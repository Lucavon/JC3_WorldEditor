class_name LiveRoads
extends Node
## RL-5 (docs/research/RL_roads_live.md §3.1, §3.4 "Feed", contract RLP1 §3.5a): editing a road in the editor edits it in the running game.
## It listens to the document: a road's `points` (a map drag through ShapeHandles, an insert, an end extension, undo / redo, the Inspector's
## table), its junctions or its other geometry settings changing marks that road dirty. WHILE the drag lasts (a Document interaction) the
## dirty roads go to the resident Python worker as a PREVIEW (`roads` op, `preview: true`, at most every PREVIEW_MS = 10 Hz, the newest state
## only): the worker answers one RLP1 piece file and the DLL re-curves the loaded road objects (`rl set PATH`), the mesh follows within frames over
## the old ground. On RELEASE (interaction_ended) or outside a drag (undo, redo, a typed value; COALESCE_MS later) the FINAL request goes out:
## the worker bakes the changed corridors into the ground (LTP1 payloads) and answers the pieces and the road rules' rows (`issues`).
## The round order is the contract's: every `lt apply` of the payloads, THEN `rl set` of the pieces, THEN the issues to the road check layer (and
## so to Problems). A release where the drag began still sends a final request: the worker sends the previewed pieces back to the committed values.
##
## **Reuse.** This node adds no process, link or settle logic of its own: the worker is LiveTerrain's (the SAME process: a sculpt delta composes over
## the road beds there), the final request is one round of LiveTerrain (run_round: single flight with sculpt and paint, `lt apply` with its
## recovery), the settle is LiveTerrain's (mark_settle: an edit that is live still needs the files; an edit that is not live only needs them).
## The worker recomputes every line from `entities`: ALL road / rail entities of the layer go in every request (cached JSON per entity), with
## Junctions.reindex already applied to the partner roads of an insert (ShapeHandles does it in the same undo step).
##
## **A new road** (drawn since the build the game holds) has no road objects there to re-curve: the final's reply carries `objects`, and before the pieces go
## out the game takes away the ones that are gone (`lo rm KEY...`), learns the location's new extent (`world locbox`) and makes the new ones from the worker's bundle
## (`lo add LOCATION BUNDLE keep replace each`, tag OBJECT_TAG): real road objects of the roads location, the very ones the settle writes into its file. From then
## on they are re-curved like any built road. Where the build has no roads location (a layer's first road) they stand in a live one (`world locadd`) until the sync's
## plan takes it away (`--stand-in`) and brings the real one. Its junction models and its traffic come with the settle.
##
## **Not live** (the worker answers `settle`: RL doc §3.6; the chip says "applies at the next settle" and the auto-settle starts as for terrain):
## roads of the build removed, rails added or removed, rails, preset / width / banking changes, a junction removed (a NEW junction goes live as a plain road: the worker says `later`, and the split of the other road, the junction model and the traffic graph come with the settle), a bridge deck, ... Properties with no live part
## at all (traffic flags, wear seed, decorations ...) only mark the settle. Edits made before the game connected (or with Live off) are sent with
## the next road edit: the worker compares every line with the build the game loaded.
##
## **DLL support** is probed like `lt apply`: `rl status` at connect. "unknown command" = the game's mod is older than this editor (not live: GameLink.OLD_MOD, the one message
## of the whole live link, the same for terrain, roads, trees ...). Live roads are part of that link, like live terrain: the editor has no install or Enable step of their own and
## never reads or writes the game's jc3mod.ini for them. A feature the game itself switched off (its ini is only a kill switch) is "not live" with one quiet line in the tooltip.
##
## **What lags behind a release (RL-5b, RL doc §3.5a "Additions RL-4 / RL-7").** The final round is a chain, one stage at a time (the worker is one
## process, LiveTerrain's round is single flight; the chip names the stage): ground (`lt apply`) -> `rl set` -> the issues to the road check -> IF the reply
## says `material_pending`: the worker's `roads_material` as a LiveTerrain round (`lt apply` each payload; `world vegx 4` follows after the idle wait,
## LiveTerrain's rule after a paint stroke) -> IF it says `graph == "reload"` (a graph node moved): `roads_graph` -> `rl graph PATH`, and the sha1 the game
## acknowledged is kept (`graph_sha1`, `plan_args()`: PlayFlow hands `--live global/roadgraph.roadgraphc=SHA1` to `build.py plan`, so the settle does not
## reload that graph again). `graph == "settle"` (lengths and samples only), a mod without `rl graph` (probed at connect: its usage line does not list it),
## the ini gate `[live_roads] graph`, a worker or game refusal: the part waits for the settle and the chip says "graph at settle" / "material at settle"
## with the reason. Once, idle, after the bind, the worker decodes the installed graph (`roads_graph` warm) so the first reload does not wait for it.
## R3 (RL-10): after the material round the baked trees a corridor clears go the same way (LiveRoadsVeg: `roads_veg` -> `veg set` -> `world vegx 4`); a block whose tile is not
## loaded is kept by the game and shown ("trees: waiting for the area to load"); chip "trees: N cleared live" (+ "rest of the trees at the next settle"). RL-9: the junction models
## are in the pieces file (`rl set` applies them), the worker's `junctions_settle` (those that cannot follow live, with the reason) is shown on the chip and marks the settle;
## junctions the game itself switched off (every junction row comes back `off`) wait for the settle like the ones the worker cannot make live: nothing to click.
##
## **The game's road handles (RL-6, build/reports/rl6-handles.md §3).** The selected road (primary selection, a road / rail of a live island layer)
## goes to the game as `rl handles <id> <world X Y Z per point> flags=<- or j per point> closed=0|1 label=<name>` (again after every change, at
## most every HANDLES_MS while a map drag runs; `rl handles clear` when the selection leaves it), so the game draws its points in level design
## mode. A gesture there comes back as `rl_edit` events and becomes the SAME document edits the map's handles make (PointEdits): the first event
## of a gesture opens a Document interaction (move a point / insert one / add one beyond an end), the next ones move that point, `end` closes it
## (ONE undo step), `cancel` takes it back (cancel_interaction). Inside the interaction this node's own feed previews the road live, on its end it
## sends the final request: an in-game drag goes the same way as a map drag. An end dragged in the game joins another line's point within
## GAME_SNAP_M metres (the map snaps in screen pixels); a game gesture that starts while an editor interaction runs is ignored.

signal changed  ## the chip's state or text changed
signal message(text: String)
## A final round's road rules (the worker's rows, the same as a road check gives) for the roads `seeds` (entity ids whose points changed); the
## overlay hands them to the road check layer (core knows no ui): its model and Problems take them, and it does not ask the builder again.
signal issues_found(rows: Array, seeds: Array)

const PREVIEW_MS := 100  ## a drag sends a preview at most this often (10 Hz)
const COALESCE_MS := 100  ## outside a drag: wait this long for more changes before the final request
const SET_TIMEOUT_MS := 8000
const GRAPH_TIMEOUT_MS := 20000  ## the game reads and installs a whole road graph (3.3 MB on Europe)
const ACK_RETRIES := 2  ## a road whose pieces did not reach the game (timeout, link down) is sent again at most this often until a final ends applied
const ROAD_KINDS := ["road", "rail"]
const RM_KEYS := 256  ## objects per `lo rm` line (the game takes 512)
const OBJECT_TAG := "live_roads"  ## the game's registry entries of new roads' pieces (`lo add ... tag=`)
const GRAPH_OFF := "the game has live road graph loads switched off"  ## (the game's own kill switch; the graph waits for the settle)
## Road properties with no live part: they change the files only (the settle brings them).
const SETTLE_ONLY := ["traffic", "authority_only", "no_traffic", "no_spawn", "no_large_vehicles", "traffic_scalar", "speed_limit", "sort_bias",
	"wear_seed", "decoration_set", "decoration_seed", "direction"]

var ctx: EditorContext
var lt: LiveTerrain  ## the worker, the round, the settle (core/live_terrain.gd)
var link: GameLink
var enabled := true  ## the Live roads switch
var clock := Callable()  ## () -> msec; tests replace the real clock
var dirty: Dictionary = {}  ## layer id -> {road / rail entity id: true when its points changed (a seed of the check), else false}
var why := ""  ## non-empty: live roads are not possible now (old mod, switched off by the game itself, project not installed, Live terrain off); the chip says it
var settle_why := ""  ## the worker's reason the last edit waits for the settle ("" = it was live)
var last: Dictionary = {}  ## the last finished final round: {kind: applied | refused | unloaded | settle, roads, patches, refused: [[oid, reason]], ms}
var dll := "unknown"  ## "unknown" | "ok" | "old" (no `rl`: a mod older than this editor) | "gate" (the game switched live roads off itself)
var previews := 0  ## preview requests sent to the worker
var finals := 0  ## final requests sent
var sets := 0  ## `rl set` lines sent (previews and finals)
var objects: Dictionary = {}  ## piece oid -> true: the pieces of new roads the game made (or makes when their location loads) since the last sync
var dropzone := ""  ## where the worker writes new roads' bundles ("" = the game's dropzone; tests use a temp folder)
var warm_enabled := true  ## prepare the patches along a selected road while idle
## RL-5b: what lags behind a release (docs/research/RL_roads_live.md §3.5a "Additions RL-4 / RL-7")
var material_why := ""  ## non-empty: the road material of the last edits waits for the settle (why)
var ground_wait := 0  ## patches of the last edit's ground the game keeps until its area loads (accepted: `lt apply` answered `pending`)
var material_wait := 0  ## ... and of its road material (like `material_why`: until the next material round or a sync)
var ground_why := ""  ## non-empty: the game refused the last edit's ground (a `stale base` that ran out of sends, ...): the settle brings it (the game's text)
var graph_why := ""  ## non-empty: the road graph of the last edits could not be loaded live (why); it waits for the settle
var graph_lag := false  ## the last edits changed only road lengths / samples: the game's traffic graph is brought up to date by the settle (not a fault: the tooltip says it)
var graph_sha1 := ""  ## the road graph the game loaded live: the sha1 of its bytes (the settle's plan skips `world roads` for them: plan_args)
var graph_support := "unknown"  ## the game's `rl graph`: "unknown" | "ok" | "old" (the mod has no such command) | "gate" (the game switched road graph loads off itself)
var graph_loads := 0  ## `rl graph` lines sent
var veg: LiveRoadsVeg  ## R3 (RL-10): the baked trees a corridor clears (core/live_roads_veg.gd)
var junction_n := 0  ## R3 (RL-9): junction models of the last final the worker could not make live (`junctions_settle`): they come with the settle
var junction_why := ""  ## ... and why, in words
var junction_gate := false  ## R3 (review2 #4): the game refused the junction rows `off` (it switched live junctions off itself): the junction models follow at the settle
## RL-6: the game's road handles
const HANDLES_MS := 100  ## while the shown road changes in an editor interaction (a map drag) its handles go out at most this often
const GAME_SNAP_M := 4.0  ## an end dragged in the game lands on another line's point within this many metres (the map: Junctions.SNAP_PX)
const OTHER_ROADS_M := 700.0  ## other lines of the selected road's kind and layer with a point this close to the game camera show their points in the game (what its end can join)
const OTHER_ROADS_MOVE_M := 120.0  ## chosen again after the game camera moved this far
const OTHER_ROADS_MAX := 31  ## the DLL's kMaxRoads less the selected road
const SCULPT_REACH_M := 24.0  ## a 3D sculpt stroke this close to a road's points changes the ground it follows (tools/re/sculpt3d_surface.py MARGIN)
const OTHER_ROADS_POINTS := 1800  ## a line with more points would not fit the link's 64 KB line
const HANDLES_LINE_MAX := 60000  ## characters of an `rl handles` line: how much of the road between its points (`via=`) still goes into it
const VIA_MIN_M := 0.1  ## a stretch between two points that stays this close to the straight line is drawn as one
var handles_road := ""  ## the road whose handles the game shows ("" = none)
var handles_off := ""  ## non-empty: the game refused `rl handles` (old mod, [live_roads] enabled=0); nothing more is sent this session
var game_edits := 0  ## gestures from the game that became edits
var _handles_line := ""  # the last `rl handles` line sent
var _other_lines: Dictionary = {}  # other line id -> its last `rl handles ... passive=1` line
var _other_at := Vector2.INF  # the game camera (X/Z) the other lines were chosen at
var _road_boxes: Dictionary = {}  # line id -> Rect2 of its world X/Z points (forgotten when it changes)
var _warn_line := ""  # the last `rl handles warn` line sent ("" = none)
var _warn_road := ""
var _refused_ids: Array = []  # the roads of the last final request: `settle_why` is about them
var _coord_rx := RegEx.create_from_string("\\((-?[0-9.]+), (-?[0-9.]+)\\)")
var _handles_due := -1  # when the handles go out again (-1 = nothing pending)
var _game_drag: Dictionary = {}  # the gesture from the game in progress: {drag, op, road, index}
var _game_seen: Dictionary = {}  # road id -> the number of its last gesture that is over (made or refused): `seen=` of its line, so the game knows which of its gestures the line answers
var _handles_plain := false  # the game's mod is older than `seen=` / `via=`: its lines go without them
var _laid: Dictionary = {}  # road id -> where a terrain-following road lies in the game (the worker's `heights`): {xf, y: {local x/z -> world height}, row: [by index], via: {_stretch -> [Vector3, ...]}}
var _laid_check := true  # the handles changed since the shown roads were looked at for points of unknown height (_unlaid)
var _laid_asked: Dictionary = {}  # road id -> hash of the state its heights were asked for (once per state: the worker cannot tell every road's)

