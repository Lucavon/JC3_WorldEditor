class_name BrushTool
extends MapTool
## The brush tools on the map (docs/brush-design.md §2.2, F1b; UI-4: docs/work-plans/ui-redesign.md §4.4): ONE class, one instance per
## tool of BrushSets.TOOLS, parameterised by its key (raise, smooth, flatten, noise, ramp, stamp in Terrain; paint, paint_smooth,
## paint_erase, paint_pick in Paint; scatter, scatter_erase in Scatter): its mode, its channel and the modifiers its strokes always have
## (Erase = Shift held, Smooth = Ctrl, Pick = Alt). Left drag paints with the channel (dabs every spacing x radius, release = one undo
## step); Shift / Ctrl / Alt still work as before (Raise: Shift lowers, Ctrl smooths, Alt+click picks the flatten height); Esc during a
## stroke puts everything back. `[` `]` (physical) / Ctrl+wheel size, Shift+`[` `]` / Ctrl+Shift+wheel strength, Ctrl+`[` `]` falloff,
## through the first SetRef that declares the key. Draws the brush circle and the falloff ring; the cursor readout goes to the status
## bar (readout), refusals are messages. The Stamp tool places a ghost instead of strokes (StampInput + the panel's StampSession; its
## settings are StampProps sets, its ghost is pending work kept across tool switches). Wheel, middle and right drag stay the map's.

const KEY_ACTIONS := ["brush.smaller", "brush.larger", "brush.weaker", "brush.stronger", "brush.harder", "brush.softer"]
var panel  ## the BrushPanel: brush settings + channels (untyped: panel and tools are one feature)
var layer: BrushLayer  ## the relief / hatch layer (hatch shown while a Terrain tool is active)
var key := ""  ## the tool's key in BrushSets.TOOLS ("raise", "flatten", "paint", ...)
var channel_id := ""  ## "height", "ground", "scatter"
var forced: Dictionary = {}  ## modifiers every stroke has ({"shift": true} = Erase ...)
var stamp_sets: Array = []  ## Stamp: the StampProps parts (pick, place, shape, write, options)
var stroking := false
var stroke_rect := Rect2()  ## world rect the current / last stroke touched (dab circles' bounds)
var _last := Vector2.ZERO  # world position of the last mouse event of the stroke
var _start := Vector2.ZERO  # BR2: the press of a "line" stroke (ramp)
var _style := "drag"  # BR2: the stroke's style (BrushChannel.stroke_style)
var _cursor := Vector2.ZERO
var _has_cursor := false
var _map: MapView
var stamp_input: StampInput  ## the Stamp tool's ghost / shape input (null for the other tools)
var _stroke_paints := true  # PN: this stroke adds paint (not Shift = erase, Ctrl = smooth)
var _stroke_blocked := Vector2.ZERO  # PN: (sum of the dabs' blocked shares, dabs) of this stroke
var _pick := ""  # UI-3: a `pick` setting armed by its eyedropper: the next click on the map fills it
var _had_stamp := false


func _init(p_panel = null, p_layer: BrushLayer = null, p_key: String = "raise") -> void:
	key = p_key
	id = p_key
	var t: Array = BrushSets.TOOLS.get(key, ["terrain", "height", "", {}])
	mode = str(t[0])
	channel_id = str(t[1])
	forced = t[3]
	panel = p_panel
	layer = p_layer
	if panel == null:
		return
	if panel.tool_settings != null:
		var ts: ToolSettings = panel.tool_settings
		for tp: ToolProps in [BrushSets.brush(ts, mode), BrushSets.flatten(ts), BrushSets.noise(ts)]:
			tp.changed.connect(func(_n: Array) -> void:
				if panel.tool == self:
					push_settings())
	if key == "stamp":
		stamp_input = StampInput.new(self)
		var hc_of := func() -> HeightChannel: return panel.channel("height") as HeightChannel
		for part: String in StampProps.PARTS:
			stamp_sets.append(StampProps.new(part, panel.stamp, panel.stamps, hc_of))
		panel.stamp.changed.connect(func() -> void:
			if _had_stamp != panel.stamp.has_stamp():
				_had_stamp = panel.stamp.has_stamp()
				sets_changed.emit()
			status_changed.emit())


# --- the declaration (UI-3 / UI-4) -----------------------------------------------------------------

## The tool's key ("raise" ... "scatter_erase").
func mode_key() -> String:
	return key


## Which mode's Brush set this tool uses (Q7: one per mode).
func brush_mode() -> String:
	return mode


