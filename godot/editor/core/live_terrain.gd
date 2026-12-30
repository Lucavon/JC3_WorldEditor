class_name LiveTerrain
extends Node
## LT-4 (docs/research/LT_live_terrain.md §6.1, §7): the sculpt brush feeds the running game. While the game link is up and Live is on, every
## change of a layer's sculpt tiles (TileStore.changed, also undo / redo) marks the touched 512 m tiles dirty; ~100 ms later the dirty tiles go to the
## resident Python worker (LiveTerrainWorker -> tools/re/lt_live.py serve) as the sculpt now + the sculpt when the game's files were built; it answers
## one LTP1 payload file per LOD 9 patch the delta reaches (a 512 m tile of the layer = exactly one patch: the tile grid is the patch grid), and
## each file goes to the DLL as `lt apply PATH` over the link. A reply of `ok: false, refused: "stale base"` makes the worker re-read the file
## (`ack false`) and send again (a second time after `lt revert`); a patch the game has not loaded or is rebuilding is KEPT by the game (`pending: true`: the
## DLL applies it when the patch is back), so it counts as accepted and the chip says it "waits for the area to load" (no retry timer: a mod that still
## refuses such a patch is older than this editor, GameLink.OLD_MOD). Live terrain is part of the live link: the editor never reads or writes the game's
## jc3mod.ini for it; a game that switched it off itself (its `gates`) is "not live" with one quiet line. Nothing here blocks the UI thread: the worker is a
## thread, the link is asynchronous.
## LOD 9 only: LOD 10-12, vegetation, navmesh and the files themselves follow with the settle step (LT-5, later) or a Play ("settle pending").
##
## **Baseline.** The worker needs the TOTAL delta against the file the game loaded, but a tile store holds the whole sculpt, part of which the
## last build already contains. So the service keeps a copy of every tile as it was when the store was first seen (editor start / project open)
## and after every finished Play / Install / Restart (after_sync); delta = tile now - that copy. Edits made after the last build but before
## Live was on are therefore NOT in the game's file; the first sculpt then shows them as part of the delta (they differ from the copy only if
## they changed since). A project the game never loaded (not installed) or a tile without a built patch is "not live" (chip says why).
##
## **Ground paint (LT-5).** The paint layers' U8 stores (`<layer>/paint/<paint layer id>`, Brush > Ground / Vegetation) feed the game the same
## way: their tiles are mirrored into `<out>/paint_src/<layer>/paint/<id>/` and a `paint` request (the dab rects, the layer's paint_layer
## entities, the build the game loaded) makes the worker compute the LOD 9 ground material of the touched patches with the build's own math
## (tools/re/lt_ground.py); each payload is a `material_duplex` array the DLL writes into the patch's CPU map and its GPU texture. A paint
## layer's settings (look, limits) changing re-sends every patch it is painted on. Near vegetation follows with `world vegx 4` once the
## painting pauses (VEG_IDLE_MS; in-game 2026-10-25: the game's grass / bushes / ground cover re-sample the new ground).
##
## **Auto-settle (LT-5).** What the live path does not reach (LOD 10-12, baked trees and small plants, the vegetation settings of a paint
## layer, the files themselves so a restart keeps the edit) comes with a settle: once edits pause for SETTLE_IDLE_MS while something is
## pending, `settle_due` asks the Play controller to save the project and run a `--sync` build + live install; the sync plan re-streams only the
## patches that changed (`lt restream`). Edits made while a settle runs stay live and are re-sent against the new files afterwards.
##
## **Warm-up (WL, 2026-11-06).** A patch's first stroke used to wait for the worker process to start and for the patch to be decoded and prepared
## (0.5-1.2 s on a fast PC, many seconds on a weak laptop). While nothing else is pending, the patches round the player (nearest first, one per
## request, built ones only) go to the worker as `warm` requests, which starts it and prepares them; a stroke then waits for at most one of those.
## Again after every sync (the files changed under the worker).
##
## **Other feeds (RL-5).** Live roads (core/live_roads.gd) runs on this service: the SAME worker process (a sculpt delta composes over the road
## beds there), the same out folder and stroke counter, the same `lt apply` round with its recovery (run_round), the same settle trigger
## (mark_settle) and warm-up queue (warm_more).

signal changed  ## the chip's state or text changed
signal message(text: String)
signal settle_due  ## LT-5: edits paused with a settle pending; the Play controller answers with begin_settle() (or not: tried again later)
signal build_began  ## RL-5 R2a: a build (Build, Play, a settle) saved the project and begins: what changes after this is not in its files (begin_build)
signal settle_ended(ok: bool)  ## RL-5: the settle is over (ok: the game has its files)
signal settle_stale  ## decision #4: the document changed while a settle runs: its build is out of date (SettleController cancels it while it builds)
signal synced  ## RL-5: a Play / Install / Restart / settle finished: the game's files are the new baseline (after_sync)

const COALESCE_MS := 100
const MAX_STALE := 3
## What a mod OLDER than this editor says when the game's patch is not loaded or not built: it refused such an `lt apply` (lowercase). The current mod keeps the payload pending.
const NOT_READY := ["no stream map holds a constructed", "not plainly constructed", "terrain user data state", "cpu data state"]
const GATES := ["live_terrain.enabled", "live_terrain.apply"]  ## the game's switches this feed needs (`GameLink.gates`)
const APPLY_TIMEOUT_MS := 8000
const WORLD_MIN := -16384.0
const PATCH_M := 512.0
const GRID := 64
const PATCH_REL := "terrain/jc3/patches/patch_09_%02d_%02d.streampatch"
const SETTLE_IDLE_MS := 4000  ## LT-5: edits paused this long with a settle pending -> settle_due
const VEG_IDLE_MS := 1200  ## LT-5: ground paint paused this long -> `world vegx 4 X0 Z0 X1 Z1 ...` (near vegetation re-samples the ground: the changed area only)
const VEGX_MAX_RECTS := 256  ## the DLL takes at most this many rects in one `world vegx 4` (vegx_scope_math.h); more = the whole landscape
const VEG_PROPS := ["trees", "canopy", "plants"]  ## paint_layer settings with no live part: they only mark a settle
const WARM_RING := 1  ## WL: patches round the player's to prepare (1 = the 3 x 3 block)

var ctx: EditorContext
var link: GameLink
var enabled := true  ## the Live toggle
var worker  ## duck: request(req, cb), poll(), stop(); null = a LiveTerrainWorker made on the first send
var dropzone := ""  ## the folder the game loads patches from ("" = the game's dropzone)
var out_dir := ""  ## where the worker writes payload files ("" = user://live_terrain)
var installed := Callable()  ## () -> bool: the project is installed in the game (GameOverlay sets it; unset = yes)
var clock := Callable()  ## () -> msec; tests replace the real clock
var settle_pending := false  ## LOD 9 changed in the game since the last build: files, LOD 10-12 and the rest wait for a Play
var why := ""  ## non-empty: live is not possible for what was just edited (shown by the chip)
var note := ""  ## a partial reason (some tiles were left out)
var last: Dictionary = {}  ## the last finished round: {kind: applied | refused | unloaded (every patch waits for its area), patches (applied now), waiting (kept pending by the game), refused: [[x, z, reason]], dll_ms, calc_ms, total_ms}
var dirty: Dictionary = {}  ## store key -> {Vector2i tile: true}
var applies := 0  ## successful `lt apply` replies since the editor started
var sent := 0  ## delta requests sent to the worker
var warm_enabled := true  ## WL: prepare the patches round the player while idle
var warmed: Dictionary = {}  ## WL: Vector2i patch -> true (asked the worker to prepare it since the last sync)
var _warm_busy := false
var _warm_more: Array = []  # RL-5: patches another feed asked to prepare first (warm_more)

var bake: LiveBake  ## the finished patches (LiveBake.setup sets it): made once the edits pause, in place of what the quick rounds show; null = none (tests)