var _bus_doc: Document
var _dragging := false
var _previewed := false  # the game shows a preview of some road (until the final round ends)
var _preview_busy := false
var _final_busy := false
var _warm_busy := false
var _warm_road := false  # ... for a road's first edit (else only for where the shown roads lie)
var _stage := ""  # the final round in flight: "ground" (worker, `lt apply`, `rl set`) | "material" | "veg" (R3: the trees) | "graph" ("" = none)
var _bound := false  # the worker has bound the road layer (answered a roads request) since the last sync
var _released := false  # `roads_release` was answered for a build: the worker keeps its hands off the files until `roads_rebind` (the build's end) or the sync's `reset`
var _was_held := false  # lt.held() at the last tick (the end of a hold is what sends `roads_rebind`)
var _preview_ids: Array = []  # the roads of the preview in flight (re-marked when its `rl set` did not arrive)
var _retries: Dictionary = {}  # road id -> how often its pieces were sent again after the game did not get them (reset by an applied final)
var _stand_ins: Dictionary = {}  # title -> its file: live locations that hold new roads where the installed build has no roads location (a layer's first road)
var _gone: Dictionary = {}  # piece oid -> true: objects of new roads the game must take away and has not confirmed yet
var _early: Dictionary = {}  # road id -> {loc, oids}: a road of the installed files that a build does not have any more, out of the game ahead of the sync (take_deleted)
var _sent_ids: Dictionary = {}  # road id -> true: it was in a final request since the last sync (a road the build does not have may be in the game)
var _names: Dictionary = {}  # piece oid -> its name (the tooltip names a refused piece)
var _stage_t0 := 0  # when the lag stage in flight started
var _stage_ms: Dictionary = {}  # ms of the stages of the last final round: material, graph, chain (the whole round); `last["stages"]` at its end
var _graph_path := ""  # the graph file the game was last told about
var _next_preview := 0
var _final_due := 0
var _edits := 0  # counts the changes of roads (_mark) ...
var _shown := 0  # ... and what it was when the last preview or final was sent: the same = nothing new to show
var _warm_id := ""  # the selected road
var _sel_bound := false
var _lt_on := true  # Live terrain on and not switched off by the game, as last seen: live roads go through it, so it coming back sends what was edited meanwhile
var _cache: Dictionary = {}  # entity id -> {h: hash, json: Dictionary}
var _lines: Dictionary = {}  # layer id -> Array of the road / rail ids in document order
var _lines_dirty := true
var _known: Dictionary = {}  # RoadCheck.hashes(doc) when the game's files were built (the project as it opened; after every sync)
var held_live: Dictionary = {}  ## R2a: game path -> sha1 of the roads location file of the new build that the game already holds exactly (the worker's `roads_held`): the plan skips its reload
var held_reload: Dictionary = {}  ## R2a: game path -> why the worker wants that file reloaded (what the plan does with it, in words)
var _build_snap: Dictionary = {}  # RoadCheck.hashes(doc) when the last build began (LiveTerrain.begin_build): what its files hold
var _warmed: Dictionary = {}  # road id -> true (its patches were asked for since the last sync)
var _round: Dictionary = {}  # the final round in flight: {reply, layer, ids, seeds, t0}
var _s3d_logs: Dictionary = {}  # layer id -> {"key": the log's stroke numbers' hash, "path": the file the worker reads} (_sculpt_log)
var _s3d_serial := 0


func _init() -> void:
	veg = LiveRoadsVeg.new(self)


func setup(p_ctx: EditorContext, p_lt: LiveTerrain) -> void:
	ctx = p_ctx
	lt = p_lt
	link = ctx.link
	if link != null:
		link.link_state.connect(_on_link_state)
		link.event_received.connect(_on_game_event)
		link.gates_changed.connect(_on_gates)
	if lt != null:
		lt.synced.connect(_on_synced)
		lt.build_began.connect(_on_build_began)
		lt.settle_ended.connect(_on_settle_ended)
		lt.feed_busy = _feed_busy
	if lt != null:
		_lt_on = lt.enabled and not lt.switched_off()
		lt.changed.connect(_on_lt_changed)
	if ctx.doc != null:
		_known = RoadCheck.hashes(ctx.doc)  # what the project opens with is what the game's files hold


func _process(_delta: float) -> void:
	tick(_now())


func _now() -> int:
	return int(clock.call()) if clock.is_valid() else Time.get_ticks_msec()


func _link_up() -> bool:
	return link != null and link.is_connected_to_game()


func set_enabled(on: bool) -> void:
	if on == enabled:
		return
	enabled = on
	if on:
		_new_session()
	else:
		dirty.clear()
		_dragging = false
	changed.emit()


## Main loop step (tests call it with their own clock).
func tick(now: int) -> void:
	_scan()
	_handles_tick(now)
	var held := lt != null and lt.held()  # a build is replacing the ground files: nothing may reach the worker (it would map them again)
	if held != _was_held:
		SessionLog.trace("roads", "a build %s the game's files: edits %s" % ["is replacing" if held else "stopped replacing", "wait" if held else "go on"])
	if _was_held and not held:
		_hold_over()
	_was_held = held
	if not held and not _early.is_empty():
		_bring_back()
	if _dragging and ctx.doc != null and not ctx.doc.in_interaction():
		_dragging = false  # (the interaction ended without telling us: the release is now)
		_final_due = now
	if dirty.is_empty():
		if not held:
			_warm_tick()
		return
	if not _possible():
		SessionLog.trace("roads", "edit not sent, live roads are not possible now: %s" % ("link down" if not _link_up() else unavailable_reason() if enabled else "Live roads off"))
		dirty.clear()
		_dragging = false
		changed.emit()
		return
	if held:
		return  # what is edited meanwhile stays dirty: the preview / the final go out when the build is over
	var layer: String = dirty.keys()[0]
	if _preview_busy:
		return
	var round_runs := _final_busy or lt.is_busy()
	if not _dragging and not round_runs:
		if now >= _final_due:
			_send(layer, false, now)
	elif _edits != _shown and now >= _next_preview and not (round_runs and _worker_works()):
		_send(layer, true, now)  # a drag, or an edit while the round of the one before still runs in the game (its ground can take seconds there): it shows at once


## Is the worker still making something for the round? It makes one thing after the other: a preview asked for now would come behind it, with old points.
func _worker_works() -> bool:
	return lt.worker != null and lt.worker.has_method("busy") and lt.worker.busy()


## The build is over (ok, failed or cancelled). A sync (settle, Play) already ended the worker's release with its `reset`; a build that was not followed by one (Build,
## a failed or cancelled chain) needs `roads_rebind`, or the worker refuses every op (rl-lag: it keeps its hands off the files until then).
func _hold_over() -> void:
	if _released and lt != null:
		_released = false
		lt.ensure_worker()
		lt.worker.request({"op": "roads_rebind"}, Callable())
	if not dirty.is_empty() and lt != null:
		lt.mark_settle()  # R3: an edit held during the build is not in its files: a settle is pending until it is
	changed.emit()


## A final round must not start another lag stage (or anything else for the worker) when something more urgent is there: the user is dragging again, the
## document changed since, or a build began. The stages that did not run are not lost: the worker's `material_pending` / `graph` are state, so the next final
## names them again.
func _preempt() -> bool:
	return _dragging or (ctx.doc != null and ctx.doc.in_interaction()) or not dirty.is_empty() or (lt != null and lt.held())


## Can an edit be sent now?
func _possible() -> bool:
	return enabled and _link_up() and unavailable_reason() == ""


## Why live roads cannot work now ("" = they can): what the game's mod said (`why`), Live terrain off (the ground goes through it), the project
## not in the game.
func unavailable_reason() -> String:
	if why != "":
		return why
	if lt == null or not lt.enabled:
		return "Live terrain is off (the ground under the road goes through it)"
	if lt.switched_off():  # (the game's own switch: the ground under the road goes through live terrain)
		return "Live terrain is switched off in the game"
	if lt.installed.is_valid() and not bool(lt.installed.call()):
		return "the project is not installed in the game yet (▶ Play first)"
	return ""


## The game's mod lacks a command this editor uses (`rl`, `rl graph` or `veg`): it is older than this editor. Not a live-roads matter: the Game link problem says it once for the whole link.
func hook_old() -> bool:
	return dll == "old" or graph_support == "old" or veg.support == "old"


# --- watching the document ---------------------------------------------------------------------

## Connects to the document's bus (again when the document is another one).
func _scan() -> void:
	if ctx == null:
		return
	if not _sel_bound and ctx.selection != null:  # (the selection service may come after this node)
		_sel_bound = true
		ctx.selection.changed.connect(_on_selection)
	if ctx.doc != null:
		for st: Sculpt3dStore in ctx.doc.sculpt3d.values():  # (a layer's store is made with its first stroke or when it is loaded)
			if not st.changed.is_connected(_on_sculpt):
				st.changed.connect(_on_sculpt.bind(st))
	if ctx.doc == null or _bus_doc == ctx.doc:
		return
	_bus_doc = ctx.doc
	var bus := ctx.doc.bus
	bus.entity_changed.connect(_on_entity_changed)
	bus.entity_added.connect(_on_entity_added)
	bus.entity_removed.connect(_on_entity_removed)
	bus.interaction_ended.connect(_on_interaction_ended)
	if ctx.validator != null and not ctx.validator.changed.is_connected(_on_problems_changed):
		ctx.validator.changed.connect(_on_problems_changed)
	_lines_dirty = true
	_cache.clear()
	_laid.clear()
	_laid_asked.clear()
	_known = RoadCheck.hashes(ctx.doc)


## The ids of a request for the session log: a few, then a count.
static func _ids_text(ids: Array) -> String:
	var a := PackedStringArray(ids.slice(0, 4).map(func(i: Variant) -> String: return str(i)))
	return ", ".join(a) + (" (+%d)" % (ids.size() - 4) if ids.size() > 4 else "")


func _is_line(id: String) -> bool:
	return ctx.doc.has_entity(id) and ROAD_KINDS.has(ctx.doc.get_entity(id).kind)


## The island layer of road `id` when live roads apply to it (an enabled island layer), else "".
func _layer_of(id: String) -> String:
	var lid := ctx.doc.layer_of(id)
	if lid == "" or not ctx.doc.has_entity(lid):
		return ""
	return lid if Placement.is_live_island(ctx.doc, lid) else ""


func _on_entity_changed(id: String, props: Array) -> void:
	_road_boxes.erase(id)
	if id == handles_road or _other_lines.has(id) or (_is_line(id) and id == _handles_target()):
		_handles_soon()
	if not enabled or not _is_line(id):
		return
	if "parent" in props:
		_lines_dirty = true
	if not props.is_empty() and props.all(func(k) -> bool: return str(k) in SETTLE_ONLY):
		settle_why = "road %s: %s changed" % [str(ctx.doc.get_entity(id).props.get("name", id)), str(props[0])]  # R5: the chip / status line say "applies at the next settle" at once
		lt.mark_settle()  # traffic flags, wear, decorations: nothing live, only the files
		if _known.has(id):
			changed.emit()
			return  # (a new road's pieces are made again as they are now: it goes on)
	_mark(id, props.is_empty() or "points" in props)


## A 3D sculpt stroke came or went: the roads it reaches lie on other ground now (the ones that follow it move with it, all get their bed planed into
## the rock), as if they had been edited.
func _on_sculpt(rect: Rect2, st: Sculpt3dStore) -> void:
	if not enabled or ctx.doc == null or ctx.doc.sculpt3d.get(st.layer) != st:
		return
	for id: String in line_ids(st.layer):
		var pts := Curves.world_points(ctx.doc, id) if ctx.doc.get_entity(id).kind == "road" else PackedVector2Array()
		if pts.is_empty():
			continue
		var box := Rect2(pts[0], Vector2.ZERO)
		for p: Vector2 in pts:
			box = box.expand(p)
		if box.grow(SCULPT_REACH_M).intersects(rect, true):
			_mark(id, true)


func _on_entity_added(id: String) -> void:
	_lines_dirty = true
	if enabled and _is_line(id):
		_mark(id, true)


func _on_entity_removed(id: String) -> void:
	var lid := ""
	for l: String in _lines:
		if (_lines[l] as Array).has(id):
			lid = l
	_lines_dirty = true
	_cache.erase(id)
	if enabled and (_known.has(id) or _sent_ids.has(id)):
		_mark(id, true, lid if lid != "" else _first_island())


## The first enabled island layer (where a road that is gone was, when the line list did not know it).
func _first_island() -> String:
	for l: String in ctx.doc.ids_of_kind("layer"):
		if Placement.is_live_island(ctx.doc, l):
			return l
	return ""


## `id` changed (`moved`: its points did, so its road rules are checked again). `layer` for a road that is gone ("" = ask the document).
func _mark(id: String, moved: bool, layer := "") -> void:
	var lid := layer if layer != "" else _layer_of(id)
	if lid == "":
		return
	if not dirty.has(lid):
		dirty[lid] = {}
	dirty[lid][id] = bool(dirty[lid].get(id, false)) or moved
	_edits += 1
	var now := _now()
	if ctx.doc.in_interaction():
		if not _dragging:
			_dragging = true
			_next_preview = now  # the first state of a drag goes out at once
	else:
		_final_due = now + COALESCE_MS
	changed.emit()


func _on_interaction_ended(_label: String, _ids: Array) -> void:
	if handles_road != "":
		_handles_due = _now()  # the committed points (also after a game gesture: the game shows the drag's own points until then)
	if _dragging:
		_dragging = false
		_final_due = _now()  # the release: the final request (also when the drag ended where it began: the worker reverts the preview)
		changed.emit()


# --- sending -----------------------------------------------------------------------------------

