class_name LiveSculpt3d
extends Node
## S3D-E: the editor's side of 3D sculpting in the running game (contract: docs/sculpt3d.md "Editor link"; side-session note s3d-e-contract.md).
## The GAME holds the volume and makes the strokes (the DLL's sculpt tool, S3D-G); the EDITOR owns what persists and the undo history:
##   game -> editor  `{"ev":"s3d","what":"stroke","rec":{n, bbox, tool, ...},"path":[[x,z]...],"radius":r}` at mouse-up: ONE undo step
##                   (Sculpt3dEdit) in the island layer's scope, the record joins the layer's log (Sculpt3dStore, strokes.jsonl);
##                   `{"ev":"s3d","what":"state","on","tool","radius","strength","falloff"}` whenever the game's tool state changes
##                   (mirrored into this node without an echo); the game's Ctrl+Z / Ctrl+Y arrive as the existing `key undo|redo` events
##                   (GameKeys), the game never undoes by itself.
##   editor -> game  `s3d mode on|off`, `s3d set tool=.. radius=.. strength=.. falloff=..` (streamed, latest wins), `s3d load PATH` (REPLACE
##                   the volume by the replay of the jsonl: connect, a refused undo), `s3d apply PATH` (APPEND records: a redo, a clear),
##                   `s3d undo N` (the newest stroke, number N), `s3d roads PATH` (the strokes the build makes for the roads). The jsonl files go to the user-data folder and are deleted on the reply.
##   both ways       `paint` events and `s3d paint ...` lines: the game's Paint tool (GamePaint, `paint` below)
## This node is the only sender of `s3d ...` lines and the only receiver of `s3d` events. It creates no UI: GameSculpt3d (ui/play) shows it.

signal changed  ## the state (mode, tool, sizes, availability, counts) changed
signal message(text: String)

const TOOLS := [  # [id, label, one line]: the ids are the DLL's own tool names (sculpt3d_tool_math.h ToolName); Ctrl in the game / the Inverse switch flips a tool
	["add", "Extrude", "Draws rock out of the ground as one smooth shape. Hold still: it grows out. Move: it follows the cursor along the ground, past an edge through the air. Pull down on the screen, or turn the wheel down while drawing: it comes towards you (radius 4 m or more)"],
	["dig", "Dig", "Cuts one smooth trench or pit into the ground. Hold still: it goes deeper. Move: it digs on at that depth. Wheel while digging: deeper / shallower"],
	["tunnel", "Tunnel", "Hold and steer with the camera to bore a tunnel through the ground"],
	["smooth", "Smooth", "Evens out the surface under the brush, the more the larger the brush: bumps up to about its radius go"],
	["flatten", "Flatten", "Pulls the surface onto the plane it has where you press: floors, ledges, slopes. Inverse (Ctrl in the game): one flat, upright wall through that point, for a cliff; the ground above and below it stays"],
	["inflate", "Inflate", "Swells the surface along its normal"],
	["pinch", "Pinch", "Draws the surface together: sharp creases, ridges"],
	["grab", "Grab", "Moves the surface under the press with the cursor, back to where it was if you go back. Wheel while pulling: towards you / away (radius 7 m or more)"],
	["noise", "Roughen", "Adds rock-like noise to the surface"],
	["optimize", "Optimize", "Simplifies the mesh of the region within a tolerance"],
	["paint", "Paint", "Paints forest, sand, rock ... onto the ground from the game's camera, into the same paint layers as the map's Paint mode. Pick the layer in the list beside the tools. Inverse (Ctrl in the game): erases"],
]
const PAINT := "paint"  ## the one tool that moves no rock: GamePaint; it has a brush of its own (`other`)
const FALLOFFS := [["smooth", "Smooth"], ["linear", "Linear"], ["sharp", "Sharp"], ["constant", "Constant"]]  ## the kernel's falloff curves
const RADIUS_MIN := 0.5
const RADIUS_MAX := 64.0  ## the game wheel's range; typing goes on (the game warns past it)
const RADIUS_HARD_MIN := 0.06  ## the game refuses 0.05 and below
const STRENGTH_MAX := 1.0
const STRENGTH_HARD_MIN := 0.01  ## the game refuses 0
const NOT_IN_MOD := "The game's mod has no 3D sculpt (update the mod: ▶ Play installs the current one)"
const NEED_GAME := "Needs the game: start it with ▶ Play"

var ctx: EditorContext
var doc: Document
var link: GameLink
var ld  ## the overlay's GameLd (set by GameOverlay): sculpt mode needs Level design on
var on := false  ## the game is in sculpt mode
var tool := "dig"
var radius := 4.0  ## m
var strength := 0.5  ## 0..1
var falloff := "smooth"  ## one of FALLOFFS
var inv := false  ## the inverse of the tool (Ctrl in the game): extrude <-> dig, inflate <-> deflate, pinch -> crease, tunnel <-> fill, paint <-> erase
var other := {"radius": 12.0, "strength": 1.0, "falloff": "smooth"}  ## the brush of the tools not chosen now: Paint and the sculpt tools have one each
var paint := GamePaint.new(self)
var off_by_game := ""  ## the game answered "[sculpt3d] enabled=0 in jc3mod.ini": the words, "" = no
var old_mod := false  ## the game answered "unknown command": its mod predates `s3d`
var last_error := ""  ## the last refusal of the game (words), "" = none
var game_strokes := -1  ## strokes the game says it holds after the last load / apply (-1 = unknown)
var loads := 0  ## `s3d load` sent (tests, chip)
var last_load_baked := false  ## the game's answer to the last load: the log was baked in its files, nothing swapped (`s3d load --baked`)
var baked_refused := 0  ## `--baked` loads an older game DLL refused (then sent again without it)
var mods_dir := ""  ## the installed mods (special-mods), "" = the game folder's (tests set their own)
var cfg_path := ""  ## persisted tool settings (set by GameOverlay outside headless runs)
var out_dir := ""  ## where the jsonl files for the game go (default: <user data>/sculpt3d_link)