var _base: Dictionary = {}  # store key -> {Vector2i: PackedFloat32Array}: the sculpt when the game's files were built
var _watched: Dictionary = {}  # store key -> TileStore
var _due := 0
var _first_ms := 0
var _busy := false
var _after_round := Callable()  # RL-5: run_round's `on_done`
var _round_once := false  # RL-5b: the round's payloads cannot be made again by `resend` (the road material)
var _round_veg := false  # RL-5b: a ground material round: near vegetation re-samples it (`world vegx 4` once things are quiet, like after paint)
var _stroke := 0
var _pending := 0
var _agg: Dictionary = {}
var _stale: Dictionary = {}  # Vector2i patch -> consecutive stale refusals
var _resending := 0  ## patches the round is sending AGAIN after `stale base` (the game's patch changed since the worker read it): the chips say so, a refusal is only a send that ran out
var _dll_off := ""  # a refusal of the command itself (a fault, an old mod, a mod that reports no `gates` and says its switch is off): nothing is sent until a new session
var _off_by_game := ""  # the switch the game REPORTS off ("live_terrain.apply" ...): "" = none (GameLink.gates)
var _old_dll := false  # the game refused a patch the way a mod older than this editor does (not loaded: the current one keeps it pending)
var _zero := PackedFloat32Array()
# s3d-live-terrain (docs/sculpt3d.md "Live terrain on sculpted patches"): a patch the game's 3D sculpt shows is not the file's mesh, so its live heights
# go to the sculpt kernel's ground (`s3d ground_region`, the worker writes the region) and the game meshes it again; its array payloads are not sent.
var sculpt_ground: Dictionary = {}  ## the game's sculpt kernel's base ground (preview.json "ground" block: path, cols, rows, x0, z0, step, north_up; LiveSculpt3d sets it); {} = none
var sculpt_held: Dictionary = {}  ## Vector2i -> true: the LOD 9 patches the game's 3D sculpt shows (the last `s3d ground_region` reply)
var regions_sent := 0  ## `s3d ground_region` lines sent (tests)
var region_off := ""  ## the game refused `s3d ground_region` (an old mod, the sculpt switched off, no ground grid): payloads only until the next ground

# LT-5 ground paint
var paint_dirty: Dictionary = {}  ## island layer id -> Array of Rect2 (world rects painted since the last send)
var paint_sent := 0  ## paint requests sent to the worker
var _paint_watched: Dictionary = {}  # store key "<layer>/paint/<id>" -> TileStore
var _paint_base: Dictionary = {}  # store key -> {Vector2i: PackedByteArray}: the paint when the game's files were built
var _paint_tiles: Dictionary = {}  # store key -> {Vector2i: true}: tiles to write into the mirror before the next paint request
var _paint_near: Array = []  # [island layer, LOD 9 patch] under the Paint brush whose material map is not made yet (warm_paint); [] = none
var _paint_warmed := {}  # LOD 9 patch -> true: made since the last sync / change of the layers
var _round_paint := ""  # "" = a sculpt round; else the island layer of the paint round in flight
var _bus_doc: Document

# LT-5 settle
var auto_settle := true  ## the Live terrain bar's "Auto-settle" switch
var settle_asap := false  ## the pending settle does not wait for the idle pause: it starts as soon as the live feed is quiet (settle_at_once; the first 3D sculpt stroke over uniform files)
var settling := false  ## a settle build / install is running (the Play controller sets it through begin_settle / end_settle)
var settles := 0  ## settles finished since the editor started
var building := Callable()  ## () -> bool: a build chain runs (ui/main.gd: the BuildRunner of Build / Play / the settle): the build's files are being replaced
var settle_failed := false  ## the last settle's build failed (or never started): no settle starts again until the document changes (rearm_settle), never a retry loop
var settle_fail_cause := ""  ## why, in words ("" = the build ran and stopped)
var settle_restarted := false  ## decision #4: the last settle was cancelled for a newer edit (it runs again after the quiet window); cleared when the next one begins
var settle_restarts := 0  ## settles cancelled for a newer edit since the editor started
var settle_wait := ""  ## non-empty: the auto-settle waits for this to be fixed first (SettleController.refresh_gate: a road problem the build would refuse), in words
var _last_edit := 0  # msec of the last edit / apply (settle and vegx timing)
var _veg_due := 0  # msec when `world vegx 4` is due (0 = none)
var _veg_rects: Array = []  # world rects [x0, z0, x1, z1] (metres) the next `world vegx 4` covers: what the feeds changed since the last one
var _veg_all := false  # a feed did not know its area: the next `world vegx 4` covers the whole landscape (what it does with no rect)
var _scatter_ids: Dictionary = {}  # ids of scatter members added in this session (their removal marks a settle too)
var _build_snap: Dictionary = {}  # {"sculpt": {key: tiles}, "paint": {key: tiles}} as they were when the last build began (begin_build): what its files hold
var _forget_on_sync := {}  # game command -> true: what the live feeds left kept in the game's registries (`lt persist clear`, `rl forget all`); after_sync sends each once
var feed_busy := Callable()  ## () -> bool: another live feed (the roads) has an edit not sent yet or in flight: the settle waits for it (LiveRoads.setup)


func setup(p_ctx: EditorContext) -> void:
	ctx = p_ctx
	link = ctx.link
	if link != null:
		link.link_state.connect(_on_link_state)
		link.gates_changed.connect(_on_gates)
	_zero.resize(TileStore.N)


func _process(_delta: float) -> void:
	tick(_now())


func _exit_tree() -> void:
	if worker != null and worker.has_method("stop"):
		worker.stop()


func _now() -> int:
	return int(clock.call()) if clock.is_valid() else Time.get_ticks_msec()


func set_enabled(on: bool) -> void:
	if on == enabled:
		return
	enabled = on
	if on:
		_new_session()
	else:
		dirty.clear()
	changed.emit()


## Main loop step (tests call it with their own clock).
func tick(now: int) -> void:
	_scan()
	if worker != null:
		worker.poll()
	flush(now)
	_warm_tick()
	_settle_tick(now)


## WL: while nothing else is pending, one `warm` request for the nearest built patch round the player that the worker has not prepared yet.
func _warm_tick() -> void:
	if not warm_enabled or not enabled or _warm_busy or _busy or blocked() or not dirty.is_empty() or not paint_dirty.is_empty() or held():
		return
	if not _link_up() or not link.has_player or ctx == null or ctx.doc == null:
		return
	if installed.is_valid() and not bool(installed.call()):
		return
	if worker != null and worker.has_method("busy") and worker.busy():
		return
	if not _paint_near.is_empty():  # what the brush is over goes first
		var req := _paint_req(_paint_near[0], [], [_paint_near[1]])
		_paint_warmed[_paint_near[1]] = true
		_paint_near = []
		if not req.is_empty():
			req["warm"] = true
			ensure_worker()
			_warm_busy = true
			worker.request(req, func(_r: Dictionary) -> void: _warm_busy = false)
			return
	var p := Vector2i(-1, -1)
	while not _warm_more.is_empty() and p.x < 0:  # RL-5: the patches along the selected road first
		var q: Vector2i = _warm_more.pop_front()
		if not warmed.has(q) and FileAccess.file_exists(patch_file(q)):
			p = q
	if p.x < 0:
		p = warm_target(Vector2(link.player.x, link.player.z), WorldBounds.of_doc(ctx.doc).rect)
	if p.x < 0:
		return
	warmed[p] = true
	ensure_worker()
	_warm_busy = true
	worker.request({"op": "warm", "patches": [[p.x, p.y]]}, func(_r: Dictionary) -> void: _warm_busy = false)


## The Paint brush is over the world rect `rect` of island layer `layer` (map or game, no stroke yet): a patch's first stroke needs its whole
## material map (seconds), later ones only what they touch, so the map is made now.
func warm_paint(layer: String, rect: Rect2) -> void:
	if not enabled or not _link_up() or ctx == null or ctx.doc == null:
		return
	for p: Vector2i in tiles_of(rect, WorldBounds.of_doc(ctx.doc).rect.position):
		if not _paint_warmed.has(p) and FileAccess.file_exists(patch_file(p)):
			_paint_near = [layer, p]
			return


## RL-5: patches (Vector2i) to prepare before the ones round the player (the ones along a selected road); built ones only, each once per sync.
func warm_more(patches: Array) -> void:
	for p in patches:
		var q := Vector2i(int(p[0]), int(p[1])) if p is Array else (p as Vector2i)
		if not warmed.has(q) and not _warm_more.has(q):
			_warm_more.append(q)


## WL: the nearest patch to `at` (world X, Z) within WARM_RING of the one under it that has a built file and is not warmed yet; (-1, -1) = none.
func warm_target(at: Vector2, world: Rect2) -> Vector2i:
	var grid := roundi(world.size.x / PATCH_M)
	var c := Vector2i(floori((at.x - world.position.x) / PATCH_M), floori((at.y - world.position.y) / PATCH_M))
	var best := Vector2i(-1, -1)
	var best_d := INF
	for dz in range(-WARM_RING, WARM_RING + 1):
		for dx in range(-WARM_RING, WARM_RING + 1):
			var p := c + Vector2i(dx, dz)
			if p.x < 0 or p.y < 0 or p.x >= grid or p.y >= grid or warmed.has(p):
				continue
			var centre := world.position + (Vector2(p) + Vector2(0.5, 0.5)) * PATCH_M
			var d := centre.distance_squared_to(at)
			if d < best_d and FileAccess.file_exists(patch_file(p)):
				best = p
				best_d = d
	return best


