class_name RoadCheckLayer
extends MapLayer
## S2: every road / rail the build would refuse is drawn red. The rules are the builder's (core/road_check.gd asks tools/editor/road_check.py,
## i.e. the same bake + road_rules.py a build runs): the layer only keeps the answer for the current state of the roads, asks again (in a
## thread, 0.7 s after the last edit) when they change and draws it. A failing stretch is a red line at least MIN_RUN_PX long and as wide as the
## road (never less than 6 px), so it shows at any zoom; a control point with a failing stretch / segment attached is a red square (also on
## roads that are not selected; the selected road's handles turn red too, ShapeHandles). While the answer is older than the last edit the marks
## are faded. Hovering a mark shows the build's own message (the map's tooltip). `install()` is the hook of BuildPlay. R3-a: every answer
## is a validator source ("roads", `publish`): rule "road.<the builder's rule>" (the builder's own check: its errors stay errors); the
## rows are stale (dimmed) while a recheck runs.

const MIN_RUN_PX := 16.0
const MIN_WIDTH_PX := 6.0
const NODE_PX := 5.5
const HOVER_PX := 10.0
const DEBOUNCE_S := 0.7
const RED := Color(1.0, 0.2, 0.2)

signal answered  ## a check answer is in `model` (RD-11: the Tunnels inspector section and the Road tunnels layer follow it)

var ctx: EditorContext
var model: RoadCheck = null  ## the last answer; null = none yet
var auto := true  ## false: never ask on its own (the tests call run_now)
var running := false

var _map: MapView
var _sig := ""
var _sig_dirty := true
var _asked := ""
var _thread: Thread
var _want_after := false
var _known: Dictionary = {}  ## RD-7, a project with a world of its own: RoadCheck.hashes() of the lines the last check has seen (it checks only what differs)


func _init(p_ctx: EditorContext = null) -> void:
	id = "road_check"
	z = 45  # over the entity lines, under the selection handles and the build-error pins
	ctx = p_ctx
	auto = DisplayServer.get_name() != "headless"


static func install(p_ctx: EditorContext) -> RoadCheckLayer:
	var map: MapView = p_ctx.tools.map if p_ctx.tools != null else null
	if map == null:
		return null
	var existing := map.layer("road_check")
	if existing != null:
		return existing as RoadCheckLayer
	var l := RoadCheckLayer.new(p_ctx)
	l.attach(map)
	map.add_layer(l)
	return l


func attach(map: MapView) -> void:
	_map = map
	if RoadCheck.use_window(map.doc):
		_known = RoadCheck.hashes(map.doc)  # what the project opens with is taken as seen: Europe's 500 roads are not checked as a whole (4.3 GB of ground); an edit checks its own window
	for sig: Signal in [map.doc.bus.entity_added, map.doc.bus.entity_removed]:
		sig.connect(func(_i: String) -> void: _sig_dirty = true)
	map.doc.bus.entity_changed.connect(func(_i: String, _p: Array) -> void: _sig_dirty = true)
	for sig: Signal in [map.doc.bus.entity_added, map.doc.bus.entity_removed]:  # R3: recheck after an edit even while the layer is
		sig.connect(func(_i: String) -> void: _sync_soon.call_deferred())          # hidden or the map is not drawn (a fixed road's
	map.doc.bus.entity_changed.connect(func(_i: String, _p: Array) -> void: _sync_soon.call_deferred())  # errors must go)
	if ctx != null and ctx.validator != null:
		ctx.validator.refresher("roads", run_now)  # Play's pre-flight reruns it when its rows are stale
	map.world_cursor.connect(_on_cursor)
	if map.layer("bores") == null:
		map.add_layer(BoreLayer.new())  # RD-11: the road tunnels the check finds, on the map


func toggle_label() -> String:
	return "Road check"


func project_dir() -> String:
	return str(ctx.project.get("dir", "")) if ctx != null and ctx.project != null else ""