## The layer's road / rail ids in document order (the order the build reads them: the worker refuses a network whose lines were reordered).
func line_ids(layer: String) -> Array:
	if _lines_dirty:
		_lines.clear()
		for e: Entity in ctx.doc.entities.values():
			if ROAD_KINDS.has(e.kind):
				var l := ctx.doc.layer_of(e.id)
				if not _lines.has(l):
					_lines[l] = []
				(_lines[l] as Array).append(e.id)
		_lines_dirty = false
	return _lines.get(layer, [])


## The road / rail entities of `layer` as the worker wants them (entities.json form, unsaved edits included); the JSON of an entity that did not
## change since the last request is the cached one.
func entities_of(layer: String) -> Array:
	var out: Array = []
	for id: String in line_ids(layer):
		var e: Entity = ctx.doc.get_entity(id)
		var h := hash([e.parent, e.props.hash(), e.extra.hash()])
		var c: Dictionary = _cache.get(id, {})
		if c.is_empty() or int(c["h"]) != h:
			c = {"h": h, "json": JSON.parse_string(JsonOut.flat(JC3ProjLoader.entity_json(e)))}  # (plain JSON types, and a copy: the worker thread writes it out while the editor goes on)
			_cache[id] = c
		out.append(c["json"])
	return out


func _request(layer: String, ids: Array, preview: bool) -> Dictionary:
	_bound = true  # (the worker binds the build with this request: from now on it maps the ground files until it is released or reset)
	return {"op": "roads", "out": lt.out_path(), "build": EditorContext.build_dir_of(ctx.doc.meta.get("project", {})), "layer": layer,
		"preview": preview, "changed": ids, "entities": entities_of(layer), "sculpt3d": _sculpt_log(layer), "heights": _shown_roads(layer),
		"bundles": {"dir": dropzone if dropzone != "" else Paths.game_dir().path_join("dropzone"), "path": LiveSpawn.bundle_folder(ctx.doc)}}


## The layer's 3D sculpt log as the editor holds it now (strokes not saved yet included) in a file of the live folder, for the worker: a
## terrain-following road through a sculpted tunnel follows the bore floor (tools/re/sculpt3d_surface.py). "" = the layer has no stroke. The
## file is written again only when the log changed (its records are only ever appended or removed: their numbers say which they are).
func _sculpt_log(layer: String) -> String:
	var st = ctx.doc.sculpt3d.get(layer) if ctx.doc != null else null
	if st == null or (st as Sculpt3dStore).records.is_empty():
		return ""
	var recs: Array = (st as Sculpt3dStore).records
	var key := hash(recs.map(func(r: Dictionary) -> int: return Sculpt3dStore.n_of(r)))
	var c: Dictionary = _s3d_logs.get(layer, {})
	if not c.is_empty() and int(c["key"]) == key and FileAccess.file_exists(str(c["path"])):
		return str(c["path"])
	_s3d_serial += 1
	var path := lt.out_path().path_join("s3d_roads_%d.jsonl" % _s3d_serial)
	var f := FileAccess.open(path, FileAccess.WRITE)
	if f == null:
		return ""
	f.store_string(Sculpt3dStore.text_of(recs))
	f.close()
	if not c.is_empty() and FileAccess.file_exists(str(c["path"])):
		DirAccess.remove_absolute(str(c["path"]))
	_s3d_logs[layer] = {"key": key, "path": path}
	return path


func _send(layer: String, preview: bool, now: int) -> void:
	var map: Dictionary = dirty[layer]
	var ids: Array = map.keys()
	_shown = _edits
	if preview:
		_preview_busy = true
		_next_preview = now + PREVIEW_MS
		previews += 1
		SessionLog.trace("roads", "preview #%d: %s" % [previews, _ids_text(ids)])
		var req := _request(layer, ids, true)
		req["stroke"] = lt.next_stroke()
		_preview_ids = ids
		lt.ensure_worker()
		lt.worker.request(req, _on_preview)
		changed.emit()
		return
	dirty.erase(layer)
	_final_busy = true
	finals += 1
	SessionLog.trace("roads", "final #%d: %s (points moved: %d)" % [finals, _ids_text(ids), ids.filter(func(i: String) -> bool: return bool(map[i])).size()])
	var seeds: Array = ids.filter(func(i: String) -> bool: return bool(map[i]))
	for id: String in ids:
		_sent_ids[id] = true
	_round = {"reply": {}, "layer": layer, "ids": ids, "seeds": seeds, "t0": now}
	_stage = "ground"
	_stage_ms = {}
	lt.run_round(_request(layer, ids, false), "payloads", _on_final_reply, _on_round_done)
	changed.emit()


func _on_preview(reply: Dictionary) -> void:
	_preview_busy = false
	_take_heights(reply)
	if not reply.get("ok", false):
		settle_why = "worker: %s" % str(reply.get("error", "?"))
		changed.emit()
		return
	if reply.get("settle") != null:
		_not_live(str(reply["settle"]))
		return
	settle_why = ""
	_previewed = true
	_bound = true
	if _final_busy and not (_round["reply"] as Dictionary).is_empty():
		_round["overtaken"] = (_round.get("overtaken", []) as Array) + _oids_of(reply)  # (the round's own of these, still waiting for its ground, are older)
	_set_pieces(reply, Callable(), _preview_ids)
	changed.emit()


## `rl set` of the reply's piece file (null = nothing differs from what the game holds). `done(reply_of_the_game)` when it answered. `ids` = the roads of the request
## (they are sent again when the pieces did not reach the game).
func _set_pieces(reply: Dictionary, done: Callable, ids: Array) -> void:
	var path = reply.get("pieces")
	if path == null or str(path) == "":
		if done.is_valid():
			done.call({})
		return
	sets += 1
	SessionLog.trace("roads", "rl set #%d: %d piece(s) for %s" % [sets, (reply.get("sent", []) as Array).size(), _ids_text(ids)])
	lt.forget_on_sync("rl forget all")  # (a piece file went to the game: its kept entries are what the sync's `rl forget all` drops)
	for s: Dictionary in (reply.get("sent", []) as Array):
		_names[str(s.get("oid", ""))] = str(s.get("name", ""))
	link.request("rl set " + str(path), _on_set.bind(str(path), done, _oids_of(reply), ids), SET_TIMEOUT_MS)


## The game's answer to `rl set`: a refused write (the game switched live roads off itself, a mod older than this editor) makes live roads not live with the reason (quiet: the
## chip and its tooltip, no message); anything else it refused shows in the chip.
func _on_set(r: Dictionary, path: String, done: Callable, sent: Array, ids: Array) -> void:
	if FileAccess.file_exists(path):
		DirAccess.remove_absolute(path)  # consumed (the DLL read it when it answered)
	_ack_missing(r, sent, ids)
	_note_junction_gate(r)
	SessionLog.trace("roads", "rl set answered: ok %s, applied %d, refused %s%s" % [str(r.get("ok", false)), (r.get("applied", []) as Array).size(),
		str((r.get("refused", []) as Array).map(func(f: Variant) -> String: return str((f as Dictionary).get("reason", "?")) if f is Dictionary else "?")), "" if r.get("ok", false) else ", error " + str(r.get("error", "?")).left(120)])
	if not r.get("ok", false):
		var text := str(r.get("error", "failed"))
		if "[live_roads]" in text:
			dll = "gate"
			why = text
		elif GameLink.is_unknown_command(text):
			dll = "old"
			why = GameLink.OLD_MOD
		elif not ("offline" in text or "timeout" in text):
			last = {"kind": "refused", "roads": 0, "refused": [["", text]]}
		changed.emit()
	if done.is_valid():
		done.call(r)


## R3 (review2 #4): a game that switched live junctions off itself refuses every junction row `off`: not a refusal of the road. The junction models follow at the settle (the
## acks above make the worker send them again with the next op for that road, so a game that has them on again takes them).
func _note_junction_gate(r: Dictionary) -> void:
	var off := false
	var other := false
	for key: String in ["applied", "refused"]:
		for row in (r.get(key, []) as Array):
			if row is Dictionary and str((row as Dictionary).get("kind", "")) == "junction":
				if str((row as Dictionary).get("reason", "")) == "off":
					off = true
				else:
					other = true
	if off:
		junction_gate = true
	elif other:
		junction_gate = false


## The worker records the pieces it sends as "what the game holds" before the game has them. What the game did not take is told to it (`ack` with the oids, ok false):
## it sends them again with the next op. Not taken = the whole file when `rl set` did not arrive or failed, else the pieces the game refused for another reason than
## `not_loaded` (those it keeps and shows when they load). A file that did not arrive (timeout, link down: transient) also sends the roads again, at most ACK_RETRIES
## times until a final ends applied; a refusal that will come again (`fault:...`, `not_road`) is only acked: the next real edit of the road sends it again.
func _ack_missing(r: Dictionary, sent: Array, ids: Array) -> void:
	var lost: Array = []
	var transient := false
	if not r.get("ok", false):
		lost = sent.duplicate()
		var text := str(r.get("error", ""))
		transient = "offline" in text or "timeout" in text
	else:
		for f: Dictionary in (r.get("refused", []) as Array):
			if str(f.get("reason", "")) != "not_loaded" and str(f.get("oid", "")) != "":
				lost.append(str(f["oid"]))
	if lost.is_empty() or lt == null:
		return
	lt.ensure_worker()
	lt.worker.request({"op": "ack", "oids": lost, "ok": false}, Callable())
	if transient:
		for id: String in ids:
			if int(_retries.get(id, 0)) < ACK_RETRIES and _is_line(id):
				_retries[id] = int(_retries.get(id, 0)) + 1
				_mark(id, false)


func _not_live(reason: String) -> void:
	settle_why = reason
	lt.mark_settle()  # the edit is in the project: the settle makes it real
	changed.emit()


## The worker answered a final request (before anything went to the game).
func _on_final_reply(reply: Dictionary) -> void:
	_round["reply"] = reply
	_take_heights(reply)
	SessionLog.trace("roads", "worker answered the final: ok %s, pieces %s, payloads %d, settle %s%s" % [str(reply.get("ok", false)), str(reply.get("pieces") != null), (reply.get("payloads", []) as Array).size(),
		str(reply.get("settle")), "" if reply.get("ok", false) else ", error " + str(reply.get("error", "?")).left(120)])
	if reply.get("ok", false):
		_bound = true
		settle_why = ""
		if reply.get("settle") != null:
			_not_live(str(reply["settle"]))
		_refused_ids = _round.get("ids", [])
		_handles_soon()  # (the game's warning icon follows the answer)


## Every `lt apply` of the round is answered (or it failed): the objects of new roads and the pieces go to the game, then the issues to the road check, then the lagging parts.
func _on_round_done() -> void:
	var reply: Dictionary = _round.get("reply", {})
	if not reply.get("ok", false):
		_road_done({"kind": "refused", "roads": 0, "refused": [["", "worker: %s" % str(reply.get("error", "no answer"))]]}, {})
		_chain_end()
		return
	_set_objects(reply, func() -> void:
		if _oids_of(reply).any(func(o: String) -> bool: return (_round.get("overtaken", []) as Array).has(o)):
			_drop_pieces(reply)
			_chain_end()
		else:
			_set_pieces(reply, _on_pieces_set.bind(reply), _round.get("ids", [])))


## The oids of the pieces in a worker reply's piece file.
static func _oids_of(reply: Dictionary) -> Array:
	return (reply.get("sent", []) as Array).map(func(s: Dictionary) -> String: return str(s.get("oid", "")))


## The round's pieces are older than what the game shows (a preview of a later edit went out while the round's ground was on its way): they would throw the road
## back, so they do not go. The worker hears it, and the roads of the round go with the next final.
func _drop_pieces(reply: Dictionary) -> void:
	SessionLog.trace("roads", "the round's pieces are older than the road in the game: not sent")
	if FileAccess.file_exists(str(reply.get("pieces"))):
		DirAccess.remove_absolute(str(reply["pieces"]))
	lt.ensure_worker()
	lt.worker.request({"op": "ack", "oids": _oids_of(reply), "ok": false}, Callable())
	lt.mark_settle()
	var layer: String = _round["layer"]
	for id: String in _round["ids"]:
		_mark(id, (_round["seeds"] as Array).has(id), layer)


## The reply's `objects` (null = none): what the game takes away, the rows of the locations that grew, the bundles of new pieces, in this order. `done()` when the game answered them all.
func _set_objects(reply: Dictionary, done: Callable) -> void:
	var o: Dictionary = reply["objects"] if reply.get("objects") is Dictionary else {}
	for oid in (o.get("rm", []) as Array):
		_gone[str(oid)] = true
	for l: Dictionary in (o.get("new", []) as Array):
		_stand_ins[str(l["title"])] = str(l["file"])
		link.request("world locadd " + str(l["locadd"]), func(_r: Dictionary) -> void: DirAccess.remove_absolute(str(l["locadd"])))
	var adds: Array = o.get("add", [])
	for b: Dictionary in adds:
		for oid in (b["oids"] as Array):
			_gone.erase(str(oid))  # (made again: `replace` takes the old one away)
	_remove_gone()
	for row: Dictionary in (o.get("rows", []) as Array):
		link.request(LiveSpawn.locbox_line(str(row["title"]), row))
	if adds.is_empty():
		done.call()
		return
	lt.forget_on_sync("lo forget tag=" + OBJECT_TAG)  # (after a sync the location's file holds them)
	var left := [adds.size()]
	for b: Dictionary in adds:
		SessionLog.trace("roads", "lo add: %d new piece(s) into %s" % [(b["oids"] as Array).size(), str(b["loc"])])
		link.request("lo add %s %s keep replace each tag=%s" % [str(b["loc"]), str(b["bundle"]), str(b["loc"]) if b.get("stand_in", false) else OBJECT_TAG], func(r: Dictionary) -> void:
			_on_objects_added(r, b)
			left[0] -= 1
			if left[0] == 0:
				done.call(), LiveSpawn.ADD_TIMEOUT_MS)