## LT-5: the debounced vegetation reload after ground paint, and settle_due once everything is quiet.
func _settle_tick(now: int) -> void:
	if not enabled or not _link_up():
		return
	var feed := feed_busy.is_valid() and bool(feed_busy.call())  # (R3: a live feed is sending or holds an edit it has not sent: the near vegetation waits for its chain, so a `veg set` comes before the `vegx`)
	var quiet := not _busy and dirty.is_empty() and paint_dirty.is_empty() and not feed and not (bake != null and bake.busy())  # (the finished patches first: they bring their own plants, and the settle then changes nothing on screen)
	if _veg_due > 0 and quiet and now >= _veg_due:
		_veg_due = 0
		var vegx := vegx_line()
		_veg_rects = []
		_veg_all = false
		SessionLog.trace("terrain", vegx.left(160))
		link.request(vegx, Callable(), 15000)
	if auto_settle and settle_pending and quiet and not settling and not settle_blocked() and _veg_due == 0 and _last_edit > 0 and (settle_asap or now - _last_edit >= SETTLE_IDLE_MS):
		_last_edit = now  # asked once per quiet window: a settle nobody could start (Play busy, frozen project) is asked again after the next one; one that ran and failed is not (settle_failed)
		settle_asap = false
		SessionLog.trace("terrain", "settle due: edits paused, a settle is pending")
		settle_due.emit()


## The near vegetation has to re-sample the ground or rebuild from edited blocks (a paint stroke, a road's material, R3: a tree clearing): `world vegx 4` goes out once things
## are quiet (VEG_IDLE_MS after the last call, and not while a live feed has a chain in flight). One place for every feed, and the one place that knows the rects: a feed passes
## the world rects of what it changed ([x0, z0, x1, z1] in metres: `patch_rects` for patches, the worker's corridor rects for roads); no rect = it does not know its area, the whole
## landscape (the DLL's reading of a vegx with no rect). The rects of everything wanted meanwhile go out in ONE command.
func want_vegx(rects: Array = []) -> void:
	if rects.is_empty():
		_veg_all = true
	else:
		_veg_rects.append_array(rects)
	_veg_due = _now() + VEG_IDLE_MS


## The near vegetation of these world rects is made (the game does it with the finished patches it takes): nothing wanted inside them any more.
func veg_done(rects: Array) -> void:
	_veg_rects = _veg_rects.filter(func(r: Array) -> bool:
		for b: Array in rects:
			if minf(r[0], r[2]) >= b[0] and minf(r[1], r[3]) >= b[1] and maxf(r[0], r[2]) <= b[2] and maxf(r[1], r[3]) <= b[3]:
				return false
		return true)
	if _veg_rects.is_empty() and not _veg_all:
		_veg_due = 0


## Nothing of the live feeds is waiting or on its way: what the game shows is the project as it is now (as the quick rounds can show it).
func is_quiet() -> bool:
	return not _busy and dirty.is_empty() and paint_dirty.is_empty() and not (feed_busy.is_valid() and bool(feed_busy.call()))


## `world vegx 4` with the wanted rects merged (touching ones into one), or alone for the whole landscape.
func vegx_line() -> String:
	var line := "world vegx 4"
	if _veg_all or _veg_rects.is_empty():
		return line
	var rs := merge_rects(_veg_rects)
	if rs.size() > VEGX_MAX_RECTS:
		return line
	for r: Array in rs:
		line += " %.1f %.1f %.1f %.1f" % [r[0], r[1], r[2], r[3]]
	return line


## Overlapping or touching rects [x0, z0, x1, z1] become one (their bounding box): fewer rects for the DLL, the same area or a little more. Sorted by x, then z.
static func merge_rects(rects: Array) -> Array:
	var out: Array = []
	for r: Array in rects:
		var cur: Array = [minf(float(r[0]), float(r[2])), minf(float(r[1]), float(r[3])), maxf(float(r[0]), float(r[2])), maxf(float(r[1]), float(r[3]))]
		var again := true
		while again:
			again = false
			for i in out.size():
				var o: Array = out[i]
				if cur[0] <= o[2] and o[0] <= cur[2] and cur[1] <= o[3] and o[1] <= cur[3]:
					cur = [minf(cur[0], o[0]), minf(cur[1], o[1]), maxf(cur[2], o[2]), maxf(cur[3], o[3])]
					out.remove_at(i)
					again = true
					break
		out.append(cur)
	out.sort_custom(func(a: Array, b: Array) -> bool: return a[0] < b[0] or (a[0] == b[0] and a[1] < b[1]))  # (the same command whatever order the feeds came in)
	return out


## The world rects of LOD 9 patches (Vector2i grid cells of this project's world): 512 m squares.
func patch_rects(patches: Array) -> Array:
	var origin := WorldBounds.of_doc(ctx.doc).rect.position if ctx != null and ctx.doc != null else Vector2(WORLD_MIN, WORLD_MIN)
	var out: Array = []
	for p: Vector2i in patches:
		var o := origin + Vector2(p) * PATCH_M
		out.append([o.x, o.y, o.x + PATCH_M, o.y + PATCH_M])
	return out


## RL-5 fixes (review #1): a build is replacing the ground files (a settle, Play or Build). No feed may reach the worker now: it would map the files the
## build must replace (Windows refuses that). What is edited meanwhile stays dirty and goes out when the build is over (the next tick sees this false).
func held() -> bool:
	return settling or (building.is_valid() and bool(building.call()))


## The auto-settle must not start now: its last build failed (until the document changes) or a problem the build would stop on is still there (settle_wait).
func settle_blocked() -> bool:
	return settle_failed or settle_wait != ""


## The SettleController's answer to "is there a problem the build would stop on" ("" = none). It is a state, set when the problem list changes (no polling); the
## settle starts by itself on the next tick after it is cleared.
func set_settle_wait(why: String) -> void:
	if why == settle_wait:
		return
	if why == "":
		_last_edit = _now()  # R2a (U1): lifting the hold is no reason to skip the quiet window (the edit that lifted it goes out first, the settle follows)
	settle_wait = why
	changed.emit()


## The document changed (an edit, an undo, a redo, a sculpt stroke, a project setting): the settle's quiet window starts again (R2a: an undo is an edit like any
## other, its live final goes out first), and after a failed settle that may be the fix, so it may start again once the window has passed. Nothing else re-arms
## a failed settle (no timer): the old "asked again after every quiet window" built the same failing project every ~4 s.
func rearm_settle() -> void:
	_last_edit = _now()
	if settling:  # decision #4: the running settle builds what was there before this change: it is stale (cancelled while it builds)
		settle_stale.emit()
	if not settle_failed:
		return
	settle_failed = false
	settle_fail_cause = ""
	changed.emit()


## An edit that matters to the settle (sculpt, paint, a setting with no live part): the quiet window starts again, and a failed settle may run again.
func _edited() -> void:
	rearm_settle()


## What the user is told about the settle while it is stopped or waits ("" = nothing special): the status bar, the Live popover and the tooltips say this.
func settle_status() -> String:
	if settle_failed:
		return "Settle stopped: %s. Your next edit tries again." % (settle_fail_cause if settle_fail_cause != "" else "the build failed; ▶ Play shows what it refused")
	if settle_wait != "" and auto_settle and settle_pending:
		return "Settle waits: %s" % settle_wait
	if settle_restarted and settle_pending and not settling:
		return SETTLE_RESTARTED % (SETTLE_IDLE_MS / 1000)
	return ""


## decision #4: the words when an edit cancelled a settle's build (status bar, Live popover, the settle's banner).
const SETTLE_RESTARTED := "Settle restarted: you edited while it built, so that build was out of date. Your edits are live; the settle builds again %d s after you stop editing."


## The Play controller starts a settle: the stores as they are now are what it builds (edits from here on are re-sent afterwards).
func begin_settle() -> void:
	settling = true
	settle_restarted = false
	SessionLog.trace("terrain", "settle begins")
	changed.emit()


## R2a: a build begins (BuildPlay._build_job: Build, Play and the settle all come through it; the project was saved just before): the stores as they are now are what
## its files will hold. Whatever is edited from here on (held while the build runs) is not in them: after_sync makes the baseline THIS, not the stores as they are when the
## build is over (Play used to take the current ones and so dropped the edits made meanwhile).
func begin_build() -> void:
	SessionLog.trace("terrain", "a build begins (the game's files are replaced: live edits wait)")
	_build_snap = {"sculpt": {}, "paint": {}}
	for key: String in _watched:
		_build_snap["sculpt"][key] = _snapshot(_watched[key])
	for key: String in _paint_watched:
		_build_snap["paint"][key] = _snapshot(_paint_watched[key])
	build_began.emit()


## The settle finished (ok: the game has the new files): the baseline becomes what it built; anything edited meanwhile goes live again.
## superseded (decision #4): an edit cancelled its build (out of date): not a failure; the settle stays pending and runs again after the quiet window
## (the edit restarted it), and the edits held for the few moments of the cancel go out at once.
func end_settle(ok: bool, cause: String = "", superseded := false) -> void:
	SessionLog.trace("terrain", "settle over: %s%s" % ["ok" if ok else ("restarted (an edit made its build out of date)" if superseded else "failed"),
		"" if ok or superseded or cause == "" else " (%s)" % cause.left(160)])
	settling = false
	if ok:
		settles += 1
		after_sync()  # (the baseline is the build's snapshot; what was edited since is marked again and a settle is pending for it)
	else:
		_build_snap = {}  # (no new files: nothing to compare with)
	if superseded:
		settle_pending = true
		settle_restarted = true
		settle_restarts += 1
	settle_failed = not ok and not superseded  # stays failed until the document changes (rearm_settle)
	settle_fail_cause = "" if ok or superseded else cause
	settle_ended.emit(ok)
	changed.emit()