var ground_error := ""  ## why the game has no ground to sculpt on ("" = it has one or none was needed yet)
var ground_sent := 0  ## `s3d ground` lines sent (tests, chip)
var mesh_mode := ""  ## the build's terrain mesh mode from the last preview.json ("uniform" / "adaptive" / "" = not known: the older `s3d ground` path)
var _roads := ""  # the roads' strokes the game has (road_strokes)
var _no_roads := false  # its mod has no `s3d roads`
var _ground_cache: Dictionary = {}  # Sculpt3dGround.cache_key -> the `s3d ground` line
var _ground_thread: Thread
var _serial := 0
var _watched: Dictionary = {}  # island layer id -> Sculpt3dStore whose signals are connected
var _loading := false
var _load_again := false


func setup(p_ctx: EditorContext) -> void:
	ctx = p_ctx
	doc = ctx.doc
	link = ctx.link
	if link != null:
		link.event_received.connect(_on_event)
		link.link_state.connect(_on_link_state)
	if ctx.live_terrain != null:
		ctx.live_terrain.synced.connect(_on_synced)
	if cfg_path != "":
		load_settings()
	Sculpt3dStore.load_all(doc, str(ctx.project.get("dir", "")))  # a project opened: the stores of the layers that have a sculpt3d folder
	for lid: String in doc.sculpt3d:
		_watch(doc.sculpt3d[lid])


# --- stores ----------------------------------------------------------------------------------

## The store of an island layer (made and watched on first use).
func store_for(layer: String) -> Sculpt3dStore:
	var st := Sculpt3dStore.of(doc, layer, str(ctx.project.get("dir", "")) if ctx != null else "")
	_watch(st)
	return st


func _watch(st: Sculpt3dStore) -> void:
	if _watched.get(st.layer) == st:
		return
	_watched[st.layer] = st
	st.appended.connect(_on_appended)
	st.popped.connect(_on_popped)
	st.reshaped.connect(resync)
	st.changed.connect(func(_r: Rect2) -> void: changed.emit())


## Strokes (records) over every layer.
func stroke_count() -> int:
	var n := 0
	for st: Sculpt3dStore in doc.sculpt3d.values():
		n += st.count()
	return n


## The unsaved-to-disk state of any store (the Inspector line).
func any_unsaved() -> bool:
	for st: Sculpt3dStore in doc.sculpt3d.values():
		if st.unsaved():
			return true
	return false


# --- availability ----------------------------------------------------------------------------

func connected() -> bool:
	return link != null and link.is_connected_to_game()


## "" = the game can sculpt now, else why not (words for a greyed control's tooltip).
func reason() -> String:
	if not connected():
		return NEED_GAME
	if old_mod:
		return NOT_IN_MOD
	if off_by_game != "":
		return off_by_game
	if ld != null and not ld.on and ld.refused_reason() != "":
		return ld.refused_reason()  # (Level design is the game's, switched off by its own ini)
	return ""


## Problems of the saved sculpt itself (for the Problems list): lines the editor could not read, a journal it cannot write.
func store_problems() -> Array:
	var items: Array = []
	for st: Sculpt3dStore in doc.sculpt3d.values():
		if st.bad_lines > 0:
			items.append({"severity": "warning", "text": "strokes.jsonl has %d unreadable line%s: Save drops %s, and until then a Build refuses the 3D sculpt" % [
				st.bad_lines, "" if st.bad_lines == 1 else "s", "it" if st.bad_lines == 1 else "them"]})
		if st.journal_error != "":
			items.append({"severity": "warning", "text": "3D sculpt: %s; strokes made now are only safe once the project is saved" % st.journal_error})
	return items


## Once when the project opens: a journal replayed (the last session did not end cleanly) and unreadable lines are said out loud.
func announce_open() -> void:
	if ctx == null or ctx.messages == null:
		return
	for st: Sculpt3dStore in doc.sculpt3d.values():
		if st.recovered > 0:
			ctx.messages.post(Messages.WARNING, "Recovered %d unsaved 3D sculpt change%s from the last session (it did not end cleanly). Save the project to keep %s" % [
				st.recovered, "" if st.recovered == 1 else "s", "it" if st.recovered == 1 else "them"])
	changed.emit()


func tool_label(id: String = "") -> String:
	var t := tool if id == "" else id
	for r: Array in TOOLS:
		if r[0] == t:
			return r[1]
	return t.capitalize()


## One line for the chip / popover: what the game does now ("" = nothing to say).
func chip_text() -> String:
	if not connected():
		return ""
	if old_mod:
		return NOT_IN_MOD
	if off_by_game != "":
		return off_by_game
	if ground_error != "":
		return ground_error
	if last_error != "":
		return last_error
	var n := stroke_count()
	return "%s%s · %d stroke%s" % ["Sculpting: " if on else "Sculpt mode off: ", tool_label(), n, "" if n == 1 else "s"]


