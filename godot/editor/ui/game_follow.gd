class_name GameFollow
extends Node
## L1d camera follow: while `follow` is on, the game camera frames the selected entity (`cam target X Y Z DIST YAW PITCH FOV`, smoothed by
## the DLL). Selection changes and every change of the selected entity (or an ancestor: drags, gizmos, property edits) mark the frame
## dirty; flush() sends at most one command per MIN_INTERVAL_MS (≤ 30 Hz) and only when the command text changed.
## Turning follow off sends `cam off`; a lost connection needs nothing (the DLL takes the camera back when the session ends), and after a
## reconnect the current frame (and editor mode) is sent again, and again once the game's world is ready (link.world_ready: a game
## that was just restarted says hello while still loading, and a camera set then is lost); frames wait while a world loads.
## Framing rule: docs/research/L1_live_link.md §2.
## LV Bring Rico (on with Editor mode): the world streams in around the PLAYER, not the camera, so when a frame aims more than
## BRING_M from Rico he is moved under it (`tp … instant` up to INSTANT_M, `tp … load` beyond: a loading screen, said in the
## status bar). look_at(rect) frames a world rectangle instead of the selection (H2: the stroke after a Sync).

const MIN_INTERVAL_MS := 34  # 30 Hz
const MIN_DIST := 25.0
const MAX_DIST := 1500.0
const DIST_PER_RADIUS := 2.5
const AIM_UP := 0.4  # aim point = centre + 0.4 r above
const PITCH := -25.0
const FOV := 50.0
const GROUND_WAIT_MS := 1500
const GROUND_CELL := 32.0  # m: the game's ground answers are cached on this grid
const SEA := 1024.0
const DEFAULT_RADIUS := 3.0
const KIND_RADIUS := {"building": 40.0, "landmark": 30.0, "static": 6.0, "prop": 4.0, "light": 5.0, "effect": 5.0, "speaker": 5.0,
	"decal": 4.0, "restart_point": 6.0, "group": 20.0, "region": 400.0, "province": 300.0}
## Kinds whose y is a world height; every other kind is ground-relative unless its `ground` prop is false.
const WORLD_Y_KINDS := ["water_box", "traffic_zone", "road_obstacle"]
const BRING_M := 400.0  ## Bring Rico when the camera aims farther than this from him (horizontal)
const INSTANT_M := 500.0  ## up to here `tp instant` (no loading screen), beyond `tp load`
const BRING_GAP_MS := 3000  ## at most one Bring Rico teleport per this long
const RICO_UP := 2.0  ## m above the ground (Editor mode: gravity off, he stays there)

signal message(text: String)  ## status bar text (Bring Rico)
signal editor_mode_changed

var doc: Document
var link: GameLink
var follow := false
var editor_mode := false
var build_dir := Callable()  ## () -> String, the project's build directory (HeightField); optional
var sculpt: SculptGround  ## PH: the editor's shared ctx.ground (GameOverlay sets it); own one when there is no context
var sent_count := 0
var last_line := ""
var bring_rico := true  ## LV: effective only while editor_mode is on (DECISION, roadmap §4.2 #5)
var last_tp := ""  ## the last Bring Rico line (tests)
var tp_count := 0

var _selected := ""
var _dirty := false
var _force := false
var _first := true  # first frame of this follow session / connection: yaw comes from the game's camera
var _last_send := -1000000
var _game_ground: Dictionary = {}  # Vector2i cell -> absolute world y
var _ground_asked: Dictionary = {}  # Vector2i cell -> deadline (msec)
var _look: Dictionary = {}  # look_at(rect): a description to frame instead of the selection ({} = the selection)
var _last_tp_ms := -1000000


func setup(p_doc: Document, p_link: GameLink, selection: Selection = null) -> void:
	doc = p_doc
	link = p_link
	if selection != null:  # A1: the selection service (ctx.selection); without one (tests) the bus's forwarded signal
		selection.changed.connect(func(primary: String, _ids: Array) -> void: _on_selection(primary))
	else:
		doc.bus.selection_changed.connect(_on_selection)
	doc.bus.entity_changed.connect(_on_changed)
	doc.bus.entity_removed.connect(func(id: String) -> void: if id == _selected: _selected = "")
	link.link_state.connect(_on_link_state)
	link.world_ready_changed.connect(_on_world_ready)


func _process(_delta: float) -> void:
	flush(link.now_ms() if link != null else Time.get_ticks_msec())


func set_selected(id: String) -> void:
	_selected = id


func selected_id() -> String:
	return _selected


func is_active() -> bool:
	return follow and link != null and link.state == GameLink.CONNECTED