# --- watching the stores ---------------------------------------------------------------------

## Sculpt stores come and go with the brush tool: find the new ones (snapshot their tiles as the baseline) and drop the gone ones.
func _scan() -> void:
	if ctx == null or ctx.doc == null:
		return
	if _bus_doc != ctx.doc:
		_bus_doc = ctx.doc
		ctx.doc.bus.entity_changed.connect(_on_entity_changed)
		ctx.doc.bus.entity_added.connect(_on_entity_added)
		ctx.doc.bus.entity_removed.connect(_on_entity_removed)
		ctx.doc.bus.project_changed.connect(func(_k: String) -> void: rearm_settle())  # (a project setting is part of what a build reads, too)
	for key: String in ctx.doc.tiles:
		var st: TileStore = ctx.doc.tiles[key]
		if key.ends_with("/sculpt"):
			if _watched.get(key) != st:
				watch(key, st)
		elif key.contains("/paint/"):
			if _paint_watched.get(key) != st:
				watch_paint(key, st)
	for key: String in _watched.keys():
		if not ctx.doc.tiles.has(key) or ctx.doc.tiles[key] != _watched[key]:
			_watched.erase(key)
			_base.erase(key)
			dirty.erase(key)
	for key: String in _paint_watched.keys():
		if not ctx.doc.tiles.has(key) or ctx.doc.tiles[key] != _paint_watched[key]:
			_paint_watched.erase(key)
			_paint_base.erase(key)
			_paint_tiles.erase(key)


## Starts following `store` (key "<layer id>/sculpt"): its tiles as they are now are the baseline.
func watch(key: String, store: TileStore) -> void:
	_watched[key] = store
	_base[key] = _snapshot(store)
	store.changed.connect(_on_changed.bind(key))


func _snapshot(store: TileStore) -> Dictionary:
	var out := {}
	for t: Vector2i in store.keys():
		var d = store.get_tile(t)
		if d != null:
			out[t] = d.duplicate()
	return out


## LT-5: starts following a paint store (key "<layer id>/paint/<paint layer id>"): its tiles now are the baseline and go into the mirror.
func watch_paint(key: String, store: TileStore) -> void:
	_paint_watched[key] = store
	var base := _snapshot(store)
	var early: Array = []  # a store first seen mid-stroke (made at the stroke's start): its touched tiles as they were before it
	var before := store.stroke_before()
	for t: Vector2i in before:
		if before[t] == null:
			base.erase(t)
		else:
			base[t] = before[t].duplicate()
		var r := _changed_rect(store, t, before[t])  # the dabs so far, not the whole tile (a tile rect reaches 9 patches)
		if r.has_area():
			early.append(r)
	_paint_base[key] = base
	var all := {}
	for t: Vector2i in store.keys():
		all[t] = true
	_paint_tiles[key] = all
	store.changed.connect(_on_paint_changed.bind(key))
	if not early.is_empty() and enabled:
		_mark_paint(key.get_slice("/", 0), early)


## World rect of the samples of tile `t` that differ from `old` (null = all zero), one sample of margin; empty when none differ.
static func _changed_rect(store: TileStore, t: Vector2i, old) -> Rect2:
	var cur = store.get_tile(t)
	var n := TileStore.TILE
	var c0 := n
	var c1 := -1
	var r0 := n
	var r1 := -1
	for r in n:
		for c in n:
			var a: int = int(cur[r * n + c]) if cur != null else 0
			var b: int = int(old[r * n + c]) if old != null else 0
			if a != b:
				c0 = mini(c0, c)
				c1 = maxi(c1, c)
				r0 = mini(r0, r)
				r1 = maxi(r1, r)
	if c1 < 0:
		return Rect2()
	var o := store.tile_rect(t).position
	return Rect2(o + Vector2(c0 - 1, r0 - 1) * TileStore.STEP, Vector2(c1 - c0 + 2, r1 - r0 + 2) * TileStore.STEP)


func _on_paint_changed(rect: Rect2, key: String) -> void:
	var st: TileStore = _paint_watched.get(key)
	if st == null:
		return
	for t in tiles_of(rect, st.origin):
		(_paint_tiles[key] as Dictionary)[t] = true
	if not enabled:
		return
	_mark_paint(key.get_slice("/", 0), [rect])


func _mark_paint(layer: String, rects: Array) -> void:
	if not paint_dirty.has(layer):
		paint_dirty[layer] = []
	(paint_dirty[layer] as Array).append_array(rects)
	if _first_ms == 0:
		_first_ms = _now()
	_due = _now() + COALESCE_MS
	_edited()
	changed.emit()


## A paint layer's settings changed (or it was added): every patch it is painted on gets its ground again.
func _on_entity_changed(id: String, props: Array) -> void:
	rearm_settle()  # (any entity, any kind: the settle's build looks at all of them)
	if not enabled or ctx == null or ctx.doc == null or not ctx.doc.has_entity(id) or ctx.doc.get_entity(id).kind != "paint_layer":
		return
	var layer := ctx.doc.get_entity(id).parent
	if not props.is_empty() and props.all(func(k) -> bool: return str(k) in VEG_PROPS):
		mark_settle()  # baked trees / canopy / plants: nothing live, the settle brings them
		return
	var st: TileStore = _paint_watched.get(layer + "/paint/" + id)
	if st != null:
		_mark_paint(layer, st.keys().map(func(t: Vector2i) -> Rect2: return st.tile_rect(t)))


func _on_entity_added(id: String) -> void:
	_on_entity_changed(id, [])
	if _is_scatter_member(id):  # S1 members stand in the game at once (live spawn previews); the settle makes them real objects
		_scatter_ids[id] = true
		mark_settle()


func _on_entity_removed(id: String) -> void:
	rearm_settle()
	if _scatter_ids.has(id):
		_scatter_ids.erase(id)
		mark_settle()
	_on_paint_layer_gone(id)


func _is_scatter_member(id: String) -> bool:
	if ctx == null or ctx.doc == null or not ctx.doc.has_entity(id):
		return false
	var e: Entity = ctx.doc.get_entity(id)
	if e.kind != "prop" or not ctx.doc.has_entity(e.parent):
		return false
	var g: Entity = ctx.doc.get_entity(e.parent)
	return g.kind == "group" and g.props.get("scatter") is Dictionary


## Something with no live part of its own changed (a vegetation setting, scatter members): only the settle brings it.
func mark_settle() -> void:
	if not enabled:
		return
	settle_pending = true
	_edited()
	changed.emit()


## Like mark_settle, and the settle does not wait for the idle pause: it starts as soon as the live edits are out (an event, not a shorter timer). The 3D sculpt's first stroke over uniform
## patch files: the files turn adaptive at once, so the rim ledge against the uniform neighbours lasts one settle. A later edit still restarts a running one (decision #4).
func settle_at_once() -> void:
	if not enabled:
		return
	mark_settle()
	settle_asap = true


func _on_paint_layer_gone(id: String) -> void:
	if not enabled:
		return
	for key: String in _paint_watched.keys():
		if key.ends_with("/paint/" + id):
			var st: TileStore = _paint_watched[key]
			_mark_paint(key.get_slice("/", 0), st.keys().map(func(t: Vector2i) -> Rect2: return st.tile_rect(t)))


func _on_changed(rect: Rect2, key: String) -> void:
	if not enabled:
		return
	var st: TileStore = _watched.get(key)
	if st == null:
		return
	for t in tiles_of(rect, st.origin):
		if not dirty.has(key):
			dirty[key] = {}
		dirty[key][t] = true
	if _first_ms == 0:
		_first_ms = _now()
	_due = _now() + COALESCE_MS
	_edited()
	changed.emit()


## The tiles (i, j) of the store (counted from `origin`) a world rect touches. A rect that ends exactly on a tile border does not touch the next tile.
static func tiles_of(rect: Rect2, origin: Vector2) -> Array:
	var out: Array = []
	var e := rect.end - Vector2(0.001, 0.001)
	var i0 := floori((rect.position.x - origin.x) / PATCH_M)
	var j0 := floori((rect.position.y - origin.y) / PATCH_M)
	var i1 := floori((e.x - origin.x) / PATCH_M)
	var j1 := floori((e.y - origin.y) / PATCH_M)
	for j in range(maxi(j0, 0), j1 + 1):
		for i in range(maxi(i0, 0), i1 + 1):
			out.append(Vector2i(i, j))
	return out