func brush_props() -> ToolProps:
	return BrushSets.brush(panel.tool_settings, mode) if panel != null and panel.tool_settings != null else null


func _decl(i: int):
	var d: Array = BrushSets.DECL.get(key, ["Brush", "brush", "", []])
	return d[i]


func title() -> String:
	return _decl(0)


func icon() -> String:
	return _decl(1)


func help() -> String:
	return _decl(2)


func keywords() -> Array:
	return _decl(3)


func about() -> String:
	return BrushSets.ABOUT_SCULPT if mode == "terrain" else ""


func help_page() -> String:
	return "09-brushes.md"


func property_sets() -> Array:
	if key == "stamp":  # no Brush set: the stamp's own sets; `[` `]` scale the ghost (its own key action, plan §5.7)
		var refs: Array = [{"set": stamp_sets[0]}]
		if panel != null and panel.stamp.has_stamp():
			for i in range(1, stamp_sets.size()):
				refs.append({"set": stamp_sets[i], "collapsed": (stamp_sets[i] as StampProps).part in ["write", "options"]})
		return refs
	var bp := brush_props()
	if bp == null:
		return []
	var ts: ToolSettings = panel.tool_settings
	match key:
		"flatten":
			return [{"set": bp}, {"set": BrushSets.flatten(ts)}]
		"noise":
			return [{"set": bp}, {"set": BrushSets.noise(ts)}]
		"ramp":
			return [{"set": bp, "labels": {"size": "Width"}, "hide": ["strength"]}]
		"paint_pick":
			return panel.data_sets.refs("paint") if panel.data_sets != null else []
	if mode in ["paint", "scatter"] and panel.data_sets != null:  # UI-5: what they paint into (layers, the selected layer / set)
		return [{"set": bp}] + panel.data_sets.refs(mode)
	return [{"set": bp}]


func actions() -> Array:
	return ["terrain.reset_sculpt"] if mode == "terrain" else []


func panel_actions() -> Array:
	if key != "stamp" or panel == null or not panel.stamp.has_stamp():
		return []
	return ["stamp.commit", "stamp.cancel", "stamp.fit_selection", "stamp.make_pad"]


func key_hints(mods: Dictionary) -> Array:
	if stamp_input != null and stamp_input.shape_drawing:
		return [["Click", "add a corner"], ["Enter / double click", "close the shape"], ["Esc", "cancel"]]
	return BrushSets.key_hints(key, mods, panel.ctx.shortcuts if panel != null and panel.ctx != null else null)


func status() -> String:
	if panel == null or panel.channel(channel_id) == null:
		return ""
	match key:
		"flatten":
			var h = BrushSets.flatten(panel.tool_settings).get_value("height")
			return "to %.1f m" % float(h) if not (h is Absent) else "to the height where the stroke starts"
		"stamp":
			if stamp_input.shape_drawing:
				var n := stamp_input.shape_pts.size()
				return "Shape: %d corner%s · Enter closes" % [n, "" if n == 1 else "s"]
			if not panel.stamp.has_stamp():
				return "pick a stamp"
			return panel.stamp.info if panel.stamp.info != "" else panel.stamp.spec.asset.name
	if mode == "paint":
		var sc := panel.channel("ground") as SurfaceChannel
		return ("layer " + panel.ctx.doc.display_name(sc.active)) if sc != null and sc.active != "" else "no layer yet"
	if mode == "scatter":
		var ch := panel.channel("scatter") as ScatterChannel
		if ch == null or ch.set_id == "" or not panel.ctx.doc.has_entity(ch.set_id):
			return "no scatter set yet"
		return "%s · %d members" % [panel.ctx.doc.display_name(ch.set_id), ch.members().size()]
	return ""


func readout(w: Vector2) -> String:
	var ch = panel.channel(channel_id) if panel != null else null
	return ch.readout(w) if ch != null else ""


func pending() -> bool:
	return stamp_input != null and panel != null and (panel.stamp.placed or stamp_input.shape_drawing)


func begin_pick(_set: PropertySource, name: String) -> void:
	_pick = name