func set_follow(on: bool) -> void:
	if on == follow:
		return
	follow = on
	if on:
		_first = true
		mark_dirty(true)
	else:
		last_line = ""
		_dirty = false
		if link != null and link.state == GameLink.CONNECTED:
			link.fire("cam off")


func set_editor_mode(on: bool) -> void:
	editor_mode = on
	editor_mode_changed.emit()
	if link != null and link.state == GameLink.CONNECTED:
		link.fire("editor on" if on else "editor off")


func mark_dirty(force: bool = false) -> void:
	_dirty = true
	_force = _force or force


## Frames a world rectangle (X/Z) instead of the selection until the selection changes (H2: the last sculpt stroke after a Sync).
func look_at(rect: Rect2, height: float = 0.0) -> void:
	_look = {"centre": rect.get_center(), "y": height, "abs_y": false, "r": maxf(rect.size.length() * 0.5, DEFAULT_RADIUS)}
	mark_dirty(true)


func _on_selection(id: String) -> void:
	_selected = id
	_look = {}
	if id != "":
		mark_dirty(true)  # picking the same entity again re-frames it


func _on_changed(id: String, _props: Array) -> void:
	if _selected == "" or not follow:
		return
	var cur := _selected
	while cur != "" and doc.has_entity(cur):
		if cur == id:
			mark_dirty()
			return
		cur = doc.get_entity(cur).parent


## The world became ready (after a restart, a load, a teleport): what was sent while it loaded is gone, send it again.
func _on_world_ready(ready: bool) -> void:
	if not ready or link.state != GameLink.CONNECTED:
		return
	_first = true
	last_line = ""
	if editor_mode:
		link.fire("editor on")
	if follow:
		mark_dirty(true)


func _on_link_state(s: String) -> void:
	if s != GameLink.CONNECTED:
		return
	_first = true
	last_line = ""
	if editor_mode:
		link.fire("editor on")
	if follow:
		mark_dirty(true)


# --- sending ---------------------------------------------------------------------------------

## Sends the pending frame when due; true when a command went out. `now` in msec.
func flush(now: int) -> bool:
	if not _dirty or not is_active():
		return false
	if _look.is_empty() and not doc.has_entity(_selected):
		_dirty = false
		return false
	if now - _last_send < MIN_INTERVAL_MS:
		return false
	if link.poses_this_link > 0 and not link.world_ready:
		return false  # the world is loading: a camera set now is lost; _on_world_ready sends it
	var d := describe(doc, _selected) if _look.is_empty() else _look
	var ground := NAN
	if not d.is_empty() and not d["abs_y"]:
		ground = ground_y(d["centre"])
		if is_nan(ground):
			var cell := _cell(d["centre"])
			if not _ground_asked.has(cell):
				_ask_ground(d["centre"], cell, now)
			if now < int(_ground_asked.get(cell, 0)):
				return false  # wait (briefly) for the game's answer, then frame on real ground
	var yaw := NAN
	if _first and link.camera.has("yaw"):
		yaw = float(link.camera["yaw"])
	var line: String = frame(d, ground, yaw)["line"]
	_dirty = false
	var forced := _force
	_force = false
	if line == last_line and not forced:
		return false
	last_line = line
	_last_send = now
	_first = false
	sent_count += 1
	link.fire(line)
	bring(d["centre"], ground, now)
	return true


## Bring Rico: moves the player under a camera that aims more than BRING_M from him (Editor mode + bring_rico, world ready, one
## teleport per BRING_GAP_MS). True = a tp went out.
func bring(at: Vector2, ground: float, now: int) -> bool:
	if not (editor_mode and bring_rico) or not link.has_player or not link.world_ready or now - _last_tp_ms < BRING_GAP_MS:
		return false
	var d := Vector2(link.player.x, link.player.z).distance_to(at)
	if d <= BRING_M:
		return false
	var mode := bring_mode(d)
	var y := (ground if not is_nan(ground) else SEA + 300.0) + RICO_UP  # unknown ground: well above it (gravity is off)
	last_tp = "tp %.2f %.2f %.2f %s" % [at.x, y, at.y, mode]
	_last_tp_ms = now
	tp_count += 1
	link.fire(last_tp)
	message.emit("Bring Rico: %s %.0f m to the camera%s" % ["moved" if mode == "instant" else "moving", d,
		"" if mode == "instant" else " (loading the area…)"])
	return true


## `instant` up to INSTANT_M (no loading screen), `load` beyond.
static func bring_mode(dist_m: float) -> String:
	return "instant" if dist_m <= INSTANT_M else "load"


