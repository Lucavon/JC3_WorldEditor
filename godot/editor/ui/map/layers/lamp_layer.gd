class_name LampLayer
extends MapLayer
## S3D-L: the street lights of the roads as small dots on the map, where the build will put them (View > Map layers > Street lights). The rules are the
## builder's (core/lamp_preview.gd asks tools/editor/lamp_preview.py, i.e. the same road_lamps.generate a build runs): the layer keeps the answer for
## the current state of the roads, asks again (in a thread, 0.8 s after the last edit) when they change and draws it; the dots are faded while the
## answer is older than the last edit. A lamp the build drops (on a road, at a junction, on a bridge, in water, on a steep slope) is not drawn. No
## road with lamps = no process, nothing drawn. A project with a world of its own (Europe) asks only through `run_now` (its ground is too big to
## check on every edit).

const DEBOUNCE_S := 0.8
const DOT := Color(1.0, 0.82, 0.3)
const DOT_EDGE := Color(0.25, 0.18, 0.0)
const STYLE_COL := {"rural": Color(1.0, 0.82, 0.3), "modern": Color(0.65, 0.9, 1.0), "modern_solar": Color(0.75, 1.0, 0.6)}

var ctx: EditorContext
var model: LampPreview = null  ## the last answer; null = none yet
var auto := true  ## false: never ask on its own (the tests call run_now)
var running := false

var _map: MapView
var _thread: Thread
var _asked := ""
var _want_after := false


func _init(p_ctx: EditorContext = null) -> void:
	id = "lamps"
	z = 43  # over the entity lines, under the road check's red marks
	ctx = p_ctx
	auto = DisplayServer.get_name() != "headless"


func toggle_label() -> String:
	return "Street lights"


func attach(map: MapView) -> void:
	_map = map
	for sig: Signal in [map.doc.bus.entity_added, map.doc.bus.entity_removed]:
		sig.connect(func(_i: String) -> void: _sync_soon.call_deferred())
	map.doc.bus.entity_changed.connect(func(_i: String, _p: Array) -> void: _sync_soon.call_deferred())


func project_dir() -> String:
	return str(ctx.project.get("dir", "")) if ctx != null and ctx.project != null else ""


func stale() -> bool:
	return model != null and _map != null and model.key != LampPreview.signature(_map.doc)


## Asks the script now (blocking: the tests). True when an answer came.
func run_now() -> bool:
	if _map == null or project_dir() == "":
		return false
	var s := LampPreview.signature(_map.doc)
	if s == "":
		model = null
		return true
	var r := LampPreview.run_sync(project_dir(), _map.doc, s)
	if r == null:
		return false
	model = r
	_map.queue_redraw()
	return true


# --- asking in the background ------------------------------------------------------------------

func _sync_soon() -> void:
	if _map != null and is_instance_valid(_map):
		_sync(_map)


func _sync(map: MapView) -> void:
	if not auto or project_dir() == "" or map.get_tree() == null or RoadCheck.use_window(map.doc):
		return
	var s := LampPreview.signature(map.doc)
	if s == "":
		model = null
		_asked = ""
		return
	if (model != null and model.key == s) or _asked == s:
		return
	_asked = s
	map.get_tree().create_timer(DEBOUNCE_S).timeout.connect(_kick.bind(s))


func _kick(s: String) -> void:
	if _map == null or not is_instance_valid(_map) or s != LampPreview.signature(_map.doc):
		_asked = ""  # edited again: the next draw asks for the new state
		if _map != null and is_instance_valid(_map):
			_map.queue_redraw()
		return
	if running:
		_want_after = true
		return
	var f := LampPreview.write_overlay(_map.doc)
	if f == "":
		return
	running = true
	_thread = Thread.new()
	_thread.start(LampPreview.run_file.bind(project_dir(), f, s))
	_poll()


func _poll() -> void:
	if _thread == null:
		return
	if _thread.is_alive():
		_map.get_tree().create_timer(0.25).timeout.connect(_poll)
		return
	var res = _thread.wait_to_finish()
	_thread = null
	running = false
	if res is LampPreview:
		model = res
	if _want_after:
		_want_after = false
		_asked = ""
	if _map != null and is_instance_valid(_map):
		_map.queue_redraw()


# --- drawing -----------------------------------------------------------------------------------

func draw(map: MapView) -> void:
	_map = map
	_sync(map)
	if model == null:
		return
	var a := 0.4 if stale() else 1.0
	var r := clampf(map.scale_px * 0.7, 2.0, 4.5)
	var view := Rect2(Vector2.ZERO, map.size).grow(8.0)
	for name_: String in model.roads:
		var road: Dictionary = model.roads[name_]
		var col: Color = STYLE_COL.get(road["style"], DOT)
		for w: Vector2 in road["at"]:
			var p := map.world_to_screen(w)
			if view.has_point(p):
				map.draw_circle(p, r + 1.0, Color(DOT_EDGE, a))
				map.draw_circle(p, r, Color(col, a))