## The declared sets into what the channels read: the mode's Brush set -> panel.brush, Flatten / Noise -> the height channel.
func push_settings() -> void:
	if panel == null or panel.tool_settings == null:
		return
	BrushSets.apply_to(brush_props(), panel.brush)
	var hc := panel.channel("height") as HeightChannel
	if hc != null:
		var fl := BrushSets.flatten(panel.tool_settings)
		var h = fl.get_value("height")
		hc.flatten_target = NAN if h is Absent else float(h)
		var dir := str(fl.value_or_default("direction"))
		hc.flatten_raise_only = dir == "raise"
		hc.flatten_lower_only = dir == "lower"
		var nz := BrushSets.noise(panel.tool_settings)
		hc.noise_amp = float(nz.value_or_default("height"))
		hc.noise_scale = float(nz.value_or_default("size"))
		if mode == "terrain":
			hc.mode = BrushSets.SCULPT_KEYS.find(key) as HeightChannel.Mode
	panel.brush_changed.emit()
	status_changed.emit()


func activate(map: MapView) -> void:
	_map = map
	if panel != null:
		panel.use_tool(self)
		push_settings()
	if layer != null:
		layer.show_hatch = mode == "terrain"
	map.queue_redraw()


func deactivate(map: MapView) -> void:
	if stroking:
		_cancel(map)
	if layer != null:
		layer.show_hatch = false
	_has_cursor = false
	CursorTag.put(map, Vector2.ZERO, "")
	map.queue_redraw()


func cursor_shape() -> int:
	return Control.CURSOR_CROSS


func _post(level: int, text: String, opts: Dictionary = {}) -> void:
	if panel != null:
		panel.post(level, text, opts)


func input(map: MapView, event: InputEvent) -> bool:
	if panel == null or panel.channel(channel_id) == null:
		return false
	_map = map
	if event is InputEventMouseButton and event.pressed and event.ctrl_pressed and event.button_index in [MOUSE_BUTTON_WHEEL_UP, MOUSE_BUTTON_WHEEL_DOWN]:
		var up: bool = event.button_index == MOUSE_BUTTON_WHEEL_UP
		var act := ("brush.stronger" if up else "brush.weaker") if event.shift_pressed else ("brush.larger" if up else "brush.smaller")
		if key == "stamp" and not event.shift_pressed and panel.stamp.has_stamp():
			panel.stamp.scale_by(1.25 if up else 1.0 / 1.25)  # the stamp's own scale owns the size keys
		elif not run_set_key(act):
			return false
		map.queue_redraw()
		return true  # Ctrl+wheel = size, Ctrl+Shift+wheel = strength (layout-free, plan §5.7)
	if stamp_input != null:  # ST-2: the Stamp tool is a placement session (ghost), not a stroke
		var r := stamp_input.input(map, event)
		if r != 0:
			return r > 0
	if event is InputEventMouseMotion:
		_cursor = map.screen_to_world(event.position)
		_has_cursor = true
		if stroking:
			if _style == "drag":
				for d: Vector2 in panel.brush.dabs_along(_last, _cursor):
					panel.channel(channel_id).dab(d, panel.brush)
					_note_blocked(d)
					stroke_rect = stroke_rect.merge(panel.brush.dab_rect(d))
			_last = _cursor
		elif channel_id == "ground" and panel.ctx.live_terrain != null:
			panel.ctx.live_terrain.warm_paint((panel.channel("ground") as SurfaceChannel).layer, panel.brush.dab_rect(_cursor))
		map.queue_redraw()
		return stroking
	if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_LEFT:
		var w := map.screen_to_world(event.position)
		if event.pressed:
			return _press(map, w, event)
		if stroking:
			_last = w
			_release(map)
			return true
		return false
	if event is InputEventKey and event.pressed:
		if event.keycode == KEY_ESCAPE and stroking:
			_cancel(map)
			return true
		if mode == "paint" and event.keycode >= KEY_1 and event.keycode <= KEY_9 and not (event.shift_pressed or event.ctrl_pressed or event.alt_pressed or event.meta_pressed):
			return panel.select_ground_layer(event.keycode - KEY_1)  # 1-9 without a modifier (Shift+1..4 are the modes)
		var act := key_action(map.shortcuts, event)
		if act != "" and run_set_key(act):  # UI-3: the first SetRef that declares the key owns it
			map.queue_redraw()
			return true
	return false


## ST-3 "New from map" (the Stamp tool): draw a shape on the map and keep it as a stamp.
func begin_shape_draw() -> void:
	if stamp_input != null:
		stamp_input.begin_shape_draw()


## Enter / double click / Commit: the ghost is written as one undo step (Shift+Enter keeps the ghost for the next one).
func stamp_commit(keep: bool) -> void:
	if stamp_input != null:
		stamp_input.commit(keep)


## The `brush.*` action of a key event ("" = none).
static func key_action(table: Shortcuts, e: InputEventKey) -> String:
	for a: String in KEY_ACTIONS:
		if table.has_action(a) and table.matches(a, e):
			return a
	return ""