# --- the game's events -----------------------------------------------------------------------

func _on_event(ev: Dictionary) -> void:
	if ev.get("ev") != "s3d":
		return
	match str(ev.get("what", "")):
		"stroke":
			receive_stroke(ev)
		"state":
			adopt_state(ev)
		"paint":
			paint.handle(ev)


## A finished stroke from the game: stored as ONE undo step. Returns the command's layer ("" = outside every island layer, not stored).
func receive_stroke(ev: Dictionary) -> String:
	var raw = ev.get("rec")
	if not (raw is Dictionary):
		return ""
	var rec := Sculpt3dStore.normalised(raw)
	var own := Sculpt3dStore.raw_member(str(ev.get("_line", "")), "rec")  # the record's own line: what is saved and sent (bit-exact)
	if own != "":
		rec[Sculpt3dStore.RAW] = own
	if not rec.has("n"):
		rec["n"] = Sculpt3dStore.next_n(doc)
		rec.erase(Sculpt3dStore.RAW)  # a record the game did not number is written by us, with its number
	var box := Sculpt3dStore.rect_of(rec)
	var path = ev.get("path")
	var rad := float(ev.get("radius", rec.get("r", radius)))
	if not (path is Array) or (path as Array).is_empty():  # the game sends the dabs in the record: [x, y, z, nx, ny, nz, ...] each; the path is their X / Z
		path = Sculpt3dStore.dab_path(rec)
	var centre := box.get_center()
	if not (path as Array).is_empty():
		var pts := Sculpt3dStore.decimate(path)
		if not pts.is_empty():
			rec["ed"] = {"path": pts, "r": rad}
			if box == Rect2():
				centre = Vector2(float(pts[0][0]), float(pts[0][1]))
	var layer := Placement.layer_at(doc, centre)
	if layer == "":
		if ctx != null and ctx.messages != null:
			ctx.messages.post(Messages.WARNING, "A 3D sculpt stroke fell outside every island layer: it stays in the game only (undo it there with Ctrl+Z)")
		return ""
	var st := store_for(layer)
	var first := st.is_empty()
	var label := "3D sculpt: %s" % tool_label(str(rec.get("tool", tool)))
	doc.execute(Sculpt3dEdit.new(st, rec, label, true))
	if _loading:  # a stroke made while an `s3d load` is on its way: the game may run the load after the stroke and drop it, so the log goes out once more when the load is answered
		_load_again = true
	if ctx != null and ctx.live_terrain != null:
		if first and mesh_mode == "uniform":  # the first stroke over uniform patch files: they turn adaptive at once, the rim ledge against the uniform neighbours lasts only until the build is in (S3D-K / orchestrator §5)
			ctx.live_terrain.settle_at_once()
		else:
			ctx.live_terrain.mark_settle()  # LOD 10-12, plants and the navmesh follow with the settle (Bake now) like any ground edit
	last_error = ""
	_want_bake()
	changed.emit()
	return layer


## The words of the patch writer's refusals (tools/native/crates/kern/src/whole.rs MESH_GUARDS, the quad budget of the sculpt mesher): a stroke whose
## patch the writer refuses made a shape the terrain files cannot hold.
const MESH_REACH := 8.0  ## m round a stroke's box the mesh follows it
const MESH_REFUSALS := ["off their surface", "needs sphere code", "exceeds the vanilla limits", "texel spacing", "buckets exceed", "quads >",
	"quads after coarsening"]
var strokes_refused := 0  ## strokes the writer refused (undone when they were still the newest step)
var _told: Dictionary = {}  # "layer|n|why" of the refusals said so far


## The tool must not leave a shape the terrain files cannot hold (2026-11-22: a pulled spire looked fine live, and the next build refused its patch). Right
## after a stroke LiveBake makes the finished patches it reaches with the build's own writer (exactly what the next build does). A refusal undoes the
## stroke in the editor and the game while it is still the layer's newest step, and says why; a later step on top keeps it and the message says so (the
## build would keep that patch's previous file). Without live finished patches (no build yet, live terrain off) the next build is the check.
func on_patches_refused(patches: Array) -> void:
	for p: Dictionary in patches:
		var why := str(p["why"])
		var refused := false
		for w: String in MESH_REFUSALS:
			refused = refused or why.contains(w)
		if not refused:
			continue
		var b: Array = p["box"]
		var hit := _newest_stroke_in(Rect2(float(b[0]), float(b[1]), float(b[2]) - float(b[0]), float(b[3]) - float(b[1])))
		if hit.is_empty():
			continue
		var key := "%s|%d|%s" % [hit["layer"], Sculpt3dStore.n_of(hit["rec"]), why]
		if _told.has(key):
			continue
		_told[key] = true
		if _refuse_stroke(hit["layer"], hit["rec"], why):
			return  # (the other patches it reached are made again without it)


## {"layer", "rec"} of the newest stroke whose box reaches the world rect ({} = none).
func _newest_stroke_in(box: Rect2) -> Dictionary:
	var out := {}
	for lid: String in doc.sculpt3d:
		for rec: Dictionary in (doc.sculpt3d[lid] as Sculpt3dStore).records:
			if Sculpt3dStore.rect_of(rec).grow(MESH_REACH).intersects(box) and (out.is_empty() or Sculpt3dStore.n_of(rec) > Sculpt3dStore.n_of(out["rec"])):
				out = {"layer": lid, "rec": rec}
	return out