## Signature of the roads now (cached until an entity changes).
func current_sig() -> String:
	if _sig_dirty and _map != null and _map.doc != null:
		_sig = RoadCheck.signature(_map.doc)
		_sig_dirty = false
	return _sig


func stale() -> bool:
	return model != null and model.key != current_sig()


## The ground may have changed (a build finished, a sculpt): the next draw asks again whatever the roads are.
func recheck() -> void:
	if model != null:
		model.key = "?"
	_asked = ""
	if _map != null and is_instance_valid(_map):
		_map.queue_redraw()


## Asks the builder now (blocking: the tests and "recheck"). True when an answer came.
func run_now() -> bool:
	if _map == null or project_dir() == "":
		return false
	var s := current_sig()
	var changed: Array = []
	var snap := {}
	if RoadCheck.use_window(_map.doc):
		snap = RoadCheck.hashes(_map.doc)
		changed = RoadCheck.changed_ids(_known, _map.doc)
		if changed.is_empty():  # nothing the check looks at has changed since it last looked
			_known = snap
			if model != null:
				model.key = s
			return true
	var r := RoadCheck.run_sync(project_dir(), _map.doc, s, changed)
	if r == null:
		return false
	model = r.merged(model, changed) if not changed.is_empty() else r
	if not snap.is_empty():
		_known = snap
	publish()
	_map.queue_redraw()
	return true


# --- asking in the background ------------------------------------------------------------------

func _sync_soon() -> void:
	if _map != null and is_instance_valid(_map):
		_sync(_map)


func _sync(map: MapView) -> void:
	if not auto or project_dir() == "" or map.get_tree() == null:
		return
	var s := current_sig()
	if not RoadCheck.has_lines(map.doc):
		if model != null:
			model = null
			publish()
		_asked = s
		return
	if (model != null and model.key == s) or _asked == s:
		return
	_asked = s
	map.get_tree().create_timer(DEBOUNCE_S).timeout.connect(_kick.bind(s))


func _kick(s: String) -> void:
	if _map == null or not is_instance_valid(_map) or s != current_sig():
		_asked = ""  # edited again: the next draw asks for the new state
		if _map != null and is_instance_valid(_map):
			_map.queue_redraw()
		return
	if running:
		_want_after = true
		return
	var changed: Array = []
	var snap := {}
	if RoadCheck.use_window(_map.doc):
		snap = RoadCheck.hashes(_map.doc)
		changed = RoadCheck.changed_ids(_known, _map.doc)
		if changed.is_empty():  # no road or rail differs: the answer stands
			_known = snap
			if model != null:
				model.key = s
			return
	var f := RoadCheck.write_overlay(_map.doc)
	if f == "":
		return
	running = true
	if ctx != null and ctx.validator != null:
		ctx.validator.set_stale("roads", true)  # R3-a: the marks dim while the recheck runs
	_thread = Thread.new()
	_thread.start(_work.bind(f, s, changed, snap))
	_poll()


func _work(f: String, s: String, changed: Array, snap: Dictionary) -> Dictionary:
	return {"r": RoadCheck.run_file(project_dir(), f, s, changed), "changed": changed, "snap": snap}


func _poll() -> void:
	if _thread == null:
		return
	if _thread.is_alive():
		_map.get_tree().create_timer(0.25).timeout.connect(_poll)
		return
	var res = _thread.wait_to_finish()
	_thread = null
	running = false
	if res is Dictionary and res.get("r") is RoadCheck:
		var r: RoadCheck = res["r"]
		var changed: Array = res["changed"]
		model = r.merged(model, changed) if not changed.is_empty() else r
		if not (res["snap"] as Dictionary).is_empty():
			_known = res["snap"]
		publish()
	if _want_after:
		_want_after = false
		_asked = ""
	if _map != null and is_instance_valid(_map):
		_map.queue_redraw()