## LOD 9 patch (px, pz) of tile `t` of a layer at `origin`: a 512 m tile is exactly one patch. (-1, -1) = off the grid or the origin is not on it.
## `world`: the project's world rectangle (WorldBounds.rect); patches count from its corner, as the builder names them (Europe: 128 x 128 from (-27648, -39936)).
static func patch_of(origin: Vector2, t: Vector2i, world := Rect2(WORLD_MIN, WORLD_MIN, GRID * PATCH_M, GRID * PATCH_M)) -> Vector2i:
	var corner := world.position
	var grid := roundi(world.size.x / PATCH_M)
	if not is_zero_approx(fposmod(origin.x - corner.x, PATCH_M)) or not is_zero_approx(fposmod(origin.y - corner.y, PATCH_M)):
		return Vector2i(-1, -1)
	var p := Vector2i(roundi((origin.x - corner.x) / PATCH_M) + t.x, roundi((origin.y - corner.y) / PATCH_M) + t.y)
	return p if p.x >= 0 and p.y >= 0 and p.x < grid and p.y < grid else Vector2i(-1, -1)


func patch_file(p: Vector2i) -> String:
	var dz := dropzone if dropzone != "" else Paths.game_dir().path_join("dropzone")
	return dz.path_join(PATCH_REL % [p.x, p.y])


# --- the cycle -------------------------------------------------------------------------------

func _link_up() -> bool:
	return link != null and link.is_connected_to_game()


## Sends what is due: the coalesced dirty tiles. (No retry timer: a patch the game cannot take yet is kept by the game, see `_on_apply`.)
func flush(now: int) -> void:
	if not enabled or _busy or not _link_up() or blocked() or held():
		return
	if not dirty.is_empty():
		if now >= _due:
			_send_delta(now)
		return
	if not paint_dirty.is_empty():
		if now >= _due:
			_send_paint(now)


## Nothing may be sent: the game refused the command itself (or is older than this editor), or it reports this feed's switch off.
func blocked() -> bool:
	return _dll_off != "" or _off_by_game != ""


func _new_agg(now: int) -> Dictionary:
	return {"t0": _first_ms if _first_ms > 0 else now, "ok": [], "waiting": [], "fail": [], "dll_ms": 0.0, "calc_ms": 0.0}


## The folders the game loads terrain patches from (vanilla's archives after them).
func roots() -> Array:
	return [dropzone if dropzone != "" else Paths.game_dir().path_join("dropzone")]


func ensure_worker() -> void:
	if worker == null:
		var w := LiveTerrainWorker.new()
		w.roots = roots()
		if ctx != null and ctx.doc != null:  # WL: a 65 km world has 128 LOD 9 patches a side; the worker dropped every patch past 63
			w.extra_args = ["--grid", str(roundi(WorldBounds.of_doc(ctx.doc).rect.size.x / PATCH_M))]
		worker = w


func out_path() -> String:
	var d := out_dir if out_dir != "" else OS.get_user_data_dir().path_join("live_terrain")
	DirAccess.make_dir_recursive_absolute(d)
	return d


func _send_delta(now: int) -> void:
	why = ""
	note = ""
	if installed.is_valid() and not bool(installed.call()):
		dirty.clear()
		why = "the project is not installed in the game yet (▶ Play first)"
		_first_ms = 0
		changed.emit()
		return
	var tiles: Array = []
	var left_out := 0
	var reason := ""
	for key: String in dirty:
		var st: TileStore = _watched.get(key)
		if st == null:
			continue
		for t: Vector2i in dirty[key]:
			var p := patch_of(st.origin, t, WorldBounds.of_doc(ctx.doc).rect)
			var r := "the layer origin is off the 512 m grid" if p.x < 0 else ("" if FileAccess.file_exists(patch_file(p))
				else "no built terrain patch for tile %d, %d (outside the built island, or not built yet: ▶ Play)" % [p.x, p.y])
			if r != "":
				reason = r
				left_out += 1
				continue
			var cur = st.get_tile(t)
			tiles.append({"x": p.x, "z": p.y, "cur": _zero.duplicate() if cur == null else (cur as PackedFloat32Array).duplicate(),
				"base": (_base.get(key, {}) as Dictionary).get(t)})
	dirty.clear()
	if tiles.is_empty():
		why = reason
		_first_ms = 0
		changed.emit()
		return
	if left_out > 0:
		note = "%d tile%s not live: %s" % [left_out, "" if left_out == 1 else "s", reason]
	ensure_worker()
	_busy = true
	_stroke += 1
	sent += 1
	_agg = _new_agg(now)
	var req := {"op": "delta", "stroke": _stroke, "out": out_path(), "mode": "set", "tiles": tiles}
	var bdir := EditorContext.build_dir_of(ctx.doc.meta.get("project", {}))
	if bdir != "":  # (the worker takes the layer's own bake of the sculpt from it: seabed, shore, pads, road beds as the build makes them)
		req["build"] = bdir
		req["layer"] = Placement.live_island(ctx.doc)
	worker.request(req, _on_calc)
	changed.emit()


## LT-5: the paint rects of one island layer go to the worker (the other layers' wait for the next round).
func _send_paint(now: int) -> void:
	why = ""
	note = ""
	var layer: String = paint_dirty.keys()[0]
	var rects: Array = paint_dirty[layer]
	paint_dirty.erase(layer)
	if installed.is_valid() and not bool(installed.call()):
		paint_dirty.clear()
		why = "the project is not installed in the game yet (▶ Play first)"
		_first_ms = 0
		changed.emit()
		return
	var wr: Array = []
	for r: Rect2 in rects:
		wr.append([r.position.x, r.position.y, r.end.x, r.end.y])
	_agg = _new_agg(now)
	_send_paint_req(layer, wr, [])


func _send_paint_req(layer: String, rects: Array, patches: Array) -> void:
	var req := _paint_req(layer, rects, patches)
	if req.is_empty():
		_first_ms = 0
		changed.emit()
		return
	ensure_worker()
	_busy = true
	_round_paint = layer
	_stroke += 1
	paint_sent += 1
	req["stroke"] = _stroke
	worker.request(req, _on_calc)
	changed.emit()


## The worker's `paint` request ({} = the layer is gone): the layer's paint as it is now, for world rects and LOD 9 patches.
func _paint_req(layer: String, rects: Array, patches: Array) -> Dictionary:
	var e: Entity = ctx.doc.get_entity(layer) if ctx != null and ctx.doc != null else null
	if e == null:
		return {}
	var src := _mirror_paint(layer)
	var layers: Array = []
	for id: String in ctx.doc.children_of(layer):
		var pe: Entity = ctx.doc.get_entity(id)
		if pe.kind == "paint_layer":
			layers.append([id, pe.props])
	var c := Placement.layer_cells(ctx.doc, layer)
	var o := Document.xz(e.props.get("origin", [0, 0]))
	var plist: Array = []
	for p: Vector2i in patches:
		plist.append([p.x, p.y])
	return {"op": "paint", "out": out_path(), "build": EditorContext.build_dir_of(ctx.doc.meta.get("project", {})),
		"layer_dir": src, "origin": [o.x, o.y], "cells": [int(c.x), int(c.y)], "layers": layers, "rects": rects, "patches": plist}


## Writes the paint tiles of `layer` that changed since the last request into the mirror folder the worker reads (a tile that is gone or
## all zero is deleted there). Returns the mirror's layer folder (it holds paint/<id>/<i>_<j>.png like a project layer).
func _mirror_paint(layer: String) -> String:
	var root := out_path().path_join("paint_src").path_join(layer)
	for key: String in _paint_watched:
		if not key.begins_with(layer + "/paint/"):
			continue
		var st: TileStore = _paint_watched[key]
		var d := root.path_join(key.substr(layer.length() + 1))
		DirAccess.make_dir_recursive_absolute(d)
		for t: Vector2i in (_paint_tiles.get(key, {}) as Dictionary):
			var path := d.path_join(TileStore.file_name(t, TileStore.Format.U8))
			var data = st.get_tile(t)
			if data == null or st.is_zero(data):
				if FileAccess.file_exists(path):
					DirAccess.remove_absolute(path)
			else:
				st.write_tile_to(path, data)
		_paint_tiles[key] = {}
	# paint layers that no longer exist: their mirror folders go (spec_for only reads the ids it is given, but keep it tidy)
	return root


## RL-5: a stroke number for a request of another feed (payload file names carry it, so it is unique across feeds).
func next_stroke() -> int:
	_stroke += 1
	return _stroke


## RL-5: a round is in flight (a sculpt, paint or run_round request, its `lt apply`s and their recovery): other feeds wait.
func is_busy() -> bool:
	return _busy


## The round is re-sending patches the game refused `stale base` (its patch was re-streamed or edited since the worker read it): not a refusal yet, the chips say "sending again".
func resending() -> bool:
	return _busy and _resending > 0