## The writer refuses the shape of stroke `rec`: taken back when it is the newest step (true), and said in the editor and on the game's screen.
func _refuse_stroke(layer: String, rec: Dictionary, why: String) -> bool:
	strokes_refused += 1
	var scope := doc.scope_of(layer)
	var top := doc.history(scope).top()
	var newest: bool = top != null and top.redo_cmd is Sculpt3dEdit and is_same((top.redo_cmd as Sculpt3dEdit).rec, rec)
	var undone := newest and doc.undo(scope)
	var text := ("3D sculpt: stroke undone. The terrain mesh cannot hold that shape (%s). Smooth the area first or use a larger brush." % why) if undone \
		else ("3D sculpt: the terrain mesh cannot hold the shape of an earlier stroke (%s). Undo it or smooth the area: a build keeps the ground there as it was." % why)
	last_error = text
	if ctx != null and ctx.messages != null:
		ctx.messages.post(Messages.WARNING, text)
	if connected() and not old_mod:  # the player is in the game: its HUD says it too (an older DLL answers "unknown": nothing lost)
		link.request("s3d note %s" % ("Stroke undone: too thin or spiky for the terrain mesh. Smooth first or use a larger brush" if undone
			else "The terrain mesh cannot hold an earlier stroke here: undo it or smooth the area"), Callable())
	message.emit(text)
	changed.emit()
	return undone


## LiveBake: the layer's strokes as they are now, as a file (the build's log of them); "" = the layer has no 3D sculpt.
func log_of(layer: String) -> String:
	return _write_file((doc.sculpt3d[layer] as Sculpt3dStore).records) if doc.sculpt3d.has(layer) else ""


## The game's sculpt changed (a stroke, an undo, a redo, a load): its finished patches are wanted.
func _want_bake() -> void:
	if ctx != null and ctx.live_terrain != null and ctx.live_terrain.get("bake") != null:
		ctx.live_terrain.bake.want()


## The game's own tool state (a key, the wheel): taken over without sending it back.
func adopt_state(s: Dictionary) -> void:
	if s.has("on"):
		on = bool(s["on"])
	if s.has("tool"):
		_take_tool(str(s["tool"]))
	if s.has("radius"):
		radius = float(s["radius"])
	if s.has("strength"):
		strength = float(s["strength"])
	if s.has("falloff"):
		falloff = str(s["falloff"])
	if s.has("inv"):
		inv = bool(s["inv"])
	changed.emit()
	paint.refresh()


# --- editor -> game --------------------------------------------------------------------------

## Enter or leave sculpt mode in the game.
func set_on(v: bool) -> void:
	if reason() != "":
		return
	if v and ld != null and not ld.on:
		ld.set_on(true)  # the game's sculpt mode runs on top of Level design (its fly camera and input block): `s3d mode on` is refused without it
	var was := on
	on = v
	changed.emit()
	link.request("s3d mode %s" % ("on" if v else "off"), func(r: Dictionary) -> void:
		if not bool(r.get("ok", false)):
			on = was
			_refused(str(r.get("error", "")))
		else:
			last_error = ""
			adopt_state(r)  # (the reply is the game's state)
			changed.emit())


func set_tool(id: String) -> void:
	_take_tool(id)
	_push_settings()


## Paint and the sculpt tools each keep their brush: a change between them swaps the two (the game does the same).
func _take_tool(id: String) -> void:
	if (id == PAINT) != (tool == PAINT):
		var mine := {"radius": radius, "strength": strength, "falloff": falloff}
		radius = other["radius"]
		strength = other["strength"]
		falloff = other["falloff"]
		other = mine
	tool = id


func set_radius(v: float) -> void:
	radius = maxf(v, RADIUS_HARD_MIN)
	_push_settings()


func set_strength(v: float) -> void:
	strength = maxf(v, STRENGTH_HARD_MIN)
	_push_settings()


func set_falloff(name: String) -> void:
	falloff = name
	_push_settings()


func set_inverse(v: bool) -> void:
	inv = v
	_push_settings()


## The tool row goes to the game as one line with every value (idempotent, so a lost line costs nothing); streamed: the latest wins.
func settings_line() -> String:
	return "s3d set tool=%s radius=%s strength=%s falloff=%s inv=%d" % [tool, _num(radius), _num(strength), falloff, 1 if inv else 0]


func _push_settings() -> void:
	changed.emit()
	save_settings()
	if connected() and not old_mod:
		link.stream("s3d_set", settings_line(), func(r: Dictionary) -> void:
			if not bool(r.get("ok", true)):
				_refused(str(r.get("error", ""))))
		paint.refresh()


static func _num(f: float) -> String:
	return JsonOut.num(f)


func _refused(error: String) -> void:
	if GameLink.is_unknown_command(error):
		old_mod = true
		last_error = ""
	elif "enabled=0" in error:  # the game's own kill switch ([sculpt3d] enabled=0 in jc3mod.ini): the editor never writes the game's ini
		off_by_game = "3D sculpt is switched off in the game's jc3mod.ini ([sculpt3d] enabled=0)"
		last_error = ""
	else:
		last_error = error if error != "" else "the game refused the 3D sculpt command"
		message.emit(last_error)
		if ctx != null and ctx.messages != null:
			ctx.messages.post(Messages.WARNING, "3D sculpt: %s" % last_error, {"source": "game"})
	changed.emit()


# --- keeping the game's volume equal to the log ----------------------------------------------