## The game made a bundle's pieces (`pending`: it makes them when their location loads), or it did not: then the worker hears it and the roads are sent again, as for pieces that did not arrive.
func _on_objects_added(r: Dictionary, b: Dictionary) -> void:
	if FileAccess.file_exists(str(b["file"])):
		DirAccess.remove_absolute(str(b["file"]))  # consumed (the game read it when it answered)
	var oids: Array = (b["oids"] as Array).map(func(o: Variant) -> String: return str(o))
	SessionLog.trace("roads", "lo add answered: ok %s%s%s" % [str(r.get("ok", false)), ", when the area loads" if r.get("pending", false) else "",
		"" if r.get("ok", false) else ", error " + (str(r.get("error", "?")) + " " + str(r.get("problems", ""))).left(200)])
	if r.get("ok", false):
		for oid: String in oids:
			objects[oid] = true
		var k := "made_later" if r.get("pending", false) else "made"
		_round[k] = int(_round.get(k, 0)) + oids.size()
		return
	_ack_missing(r, oids, _round.get("ids", []))
	for oid: String in oids:
		_gone[oid] = true  # (some of them may stand there: they go with the next edit, or are replaced by it)
	var text := str(r.get("error", "failed"))
	_round["not_made"] = GameLink.OLD_MOD if GameLink.is_unknown_command(text) or "unknown option" in text else text


## The live locations go (the installed files have the real ones, or everything is made again): what stands in them, their index rows, their files.
func _drop_stand_ins() -> void:
	for t: String in _stand_ins:
		if _link_up():
			link.request("lo rm tag=" + t)
			link.request("world locenable %s 0" % t)
		if FileAccess.file_exists(str(_stand_ins[t])):
			DirAccess.remove_absolute(str(_stand_ins[t]))
	_stand_ins.clear()


## A build's new ground goes into the game before its files are there (LiveBake.ask_held): the roads of the installed files (`installed`: the folder with their objects.json)
## that the build in `build_dir` does not have go out first, asphalt included, or its trees stand in a road until the install is over. A piece that is gone from a road that
## stays (it was split at a junction) keeps its place until the files bring what replaces it (the plan's `rl gone`). `done()` once, always.
func take_deleted(done: Callable, installed: String, build_dir: String) -> void:
	var was := ObjectsMap.new()
	var now := ObjectsMap.new()
	if enabled and dll == "ok" and _link_up() and was.load_file(installed.path_join("objects.json")) and now.load_file(ObjectsMap.path_in(build_dir)):
		for id: String in was.entities:
			var e: Dictionary = was.entities[id]
			if str(e.get("kind", "")) == "road" and e.has("objects") and not now.entities.has(id):
				_early[id] = {"loc": str(e["location"]), "oids": (e["objects"] as Array).map(func(o: Dictionary) -> String: return str(o["oid"]))}
				for oid: String in _early[id]["oids"]:
					_gone[oid] = true
	_remove_gone(done)


## The sync did not come (a failed install) and such a road is wanted again (an undo): the game loads its location from the files it still has, which hold it. The
## reload also takes the new roads drawn into that location: they are made again, as in a new session.
func _bring_back() -> void:
	var back := _early.keys().filter(func(id: String) -> bool: return ctx.doc != null and ctx.doc.get_entity(id) != null)
	if back.is_empty() or not _link_up():
		return
	var locs: Dictionary = {}
	for id: String in _early:  # (the reload brings every road of the location)
		locs[_early[id]["loc"]] = true
		for oid: String in _early[id]["oids"]:
			_gone.erase(oid)
	SessionLog.trace("roads", "the sync did not come: the roads it had taken away come back from the files (%s)" % ", ".join(locs.keys()))
	link.request("reload locations " + " ".join(locs.keys()))
	_new_session()


## Takes the objects in `_gone` out of the game; one the game does not have is gone as well. What gets no answer (the link is down) stays in the list.
## `done()` once, when the game answered for all of them.
func _remove_gone(done := Callable()) -> void:
	var keys := _gone.keys()
	var left := [ceili(keys.size() / float(RM_KEYS))]
	if keys.is_empty() and done.is_valid():
		done.call()
	for i in range(0, keys.size(), RM_KEYS):
		var part := keys.slice(i, i + RM_KEYS)
		link.request("lo rm " + " ".join(PackedStringArray(part)), func(r: Dictionary) -> void:
			var text := str(r.get("error", ""))
			if not ("offline" in text or "timeout" in text):
				for oid: String in part:
					_gone.erase(oid)
					objects.erase(oid)
				SessionLog.trace("roads", "lo rm answered: %d road piece(s)%s" % [part.size(), "" if r.get("ok", false) else ", not all were there"])
			left[0] -= 1
			if left[0] == 0 and done.is_valid():
				done.call(), SET_TIMEOUT_MS)


## `rl set` answered (or there was nothing to send): the road part of the round is over; the material and the graph follow.
func _on_pieces_set(set_reply: Dictionary, reply: Dictionary) -> void:
	_road_done({}, set_reply)
	if not set_reply.is_empty() and not set_reply.get("ok", false):
		_chain_end()  # the game refused the road: nothing of this is live, the settle brings it all
		return
	_lag(reply)


## The road part of the final round (the game has the pieces and the ground): the chip's numbers, the settle marked, the rule rows to the road check.
func _road_done(result: Dictionary, set_reply: Dictionary) -> void:
	var reply: Dictionary = _round.get("reply", {})
	var kind := str(result.get("kind", "applied"))
	var applied: Array = set_reply.get("applied", [])
	var refused: Array = []
	var junction_off := false
	for r: Dictionary in (set_reply.get("refused", []) as Array):
		if str(r.get("kind", "")) == "junction" and str(r.get("reason", "")) == "off":
			junction_off = true
			continue  # (the junctions gate, not a refusal of the road: `junction_gate`)
		refused.append([str(r.get("oid", "")), str(r.get("reason", "?"))])
	if result.has("refused"):
		refused = result["refused"]
	if not result.has("kind"):
		if not set_reply.is_empty() and not set_reply.get("ok", false):
			kind = "refused"
			refused = [["", str(set_reply.get("error", "failed"))]]
		elif not refused.is_empty() and applied.is_empty():
			kind = "unloaded" if refused.all(func(r: Array) -> bool: return r[1] == "not_loaded") else "refused"
		elif reply.get("settle") != null:
			kind = "settle"
	var ms: Dictionary = reply["ms"] if reply.get("ms") is Dictionary else {}
	# the ground of this edit went to the game first (`lt apply`, a `stale base` is sent again by LiveTerrain): what it refused for good is not "ground on N patches"
	var payload_n := (reply.get("payloads", []) as Array).size()
	var g_fail: Array = (lt.last.get("refused", []) as Array) if payload_n > 0 and str(lt.last.get("kind", "")) == "refused" else []
	ground_why = str((g_fail[0] as Array)[2]) if not g_fail.is_empty() else ""
	ground_wait = int(lt.last.get("waiting", 0)) if payload_n > 0 and str(lt.last.get("kind", "")) in ["applied", "unloaded"] else 0
	var nj := applied.filter(func(a) -> bool: return a is Dictionary and str((a as Dictionary).get("kind", "")) == "junction").size()  # R3 (RL-9): `rl set` applies the file's junction models too
	last = {"kind": kind, "roads": applied.size() - nj, "junctions": nj, "junction_off": junction_off, "patches": maxi(payload_n - g_fail.size() - ground_wait, 0), "refused": refused, "material": 0, "later": str(reply.get("later")) if reply.get("later") != null else "",
		"ms": _now() - int(_round.get("t0", _now())), "calc_ms": float(ms.get("op", 0.0)), "pieces": (reply.get("sent", []) as Array).size(),
		"made": int(_round.get("made", 0)), "made_later": int(_round.get("made_later", 0)), "not_made": str(_round.get("not_made", ""))}
	if kind == "applied" and refused.is_empty():
		for id: String in (_round.get("ids", []) as Array):
			_retries.erase(id)  # (its pieces reached the game: the next transient failure starts the count again)
	if not applied.is_empty() or reply.get("objects") != null:
		lt.mark_settle()  # the game shows what the files do not: the settle brings them
	if reply.get("ok", false) and reply.get("settle") == null:
		_adopt_issues(reply)
		_adopt_junctions(reply)
	_previewed = false
	changed.emit()


## R3 (RL-9): the junction models the worker could not make live (`junctions_settle`: appear / model change / cell change, with the reason): the files bring them, so a settle
## is pending; the chip and tooltip say it. The ones that follow live need nothing here (the pieces file carries them, `rl set` applies them: `last["junctions"]`).
func _adopt_junctions(reply: Dictionary) -> void:
	var list: Array = reply["junctions_settle"] if reply.get("junctions_settle") is Array else []
	junction_n = list.size()
	junction_why = LiveRoadsText.junctions(list)
	if junction_n > 0:
		lt.mark_settle()


## The whole final round is over (the road, its material, its graph): the next edit may go.
func _chain_end() -> void:
	SessionLog.trace("roads", "chain over (stage '%s'%s)" % [_stage, ", %d ms" % (_now() - int(_round.get("t0", _now()))) if not _round.is_empty() else ""])
	if _stage == "graph":
		_stage_ms["graph"] = _now() - _stage_t0
	if not _round.is_empty():
		_stage_ms["chain"] = _now() - int(_round.get("t0", _now()))
		if not last.is_empty():
			last["stages"] = _stage_ms.duplicate()  # where the time of a release went (the chip's tooltip)
	_final_busy = false
	_stage = ""
	_round = {}
	if not dirty.is_empty():
		_final_due = _now()  # more arrived meanwhile: no further wait
	changed.emit()


# --- what lags behind a release: the road material (RL-4), the road graph (RL-7) ------------------------------

## After a final round's ground and pieces: the worker's `material_pending` -> `roads_material` (a round of LiveTerrain: `lt apply` each payload,
## then `world vegx 4` after the idle wait, as after a paint stroke), then its `graph` -> `roads_graph` -> `rl graph`. One at a time (the worker is
## one process, the round is single flight); a step that cannot run says why in `material_why` / `graph_why` and waits for the settle.
func _lag(reply: Dictionary) -> void:
	if not reply.get("ok", false) or reply.get("settle") != null:
		_chain_end()  # nothing live happened: nothing lags
		return
	_bound = true
	veg.owe(reply)  # (R3: the trees' corridor boxes are the material's: they stay owed until a `roads_veg` call has looked at them)
	if _preempt():
		_chain_end()  # something more urgent (a new drag, a build): the next final names the lagging parts again
		return
	if bool(reply.get("material_pending", false)):
		_stage = "material"
		_stage_t0 = _now()
		changed.emit()
		var req := {"op": "roads_material", "out": lt.out_path(), "build": EditorContext.build_dir_of(ctx.doc.meta.get("project", {}))}
		lt.run_round(req, "patches", _on_material_reply, _on_material_done.bind(reply), true)
		return
	_veg_stage(reply)


func _on_material_reply(r: Dictionary) -> void:
	if not r.get("ok", false):
		material_why = "worker: %s" % str(r.get("error", "?"))
		return
	var skipped: Array = r.get("skipped", [])
	material_why = ""
	if (r.get("patches", []) as Array).is_empty() and not skipped.is_empty():
		material_why = str((skipped[0] as Dictionary).get("skipped", "?"))  # e.g. a build whose LOD 9 mesh follows the corridors


func _on_material_done(reply: Dictionary) -> void:
	_stage_ms["material"] = _now() - _stage_t0
	var k := str(lt.last.get("kind", ""))
	material_wait = int(lt.last.get("waiting", 0)) if k in ["applied", "unloaded"] else 0
	if k == "applied":
		last["material"] = int(lt.last.get("patches", 0))
	elif k == "unloaded":  # (every patch waits for its area: the game keeps the material and applies it by itself)
		last["material"] = 0
	elif k == "refused" and material_why == "":
		var rr: Array = lt.last.get("refused", [])
		material_why = "the game refused it (%s)" % str((rr[0] as Array)[2] if not rr.is_empty() else "?")
	_veg_stage(reply)


## R3 (RL-10): the baked trees of the corridors the material round just looked at (LiveRoadsVeg: `roads_veg` -> `veg set`; `world vegx 4` follows by LiveTerrain's idle rule).
## Skipped when the game's mod has no live trees or nothing is owed; a failure only says why (`veg.why`) and the graph stage follows.
func _veg_stage(reply: Dictionary) -> void:
	if not veg.wanted():
		_graph_stage(reply)
		return
	if _preempt():
		_chain_end()  # (the trees stay owed: the next final's stage looks at these corridors again)
		return
	_stage = "veg"
	_stage_t0 = _now()
	changed.emit()
	veg.run([], func() -> void:
		_stage_ms["veg"] = _now() - _stage_t0
		_graph_stage(reply))


## The reply's `graph`: "reload" (a node moved: the game loads a new graph), "settle" (lengths and samples only: the settle's graph), null.
func _graph_stage(reply: Dictionary) -> void:
	var g = reply.get("graph")
	if g != null and _preempt():
		_chain_end()
		return
	if g == "reload":
		if graph_support == "old":
			graph_why = GameLink.OLD_MOD
		elif graph_support == "gate":
			graph_why = GRAPH_OFF
		else:
			_stage = "graph"
			_stage_t0 = _now()
			changed.emit()
			lt.ensure_worker()
			lt.worker.request({"op": "roads_graph", "out": lt.out_path(), "stroke": lt.next_stroke()}, _on_graph_reply)
			return
	elif g == "settle":
		graph_why = ""  # (N4: only road lengths and samples changed: traffic follows at the settle; nothing for the chip, the tooltip says it)
		graph_lag = true
	_chain_end()