## RL-5: runs a request of another feed (the roads op) as one round of this service, single flight (the caller waits while is_busy()): the
## payload files of the reply's `key` list go out as `lt apply` with the same recovery (stale base is sent again; a patch the game cannot take yet is kept by the game),
## the settle is marked when the ground changed. `on_reply(reply)` sees the worker's reply first (before anything is sent to the game);
## `on_done()` runs once the round is over (every `lt apply` answered, or the request failed): the road feed sends `rl set` then.
## `material` (RL-5b, the road material): the payloads are ground material like a paint stroke's (the chip says "ground on", `world vegx 4` follows
## after the idle wait) and `resend` cannot make them again.
func run_round(req: Dictionary, key: String, on_reply: Callable, on_done: Callable, material := false) -> void:
	SessionLog.trace("terrain", "round: worker op '%s'%s" % [str(req.get("op", "?")), " (material, no resend)" if material else ""])
	ensure_worker()
	_busy = true
	_round_once = material
	_round_veg = material
	_after_round = on_done
	_agg = _new_agg(_now())
	req["stroke"] = next_stroke()
	worker.request(req, func(r: Dictionary) -> void:
		if on_reply.is_valid():
			on_reply.call(r)
		_on_calc(r, key))
	changed.emit()


func _resend(patches: Array) -> void:
	ensure_worker()
	_busy = true
	_stroke += 1
	var list: Array = []
	for p: Vector2i in patches:
		list.append({"x": p.x, "z": p.y})
	worker.request({"op": "resend", "stroke": _stroke, "out": out_path(), "patches": list}, _on_calc)
	changed.emit()


## The worker answered: its payload files (the reply's `key` list: `patches` for sculpt / paint / resend, `payloads` for the roads op) go out
## as `lt apply`, one request each; _on_apply collects the replies.
func _on_calc(reply: Dictionary, key := "patches") -> void:
	var ms = reply.get("ms", 0.0)  # (a number; the roads op answers its stages in a dictionary: `op` is the whole request)
	_agg["calc_ms"] = float(_agg["calc_ms"]) + (float((ms as Dictionary).get("op", 0.0)) if ms is Dictionary else float(ms))
	if not reply.get("ok", false):
		_busy = false
		_round_paint = ""
		_round_once = false
		_round_veg = false
		_first_ms = 0
		_resending = 0
		last = {"kind": "refused", "patches": 0, "refused": [[-1, -1, "worker: %s" % str(reply.get("error", "?"))]], "dll_ms": 0.0,
			"calc_ms": float(_agg["calc_ms"]), "total_ms": _now() - int(_agg["t0"])}
		if reply.get("released", false):  # a build began between the request and the worker (it keeps its hands off the files): the settle brings the stroke
			mark_settle()
		changed.emit()
		_after()
		return
	if reply.get("settle") != null and not _round_once:  # rl-lag #9: the road beds of this stroke's tiles could not be composed: plain sculpt, the settle brings the rest
		note = "the exact ground of this stroke waits for the settle: %s" % str(reply["settle"])
		mark_settle()
	if reply.get("full", false):  # (a layer came, went or got other limits: every map starts anew)
		_paint_warmed.clear()
	var patches: Array = reply.get(key, [])
	var skips: Array = reply.get("skipped", [])
	# (roads too: their material on sculpted ground, and `beds`, the floor of a road that moved in a tunnel)
	_agg["painted"] = (_round_paint != "" and not (patches.is_empty() and skips.is_empty())) or reply.get("beds", false) \
		or skips.any(func(s: Dictionary) -> bool: return s.get("sculpted", false))
	_send_regions(reply.get("s3d_regions", []), _send_payloads.bind(patches))


## The payloads of a round go out as `lt apply`, except those of patches the game's 3D sculpt shows (their heights went as the ground region
## before: the file's arrays would be refused, and a material payload waits for the settle).
func _send_payloads(patches: Array) -> void:
	var send: Array = []
	for p: Dictionary in patches:
		var q := Vector2i(int(p["x"]), int(p["z"]))
		if not sculpt_held.has(q):
			send.append(p)
			continue
		var path := str(p.get("path", ""))
		if path != "" and FileAccess.file_exists(path):
			DirAccess.remove_absolute(path)
		worker.request({"op": "ack", "x": q.x, "z": q.y, "ok": false}, Callable())  # (the worker assumed it applied: the game holds the file's arrays under the sculpt)
		if not (_agg["ok"] as Array).has(q):
			(_agg["ok"] as Array).append(q)  # (its files need the settle like an applied patch)
	_pending = send.size()
	if _pending == 0:
		_finish()
		return
	for p: Dictionary in send:
		var px := int(p["x"])
		var pz := int(p["z"])
		var path := str(p.get("path", ""))
		if not _link_up():
			_on_apply({"ok": false, "error": "offline"}, px, pz, path)
		else:
			link.request("lt apply " + path, _on_apply.bind(px, pz, path), APPLY_TIMEOUT_MS)


## The `s3d ground_region` line of a worker region (lt_live.py `s3d_region`).
static func region_line(r: Dictionary) -> String:
	return "s3d ground_region %s %d %d %s %s %s %s" % [str(r["path"]), int(r["cols"]), int(r["rows"]), str(float(r["x0"])), str(float(r["z0"])),
		str(float(r["step"])), str(r.get("key", "0"))]


## Sends the worker's ground regions one after another (the game meshes the sculpted patches they reach), then `then`. Nothing is sent without a
## link, or once the game refused the command (region_off).
func _send_regions(regions: Array, then: Callable) -> void:
	if regions.is_empty() or region_off != "" or not _link_up():
		for r: Dictionary in regions:
			_drop_file(str(r.get("path", "")))
		if then.is_valid():
			then.call()
		return
	var r: Dictionary = regions[0]
	var rest := regions.slice(1)
	regions_sent += 1
	link.request(region_line(r), func(rep: Dictionary) -> void:
		_drop_file(str(r.get("path", "")))
		_on_region(rep)
		_send_regions(rest, then), 60000)  # (a replay of the whole log over the new ground can take a second)


func _drop_file(path: String) -> void:
	if path != "" and FileAccess.file_exists(path):
		DirAccess.remove_absolute(path)


## The game's answer to `s3d ground_region`: the patches the sculpt shows now (held), the ones it meshed again (applied, in a round).
func _on_region(rep: Dictionary) -> void:
	if not bool(rep.get("ok", false)):
		var err := str(rep.get("error", ""))
		SessionLog.trace("terrain", "s3d ground_region refused: %s" % err.left(160))
		if not ("timeout" in err or "offline" in err or "closed" in err):
			region_off = err
		return
	var held := {}
	for h in rep.get("held", []):
		held[Vector2i(int(h[0]), int(h[1]))] = true
	if held != sculpt_held:
		for q: Vector2i in held:
			if not sculpt_held.has(q) and worker != null:
				worker.request({"op": "ack", "x": q.x, "z": q.y, "ok": false}, Callable())  # (now under the sculpt: the game holds the file's arrays there)
		sculpt_held = held
		if worker != null:
			var list: Array = []
			for q: Vector2i in held:
				list.append([q.x, q.y])
			worker.request({"op": "s3d_held", "held": list}, Callable())
	if _busy and _agg.has("ok"):
		for m in rep.get("meshed", []):
			var q := Vector2i(int(m[0]), int(m[1]))
			if not (_agg["ok"] as Array).has(q):
				(_agg["ok"] as Array).append(q)
	SessionLog.trace("terrain", "s3d ground_region: %s, %d patch(es) meshed%s, %.1f ms" % ["changed" if rep.get("changed") != null else "unchanged",
		(rep.get("meshed", []) as Array).size(), ", log replayed" if bool(rep.get("replayed", false)) else "", float(rep.get("ms", 0.0))])


## LiveSculpt3d: the game's sculpt kernel now stands on this base ground (`s3d preview` / `s3d ground` answered ok); {} = it has none. The worker
## answers with the regions of the live heights it holds (the kernel's ground is the build's again), which go to the game at once.
func set_sculpt_ground(g: Dictionary) -> void:
	sculpt_ground = g
	region_off = ""
	if worker == null and g.is_empty():
		return
	ensure_worker()
	worker.request({"op": "s3d_ground", "ground": g if not g.is_empty() else null, "out": out_path(), "stroke": next_stroke()}, func(r: Dictionary) -> void:
		if bool(r.get("ok", false)):
			_send_regions(r.get("s3d_regions", []), Callable()))


func _on_apply(r: Dictionary, px: int, pz: int, path: String) -> void:
	if path != "" and FileAccess.file_exists(path):
		DirAccess.remove_absolute(path)  # consumed (the DLL read it when it answered)
	var p := Vector2i(px, pz)
	if r.get("ok", false):
		_agg["dll_ms"] = float(_agg["dll_ms"]) + float(r.get("ms", 0.0))
		_stale.erase(p)
		if r.get("pending", false):  # the game's patch is not loaded / being rebuilt: it KEEPS the payload and applies it when the patch is back (accepted, not applied yet)
			(_agg["waiting"] as Array).append(p)
		else:
			(_agg["ok"] as Array).append(p)
			applies += 1
	else:
		(_agg["fail"] as Array).append({"p": p, "refused": str(r.get("refused", "")), "error": str(r.get("error", "failed"))})
	_pending -= 1
	if _pending <= 0:
		_round_done()