func _on_appended(rec: Dictionary, silent: bool) -> void:
	changed.emit()
	if not silent:
		_told.clear()  # a redo brings a stroke back: a refused one is taken back once more
	if silent or not connected() or old_mod:
		return
	var path := _write_file([rec])
	link.request("s3d apply %s" % path, func(r: Dictionary) -> void:
		_drop(path)
		_after_reply(r), 15000)


func _on_popped(rec: Dictionary) -> void:
	changed.emit()
	if not connected() or old_mod:
		return
	link.request("s3d undo %d" % Sculpt3dStore.n_of(rec), func(r: Dictionary) -> void:
		if not bool(r.get("ok", false)) and not GameLink.is_unknown_command(str(r.get("error", ""))) and not link_failed(str(r.get("error", ""))):
			resync()  # the game does not have it as its newest stroke: make its volume the log again
		else:
			_after_reply(r, false))


func _after_reply(r: Dictionary, may_resync: bool = true) -> void:
	if bool(r.get("ok", false)):
		game_strokes = int(r.get("strokes", game_strokes))
		last_error = ""
		_want_bake()
		changed.emit()
		return
	var err := str(r.get("error", ""))
	if GameLink.is_unknown_command(err):
		old_mod = true
		changed.emit()
	elif link_failed(err):
		return  # the game went away or did not answer: the next connect sends the whole log (nothing to say, nothing to retry now)
	else:
		_refused(err)
		if may_resync:  # (a refused `load` is not answered with another `load`)
			resync()


## The link itself failed (no answer, closed, offline), not the game's sculpt code.
static func link_failed(error_text: String) -> bool:
	for w: String in ["timeout", "closed by the game", "offline"]:
		if error_text.begins_with(w):
			return true
	return false


## `s3d load`: the game's volume becomes the replay of every layer's log (a connect, a refused undo, a project switch).
func resync() -> void:
	if not connected() or old_mod:
		return
	if _loading:
		_load_again = true
		return
	_loading = true
	var recs := Sculpt3dStore.all_records(doc)
	var path := _write_file(recs)
	var baked := baked_in_install(Sculpt3dStore.text_of(recs))
	loads += 1
	link.request(("s3d load --baked %s" if baked else "s3d load %s") % path, func(r: Dictionary) -> void:
		if baked and not bool(r.get("ok", false)) and not link_failed(str(r.get("error", ""))):
			baked_refused += 1  # a game DLL without `--baked` reads it as part of the path: the plain load, which swaps
			link.request("s3d load %s" % path, func(r2: Dictionary) -> void:
				_load_done(path, r2), 60000)
			return
		_load_done(path, r), 60000)


func _load_done(path: String, r: Dictionary) -> void:
	_drop(path)
	_loading = false
	last_load_baked = bool(r.get("baked", false))
	_after_reply(r, false)
	if _load_again:
		_load_again = false
		resync()


## Are the terrain files the game has the bake of exactly this log? Then `s3d load --baked`: the game replays the log into its kernel (for the next
## stroke, undo, the brush's hit) but swaps no patch: it shows the files, as any terrain (before: every connect re-meshed and swapped every sculpted
## patch over its own bake, before the patches had streamed in). True when the build's copy of the log (work/terrain/sculpt3d.jsonl, rewritten only
## when the log changes: steps/sculpt3d.py stage) holds this text and the installed mod of that build (special-mods/*/mod.json "build", written by an
## install of another build) is not older than that copy. One sculpted layer only (the build copies one layer's log); anything else = the full load.
## The copy also has the strokes the build makes for the roads (their tunnels and beds, each with the "road" it is for): those are no strokes of the log.
func baked_in_install(text: String) -> bool:
	if ctx == null or text == "":
		return false
	var layers := 0
	for st: Sculpt3dStore in doc.sculpt3d.values():
		if not st.records.is_empty():
			layers += 1
	if layers != 1:
		return false
	var bdir := str(ctx.project.get("build", "")).replace("\\", "/")
	var copy := bdir.path_join("work/terrain/sculpt3d.jsonl")
	if bdir == "" or not FileAccess.file_exists(copy) or split_log(FileAccess.get_file_as_string(copy))[0] != text:
		return false
	var copy_t := FileAccess.get_modified_time(copy)
	var mods := mods_dir if mods_dir != "" else Paths.game_dir().path_join("special-mods")
	if not DirAccess.dir_exists_absolute(mods):
		return false
	for name: String in DirAccess.get_directories_at(mods):
		var mj := mods.path_join(name).path_join("mod.json")
		if not FileAccess.file_exists(mj):
			continue
		var m = JSON.parse_string(FileAccess.get_file_as_string(mj))
		if not (m is Dictionary):
			continue
		var b := str((m as Dictionary).get("build", "")).replace("\\", "/")
		if b != "" and (bdir == b or bdir.ends_with("/" + b)):
			return FileAccess.get_modified_time(mj) >= copy_t
	return false


## The lines of a build's copy of the log: [the project's own strokes, those the build made for the roads].
static func split_log(text: String) -> PackedStringArray:
	var own := PackedStringArray()
	var roads := PackedStringArray()
	for line in text.split("\n", false):
		var rec = JSON.parse_string(line) if '"road"' in line else null
		if rec is Dictionary and rec.has("road"):
			roads.append(line + "\n")
		else:
			own.append(line + "\n")
	return PackedStringArray(["".join(own), "".join(roads)])