## `roads_graph` answered: the file goes to the game (`rl graph PATH`), the sha1 the game acknowledged is kept for the settle's plan.
func _on_graph_reply(r: Dictionary) -> void:
	if not r.get("ok", false):
		graph_why = "worker: %s" % str(r.get("error", "?"))
	elif r.get("settle") != null:
		graph_why = str(r["settle"])
	elif r.get("graph") == null or str(r.get("graph")) == "":
		graph_why = ""  # nothing to load (no edge changed since the last file)
	else:
		var path := str(r["graph"])
		graph_loads += 1
		link.request("rl graph " + path, _on_graph_set.bind(path, str(r.get("sha1", ""))), GRAPH_TIMEOUT_MS)
		return
	_chain_end()


func _on_graph_set(r: Dictionary, path: String, sha1: String) -> void:
	if r.get("ok", false):
		var ack := str(r.get("sha1", sha1)).to_lower()
		if sha1 != "" and ack == sha1.to_lower():
			graph_sha1 = sha1.to_lower()  # the game holds exactly these bytes: the settle's plan needs no `world roads` for them
			graph_why = ""
			_drop_graph_file()
			_graph_path = path
		else:
			graph_why = "the game loaded other bytes than the worker wrote"
			DirAccess.remove_absolute(path)
	else:
		var text := str(r.get("error", "failed"))
		if "graph" in text.to_lower() and "[live_roads]" in text:
			graph_support = "gate"
			graph_why = GRAPH_OFF
		elif "usage" in text.to_lower() and "rl graph" not in text:
			graph_support = "old"
			graph_why = GameLink.OLD_MOD
		elif "offline" in text or "timeout" in text:
			graph_why = "the game did not answer"
		else:
			graph_why = "the game refused the graph: %s" % text
		if FileAccess.file_exists(path):
			DirAccess.remove_absolute(path)
	_chain_end()


## The graph file the game was last told about (the worker writes a new name for each): the older one goes.
func _drop_graph_file() -> void:
	if _graph_path != "" and FileAccess.file_exists(_graph_path):
		DirAccess.remove_absolute(_graph_path)
	_graph_path = ""


## The bytes of the road graph the running game holds from the live path, as the arguments of `build.py plan` (RL-7): the settle's plan then skips
## `world roads` when the settle writes those very bytes. [] = the game holds none.
func plan_args() -> Array:
	var out: Array = []
	if graph_sha1 != "":
		out.append_array(["--live", "global/roadgraph.roadgraphc=" + graph_sha1])
	for path: String in held_live:  # R2a: the roads location files the game already holds exactly (`ask_held`)
		out.append_array(["--live", "%s=%s" % [path, str(held_live[path])]])
	for title: String in _stand_ins:  # (their roads' real location comes with this sync: they go first)
		out.append_array(["--stand-in", title])
	return out


## R2a (RL doc 3.1, build/rl47/fix_plan2.md): after the build, before the sync plan: which roads location files does the game already show exactly? `rl status` (every kept
## piece with its live CRC) goes to the worker's `roads_held` with the new build's folder; its answer is one `--live PATH=SHA1` per file (`plan_args`), and the plan then keeps that
## file's `reload locations` with an `unless` the sync checks after the install: the roads do not blink. Any doubt (no link, an old mod or worker, an error, a worker that says
## "reload") = nothing is held = every file reloads, as before. `done()` once, always: this step never stops the settle.
func ask_held(build_dir: String, done: Callable) -> void:
	held_live = {}
	held_reload = {}
	if not enabled or lt == null or not _link_up() or dll != "ok":
		done.call()
		return
	link.request("rl status", func(status: Dictionary) -> void:
		if not status.get("ok", false):
			done.call()
			return
		lt.ensure_worker()
		var kept := status.duplicate()
		_ask_objects(objects.keys(), kept, func() -> void:
			kept.erase("id")  # (the link's own request id: the worker reads the oids, "ok" and nothing else)
			lt.worker.request({"op": "roads_held", "build": build_dir, "status": kept}, func(r: Dictionary) -> void:
				if r.get("ok", false):
					held_live = r["live"] if r.get("live") is Dictionary else {}
					held_reload = r["reload"] if r.get("reload") is Dictionary else {}
				done.call())), 5000)


## `rl status OID...` of the new roads' pieces `oids` (not kept edits: the plain `rl status` does not list them) into `into`, a line at a time; then `done()`.
func _ask_objects(oids: Array, into: Dictionary, done: Callable) -> void:
	if oids.is_empty():
		done.call()
		return
	link.request("rl status " + " ".join(PackedStringArray(oids.slice(0, RM_KEYS))), func(r: Dictionary) -> void:
		for oid: String in oids.slice(0, RM_KEYS):
			if r.get(oid) is Dictionary:
				into[oid] = r[oid]
		_ask_objects(oids.slice(RM_KEYS), into, done), 5000)


## RL-5c: before a build of the project: the worker lets go of the files of the build it memory-maps (pads.npy, heightmap.npy): on Windows no process can
## replace a file another one maps, so the settle's (or Play's, or Build's) own build would fail. `roads_release` keeps the sculpt tiles and the live
## curves; from now on it touches no file until `roads_rebind` (sent when the build is over, tick -> _hold_over) or the sync's `reset`. `done(ok, why)` once the worker answered; an old worker (it does
## not know the op) cannot let go and the build is refused with the reason: `reset` would drop the stored sculpt. A worker process that is gone holds nothing.
## A settle's build also binds the road layer first when nothing is bound yet (`bind`, prebind_layer): the build removes the folder's manifest.json, and the worker
## binds only the build the game holds. Without it, a road edit that cancels the settle (decision #4) had no binding to answer with: every edit said
## "applies at the next settle" until a settle got through (user report 2026-12-07: terrain edited, the settle began, live roads stopped).
func release(done: Callable) -> void:
	var layer := prebind_layer() if lt != null and lt.settling else ""
	if lt == null or ((lt.worker == null or not _bound) and layer == ""):
		done.call(true, "")  # nothing is bound: nothing is mapped
		return
	var req := {"op": "roads_release"}
	if layer != "":
		req["bind"] = {"build": EditorContext.build_dir_of(ctx.doc.meta.get("project", {})), "layer": layer}
		SessionLog.trace("roads", "the settle's build begins: the worker binds layer %s first (an edit that cancels the settle goes live)" % layer)
	lt.ensure_worker()
	lt.worker.request(req, _on_released.bind(done))


## The island layer a settle's build binds first ("" = none): the selected road's, else the first live island layer with a road (document order). Only while
## live roads can work (a game linked, Live terrain on): the bind is for the edits made while that build runs.
func prebind_layer() -> String:
	if not _possible() or ctx == null or ctx.doc == null:
		return ""
	var sel := _handles_target()
	if sel != "":
		return _layer_of(sel)
	for e: Entity in ctx.doc.entities.values():
		if e.kind == "road":
			var l := _layer_of(e.id)
			if l != "":
				return l
	return ""


func _on_released(r: Dictionary, done: Callable) -> void:
	var text := str(r.get("error", ""))
	if r.get("ok", false) or "stopped answering" in text or "cannot start python" in text:
		if r.has("bound"):
			SessionLog.trace("roads", "worker bound the roads before the build" if r["bound"] == null else "worker could not bind the roads before the build: %s" % str(r["bound"]).left(160))
		_bound = false
		_released = r.get("ok", false)  # a worker that is gone holds nothing and needs no rebind
		done.call(true, "")
	elif "unknown op" in text:
		done.call(false, "The live worker is older than this editor and cannot let go of the road ground files, so the build could not replace them. " +
			"Restart the editor (it starts a new live worker); nothing was changed.")
	else:
		done.call(false, "The live worker could not let go of the road ground files, so the build could not replace them: %s" % text)


## The worker's road rules on the live ground go to the road check layer (its model, and so Problems): the same rows a check gives.
func _adopt_issues(reply: Dictionary) -> void:
	issues_found.emit(reply.get("issues", []), _round.get("seeds", []))


# --- warm-up, sessions -------------------------------------------------------------------------

func _on_selection(primary: String, _ids: Array) -> void:
	_warm_id = primary
	_handles_due = _now()


## A road is selected and nothing else is going on: the worker binds the build and names the LOD 9 patches along it; LiveTerrain prepares them
## (one per request, the ones round the player after). Once per road and sync.
func _warm_tick() -> void:
	if not warm_enabled or _warm_id == "" or _warm_busy or _preview_busy or _final_busy or not enabled or not _link_up() or lt == null:
		return
	if ctx.doc != null and ctx.doc.in_interaction():
		return  # never while the user drags something: the worker is one process, a preview would wait behind the warm-up
	if (_warmed.has(_warm_id) and not _laid_check) or not _is_line(_warm_id) or lt.is_busy() or not _possible() or ctx.doc.get_entity(_warm_id).kind != "road":
		return
	var layer := _layer_of(_warm_id)
	if layer == "":
		return
	var ids := [] if _warmed.has(_warm_id) else [_warm_id]
	var asked := _unlaid(layer)
	_laid_check = false
	if ids.is_empty() and asked.is_empty():
		return
	_warmed[_warm_id] = true
	_warm_road = not ids.is_empty()
	_laid_asked.merge(asked, true)
	veg.refresh()  # R3: a road is selected and things are quiet: which kept trees have their area by now (one list, no timer)
	_warm_busy = true
	var req := _request(layer, ids, true)
	req["warm"] = true
	req["stroke"] = lt.next_stroke()
	lt.ensure_worker()
	lt.worker.request(req, func(r: Dictionary) -> void:
		_warm_busy = false
		_take_heights(r)
		if r.get("ok", false):
			_bound = true
			lt.warm_more(r.get("warm", [])))


func _on_lt_changed() -> void:
	if (lt.enabled and not lt.switched_off()) != _lt_on:
		_lt_on = lt.enabled and not lt.switched_off()
		if _lt_on and enabled:
			_new_session()
	changed.emit()


func _on_link_state(st: String) -> void:
	if st == GameLink.CONNECTED and enabled:
		_new_session()
	if st == GameLink.CONNECTED:  # a new game session shows no handles yet (RL-6); one that was there before starts from what the document says
		link.fire("rl handles clear")
		_handles_line = ""
		handles_road = ""
		handles_off = ""
		_handles_plain = false
		_game_seen = {}
		_other_lines = {}
		_other_at = Vector2.INF
		_warn_line = ""
		_warn_road = ""
		_handles_due = _now()
	elif not _game_drag.is_empty():
		_finish_game_drag(true)  # the game went away mid-gesture: what it did so far is kept (one undo step)
	changed.emit()


## A (re)connected game or Live roads switched on: forget what we assumed about the game and ask whether it can do this.
func _new_session() -> void:
	SessionLog.trace("roads", "new session: the game is asked again (link %s)" % ("up" if _link_up() else "down"))
	dll = "unknown"
	why = ""
	settle_why = ""
	graph_support = "unknown"
	graph_why = ""
	material_why = ""
	ground_why = ""
	ground_wait = 0
	material_wait = 0
	graph_sha1 = ""  # (another game, or a game asked again: it holds no live graph we know of)
	veg.reset(true)
	junction_n = 0
	junction_why = ""
	junction_gate = false
	_bound = false
	_released = false
	_previewed = false
	_dragging = false
	_early.clear()  # (the game has what its files hold)
	_warmed.clear()
	_laid_asked.clear()
	if _link_up() and (not objects.is_empty() or not _gone.is_empty()):  # the new roads are made again below: what an earlier session made goes, and the worker hears it
		link.request("lo rm tag=" + OBJECT_TAG)
		_drop_stand_ins()
		_remove_gone()
		if lt != null and lt.worker != null and not objects.is_empty():
			lt.worker.request({"op": "ack", "oids": objects.keys(), "ok": false}, Callable())
		objects.clear()
	_apply_gates()
	if _link_up() and dll != "gate":  # (a game that reports its roads switched off is not asked)
		link.request("rl status", _on_probe, 5000)
	if ctx.doc != null:  # roads edited while the game was away (or Live was off) and not built since: sent now
		for id: String in RoadCheck.changed_ids(_known, ctx.doc):
			if _is_line(id):
				_mark(id, true)


## The game's switches, as it reports them (`GameLink.gates`: effective values, its jc3mod.ini only a kill switch): what it has switched off itself is "not live" at once, with no
## edit refused first, and what it has on again is asked again. The editor reads no ini and repeats no default: a game that reports no gates (an older mod) is judged by its refusals
## (`_on_probe`, `_on_set` ... below, the same words).
func _apply_gates() -> void:
	if link == null or link.gates.is_empty():
		return
	var off := link.first_off(["live_roads.enabled", "live_roads.set"])
	if off != "":
		dll = "gate"
		why = GameLink.gate_text(off)
	elif dll == "gate":
		dll = "unknown"  # (on again: `_on_gates` asks the game)
		why = ""
	if link.gates.has("live_roads.graph"):
		if link.gate_off("live_roads.graph"):
			graph_support = "gate"
		elif graph_support == "gate":
			graph_support = "ok"
	if link.gates.has("live_roads.junctions"):
		junction_gate = link.gate_off("live_roads.junctions")
	var veg_off := link.first_off(["live_veg.enabled", "live_veg.apply"])
	if veg_off != "":
		veg.support = "gate"
		veg.why = GameLink.gate_text(veg_off)
	elif veg.support == "gate":
		veg.support = "ok"
		veg.why = ""