## RL-5: the live road feed's own answer for the roads `seeds` (the worker's road rules on the live ground: the same rows a check gives): they
## replace those roads' rows in the model and the layer does not ask again for this state. Nothing to merge into (no answer yet): the layer's own
## check gives the first one. Returns true when the rows were taken.
func adopt(rows: Array, seeds: Array) -> bool:
	if model == null or _map == null or not is_instance_valid(_map):
		return false
	var s := current_sig()
	var r := RoadCheck.from_dict({"ok": true, "roads": seeds.size(), "issues": rows}, s)
	model = r.merged(model, seeds)
	model.key = s
	_asked = s
	if RoadCheck.use_window(_map.doc):
		_known = RoadCheck.hashes(_map.doc)
	publish()
	_map.queue_redraw()
	return true


## R3-a: the answer's issues as validator rows of the background source "roads" (the crossing copies marked `also` are left out: one
## row per issue). The rule is the builder's own ("road.slope"), its message the text; the field is the curve's points.
func publish() -> void:
	answered.emit()  # RD-11: the Tunnels section follows every answer
	if ctx == null or ctx.validator == null:
		return
	var items: Array = []
	if model != null:
		for i: Dictionary in model.issues:
			if i["also"]:
				continue
			var rule := "road." + (str(i["rule"]).to_lower() if str(i["rule"]) != "" else "check")
			if not ctx.validator.has_rule(rule):
				ctx.validator.register({"id": rule, "severity": "error", "text": "The road check refuses it (%s)." % i["rule"], "field": "points",
					"origin": "builder"})
			items.append({"rule": rule, "severity": i["severity"], "text": str(i["msg"]), "entity": i["entity"], "pos": i["pos"], "field": "points",
				"fixes": ["road.set_graded", "road.snap_to_ground"] if str(i["kind"]) == "road" and (str(i["rule"]) in ["FLAT", "WIDTH"]) else []})
	ctx.validator.publish("roads", items)


# --- drawing -----------------------------------------------------------------------------------

func draw(map: MapView) -> void:
	_map = map
	_sync(map)
	if model == null:
		return
	var a := 0.35 if stale() else 0.95
	var doc := map.doc
	for id_: String in model.by_entity:
		if not doc.has_entity(id_) or not model.has_errors(id_):
			continue
		var col := Color(RED, a)
		var w := maxf(RoadPreview.width_of(doc, id_) * map.scale_px, MIN_WIDTH_PX) if doc.get_entity(id_).kind == "road" else MIN_WIDTH_PX
		for run: PackedVector2Array in model.bad_runs(id_):
			var sl := RoadCheck.screen_run(run, map.world_to_screen, MIN_RUN_PX)
			if sl.size() >= 2:
				map.draw_polyline(sl, col, w)
		var pts := Curves.world_points(doc, id_)
		for n: int in model.bad_nodes(id_):
			if n < pts.size():
				var p := map.world_to_screen(pts[n])
				var r := Rect2(p - Vector2(NODE_PX, NODE_PX), Vector2(NODE_PX, NODE_PX) * 2.0)
				map.draw_rect(r, col)
				map.draw_rect(r, Color(0.35, 0, 0, a), false, 1.5)


## The red marks' hover text through the map's own tooltip ("" = none here).
func _on_cursor(w: Vector2) -> void:
	if model == null or _map == null or not is_instance_valid(_map):
		return
	var t := model.text_at(_map.doc, w, HOVER_PX / _map.scale_px)
	var bl = _map.layer("bores")  # RD-11: a bore's own text where there is no failing stretch
	if t == "" and bl != null and bl.visible:
		t = bl.text_at(_map, w, HOVER_PX / _map.scale_px)
	_map.tooltip_text = t


## Handle colour for control point `n` of road `id` (ShapeHandles): red when it has an invalid stretch attached, else `normal`.
func node_colour(id_: String, n: int, normal: Color) -> Color:
	if model != null and model.has_errors(id_) and model.bad_nodes(id_).has(n):
		return Color(RED, 0.35 if stale() else 1.0)
	return normal