# --- the roads' ground -----------------------------------------------------------------------

## The strokes the build makes for the roads (the tunnels it bores, the beds that plane a strip into sculpted rock) are none of the project's, and without them the game's own meshes
## would fill a tunnel and leave a road lying in the air or under the rock. The files of a new build are made with that build's strokes; LiveBake says when the live roads need others.
func _send_build_roads() -> void:
	var copy := str(ctx.project.get("build", "")).path_join("work/terrain/sculpt3d.jsonl") if ctx != null else ""
	_roads = split_log(FileAccess.get_file_as_string(copy))[1] if FileAccess.file_exists(copy) else ""
	var path := _write_text(_roads)
	link.request("s3d roads --load %s" % path, func(r: Dictionary) -> void:
		_drop(path)
		_no_roads = not bool(r.get("ok", false)) and GameLink.is_unknown_command(str(r.get("error", ""))), 60000)


## LiveBake: the strokes the roads need as they are live now (a jsonl). `done`(true) = the game got them and meshed the patches they change.
func show_roads(path: String, done: Callable) -> void:
	var text := split_log(FileAccess.get_file_as_string(path))[1]
	if text == _roads or _no_roads or not connected() or old_mod or off_by_game != "":
		done.call(false)
		return
	_roads = text
	link.request("s3d roads %s" % path, func(r: Dictionary) -> void:
		if not bool(r.get("ok", false)):
			_roads = "?"  # (sent again with the next cycle)
			SessionLog.trace("terrain", "the roads' strokes: the game did not take them (%s)" % str(r.get("error", "?")).left(200))
		done.call(bool(r.get("ok", false)) and not bool(r.get("queued", false))), 60000)


func _on_link_state(st: String) -> void:
	if st == GameLink.CONNECTED:
		old_mod = false
		off_by_game = ""
		last_error = ""
		game_strokes = -1
		_new_session()
	else:
		on = false
		_loading = false
		_load_again = false
		paint.offline()
		changed.emit()


## A (re)connected game: first its state. A game that sculpted while no editor was connected holds strokes the project does not have (its own history,
## `history.editor` false): they are imported as ONE undo step before the game's volume is made the log again (`s3d load` would wipe them). Then the game gets the
## log (even an empty one: it may hold another project's volume) and the editor's tool row (the editor's settings are remembered, the game's are not).
func _new_session() -> void:
	link.request("s3d state", func(r: Dictionary) -> void:
		if bool(r.get("ok", false)):
			adopt_state({"on": bool(r.get("on", false))})
			var h = r.get("history")
			if h is Dictionary and not bool(h.get("editor", false)) and int(h.get("strokes", 0)) > 0:
				_import_local()
				return
		elif GameLink.is_unknown_command(str(r.get("error", ""))):
			old_mod = true
			changed.emit()
			return
		elif not link_failed(str(r.get("error", ""))):
			_refused(str(r.get("error", "")))
			return
		_begin_sync())


func _begin_sync() -> void:
	link.stream("s3d_set", settings_line())  # before the ground (seconds): sculpt mode switched on meanwhile answers with the game's tool, which the editor takes over
	paint.send("s3d paint other %s %s %s" % [_num(other["radius"]), _num(other["strength"]), other["falloff"]])
	paint.refresh()
	_send_ground(resync)


## The kernel sculpts on the project's ground: `s3d ground ...` goes BEFORE `s3d load` (the game refuses every stroke with "NO GROUND YET" without it). The raw grid and the line
## come from the build's own tool (Sculpt3dGround runs `terrain_sculpt3d.py ground` on a thread), once per build; no build yet = no ground, and the state line says so. `next` runs after.
func _send_ground(next: Callable) -> void:
	ground_error = ""
	_send_build_roads()
	var lid := _ground_layer()
	var bdir := str(ctx.project.get("build", "")) if ctx != null else ""
	var psrc := Sculpt3dGround.source_of(bdir) if lid != "" else ""
	if psrc != "":  # S3D-G: `s3d preview FILE` sets the kernel's ground and the build's mesher values; the older `s3d ground` stays as the fallback
		var pk := "preview|%s|%d" % [psrc, FileAccess.get_modified_time(psrc)]
		if _ground_cache.has(pk):
			_ground_go(str(_ground_cache[pk]), next)
			return
		if _ground_thread != null and _ground_thread.is_started():
			_ground_thread.wait_to_finish()
		var pout := _dir().path_join("preview_%s" % lid)
		_ground_thread = Thread.new()
		_ground_thread.start(func() -> void: _preview_done.call_deferred(Sculpt3dGround.make_preview(bdir, pout), pk, next))
		return
	_send_ground_legacy(next)


func _preview_done(res: Dictionary, pk: String, next: Callable) -> void:
	if _ground_thread != null and _ground_thread.is_started():
		_ground_thread.wait_to_finish()
	if not bool(res.get("ok", false)):  # (an older tool): the ground alone
		_send_ground_legacy(next)
		return
	_ground_cache[pk] = res["line"]
	mesh_mode = str(res.get("mode", ""))
	_ground_go(str(res["line"]), next)