## A pose brought other switches than the ones known: the roads that were off are on again (a new session sends what was edited meanwhile), or one went off now.
func _on_gates() -> void:
	var was_off := dll == "gate"
	SessionLog.trace("gates", "the game's switches off: %s" % str(link.gates.keys().filter(func(k: String) -> bool: return not bool(link.gates[k]))))
	_apply_gates()
	if was_off and dll != "gate" and enabled:
		_new_session()
	changed.emit()


## `rl status` answered: the mod has live roads (ok), or it says why not.
func _on_probe(r: Dictionary) -> void:
	if r.get("ok", false):
		dll = "ok"
		link.request("rl graph", _on_graph_probe, 5000)  # no path: the answer tells whether the mod knows the command (its usage line lists it)
		veg.probe()  # R3: and the trees' commands
		return
	var text := str(r.get("error", ""))
	if GameLink.is_unknown_command(text):
		dll = "old"
		why = GameLink.OLD_MOD
	elif "[live_roads]" in text:
		dll = "gate"
		why = text
	changed.emit()


## `rl graph` without a path answered: an old mod lists no such command in its usage line; a new one does (or says its gate is off).
func _on_graph_probe(r: Dictionary) -> void:
	var text := (str(r.get("error", "")) + " " + str(r.get("usage", ""))).to_lower()
	if r.get("ok", false):
		graph_support = "ok"
	elif "graph=1" in text or ("[live_roads]" in text and "graph" in text):
		graph_support = "gate"
	elif "rl graph" in text:
		graph_support = "ok"
	elif not ("offline" in text or "timeout" in text):
		graph_support = "old"
	changed.emit()


## A Play / Install / Restart / settle finished: the game's files hold the project as it was when that build started.
## Review #4: the game keeps an entry per live road piece (its registry re-applies it when a location streams in again). After a sync the files hold what was live
## (what is newer than the build is re-sent from here, `_on_settle_ended`), but a kept entry still carries the file CRC of before the sync and could re-apply an old state
## when the road later returns to the old bytes through files alone. So the registry is emptied (LiveTerrain.after_sync sends `rl forget all`, registered when a piece went
## out): nothing is lost (the files, or the re-sent pieces, have it all).
func _on_synced() -> void:
	var snap := _build_snap  # (R2a: the build's snapshot, also for Play: what was edited while it built is not in its files and goes live again below)
	_build_snap = {}
	held_live = {}  # (the plan has run: what it skipped is in the game's files now)
	held_reload = {}
	_known = snap if not snap.is_empty() else RoadCheck.hashes(ctx.doc)
	_warmed.clear()
	_laid_asked.clear()
	_drop_stand_ins()
	objects.clear()  # (the files hold them; what was drawn while it built is sent again below)
	_gone.clear()
	_early.clear()
	_sent_ids.clear()
	_previewed = false
	settle_why = ""
	graph_why = ""  # (the plan has run: its files are the baseline; a graph the game holds live was skipped by it)
	material_why = ""
	ground_why = ""
	ground_wait = 0
	material_wait = 0
	graph_sha1 = ""
	graph_lag = false
	veg.reset()  # (R3: the files hold the cleared trees now; the worker, reset by the sync, starts from them)
	_apply_gates()  # (the game's switches are still what they were: the trees' one is told again)
	junction_n = 0
	junction_why = ""
	_bound = false  # (the worker was reset: it binds the new build with the next request)
	_released = false  # (and the reset ended its release)
	_drop_graph_file()
	last = {}
	if enabled and not snap.is_empty():  # what changed while it built is not in its files (the worker, reset by the sync, binds the new build): sent again
		for id: String in RoadCheck.changed_ids(snap, ctx.doc):
			if _is_line(id):
				_mark(id, true)
	changed.emit()


func _on_build_began() -> void:
	_build_snap = RoadCheck.hashes(ctx.doc)


## The settle is over: an edit held while it built is not in its files (`_on_synced` marked what changed; a held one is still dirty).
func _on_settle_ended(ok: bool) -> void:
	if ok and not dirty.is_empty() and lt != null:
		lt.mark_settle()  # R3: what was edited while it built is not in its files: the next settle brings it (`finished` does not say "Settled" over it)
	if not ok:
		_build_snap = {}


## R2a (U1): the settle does not start while an edit of the live feed is not sent yet or in flight (an undo that lifts the road problems: its final goes out first).
func _feed_busy() -> bool:
	return enabled and (not dirty.is_empty() or _final_busy or _preview_busy or _dragging)


# --- RL-6: the game's road handles ---------------------------------------------------------------

## The road whose handles the game shows: the primary selection when it is a road / rail line of a live island layer, else "".
func _handles_target() -> String:
	if ctx == null or ctx.selection == null or ctx.doc == null:
		return ""
	var id: String = ctx.selection.primary
	if id == "" or not _is_line(id) or not Curves.is_curve(ctx.doc, id) or _layer_of(id) == "":
		return ""
	return id


## The shown road changed: its handles go out again (at once; at most every HANDLES_MS while an editor interaction runs; not during a game
## gesture: the game draws that one itself, and the end sends the result).
func _handles_soon() -> void:
	if not _game_drag.is_empty():
		return
	var at := _now() + (HANDLES_MS if ctx.doc.in_interaction() else 0)
	if _handles_due < 0 or at < _handles_due:
		_handles_due = at


func _handles_tick(now: int) -> void:
	var cam = _camera_xz()
	if handles_road != "" and cam != null and (_other_at == Vector2.INF or (cam as Vector2).distance_to(_other_at) >= OTHER_ROADS_MOVE_M):
		_other_at = cam
		_handles_soon()
	if _handles_due < 0 or now < _handles_due or not _game_drag.is_empty():
		return
	_handles_due = -1
	if not _link_up() or handles_off != "" or dll == "old":
		return
	var id := _handles_target()
	var line := handles_line(id) if id != "" else ("rl handles clear" if handles_road != "" else "")
	if line != "" and line != _handles_line:
		if handles_road != "" and id != "" and handles_road != id:
			link.fire("rl handles clear %s" % handles_road)  # (the game keeps handles per road: the one selected before goes)
		_handles_line = line
		handles_road = id
		link.request(line, _on_handles_reply, 5000)
	_send_others(id)
	_send_warn(id)
	_laid_check = true


## The validator's rows changed (the road check, the live rules): the game's warning icon may have to follow.
func _on_problems_changed() -> void:
	if handles_road != "":
		_handles_soon()


## The game camera's X/Z, null while unknown.
func _camera_xz() -> Variant:
	var cam = link.get("camera") if link != null else null
	var p = (cam as Dictionary).get("pos") if cam is Dictionary else null
	return Vector2(float(p[0]), float(p[2])) if p is Array and p.size() == 3 else null


## The other lines the selected line `id` can join (its kind and layer) with a point within OTHER_ROADS_M of the game camera, the nearest first.
func _other_roads(id: String) -> Array:
	var cam = _camera_xz()
	if cam == null:
		return []
	var hits: Array = []
	var layer := ctx.doc.layer_of(id)
	for o: String in ctx.doc.ids_of_kind(ctx.doc.get_entity(id).kind):
		if o == id or ctx.doc.layer_of(o) != layer or not Curves.is_curve(ctx.doc, o):
			continue
		if not _road_boxes.has(o):
			var ws := Curves.world_points(ctx.doc, o)
			var box := Rect2(ws[0], Vector2.ZERO)
			for w: Vector2 in ws:
				box = box.expand(w)
			_road_boxes[o] = box
		if not (_road_boxes[o] as Rect2).grow(OTHER_ROADS_M).has_point(cam):
			continue
		var best := INF
		var world := Curves.world_points(ctx.doc, o)
		if world.size() > OTHER_ROADS_POINTS:
			continue
		for w: Vector2 in world:
			best = minf(best, w.distance_to(cam))
		if best <= OTHER_ROADS_M:
			hits.append([best, o])
	hits.sort_custom(func(a: Array, b: Array) -> bool: return a[0] < b[0])
	return hits.slice(0, OTHER_ROADS_MAX).map(func(h: Array) -> String: return h[1])


## The other lines shown around the selected one: what changed goes out, what left the area is cleared in the game.
func _send_others(id: String) -> void:
	var want: Dictionary = {}
	if id != "":
		for o: String in _other_roads(id):
			want[o] = handles_line(o, true)
	for o: String in _other_lines.keys():
		if not want.has(o) and o != id:
			link.fire("rl handles clear %s" % o)
	for o: String in want:
		if _other_lines.get(o, "") != want[o]:
			link.fire(want[o])
	_other_lines = want


## What is wrong with line `id`, for the game's warning icon: {error, text, pos (world Vector3), point (index)}; {} = nothing. The refusal of its last final request
## in the worker's words, else the road check's first error, else its first warning.
func _warn_of(id: String) -> Dictionary:
	var world := _points3(id)
	if world.is_empty():
		return {}
	if _refused_ids.has(id) and "refuse" in settle_why.to_lower():
		var m := _coord_rx.search(settle_why)
		return _warn_at(world, true, "Road refused: " + settle_why, Vector2(float(m.get_string(1)), float(m.get_string(2))) if m != null else null)
	if ctx.validator == null:
		return {}
	var rows: Array = ctx.validator.problems_of(id).filter(func(p: Dictionary) -> bool: return str(p["rule"]).begins_with("road.") and not bool(p["stale"]))
	for severity: String in ["error", "warning"]:
		for p: Dictionary in rows:
			if str(p["severity"]) == severity:
				return _warn_at(world, severity == "error", ("Road refused: " if severity == "error" else "Road: ") + str(p["text"]).split(" Details:")[0], p.get("pos"))
	return {}


func _warn_at(world: Array, error: bool, text: String, at: Variant) -> Dictionary:
	var k := 0
	var w := Vector2.INF
	if at is Vector2:
		w = at
	elif at is Array and (at as Array).size() >= 2:
		w = Vector2(float(at[0]), float(at[1]))
	if w != Vector2.INF:
		var best := INF
		for i in world.size():
			var d := Vector2((world[i] as Vector3).x, (world[i] as Vector3).z).distance_to(w)
			if d < best:
				best = d
				k = i
	return {"error": error, "text": text.replace("\n", " "), "pos": world[k], "point": k}


## The warning icon of the selected line in the game: sent when it changes, cleared when it is gone or another line is selected.
func _send_warn(id: String) -> void:
	var w := _warn_of(id) if id != "" else {}
	var line := ""
	if not w.is_empty():
		var p: Vector3 = w["pos"]
		line = "rl handles warn %s %s %.3f %.3f %.3f %s" % [id, "error" if w["error"] else "warning", p.x, p.y, p.z, w["text"]]
	if line == _warn_line:
		return
	if _warn_road != "" and (line == "" or _warn_road != id):
		link.fire("rl handles warn %s" % _warn_road)
	if line != "":
		link.fire(line)
	_warn_line = line
	_warn_road = id if line != "" else ""


func _on_handles_reply(r: Dictionary) -> void:
	if r.get("ok", false):
		return
	var text := str(r.get("error", "failed"))
	if "offline" in text or "timeout" in text:
		_handles_line = ""  # sent again with the next change
		return
	if "unknown option" in text and not _handles_plain:
		_handles_plain = true  # (a mod older than this editor: its handles as they were)
		_handles_soon()
		return
	handles_off = text
	message.emit("The game shows no road handles: %s" % text)
	changed.emit()


## The `rl handles` line of road `id`: its points in world X Y Z (_points3), `j` on a point a junction row sits on, closed, the road between its points where it is
## not the straight line (`via`), the last of the game's gestures that is in it (`seen`), the name as label.
func handles_line(id: String, other := false) -> String:
	var pts: Array = ctx.doc.get_entity(id).props.get("points", [])
	var nums := PackedStringArray()
	for w: Vector3 in _points3(id):
		nums.append("%.3f %.3f %.3f" % [w.x, w.y, w.z])
	var flags := PackedStringArray()
	flags.resize(pts.size())
	flags.fill("-")
	for k: int in Junctions.joined_points(ctx.doc, id):  # (also a point another road joins: it moves that road's end along, and double clicking it unjoins)
		flags[k] = "j"
	var warn := _warn_of(id) if not other else {}
	if not warn.is_empty() and warn["error"] and flags[int(warn["point"])] == "-":
		flags[int(warn["point"])] = "x"
	var closed := Curves.is_closed(ctx.doc, id)
	# ground=1: the road follows the ground, so the game offers no height drag on it (incident F1, rl6-handles.md §13)
	var extra := " ground=1" if Curves.follows_ground(ctx.doc, id) else ""
	if other:
		extra += " passive=1"  # another road: shown, so that its points can be seen and joined
	elif Junctions.supports(ctx.doc, id) and not closed:
		extra += " snap=%.1f" % GAME_SNAP_M  # (the game rings the point this road's end will join)
	var head := "rl handles %s %s" % [id, " ".join(nums)]
	var tail := " flags=%s closed=%d%s label=%s" % ["".join(flags), 1 if closed else 0, extra, ctx.doc.display_name(id).replace("\n", " ")]
	if not _handles_plain:
		head += " seen=%d" % int(_game_seen.get(id, 0))
		head += _via_option(id, closed, HANDLES_LINE_MAX - head.length() - tail.length())
	return head + tail