## Absolute world y of the ground at a world X/Z: the project's baked heightmap, else the game's own answer (cached); NAN = unknown.
func ground_y(w: Vector2) -> float:
	if build_dir.is_valid():
		if sculpt == null:
			sculpt = SculptGround.new()
		sculpt.build_dir = str(build_dir.call())
		var s: float = sculpt.height(doc, w)  # PH: freshly sculpted ground first
		if not is_nan(s):
			return SEA + s
	var layer := Placement.layer_at(doc, w)
	if layer != "" and build_dir.is_valid():
		var hf := HeightField.for_layer(doc, layer, str(build_dir.call()))
		if hf != null:
			var h := hf.height(w)
			if not is_nan(h):
				return SEA + h
	return float(_game_ground.get(_cell(w), NAN))


func _cell(w: Vector2) -> Vector2i:
	return Vector2i(roundi(w.x / GROUND_CELL), roundi(w.y / GROUND_CELL))


func _ask_ground(w: Vector2, cell: Vector2i, now: int) -> void:
	_ground_asked[cell] = now + GROUND_WAIT_MS
	link.request("ground %.2f %.2f" % [w.x, w.y], func(r: Dictionary) -> void:
		var pts = r.get("points")
		if r.get("ok", false) and pts is Array and not pts.is_empty():
			_game_ground[cell] = float(pts[0].get("y", NAN))
		else:
			_game_ground[cell] = SEA  # no answer: sea level, so the frame is not held up again
		mark_dirty())


# --- framing (pure) --------------------------------------------------------------------------

## What the camera frames for an entity: {centre: Vector2 (world X/Z), y: float, abs_y: bool (y is a world height; else it is
## added to the ground), r: float (metres)}. A curve / polygon is framed by the bounding box of its world points.
static func describe(doc: Document, id: String) -> Dictionary:
	var e: Entity = doc.get_entity(id)
	if e == null:
		return {}
	var xf: Array = doc.world_xf(id)
	var centre: Vector2 = xf[0]
	var y: float = doc.world_xf3(id)[0].y
	var r: float = KIND_RADIUS.get(e.kind, DEFAULT_RADIUS)
	var abs_y: bool = e.kind in WORLD_Y_KINDS or e.props.get("ground", true) == false
	var size = e.props.get("size")
	if size is Array and size.size() >= 2:
		r = 0.5 * Vector2(float(size[0]), float(size[1])).length()
	var pts = e.props.get("points")
	if e.kind == "layer":
		var n := Placement.layer_cells(doc, id)
		var ext := n * Placement.CELL
		centre += ext * 0.5
		r = ext.length() * 0.5
	elif pts is Array and pts.size() >= 1:
		var lo := Vector2(INF, INF)
		var hi := Vector2(-INF, -INF)
		var ys := 0.0
		var n3 := 0
		for pt in pts:
			var w: Vector2 = xf[0] + Document.rot(Document.xz(pt), xf[1])
			lo = lo.min(w)
			hi = hi.max(w)
			if pt is Vector3 or (pt is Array and pt.size() == 3):
				ys += pt.y if pt is Vector3 else float(pt[1])
				n3 += 1
		centre = (lo + hi) * 0.5
		r = maxf(r if size is Array else 0.0, ((hi - lo) * 0.5).length())
		if n3 > 0:
			abs_y = true  # curve points are world heights (Placement: road / rail / river)
			y += ys / n3
	return {"centre": centre, "y": y, "abs_y": abs_y, "r": r}


## The `cam target` for a description: {focus: Vector3, dist, yaw (NAN = keep), pitch, fov, line}. ground = absolute world y of the
## ground under the centre (NAN = unknown: sea level); ignored when the description's y is a world height.
static func frame(d: Dictionary, ground: float, yaw: float = NAN) -> Dictionary:
	if d.is_empty():
		return {}
	var r: float = d["r"]
	var dist := clampf(maxf(MIN_DIST, DIST_PER_RADIUS * r), MIN_DIST, MAX_DIST)
	var y: float = d["y"] if d["abs_y"] else (SEA if is_nan(ground) else ground) + float(d["y"])
	var c: Vector2 = d["centre"]
	var focus := Vector3(c.x, y + AIM_UP * r, c.y)
	var yaw_s := "-" if is_nan(yaw) else "%.1f" % fposmod(yaw, 360.0)
	return {"focus": focus, "dist": dist, "yaw": yaw, "pitch": PITCH, "fov": FOV,
		"line": "cam target %.2f %.2f %.2f %.1f %s %.1f %.1f" % [focus.x, focus.y, focus.z, dist, yaw_s, PITCH, FOV]}