## `s3d ground ...` from the build's heightmap (the game without `s3d preview`, or a tool without `preview`): the kernel's own mesher values.
func _send_ground_legacy(next: Callable) -> void:
	var lid := _ground_layer()
	var src := Sculpt3dGround.source_of(str(ctx.project.get("build", ""))) if ctx != null and lid != "" else ""
	if src == "":
		if ctx != null and lid != "":
			ground_error = "Build the project once (Build > Build only): the 3D sculpt needs the built ground to start from"
			changed.emit()
		next.call()
		return
	var e: Entity = doc.get_entity(lid)
	var at := Sculpt3dGround.cell_of(Document.xz(e.props.get("origin", [0, 0])), WorldBounds.of_doc(doc).rect.position)
	if not bool(at["ok"]):
		ground_error = "The island layer's origin is not on the 4096 m cell grid: the 3D sculpt's ground tool takes whole cells"
		changed.emit()
		next.call()
		return
	var cell: Vector2i = at["cell"]
	var ck := Sculpt3dGround.cache_key(src, cell)
	if _ground_cache.has(ck):
		_ground_go(str(_ground_cache[ck]), next)
		return
	var out := _dir().path_join("ground_%s.raw" % lid)
	if _ground_thread != null and _ground_thread.is_started():
		_ground_thread.wait_to_finish()
	_ground_thread = Thread.new()
	_ground_thread.start(func() -> void: _ground_done.call_deferred(Sculpt3dGround.make(src, cell, out), ck, next))


func _ground_done(res: Dictionary, ck: String, next: Callable) -> void:
	if _ground_thread != null and _ground_thread.is_started():
		_ground_thread.wait_to_finish()
	if not bool(res.get("ok", false)):
		ground_error = "The 3D sculpt's ground could not be made: %s" % str(res.get("error", "?"))
		changed.emit()
		next.call()
		return
	_ground_cache[ck] = res["line"]
	_ground_go(str(res["line"]), next)


func _ground_go(line: String, next: Callable) -> void:
	if connected() and not old_mod:
		ground_sent += 1
		link.request(line, func(r: Dictionary) -> void:
			if line.begins_with("s3d preview") and not bool(r.get("ok", false)) and "unknown" in str(r.get("error", "")):  # a game whose mod has no `s3d preview` yet
				_send_ground_legacy(func() -> void: resync())
				return
			if bool(r.get("ok", false)) and ctx != null and ctx.live_terrain != null:  # s3d-live-terrain: live height edits reach this ground (and the sculpted patches on it)
				ctx.live_terrain.set_sculpt_ground(Sculpt3dGround.ground_spec(line))
			_after_reply(r, false), 30000)
	next.call()


## s3d-live-terrain: a settle (or Play / Install) put a new build in the game: the kernel gets that build's ground (a new preview) and the log again, so the
## sculpted patches stand on the ground the build baked them on (live terrain sends nothing to the kernel until then: LiveTerrain.after_sync).
func _on_synced() -> void:
	if connected() and not old_mod and off_by_game == "":
		_send_ground(func() -> void: resync())


## The island layer the volume stands on: the first one with a 3D sculpt, else the first island layer.
func _ground_layer() -> String:
	var first := ""
	for lid: String in doc.ids_of_kind("layer"):
		if Placement.is_island(doc, lid):
			if doc.sculpt3d.has(lid) and not (doc.sculpt3d[lid] as Sculpt3dStore).is_empty():
				return lid
			if first == "":
				first = lid
	return first


func _exit_tree() -> void:
	if _ground_thread != null and _ground_thread.is_started():
		_ground_thread.wait_to_finish()


## `s3d export FILE` of the game's own log; the strokes numbered above the project's newest are the ones made without an editor (a lower number is a stroke the
## project already has: the game kept its volume when the editor went away).
func _import_local() -> void:
	var path := _dir().path_join("s3d_export_%d.jsonl" % (_serial + 1))
	_serial += 1
	link.request("s3d export %s" % path, func(r: Dictionary) -> void:
		var text := FileAccess.get_file_as_string(path) if bool(r.get("ok", false)) else ""
		_drop(path)
		var added := import_records(text)
		if added > 0 and ctx != null and ctx.messages != null:
			ctx.messages.post(Messages.INFO, "Imported %d 3D sculpt stroke%s the game made while no editor was connected (one undo step)" % [added, "" if added == 1 else "s"])
		_begin_sync(), 30000)


## Adds the records of a jsonl text whose number is above every number the project has, as one undo step, each into the island layer under it. Returns how many.
func import_records(text: String) -> int:
	var top := 0
	for st: Sculpt3dStore in doc.sculpt3d.values():
		for rec: Dictionary in st.records:
			top = maxi(top, Sculpt3dStore.n_of(rec))
	var cmds: Array = []
	for line: String in text.split("\n", false):
		var parsed = Sculpt3dStore.parse_line(line)
		if parsed == null:
			continue
		var rec := Sculpt3dStore.normalised(parsed)
		if Sculpt3dStore.n_of(rec) <= top:
			continue
		var path := Sculpt3dStore.dab_path(rec)
		var box := Sculpt3dStore.rect_of(rec)
		if not path.is_empty():
			rec["ed"] = {"path": path, "r": float(rec.get("r", radius))}
		var layer := Placement.layer_at(doc, box.get_center())
		if layer != "":
			cmds.append(Sculpt3dEdit.new(store_for(layer), rec, "3D sculpt: %s" % tool_label(str(rec.get("tool", ""))), true))
	if not cmds.is_empty():
		doc.execute_batch(cmds, "Import %d 3D sculpt strokes from the game" % cmds.size())
	return cmds.size()