## World X Y Z of the points of line `id`: the entity's frame applied, as the builder's Frame.point; a road that follows the ground has its points where it lies.
func _points3(id: String) -> Array:
	var xf: Array = ctx.doc.world_xf3(id)
	var o: Vector3 = xf[0]
	var rows: Array = xf[1]
	var out: Array = []
	for p in ctx.doc.get_entity(id).props.get("points", []):
		var l := _local3(p)
		out.append(o + l.x * (rows[0] as Vector3) + l.y * (rows[1] as Vector3) + l.z * (rows[2] as Vector3))
	if Curves.follows_ground(ctx.doc, id):
		_put_on_ground(id, out)
	return out


# The document keeps the points of a road that follows the ground at the height they were drawn at; the road lies on the ground there is now, on sculpted rock far above
# them. The worker, which lays it, says where (`heights` of its replies); a point put down in the game since has the height the cursor showed.

## The roads of `layer` whose points the game shows and that follow the ground: the worker is asked where they lie with every request.
func _shown_roads(layer: String) -> Array:
	var ids: Array = [_handles_target()] + _other_lines.keys()
	return ids.filter(func(id: String) -> bool: return id != "" and ctx.doc.has_entity(id) and Curves.follows_ground(ctx.doc, id) and _layer_of(id) == layer)


## Those of them with a point whose height is not known, and that were not asked for as they are now: {id: hash of that state}.
func _unlaid(layer: String) -> Dictionary:
	var out := {}
	for id: String in _shown_roads(layer):
		var laid := _laid_of(id)
		var pts: Array = ctx.doc.get_entity(id).props.get("points", [])
		if not laid.is_empty() and pts.all(func(p: Variant) -> bool: return (laid["y"] as Dictionary).has(Document.xz(p))):
			continue
		var h := hash([ctx.doc.world_xf3(id), pts])
		if _laid_asked.get(id) != h:
			out[id] = h
	return out


## What is known about where road `id` lies ({} = nothing, or the road was moved as a whole since).
func _laid_of(id: String) -> Dictionary:
	var laid: Dictionary = _laid.get(id, {})
	return laid if not laid.is_empty() and laid["xf"] == ctx.doc.world_xf3(id) else {}


## A worker reply's `heights`: where the shown roads lie, by the points the request had. A point moved since keeps the height it was put down at in the game.
func _take_heights(reply: Dictionary) -> void:
	var all: Dictionary = reply["heights"] if reply.get("heights") is Dictionary else {}
	if all.is_empty() or ctx.doc == null:
		return
	for id: String in all:
		if not ctx.doc.has_entity(id):
			continue
		var h: Dictionary = all[id]
		var at: Array = (h["at"] as Array).map(func(q: Array) -> Vector2: return Vector2(float(q[0]), float(q[1])))
		var laid := {"xf": ctx.doc.world_xf3(id), "y": {}, "row": h["y"], "via": {}}
		for i in at.size():
			laid["y"][at[i]] = float(h["y"][i])
		for i in (h["via"] as Array).size():
			laid["via"][_stretch(at[i], at[(i + 1) % at.size()])] = (h["via"][i] as Array).map(func(q: Array) -> Vector3: return Vector3(float(q[0]), float(q[1]), float(q[2])))
		var before: Dictionary = _laid_of(id).get("y", {})
		for p in ctx.doc.get_entity(id).props.get("points", []):
			if before.has(Document.xz(p)) and not laid["y"].has(Document.xz(p)):
				laid["y"][Document.xz(p)] = before[Document.xz(p)]
		_laid[id] = laid
	_handles_soon()


## The key of a road's stretch between two of its points (local x/z).
static func _stretch(a: Vector2, b: Vector2) -> Vector4:
	return Vector4(a.x, a.y, b.x, b.y)


## The point the user put down in the game lies at world height `y` (what the cursor showed), until the worker has laid the road.
func _note_height(id: String, i: int, y: float) -> void:
	if is_nan(y) or not Curves.follows_ground(ctx.doc, id):
		return
	if _laid_of(id).is_empty():
		_laid[id] = {"xf": ctx.doc.world_xf3(id), "y": {}, "row": [], "via": {}}
	_laid[id]["y"][Document.xz(_points_of(id)[i])] = y


## Sets the heights of `world` (the points of the ground-following road `id`): what is known of the very point, else the pin it was put down with, else the same
## point before its last move, else the course between its neighbours. A road the worker has not laid yet: the document's.
func _put_on_ground(id: String, world: Array) -> void:
	var laid := _laid_of(id)
	var props: Dictionary = ctx.doc.get_entity(id).props
	var pts: Array = props["points"]
	var pins: Array = props["pins"] if props.get("pins") is Array else []
	var o: Vector3 = ctx.doc.world_xf3(id)[0]
	var known: Array = []
	for i in world.size():
		var at := Document.xz(pts[i])
		var y := NAN
		if not laid.is_empty() and (laid["y"] as Dictionary).has(at):
			y = laid["y"][at]
		else:
			for p in pins:
				if Document.xz(p).distance_to(at) <= PointEdits.PIN_NEAR_M:
					y = o.y + _local3(p).y
			if is_nan(y) and not laid.is_empty() and (laid["row"] as Array).size() == world.size():
				y = float(laid["row"][i])
		if not is_nan(y):
			world[i].y = y
			known.append(i)
	if known.is_empty() or (laid.get("row", []) as Array).is_empty():
		return
	var next := 0
	for i in world.size():
		if next < known.size() and known[next] == i:
			next += 1
			continue
		var a: Vector3 = world[known[maxi(next - 1, 0)]]
		var b: Vector3 = world[known[mini(next, known.size() - 1)]]
		var da := Vector2(world[i].x - a.x, world[i].z - a.z).length()
		var db := Vector2(world[i].x - b.x, world[i].z - b.z).length()
		world[i].y = lerpf(a.y, b.y, da / (da + db)) if da + db > 0.0 else a.y


## ` via=SEG:X,Y,Z,X,Y,Z;SEG:...` of a road that lies on the ground: its course between its points, where that is not the straight line. A long road's go in as far as `room`
## characters reach, those that differ most first (the others are drawn straight).
func _via_option(id: String, closed: bool, room: int) -> String:
	if not Curves.follows_ground(ctx.doc, id) or _laid_of(id).is_empty():
		return ""
	var via: Dictionary = _laid[id]["via"]
	var pts: Array = ctx.doc.get_entity(id).props["points"]
	var world := _points3(id)
	var rows: Array = []
	for i in pts.size() if closed else pts.size() - 1:
		var j := (i + 1) % pts.size()
		var off := 0.0
		var nums := PackedStringArray()
		for v: Vector3 in via.get(_stretch(Document.xz(pts[i]), Document.xz(pts[j])), []):
			off = maxf(off, v.distance_to(Geometry3D.get_closest_point_to_segment(v, world[i], world[j])))
			nums.append("%.2f,%.2f,%.2f" % [v.x, v.y, v.z])
		if off > VIA_MIN_M:
			rows.append([off, i, "%d:%s" % [i, ",".join(nums)]])
	rows.sort_custom(func(a: Array, b: Array) -> bool: return a[0] > b[0])
	var left := room - 5
	var take: Array = []
	for r: Array in rows:
		left -= (r[2] as String).length() + 1
		if left < 0:
			break
		take.append(r)
	take.sort_custom(func(a: Array, b: Array) -> bool: return a[1] < b[1])
	return " via=" + ";".join(PackedStringArray(take.map(func(r: Array) -> String: return r[2]))) if not take.is_empty() else ""


static func _local3(p) -> Vector3:
	if p is Vector3:
		return p
	if p is Vector2:
		return Vector3(p.x, 0.0, p.y)
	if p is Array and p.size() >= 3:
		return Vector3(float(p[0]), float(p[1]), float(p[2]))
	if p is Array and p.size() == 2:
		return Vector3(float(p[0]), 0.0, float(p[1]))
	return Vector3.ZERO


func _on_game_event(ev: Dictionary) -> void:
	if str(ev.get("ev", "")) == "rl_edit":
		game_edit(ev)
	elif str(ev.get("ev", "")) == "lo" and str(ev.get("what", "")) == "readd" and not ev.get("ok", true) \
			and (str(ev.get("tag", "")) == OBJECT_TAG or _stand_ins.has(str(ev.get("tag", "")))):
		last["not_made"] = str(ev.get("error", "?"))  # (a new road's area loaded again and the game could not make its pieces there)
		_not_live("a new road's surface did not come back with its area")


## One `rl_edit` event of the game -> the document. The first event of a gesture (its `drag` number) opens a Document interaction and makes the
## edit (move point `index` / insert a point at `index` / add one beyond the `at` end), the next ones move that point to `pos` (X / Z; Y too when
## `vertical`), `end` closes the interaction (one undo step), `cancel` takes it all back. `remove` is one step by itself. False = not used.
## The game shows a gesture's own result until a line answers it (`seen`): one that is over is answered in any case, also when it was not made (the point goes back).
func game_edit(ev: Dictionary) -> bool:
	var used := _game_edit(ev)
	if str(ev.get("phase", "")) in ["end", "cancel"] and ctx.doc != null and ctx.doc.has_entity(str(ev.get("road", ""))):
		_game_seen[str(ev["road"])] = int(ev.get("drag", 0))
		_handles_soon()
	return used


func _game_edit(ev: Dictionary) -> bool:
	var road := str(ev.get("road", ""))
	var phase := str(ev.get("phase", ""))
	var op := str(ev.get("op", ""))
	var seq := int(ev.get("drag", -1))
	var pos = ev.get("pos")
	var same := not _game_drag.is_empty() and int(_game_drag["drag"]) == seq and str(_game_drag["road"]) == road
	if phase == "cancel":
		if same:
			_finish_game_drag(false)
		return same
	if phase != "drag" and phase != "end":
		return false
	if ctx.doc == null or not ctx.doc.has_entity(road) or not _is_line(road) or not Curves.is_curve(ctx.doc, road) or not (pos is Array) or (pos as Array).size() != 3:
		return false
	var w := Vector2(float(pos[0]), float(pos[2]))
	var wy := float(pos[1]) if bool(ev.get("vertical", false)) else NAN
	var ground := float(ev["ground"]) if ev.get("ground") != null else NAN  # the height the cursor showed: the level the point is put on
	if same:
		_game_move(w, wy, ground)
	else:
		if not _game_drag.is_empty():
			_finish_game_drag(true)  # a gesture whose end never came: what it did is kept
		if ctx.doc.in_interaction():
			message.emit("Busy: dragging in the editor (the road edit from the game was not made)")
			return false
		if op == "remove":
			return _game_remove(road, int(ev.get("index", -1)))
		if op == "unjoin":
			return _game_unjoin(road, int(ev.get("index", -1)))
		if not _begin_game_drag(road, op, seq, int(ev.get("index", -1)), str(ev.get("at", "")) == "start", w, wy, ground):
			if phase == "end":
				_not_made(road)
			return false
	if phase == "end":
		_finish_game_drag(true)
	return true


func _points_of(road: String) -> Array:
	return ctx.doc.get_entity(road).props["points"]


func _begin_game_drag(road: String, op: String, seq: int, index: int, at_start: bool, w: Vector2, wy: float, ground: float) -> bool:
	var doc := ctx.doc
	var n := _points_of(road).size()
	var i := index
	match op:
		"move":
			if index < 0 or index >= n:
				return false
			doc.begin_interaction("Move point")
		"insert":
			if index < 1 or index > (n if Curves.is_closed(doc, road) else n - 1):
				return false
			doc.begin_interaction("Insert point")
			PointEdits.insert(doc, road, index, w)
		"extend":
			if Curves.is_closed(doc, road):
				return false
			doc.begin_interaction("Add point at the %s of %s" % ["start" if at_start else "end", doc.display_name(road)])
			i = PointEdits.extend(doc, road, at_start, w)
			if i < 0:
				doc.cancel_interaction()
				return false
		_:
			return false
	_game_drag = {"drag": seq, "op": op, "road": road, "index": i}
	game_edits += 1
	if op == "move" or not is_nan(wy) or _joinable_end(road, i):
		_game_move(w, wy, ground)
	else:
		PointEdits.pin(doc, road, i, ground)
		_note_height(road, i, ground)
	return true


## The road is not what the game's handles showed any more (a point it does not have, a road that was closed): the edit from the game cannot be made, and that is said.
func _not_made(road: String) -> void:
	message.emit("%s changed in the editor meanwhile: the edit from the game was not made" % ctx.doc.display_name(road))


## The gesture's point to world X/Z `w` (and world height `wy` unless NAN); an open road's end lands on another line's point within GAME_SNAP_M
## and joins it, or loses the join it had (as a map drag of an end).
func _game_move(w: Vector2, wy: float, ground: float) -> void:
	var road := str(_game_drag["road"])
	var i := int(_game_drag["index"])
	var end_ := _joinable_end(road, i)
	var join := {}
	if end_:
		join = Junctions.candidate(ctx.doc, road, w, func(v: Vector2) -> Vector2: return v, GAME_SNAP_M)  # (metres: no screen here)
		if not join.is_empty():
			w = join["w"]
	PointEdits.move(ctx.doc, road, i, w, wy)
	PointEdits.pin(ctx.doc, road, i, ground)
	if not join.is_empty():
		ground = (_points3(join["id"])[int(join["point"])] as Vector3).y  # (it lies on the joined point, as the game shows it)
	_note_height(road, i, ground)
	for r: Array in Junctions.rows_onto(ctx.doc, road):  # (the ends joined onto the point came along)
		if int(r[2]) == i:
			_note_height(r[0], Junctions.index_of((r[1] as Dictionary).get("at"), _points_of(r[0]).size()), ground)
	if end_:
		PointEdits.write_join(ctx.doc, road, "start" if i == 0 else "end", join, _points_of(road).size())