## Every reply of one round is in: what failed gets its recovery (worker told the file's arrays are back, resend; revert; retry later).
func _round_done() -> void:
	var fails: Array = _agg["fail"]
	_agg["fail"] = []
	var again: Array = []
	var final_fail: Array = _agg.get("final", [])
	for f: Dictionary in fails:
		var p: Vector2i = f["p"]
		var text := (str(f["refused"]) + " " + str(f["error"])).to_lower()
		worker.request({"op": "ack", "x": p.x, "z": p.y, "ok": false}, Callable())  # the game holds the file's arrays (or something we do not know)
		var said := str(f["refused"] if f["refused"] != "" else f["error"])
		if "jc3mod.ini" in text or "[live_terrain]" in text:  # the game's switch is off (a mod that reports no `gates` says so in its refusal): one quiet line, nothing to click
			_dll_off = said
			final_fail.append([p.x, p.y, _dll_off])
		elif f["refused"] == "" and not ("offline" in text or "timeout" in text or "closed" in text):
			_dll_off = str(f["error"])  # no refusal: the command itself failed (an old mod without `lt`, a fault)
			final_fail.append([p.x, p.y, _dll_off])
		elif "stale" in text:
			var n := int(_stale.get(p, 0)) + 1
			_stale[p] = n
			SessionLog.trace("terrain", "patch %d,%d: the game's patch changed under the edit (stale base), send #%d of %d" % [p.x, p.y, n, MAX_STALE])
			if n >= MAX_STALE:
				_stale.erase(p)
				final_fail.append([p.x, p.y, str(f["refused"])])
			else:
				if n == 2 and link != null:
					link.fire("lt revert %d %d" % [p.x, p.y])  # something else is in the game: back to the file, then ours
				again.append(p)
		elif _is_not_ready(text):  # a mod OLDER than this editor: the current one keeps such a payload pending. No retry timer: the one old-mod message says to update it
			SessionLog.trace("terrain", "patch %d,%d: refused as a mod older than this editor does (%s)" % [p.x, p.y, said.left(120)])
			_dll_off = said
			_old_dll = true
			final_fail.append([p.x, p.y, said])
		else:  # refused for another reason: nothing the editor could send again as it is (the chip says it; the next edit of the patch sends a new payload)
			SessionLog.trace("terrain", "patch %d,%d: refused (%s)" % [p.x, p.y, said.left(120)])
			final_fail.append([p.x, p.y, said])
	_agg["final"] = final_fail
	if not again.is_empty() and _link_up():
		_resending = again.size()
		if _round_paint != "":
			_send_paint_req(_round_paint, [], again)
		else:
			_resend(again)
		return
	_finish()


func _finish() -> void:
	_busy = false
	_resending = 0
	_agg["paint"] = _round_paint != "" or _round_veg
	var before: bool = _round_once and last.get("painted", false)  # (a road's material round: the ground its road left to the finished patches still follows)
	_round_paint = ""
	_round_once = false
	_round_veg = false
	var ok_n := (_agg["ok"] as Array).size()
	var wait_n := (_agg["waiting"] as Array).size()
	var final_fail: Array = _agg.get("final", [])
	var kind := "applied"
	if not final_fail.is_empty():
		kind = "refused"
	elif wait_n > 0 and ok_n == 0:
		kind = "unloaded"
	var painted := bool(_agg.get("painted", false))  # (paint on ground sculpted since the build has no quick payload, and plants change where the material does not: the finished patches bring both)
	if ok_n + wait_n > 0 or painted:  # (a patch the game keeps pending is accepted: its files and the kept entry need the settle like an applied one)
		settle_pending = true
		forget_on_sync("lt persist clear")
		_last_edit = _now()
		if _agg["paint"] and ok_n > 0:
			want_vegx(patch_rects(_agg["ok"]))  # (the changed area only; a patch that waits has no vegetation loaded to re-sample yet)
		if bake != null:
			bake.want()
	SessionLog.trace("terrain", "round over: %s, %d patch(es) applied, %d kept by the game until its area loads, %d refused%s" % [kind, ok_n, wait_n, final_fail.size(),
		"" if final_fail.is_empty() else ", first refusal: " + str((final_fail[0] as Array)[2]).left(140)])
	last = {"kind": kind, "patches": ok_n, "waiting": wait_n, "refused": final_fail,
		"dll_ms": float(_agg["dll_ms"]), "calc_ms": float(_agg["calc_ms"]), "total_ms": _now() - int(_agg["t0"]), "paint": bool(_agg["paint"]),
		"painted": painted or before}
	_first_ms = 0
	if kind == "refused" and _dll_off != "":
		if hook_old():  # a mod older than this editor: the ONE message of the whole live link (the Game link problem), not a Live terrain one
			why = GameLink.OLD_MOD
		elif switched_off():  # the game's own switch: one quiet line in the chip's tooltip, no message
			why = _dll_off
		else:
			why = "the game refused `lt apply`: %s" % _dll_off
			message.emit("Live terrain stopped: the game refused `lt apply`: %s" % _dll_off)
	if not dirty.is_empty() or not paint_dirty.is_empty():
		_due = _now()  # more arrived meanwhile: no further wait
	changed.emit()
	_after()


## RL-5: the round is over: run_round's `on_done` (once).
func _after() -> void:
	var cb := _after_round
	_after_round = Callable()
	if cb.is_valid():
		cb.call()


# --- sessions --------------------------------------------------------------------------------

func _on_link_state(st: String) -> void:
	if st == GameLink.CONNECTED and enabled:
		_new_session()
	changed.emit()


## The game has live terrain switched off itself (its jc3mod.ini is only a kill switch): it REPORTS it (`gates`), or, a mod that reports none, its refusal says so. One quiet line, no
## button: the editor never writes the game's ini for live terrain.
func switched_off() -> bool:
	return _off_by_game != "" or "jc3mod.ini" in _dll_off or "[live_terrain]" in _dll_off


## The game's mod is older than this editor: it does not know `lt`, or it refuses a patch that is not loaded (the current one keeps it pending). The one message of the live
## link says so (GameLink.OLD_MOD), the same as for roads and trees.
func hook_old() -> bool:
	return _old_dll or GameLink.is_unknown_command(_dll_off)


## Why live terrain is not possible now ("" = it is): what the last refusal made `why`, else the switch the game reports off.
func reason() -> String:
	if why != "":
		return why
	return GameLink.gate_text(_off_by_game) if _off_by_game != "" else ""


## The game's switches, as it reports them (`GameLink.gates`): off = not live at once, with no edit refused first; on again = a new session sends what differs. A game that
## reports none (an older mod) is judged by its refusals.
func _apply_gates() -> void:
	if link != null and not link.gates.is_empty():
		_off_by_game = link.first_off(GATES)


func _on_gates() -> void:
	var was := _off_by_game
	_apply_gates()
	if was != "" and _off_by_game == "" and enabled and _link_up():
		_new_session()
	changed.emit()


func _is_not_ready(text: String) -> bool:
	for t: String in NOT_READY:
		if t in text:
			return true
	return false


## A (re)connected game or Live switched on: forget what we assumed about its state and send every tile that differs from the baseline.
func _new_session() -> void:
	SessionLog.trace("terrain", "new session: what differs from the baseline is sent again")
	_dll_off = ""
	_old_dll = false
	_off_by_game = ""
	why = ""
	_apply_gates()
	_stale.clear()
	if worker != null:
		worker.request({"op": "reset", "tiles": true}, Callable())
	sculpt_held.clear()
	if worker != null:
		worker.request({"op": "s3d_held", "held": []}, Callable())
	set_sculpt_ground({})  # (a new game: LiveSculpt3d sets it once the game's kernel has its ground)
	if bake != null:
		bake.new_session()
	mark_all_differing()


## Marks every tile of every watched store whose samples differ from the baseline (an edit made while Live was off or the game was away).
func mark_all_differing() -> void:
	for key: String in _watched:
		var st: TileStore = _watched[key]
		var base: Dictionary = _base.get(key, {})
		var seen := {}
		for t in st.keys() + base.keys():
			if seen.has(t):
				continue
			seen[t] = true
			var cur = st.get_tile(t)
			var b = base.get(t)
			if (_zero if cur == null else cur) != (_zero if b == null else b):
				if not dirty.has(key):
					dirty[key] = {}
				dirty[key][t] = true
	for key: String in _paint_watched:  # LT-5: paint tiles that differ from the build's
		var st: TileStore = _paint_watched[key]
		var base: Dictionary = _paint_base.get(key, {})
		var rects: Array = []
		var seen := {}
		for t in st.keys() + base.keys():
			if seen.has(t):
				continue
			seen[t] = true
			var cur = st.get_tile(t)
			var b = base.get(t)
			if (cur == null or st.is_zero(cur)) != (b == null or st.is_zero(b)) or (cur != null and b != null and cur != b):
				rects.append(st.tile_rect(t))
		if not rects.is_empty():
			_mark_paint(key.get_slice("/", 0), rects)
	if not dirty.is_empty() or not paint_dirty.is_empty():
		_first_ms = _now()
		_due = _now()