func _press(map: MapView, w: Vector2, e: InputEventMouseButton) -> bool:
	var ch: BrushChannel = panel.channel(channel_id)
	var mods := {"shift": e.shift_pressed or bool(forced.get("shift", false)), "ctrl": e.is_command_or_control_pressed() or bool(forced.get("ctrl", false)),
		"alt": e.alt_pressed or bool(forced.get("alt", false))}
	var picking: bool = mods["alt"] or _pick != ""
	_pick = ""
	if picking and ch is SurfaceChannel:
		(ch as SurfaceChannel).pick_layer(w)
		panel.show_ground_layer()
		status_changed.emit()
		return true
	if picking and ch is HeightChannel:
		var h: float = (ch as HeightChannel).pick_target(w)
		if is_nan(h):
			_post(Messages.WARNING, "No height here (outside the island, or no height export yet)")
		else:
			BrushSets.flatten(panel.tool_settings).apply("height", h)  # the picked height (a stamp's "Picked height" level reads it too)
			if key == "stamp" and panel.stamp.has_stamp():
				(stamp_sets[1] as StampProps).apply("target_y", h)
			_post(Messages.INFO, "Picked height: %.1f m" % h)
		return true
	if map.doc.frozen:  # FROZEN: a stroke writes the tiles first and only then asks the document, which would refuse: no undo step, ground changed
		map.doc.bus.edit_refused.emit(title() + " stroke")
		return true
	if not panel.prepare():
		MapCallout.refuse(map, w, "No island to work on: File > New project makes one")
		return true
	var why: String = panel.paint_refusal() if ch is SurfaceChannel else ""
	if why != "":
		_post(Messages.WARNING, why)
		MapCallout.refuse(map, w, why)
		return true
	if ch is SurfaceChannel and (ch as SurfaceChannel).active == "":
		if not _offer_layer(map, w):
			_post(Messages.WARNING, "Add a paint layer first (the layer list of the Tool panel: pick a look, Add)")
		return true
	if ch is HeightChannel and mode == "terrain":
		(ch as HeightChannel).mode = BrushSets.SCULPT_KEYS.find(key) as HeightChannel.Mode
	ch.begin_stroke(mods, w)
	stroking = true
	_last = w
	_start = w
	_style = ch.stroke_style()
	_stroke_paints = not (mods["shift"] or mods["ctrl"])
	_stroke_blocked = Vector2.ZERO
	stroke_rect = panel.brush.dab_rect(w)
	if _style == "line":  # a ramp: nothing until the release
		map.queue_redraw()
		return true
	for d: Vector2 in panel.brush.begin(w):
		ch.dab(d, panel.brush)
		_note_blocked(d)
	if _style == "click":  # one click = one stroke
		_release(map)
	map.queue_redraw()
	return true


func _release(map: MapView) -> void:
	stroking = false
	var ch: BrushChannel = panel.channel(channel_id)
	if _style == "line":
		ch.line(_start, _last, panel.brush)
		stroke_rect = panel.brush.dab_rect(_start).merge(panel.brush.dab_rect(_last))
	_style = "drag"
	if panel.commit_stroke(ch, stroke_rect):
		_tell_blocked(map)
	status_changed.emit()
	map.queue_redraw()


# --- PN: paint that cannot grow (never a stroke that silently does nothing) -------------------

## What keeps the active paint layer from growing under a brush circle at `w` ({} for the other tools and while nothing is known).
func blocked(w: Vector2) -> Dictionary:
	if key != "paint" or panel == null or (stroking and not _stroke_paints):
		return {}
	var sc := panel.channel("ground") as SurfaceChannel
	if sc == null or sc.active == "":
		return {}
	return sc.blocked_under(w, panel.brush.radius, sc.active, SurfaceChannel.looks())


## Nothing to paint with yet: the usual looks as buttons, right where the user pressed (false: no map callout to offer them in).
func _offer_layer(map: MapView, w: Vector2) -> bool:
	var callout := MapCallout.of(map)
	if callout == null or panel.data_sets == null:
		return false
	var rows: Array = []
	for look: Array in [["forest", "Forest"], ["meadow", "Meadow"], ["rock", "Rock"]]:
		rows.append({"severity": "info", "text": "", "action": {"label": look[1], "call": func() -> void:
			panel.data_sets._add_layer(look[0])
			callout.close()}})
	rows[0]["text"] = "What do you want to paint?"
	rows.append({"severity": "info", "text": "", "action": {"label": "More looks...", "call": func() -> void:
		panel.show_looks()
		callout.close()}})
	callout.show_at(w, "Pick a ground first", rows)
	return true