func _joinable_end(road: String, i: int) -> bool:
	var n := _points_of(road).size()
	return Junctions.supports(ctx.doc, road) and not Curves.is_closed(ctx.doc, road) and (i == 0 or i == n - 1)


func _game_remove(road: String, i: int) -> bool:
	var n := _points_of(road).size()
	if i < 0 or i >= n:
		_not_made(road)
		return false
	if n <= PointEdits.min_points(ctx.doc, road):
		message.emit("%s keeps at least %d points" % [ctx.doc.display_name(road), PointEdits.min_points(ctx.doc, road)])
		return false
	ctx.doc.begin_interaction("Remove point")
	PointEdits.remove(ctx.doc, road, i)
	ctx.doc.end_interaction()
	game_edits += 1
	return true


## A double click in the game on a joined point or the line next to it: the join goes, one undo step (the points stay where they are).
func _game_unjoin(road: String, i: int) -> bool:
	if i < 0 or i >= _points_of(road).size() or Junctions.joined_points(ctx.doc, road).get(i) == null:
		return false
	ctx.doc.begin_interaction("Remove join")
	PointEdits.unjoin(ctx.doc, road, i)
	ctx.doc.end_interaction()
	game_edits += 1
	return true


## The game gesture is over: kept as one undo step (commit), or everything it did taken back.
func _finish_game_drag(commit: bool) -> void:
	_game_drag = {}
	if ctx.doc == null or not ctx.doc.in_interaction():
		return
	if commit:
		ctx.doc.end_interaction()
	else:
		ctx.doc.cancel_interaction()


## A gesture from the game is in progress (its interaction is open).
func game_dragging() -> bool:
	return not _game_drag.is_empty()


# --- the chip ----------------------------------------------------------------------------------

## "off" / "no_game" / "unavailable" / "working" / "preview" / "waiting" / "settle" / "refused" / "unloaded" / "applied" / "ready"
func state() -> String:
	if not enabled:
		return "off"
	if not _link_up():
		return "no_game"
	if unavailable_reason() != "":
		return "unavailable"
	if _final_busy:
		return "working"
	if _warm_busy and _warm_road:
		return "preparing"  # the worker opens the road's ground (once per road and sync); a first edit waits behind it
	if not dirty.is_empty() and lt != null and lt.held():
		return "held"  # a build is replacing the game's files: this edit goes out when it is over
	if _dragging or _preview_busy or _previewed:
		return "preview"
	if not dirty.is_empty():
		return "waiting"
	if settle_why != "":
		return "settle"
	var k := str(last.get("kind", ""))
	if k == "refused" or k == "unloaded" or k == "applied":
		return k
	return "ready"


func chip_text() -> String:
	match state():
		"off":
			return "Live roads: off"
		"no_game":
			return "Live roads: no game"
		"unavailable":
			return "Live roads: not live (%s)" % _short(LiveRoadsText.unavailable(unavailable_reason()))
		"working":
			var again := " (sent again: the game's ground changed)" if lt != null and lt.resending() else ""  # (`stale base`: the editor reads the patch again and re-sends it)
			match _stage:
				"material":
					return "Live roads: material pending%s..." % again
				"veg":
					return "Live roads: trees pending..."
				"graph":
					return "Live roads: graph loading..."
			return "Live roads: ground pending%s..." % again
		"preparing":
			return "Live roads: preparing the ground..."
		"held":
			return "Live roads: waits for the build"
		"preview":
			return "Live roads: road live (preview)"
		"waiting":
			return "Live roads: waiting..."
		"settle":
			return "Live roads: applies at the next settle (%s)" % _short(LiveRoadsText.settle(settle_why))
		"refused":
			var r: Array = last.get("refused", [])
			return "Live roads: refused (%s)%s%s" % [_short(LiveRoadsText.refusal(str((r[0] as Array)[1]) if not r.is_empty() else "")), "" if r.size() <= 1 else " (+%d)" % (r.size() - 1),
				LiveRoadsText.tail(_reasons())]
		"unloaded":
			var n := (last.get("refused", []) as Array).size()
			return "Live roads: %d road%s not loaded in the game" % [n, "" if n == 1 else "s"]
		"applied":
			var parts := PackedStringArray()
			if int(last.get("roads", 0)) > 0 or int(last.get("made", 0)) > 0:
				parts.append("road live")
			if int(last.get("junctions", 0)) > 0:  # R3 (RL-9)
				parts.append("junction live" if int(last["junctions"]) == 1 else "%d junctions live" % int(last["junctions"]))
			if int(last.get("patches", 0)) > 0:
				parts.append("ground on %d patch%s" % [int(last["patches"]), "" if int(last["patches"]) == 1 else "es"])
			if int(last.get("material", 0)) > 0:
				parts.append("material on %d" % int(last["material"]))
			if veg.part() != "":  # R3 (RL-10)
				parts.append(veg.part())
			var jgate := bool(last.get("junction_off", false))  # (this edit's junction models were refused by the ini gate)
			var not_taken := _reasons(true).size()  # (the game took the rest of the edit but refused these parts: not `not_loaded`, which it keeps and shows when it loads)
			if parts.is_empty() and graph_why == "" and material_why == "" and ground_why == "" and ground_wait == 0 and material_wait == 0 and junction_n == 0 and not jgate and veg.tail() == "" and not_taken == 0 \
					and str(last.get("not_made", "")) == "" and int(last.get("made_later", 0)) == 0:
				return "Live roads: no change"
			var tail := ""
			if not_taken > 0:
				tail += " · %d part%s of the edit not taken by the game (▶ Play rebuilds %s)" % [not_taken, "" if not_taken == 1 else "s", "it" if not_taken == 1 else "them"]
			if str(last.get("not_made", "")) != "":
				tail += " · the new road's surface at the next settle"
			if int(last.get("made_later", 0)) > 0:
				tail += " · new road waits for the area to load"
			if ground_why != "":
				tail += " · ground at the next settle"
			if ground_wait > 0:
				tail += " · ground waits for the area to load"
			if material_wait > 0:
				tail += " · road material waits for the area to load"
			if material_why != "":
				tail += " · road material at the next settle"
			tail += veg.tail()
			if jgate:
				tail += " · junctions follow at the next settle"
			elif junction_n > 0:
				tail += " · %d junction%s at the next settle" % [junction_n, "" if junction_n == 1 else "s"]
			if graph_why != "":
				tail += " · traffic graph at the next settle"
			if str(last.get("later", "")) != "":
				tail += " · the junction at the next settle"
			var base := (", ".join(parts) + ", %s ms" % _ms(float(last.get("ms", 0.0)))) if not parts.is_empty() else "no change"
			return "Live roads: %s%s" % [base, tail]
	return "Live roads: ready"


func chip_tooltip() -> String:
	var lines := PackedStringArray()
	match state():
		"off":
			lines.append("Road edits do not reach the running game until the next Play.")
		"no_game":
			lines.append("Start the game (or ▶ Play) and the link connects; dragging a road point then moves the road in the game as you drag.")
		"unavailable":
			lines.append(LiveRoadsText.unavailable_line(unavailable_reason()))
		"settle":
			lines.append("Applies at the next settle: %s." % LiveRoadsText.settle(settle_why))
		"refused":
			for r: Array in last.get("refused", []):
				var who := str(_names.get(str(r[0]), ""))
				lines.append("%s: %s" % [who if who != "" else "a road piece", LiveRoadsText.refusal(str(r[1]))])
			lines.append(LiveRoadsText.step(_reasons(), lt != null and lt.settle_pending))  # what is in the game now, and what to do (finding 2 of the final round)
		"unloaded":
			lines.append("The game has not loaded %s (roads load within about 2 km of the camera). The edit is kept and shows when it loads." % (
				"this road" if (last.get("refused", []) as Array).size() == 1 else "these roads"))
		"applied":
			lines.append("Road: %d piece%s re-curved, ground: %d patch(es); worker %s ms, edit to screen %s ms." % [int(last.get("roads", 0)),
				"" if int(last.get("roads", 0)) == 1 else "s", int(last.get("patches", 0)), _ms(float(last.get("calc_ms", 0.0))), _ms(float(last.get("ms", 0.0)))])
			if int(last.get("made", 0)) > 0:
				lines.append("New road: %d piece%s made in the game. Its junction models and its traffic come with the next settle." % [int(last["made"]), "" if int(last["made"]) == 1 else "s"])
			if int(last.get("made_later", 0)) > 0:
				lines.append("New road: the game has not loaded the area of %d piece%s. It makes them by itself when the area loads." % [int(last["made_later"]), "" if int(last["made_later"]) == 1 else "s"])
			if str(last.get("not_made", "")) != "":
				lines.append("New road: the game did not make its surface (%s). The next settle or ▶ Play builds it." % LiveRoadsText.unavailable(str(last["not_made"])))
			if not _reasons(true).is_empty():  # the rest of the edit is live, these parts were refused
				for r: Array in last.get("refused", []):
					if LiveRoadsText.cure(str(r[1])) != "later":
						var who := str(_names.get(str(r[0]), ""))
						lines.append("%s: %s" % [who if who != "" else "a road piece", LiveRoadsText.refusal(str(r[1]))])
				lines.append(LiveRoadsText.step(_reasons(true), lt != null and lt.settle_pending))
		"preparing":
			lines.append("The live worker opens this road's ground (a few seconds on the 65 km world, once per road); your first edit follows right after.")
		"held":
			lines.append("A build is replacing the game's files. The edit is kept and goes into the game as soon as the build is over.")
		"preview":
			lines.append("The road follows the point while you drag (over the old ground); the ground, material and rules follow when you let go.")
		_:
			if state() == "working" and lt != null and lt.resending():
				lines.append("The game's ground tile was re-streamed or changed since the editor read it. The editor reads it again and sends it again, up to %d times; only a send that runs out is a refusal." % LiveTerrain.MAX_STALE)
			else:
				lines.append("Dragging a road point, adding one or extending an end shows in the running game while you edit (road and ground).")
	if settle_why != "" and state() != "settle":
		lines.append("Not live: %s (applies at the next settle)." % LiveRoadsText.settle(settle_why))
	if ground_why != "":
		lines.append("Ground at the next settle: %s. The road itself is live; the game keeps the old ground under it until then." % LiveRoadsText.ground(ground_why, true))
	if ground_wait > 0:
		lines.append("Ground: the game has not built %d patch%s under the road yet. It keeps the edit and applies it by itself when the area loads (the road itself is live)." % [ground_wait, "" if ground_wait == 1 else "es"])
	if material_wait > 0:
		lines.append("Road material: %d patch%s not built in the game yet; it keeps the edit and applies it by itself when the area loads." % [material_wait, "" if material_wait == 1 else "es"])
	if material_why != "":
		lines.append("Road material at the next settle: %s (the asphalt and bare-bed look of the new line follow with the settle or ▶ Play)." % LiveRoadsText.settle(material_why))
	if graph_why != "":
		lines.append("Traffic graph at the next settle: %s (traffic and the AI keep the old road graph until then)." % LiveRoadsText.settle(graph_why))
	elif graph_lag:
		lines.append("Road lengths for traffic and the AI are brought up to date by the next settle (nothing you can see in the game is waiting).")
	lines.append_array(veg.tooltip_lines())  # R3 (RL-10)
	if junction_gate and bool(last.get("junction_off", false)):  # R3 (review2 #4)
		lines.append("Junction models follow at the next settle: the game has live junctions switched off itself (its jc3mod.ini); the roads themselves are live.")
	if junction_n > 0:  # R3 (RL-9)
		lines.append("%d junction model%s cannot follow live (%s); %s the next settle." % [junction_n, "" if junction_n == 1 else "s", junction_why, "it comes with" if junction_n == 1 else "they come with"])
	var raw := PackedStringArray()
	for t: String in [settle_why, material_why, graph_why, veg.why]:
		if t != "" and LiveRoadsText.settle(t) != t and not raw.has(t):
			raw.append(t)
	if ground_why != "" and LiveRoadsText.ground(ground_why) != ground_why and not raw.has(ground_why):
		raw.append(ground_why)
	var ur := unavailable_reason()
	if ur != "" and ur != GameLink.OLD_MOD and LiveRoadsText.unavailable(ur) != ur:  # (the old-mod message is its own sentence: nothing more to report)
		raw.append(ur)
	for r: Array in (last.get("refused", []) as Array):
		if str(r[1]) != "" and LiveRoadsText.refusal(str(r[1])) != str(r[1]) and not raw.has(str(r[1])):
			raw.append(str(r[1]))
	if not raw.is_empty():
		lines.append("Details: " + " | ".join(raw))
	var st: Dictionary = last.get("stages", {})
	if not st.is_empty():
		lines.append("Where the time went: road + ground %s ms, material %s ms,%s graph %s ms, the whole round %s ms." % [_ms(float(last.get("ms", 0.0))),
			str(st.get("material", "-")), " trees %s ms," % str(st["veg"]) if st.has("veg") else "", str(st.get("graph", "-")), str(st.get("chain", "-"))])
	if lt != null and lt.settle_pending:
		lines.append(lt.settle_hint())
	return "\n".join(lines)


## The reason strings of the last edit's refusals (`hard_only`: without the ones the game keeps and applies by itself, `not_loaded` / `not_ready`).
func _reasons(hard_only := false) -> Array:
	var out: Array = []
	for r: Array in (last.get("refused", []) as Array):
		if not hard_only or LiveRoadsText.cure(str(r[1])) != "later":
			out.append(str(r[1]))
	return out


static func _ms(v: float) -> String:
	return "%d" % roundi(v) if v >= 10.0 else "%.1f" % v


static func _short(s: Variant) -> String:
	var t := str(s)
	return t if t.length() <= 48 else t.left(45) + "..."