## R2a-2: a live path put an entry into one of the game's registries (the DLL re-applies it when the patch / road streams in again: `lt apply` keeps the patch's arrays, `rl set`
## the piece). Once a sync's files hold what was live, `cmd` drops that registry: an entry still carries the file CRCs of before the sync and would re-apply an old state when the
## files later go back to those bytes without the thing streaming in between (rl6-handles.md section 11, review #4). One place for every feed; `after_sync` sends each command once.
func forget_on_sync(cmd: String) -> void:
	_forget_on_sync[cmd] = true


## A Play / Install / Restart / settle finished: the game's files now contain the sculpt as it was when that build started (`begin_build`). New baseline: that snapshot
## (a store that did not exist yet had no tiles in the build); what was edited since is marked again and goes live, a settle is pending for it. Without a snapshot (nothing
## built in this session: an Install of an older build) the stores as they are now.
func after_sync() -> void:
	SessionLog.trace("terrain", "sync: the game's files are the new baseline")
	var snap := _build_snap
	_build_snap = {}
	var have := not snap.is_empty()
	for key: String in _watched:
		_base[key] = (snap["sculpt"].get(key, {}) as Dictionary) if have else _snapshot(_watched[key])
	for key: String in _paint_watched:
		_paint_base[key] = (snap["paint"].get(key, {}) as Dictionary) if have else _snapshot(_paint_watched[key])
	dirty.clear()
	paint_dirty.clear()
	_stale.clear()
	settle_pending = false
	settle_failed = false
	settle_fail_cause = ""
	last = {}
	why = ""
	note = ""
	warmed.clear()  # WL: the files changed: the worker re-reads them, so prepare them again
	_paint_warmed.clear()
	_paint_near = []
	_warm_more.clear()
	if _link_up():
		for cmd: String in _forget_on_sync:  # (before what was edited since goes live again below: those applies register new entries)
			link.request(cmd, Callable(), 5000)
	_forget_on_sync.clear()
	if have:
		mark_all_differing()
		if not dirty.is_empty() or not paint_dirty.is_empty():
			settle_pending = true
	if worker != null:
		worker.request({"op": "reset", "tiles": true}, Callable())
	set_sculpt_ground({})  # (the game's sculpt kernel still stands on the old build's ground: LiveSculpt3d sends the new one and sets it again)
	synced.emit()
	changed.emit()


# --- the chip --------------------------------------------------------------------------------

## "off" / "no_game" / "unavailable" / "working" / "waiting" / "refused" / "unloaded" / "applied" / "ready"
func state() -> String:
	if not enabled:
		return "off"
	if not _link_up():
		return "no_game"
	if reason() != "":
		return "unavailable"
	if _busy:
		return "working"
	if settling:
		return "settling"
	if not dirty.is_empty() or not paint_dirty.is_empty():
		return "held" if held() else "waiting"
	var k := str(last.get("kind", ""))
	if k == "refused" or k == "unloaded" or k == "applied":
		return k
	return "ready"


func chip_text() -> String:
	match state():
		"off":
			return "Live terrain: off"
		"no_game":
			return "Live terrain: no game"
		"unavailable":
			return "Live terrain: not live (switched off in the game)" if switched_off() else "Live terrain: not live"
		"working":
			return "Live terrain: sending again (the game's ground changed)..." if _resending > 0 else "Live terrain: working..."
		"waiting":
			return "Live terrain: waiting..."
		"held":
			return "Live terrain: waits for the build"
		"settling":
			return "Live terrain: settling (building the files)..."
		"refused":
			var r: Array = (last.get("refused", []) as Array)
			var n := r.size()
			return "Live terrain: refused %s%s" % [_short(LiveRoadsText.ground(str((r[0] as Array)[2]) if n > 0 else "?")), "" if n <= 1 else " (+%d)" % (n - 1)]
		"unloaded":
			var w := int(last["waiting"])
			return "Live terrain: %d patch%s wait%s for the area to load" % [w, "" if w == 1 else "es", "s" if w == 1 else ""]
		"applied":
			var n := int(last["patches"])
			var w := int(last.get("waiting", 0))
			if n == 0 and last.get("painted", false):
				return "Live terrain: ground follows..." if bake != null and bake.busy() else "Live terrain: ground on"
			if n == 0:
				return "Live terrain: no change"
			return "Live terrain: %s %d patch%s, %s ms%s" % ["ground on" if last.get("paint", false) else "applied", n, "" if n == 1 else "es",
				_ms(float(last["total_ms"])), "" if w == 0 else " · %d waiting for the area to load" % w]
	return "Live terrain: ready"


func chip_tooltip() -> String:
	var lines := PackedStringArray()
	match state():
		"off":
			lines.append("Sculpting does not reach the running game until the next Play.")
		"no_game":
			lines.append("Start the game (or ▶ Play) and the link connects; sculpt strokes then show in the game within a fraction of a second.")
		"unavailable":
			if switched_off():
				lines.append("Live terrain is switched off in the game itself (its jc3mod.ini); your sculpting reaches the game with the next ▶ Play.")
				lines.append("Details: %s" % reason())
			elif hook_old():
				lines.append(GameLink.OLD_MOD + ".")
			else:
				lines.append("Not live: %s." % reason())
		"working":
			if _resending > 0:
				lines.append("The game's patch was re-streamed or changed since the editor read it. The editor reads it again and sends it again, up to %d times; only a send that runs out is a refusal." % MAX_STALE)
			else:
				lines.append("Sculpt strokes go into the running game live (LOD 9 ground and collision).")
		"refused":
			for r: Array in last.get("refused", []):
				lines.append("Patch %s, %s: %s" % [str(r[0]), str(r[1]), LiveRoadsText.ground(str(r[2]), true)] if int(r[0]) >= 0 else LiveRoadsText.ground(str(r[2]), true))
			var raw := PackedStringArray()
			for r: Array in last.get("refused", []):
				if LiveRoadsText.ground(str(r[2])) != str(r[2]) and not raw.has(str(r[2])):
					raw.append(str(r[2]))
			if not raw.is_empty():
				lines.append("Details: " + " | ".join(raw))
		"unloaded":
			lines.append("The game has not built %s yet (its terrain window is about 2 km round the camera, and a patch the streamer is rebuilding is not ready). The game keeps the edit and applies it by itself when the area is there; Follow or fly the game camera there to load it." % [
				"this patch" if int(last["waiting"]) == 1 else "these patches"])
		"held":
			lines.append("A build is replacing the game's files: your sculpt goes into the game as soon as it is over.")
		"settling":
			lines.append("A settle is building the files in the background. An edit now makes that build out of date: it is cancelled at once, your edit goes live, and the settle builds again %d s after you stop editing." % (SETTLE_IDLE_MS / 1000))
		"applied":
			if int(last["patches"]) == 0 and last.get("painted", false):
				lines.append("Ground that was sculpted in 3D gets its paint and its roads with the finished terrain, a few seconds after your last edit.")
			else:
				lines.append("Applied %d patch(es): worker %s ms, game %s ms, edit to screen %s ms." % [int(last["patches"]), _ms(float(last["calc_ms"])),
					_ms(float(last["dll_ms"])), _ms(float(last["total_ms"]))])
			if int(last.get("waiting", 0)) > 0:
				lines.append("%d more patch(es) are not built in the game yet: it keeps the edit and applies it by itself when the area loads." % int(last["waiting"]))
		_:
			lines.append("Sculpt strokes go into the running game live (LOD 9 ground and collision).")
	if note != "":
		lines.append(note)
	if settle_pending:
		lines.append(settle_hint())
	return "\n".join(lines)


func settle_hint() -> String:
	var s := settle_status()
	if s != "":
		return s + (" The build would stop on it, so none is started; ▶ Play builds anyway and shows the problem." if settle_wait != "" and not settle_failed else "")
	if auto_settle and settle_asap:
		return "Settle pending: the first 3D sculpt turns the layer's terrain files adaptive, so the build starts as soon as the edit is live (Auto-settle saves the project and builds in the background)."
	if auto_settle:
		return "Settle pending: far terrain, baked trees / plants and the files follow %d s after you stop editing (Auto-settle saves the project and builds in the background)." % (SETTLE_IDLE_MS / 1000)
	return "Settle pending: far terrain, baked trees / plants and the files change only with ▶ Play (build), or switch Auto-settle on."


static func _ms(v: float) -> String:
	return "%d" % roundi(v) if v >= 10.0 else "%.1f" % v


static func _short(s: Variant) -> String:
	var t := str(s)
	return t if t.length() <= 48 else t.left(45) + "..."