func _note_blocked(d: Vector2) -> void:
	var b := blocked(d)
	if not b.is_empty():
		_stroke_blocked += Vector2(float(b["share"]), 1.0)


## A stroke of which (almost) nothing can grow says so where it was made, with the way out. The paint stays: it shows once the limit is gone.
func _tell_blocked(map: MapView) -> void:
	if not _stroke_paints or _stroke_blocked.y <= 0.0 or _stroke_blocked.x / _stroke_blocked.y < 0.9:
		return
	var callout := MapCallout.of(map)
	var b := blocked(_last)
	if callout == null or b.is_empty() or str(b["kind"]) == "":
		return
	var sc := panel.channel("ground") as SurfaceChannel
	var pid := sc.active
	var doc: Document = map.doc
	var nm := doc.display_name(pid)
	var row := {"severity": "warning", "text": "This spot is %s." % b["text"]}
	var fix := SurfaceChannel.without_limit(doc, pid, str(b["kind"]), SurfaceChannel.looks())
	if not fix.is_empty():
		row["text"] += " Your paint is kept, it only does not show in the game."
		row["action"] = {"label": SurfaceChannel.allow_label(str(b["kind"])),
			"call": func() -> void:
				if doc.has_entity(pid):
					doc.execute(Commands.SetProperty.new(pid, fix[0], fix[1]))
				callout.close()
				map.queue_redraw()}
	callout.show_at(_last, "\"%s\" has no effect here" % nm, [row])


func _cancel(map: MapView) -> void:
	stroking = false
	panel.channel(channel_id).cancel_stroke()
	_post(Messages.INFO, "Stroke cancelled")
	map.queue_redraw()


func draw(map: MapView) -> void:
	if panel == null:
		return
	if stamp_input != null:
		stamp_input.draw(map)
		return
	if not _has_cursor:
		return
	var c := map.world_to_screen(_cursor)
	var r: float = panel.brush.radius * map.scale_px
	var inner: float = r * (1.0 - panel.brush.falloff)
	var stuck := blocked_tag()
	map.draw_arc(c, r, 0, TAU, 64, EditorTheme.color("warn") if stuck != "" else Color(1, 1, 1, 0.9), 2.5 if stuck != "" else 1.5, true)
	var callout := MapCallout.of(map)
	var tag := stuck if stuck != "" else sculpt_tag()
	CursorTag.put(map, c + Vector2(0.0, r + 8.0), tag if callout == null or not callout.is_open() else "", stuck != "")  # (the callout says it, with more)
	if inner > 2.0 and inner < r - 1.0:
		map.draw_arc(c, inner, 0, TAU, 48, Color(1, 1, 1, 0.45), 1.0, true)
	if stroking and _style == "line":  # BR2 ramp: the slope's axis and its width
		var a := map.world_to_screen(_start)
		map.draw_line(a, c, Color(1, 1, 1, 0.35), maxf(2.0, 2.0 * r))
		map.draw_line(a, c, Color(1, 1, 1, 0.9), 1.5)
	map.draw_line(c - Vector2(4, 0), c + Vector2(4, 0), Color(1, 1, 1, 0.8))
	map.draw_line(c - Vector2(0, 4), c + Vector2(0, 4), Color(1, 1, 1, 0.8))


## The brush's value tag where the layer cannot grow on (most of) the circle, "" elsewhere.
func blocked_tag() -> String:
	var b := blocked(_cursor) if _has_cursor else {}
	return "No effect here: %s" % b["text"] if float(b.get("share", 0.0)) >= 0.5 else ""


## Over 3D-sculpted ground: where on it the layer grows (the map knows where the rock is, not how steep it is), "" elsewhere.
func sculpt_tag() -> String:
	var sc := panel.channel("ground") as SurfaceChannel if key == "paint" and panel != null and _has_cursor else null
	if sc == null or sc.active == "" or sc._doc == null or not sc._doc.has_entity(sc.active) or not sc.on_sculpt(_cursor):
		return ""
	var most := SurfaceChannel.limit_of(sc._doc, sc.active, "slope", SurfaceChannel.looks()).y
	return "Sculpted ground: grows on top, where it is flatter than %d° (the layer's Slopes)" % roundi(most) if most < 90.0 else "Sculpted ground: covers its top and sides"