func _dir() -> String:
	var d := out_dir if out_dir != "" else OS.get_user_data_dir().path_join("sculpt3d_link")
	DirAccess.make_dir_recursive_absolute(d)
	return d


func _write_file(recs: Array) -> String:
	return _write_text(Sculpt3dStore.text_of(recs))


func _write_text(text: String) -> String:
	_serial += 1
	var p := _dir().path_join("s3d_%d.jsonl" % _serial)
	var f := FileAccess.open(p, FileAccess.WRITE)
	if f != null:
		f.store_string(text)
		f.close()
	return p


func _drop(path: String) -> void:
	if FileAccess.file_exists(path):
		DirAccess.remove_absolute(path)


# --- clear / bake ----------------------------------------------------------------------------

## "Clear 3D sculpt in this region": the strokes of every layer that touch `rect` are taken out of its log (one undo step; the game's volume is rebuilt from the
## logs). A stroke that reaches outside the rectangle goes whole: the log is the truth and a replay needs no special record. Returns how many strokes went (0 = none).
func clear_region(rect: Rect2) -> int:
	var cmds: Array = []
	var n := 0
	for lid: String in doc.ids_of_kind("layer"):
		if not doc.sculpt3d.has(lid):
			continue
		var st: Sculpt3dStore = doc.sculpt3d[lid]
		var idx: Array = []
		for i in st.records.size():
			if Sculpt3dStore.hits(st.records[i], rect):
				idx.append(i)
		if not idx.is_empty():
			n += idx.size()
			cmds.append(Sculpt3dClear.new(st, idx))
	if cmds.is_empty():
		if ctx != null and ctx.messages != null:
			ctx.messages.post(Messages.INFO, "No 3D sculpt in that region")
		return 0
	var over := _newer_over_cleared(rect)
	doc.execute_batch(cmds, "Clear 3D sculpt")
	if over > 0 and ctx != null and ctx.messages != null:
		ctx.messages.post(Messages.WARNING, "%d later stroke%s lie on what you cleared: %s kept and replay%s on the changed ground (smooth, flatten and the like can come out differently). Ctrl+Z brings the cleared strokes back" % [
			over, "" if over == 1 else "s", "it is" if over == 1 else "they are", "s" if over == 1 else ""])
	if ctx != null and ctx.live_terrain != null:
		ctx.live_terrain.mark_settle()
	changed.emit()
	return n


## How many strokes that stay were made AFTER a stroke clear_region(rect) takes out and overlap it: they read the ground the cleared one made, so they replay on different ground.
func _newer_over_cleared(rect: Rect2) -> int:
	var count := 0
	for st: Sculpt3dStore in doc.sculpt3d.values():
		var gone: Array = []
		var keep: Array = []
		for r: Dictionary in st.records:
			(gone if Sculpt3dStore.hits(r, rect) else keep).append(r)
		if gone.is_empty():
			continue
		var first := Sculpt3dStore.n_of(gone[0])
		for g: Dictionary in gone:
			first = mini(first, Sculpt3dStore.n_of(g))
		for k: Dictionary in keep:
			if Sculpt3dStore.n_of(k) <= first:
				continue
			var kr := Sculpt3dStore.rect_of(k)
			for g: Dictionary in gone:
				if kr.intersects(Sculpt3dStore.rect_of(g)) and Sculpt3dStore.n_of(g) < Sculpt3dStore.n_of(k):
					count += 1
					break
	return count


## "" = Bake now can run, else why not.
func bake_reason() -> String:
	if stroke_count() == 0:
		return "Nothing sculpted yet"
	if doc.frozen:
		return "This project is frozen"
	return ""


## Bake now: the build's sculpt step (patches, collision, plants, navmesh), through the settle when the game runs with Live terrain on (the game
## re-loads the patches), else a plain Build. Returns "settle", "build" or "" (could not start: see bake_reason(), or a build is already running).
func bake_now() -> String:
	if bake_reason() != "":
		return ""
	var lt = ctx.live_terrain if ctx != null else null
	if lt != null and lt.enabled and connected() and ctx.settle_ctl != null:
		lt.mark_settle()
		if bool(ctx.settle_ctl.on_settle()):
			return "settle"
	if ctx != null and ctx.actions != null and ctx.actions.has_handler("build.build_only") and ctx.actions.available("build.build_only").get("ok", false):
		ctx.actions.run("build.build_only")
		return "build"
	return ""


# --- persistence of the tool row -------------------------------------------------------------

func save_settings() -> void:
	if cfg_path == "":
		return
	var c := ConfigFile.new()
	c.set_value("sculpt3d", "tool", tool)
	c.set_value("sculpt3d", "radius", radius)
	c.set_value("sculpt3d", "strength", strength)
	c.set_value("sculpt3d", "falloff", falloff)
	c.set_value("sculpt3d", "inv", inv)
	c.set_value("sculpt3d", "other", other)
	c.save(cfg_path)


func load_settings() -> void:
	var c := ConfigFile.new()
	if c.load(cfg_path) != OK:
		return
	tool = str(c.get_value("sculpt3d", "tool", tool))
	radius = float(c.get_value("sculpt3d", "radius", radius))
	strength = float(c.get_value("sculpt3d", "strength", strength))
	falloff = str(c.get_value("sculpt3d", "falloff", falloff))
	inv = bool(c.get_value("sculpt3d", "inv", inv))
	var o = c.get_value("sculpt3d", "other", other)
	if o is Dictionary and (o as Dictionary).has_all(other.keys()):
		other = o
