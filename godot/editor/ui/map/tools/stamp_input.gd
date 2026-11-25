class_name StampInput
extends RefCounted
## UI-4: the Stamp tool's map input (split out of BrushTool; docs/research/ST_shape_stamps.md §3): the ghost follows the mouse, a click
## drops it, its handles scale / turn it, `[` `]` scale it, Q / E turn it, Enter writes it as ONE undo step (Shift+Enter keeps it), Esc
## takes it back; "New from map" draws a shape point by point and keeps it as a stamp. The ghost is the panel's StampSession (pending work
## that survives a tool switch). Results and refusals are messages.

var tool  ## the Stamp BrushTool (untyped: the two are one tool)
var shape_pts: Array = []  ## "New from map": the corners clicked so far (world)
var shape_drawing := false


func _init(p_tool) -> void:
	tool = p_tool


## Events: 1 = consumed, -1 = not consumed (final), 0 = go on with the normal brush handling (Alt+click picks a height).
func input(map: MapView, event: InputEvent) -> int:
	var panel = tool.panel
	var st: StampSession = panel.stamp
	if shape_drawing:
		return _shape_input(map, event)
	if event is InputEventMouseMotion:
		tool._cursor = map.screen_to_world(event.position)
		tool._has_cursor = true
		var used := st.motion(tool._cursor, event.shift_pressed)
		map.queue_redraw()
		return 1 if used else -1
	if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_LEFT:
		if event.pressed:
			if event.alt_pressed or tool._pick != "":
				return 0  # Alt+click / the eyedropper picks the level height (the normal path)
			var w := map.screen_to_world(event.position)
			if map.doc.frozen:
				map.doc.bus.edit_refused.emit("Stamp")
				return 1
			if not panel.prepare():
				return 1
			if not st.has_stamp():
				panel.post(Messages.WARNING, "Pick a stamp first (the Stamp section of the Tool panel)", {"action": {"label": "Show the Tool panel", "action": "view.mode_panel"}})
				return 1
			var used := st.press(map, w, event.position, event.double_click)
			map.queue_redraw()
			return 1 if used else -1
		var was := st.dragging()
		st.release()
		map.queue_redraw()
		return 1 if was else -1
	if event is InputEventKey and event.pressed:
		var act := BrushTool.key_action(map.shortcuts, event)
		if act in ["brush.smaller", "brush.larger"] and st.has_stamp():
			st.scale_by(1.0 / 1.25 if act == "brush.smaller" else 1.25)
			map.queue_redraw()
			return 1
		if st.key(event):
			map.queue_redraw()
			return 1
	return 0


## ST-3 "New from map": click the corners of a shape, Enter (or a double click) closes it and saves it as a stamp.
func begin_shape_draw() -> void:
	shape_drawing = true
	shape_pts = []
	tool.panel.stamp.cancel()
	tool.status_changed.emit()
	if tool._map != null:
		tool._map.queue_redraw()


func _shape_input(map: MapView, event: InputEvent) -> int:
	if event is InputEventMouseMotion:
		tool._cursor = map.screen_to_world(event.position)
		tool._has_cursor = true
		map.queue_redraw()
		return -1
	if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_LEFT and event.pressed:
		shape_pts.append(map.screen_to_world(event.position))
		if event.double_click:
			_shape_finish()
		tool.status_changed.emit()
		map.queue_redraw()
		return 1
	if event is InputEventKey and event.pressed:
		if event.keycode in [KEY_ENTER, KEY_KP_ENTER]:
			_shape_finish()
			return 1
		if event.keycode == KEY_ESCAPE:
			shape_drawing = false
			shape_pts = []
			tool.panel.post(Messages.INFO, "Shape cancelled")
			tool.status_changed.emit()
			map.queue_redraw()
			return 1
	return 0


func _shape_finish() -> void:
	var panel = tool.panel
	shape_drawing = false
	var pts := shape_pts.duplicate()
	shape_pts = []
	if pts.size() >= 2 and (pts[pts.size() - 1] as Vector2).distance_to(pts[pts.size() - 2]) < 0.5:
		pts.pop_back()  # a double click added the last corner twice
	var a: StampAsset = panel.stamps.save_polygon(pts, "Shape %d" % (panel.stamps.assets.size() + 1))
	if a == null:
		panel.post(Messages.WARNING, "A shape needs at least three corners")
	else:
		panel.stamps_changed.emit(a.id)
		panel.post(Messages.INFO, "Saved %s in your stamps" % a.name)
	tool.status_changed.emit()
	if tool._map != null:
		tool._map.queue_redraw()


## Enter / double click: the ghost is written as one undo step (Shift+Enter keeps the ghost for the next one).
func commit(keep: bool) -> void:
	var panel = tool.panel
	var map: MapView = tool._map
	var st: StampSession = panel.stamp
	var hc := panel.channel("height") as HeightChannel
	if map == null or st == null or hc == null or not st.has_stamp():
		return
	if map.doc.frozen:
		map.doc.bus.edit_refused.emit("Stamp")
		return
	var spec := st.spec
	var parts: Array = []
	var notes: Array = []
	if st.targets.get("height", true):
		var ch := st.commit_height(hc)
		if ch != null:
			parts.append(ch)
	if st.targets.get("ground", false):
		var sc := panel.channel("ground") as SurfaceChannel
		var cg: Command = sc.place_stamp(spec, hc._limit_nodes) if sc != null else null
		if cg != null:
			parts.append(cg)
		else:
			notes.append("no paint layer to paint (Paint mode: add one)")
	var scatter_cmd: Command = null
	if st.targets.get("scatter", false):
		var sch := panel.channel("scatter") as ScatterChannel
		scatter_cmd = sch.place_stamp(spec, hc.store.origin, hc._limit_nodes) if sch != null else null
		if scatter_cmd == null:
			notes.append("nothing scattered (Scatter mode: pick a set with models)")
	if parts.is_empty() and scatter_cmd == null:
		panel.post(Messages.WARNING, "The stamp touches nothing here (outside the island)" + ("" if notes.is_empty() else ": " + ", ".join(notes)))
		return
	if parts.size() == 1:
		map.doc.execute(parts[0])
	elif parts.size() > 1:
		map.doc.execute(Commands.Batch.new(parts, "Stamp: %s" % spec.asset.name, map.doc.scope_of(hc.layer)))
	if scatter_cmd != null:
		map.doc.execute(scatter_cmd)
	var reach := spec.size.length() * 0.5 + spec.feather
	panel.note_stroke(Rect2(spec.centre - Vector2(reach, reach), Vector2(reach, reach) * 2.0))
	st.committed(keep)
	if notes.is_empty():
		panel.post(Messages.INFO, "Stamped %s" % spec.asset.name)
	else:
		panel.post(Messages.WARNING, "Stamped %s, but %s" % [spec.asset.name, ", ".join(notes)])
	map.queue_redraw()


func draw(map: MapView) -> void:
	tool.panel.stamp.draw(map, tool.panel.channel("height") as HeightChannel)
	if shape_drawing and not shape_pts.is_empty():
		var prev: Vector2 = map.world_to_screen(shape_pts[0])
		for i in range(1, shape_pts.size() + (1 if tool._has_cursor else 0)):
			var q: Vector2 = map.world_to_screen(shape_pts[i] if i < shape_pts.size() else tool._cursor)
			map.draw_line(prev, q, Color(1, 0.9, 0.3), 1.6, true)
			prev = q
		for p: Vector2 in shape_pts:
			map.draw_circle(map.world_to_screen(p), 4.0, Color(1, 0.9, 0.3))
