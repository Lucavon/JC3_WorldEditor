class_name GameSculpt3d
extends Node
## S3D-E: the 3D sculpt controls in their homes (docs/ui-guidelines.md §1, §5). Shown only while a game is connected, in the violet group of the
## toolbar after Level design / Live: a "3D sculpt" toggle (sculpt mode in the game) + ▾ (the tool row: tool, radius, strength, falloff, "Clear 3D
## sculpt in region...", "Bake 3D sculpt now", a state line). Every control is an action (`game.sculpt3d`, `game.sculpt3d_tool.<id>`,
## `sculpt3d.clear_region`, `sculpt3d.bake_now`; the Game menu > 3D sculpt is their index; F3 finds them). The tool row is mirrored with the game: a
## change here goes out as one `s3d set` line, a change in the game (a key, the wheel) arrives as a `state` event and moves the controls. The regions
## show on the map as the layer View > Map layers > 3D sculpt (Sculpt3dLayer). The state itself is LiveSculpt3d (core/live_sculpt3d.gd).
## GameControls makes this node (one line at the end of its setup).

const RADIUS_DEF := {"min": LiveSculpt3d.RADIUS_MIN, "max": LiveSculpt3d.RADIUS_MAX, "hard_min": LiveSculpt3d.RADIUS_HARD_MIN, "unit": "m",
	"limit": "the game's brush wheel goes from 0.5 to 64 m (it warns past that)"}
const PAINT_RADIUS_DEF := {"min": 2.0, "max": 128.0, "hard_min": 1.0, "unit": "m",
	"limit": "the game's Paint brush goes from 2 to 128 m by the wheel (the paint has one value every 2 m)"}
const STRENGTH_DEF := {"min": 0.02, "max": LiveSculpt3d.STRENGTH_MAX, "hard_min": LiveSculpt3d.STRENGTH_HARD_MIN, "percent": true,
	"limit": "the game's brush is made for 2 to 100 % (it warns past that)"}

var ctx: EditorContext
var shell: Shell
var map: MapView
var controls: GameControls
var svc: LiveSculpt3d
var btn: Button
var more: Button
var pop: ActionPopover
var tool_combo: OptionButton
var radius_slider: ValueSlider
var strength_slider: ValueSlider


## Makes the node as a child of `controls` (null service = no map / no link: nothing to show).
static func install(p_ctx: EditorContext, p_shell: Shell, p_map: MapView, p_controls: GameControls) -> GameSculpt3d:
	if p_map.game_overlay == null or p_map.game_overlay.sculpt3d == null:
		return null
	var g := GameSculpt3d.new()
	g.name = "sculpt3d_controls"
	p_controls.add_child(g)
	g.setup(p_ctx, p_shell, p_map, p_controls)
	return g


func setup(p_ctx: EditorContext, p_shell: Shell, p_map: MapView, p_controls: GameControls) -> void:
	ctx = p_ctx
	shell = p_shell
	map = p_map
	controls = p_controls
	svc = map.game_overlay.sculpt3d
	_register_keys()
	_bind_actions()
	_build_popover()
	_build_toolbar()
	_build_menus()
	svc.changed.connect(_on_changed)
	shell.add_hint_provider(hints, true)
	_on_changed()


func _register_keys() -> void:
	var rows: Array = [["game.sculpt3d", "3D sculpt: sculpt the ground in the game (tunnels, caves, overhangs)"],
		["game.sculpt3d_options", "3D sculpt options (tool, radius, strength)"], ["game.sculpt3d_inverse", "3D sculpt: the inverse of the tool (Ctrl in the game)"],
		["sculpt3d.clear_region", "Clear the 3D sculpt in a region you drag on the map"], ["sculpt3d.bake_now", "Bake the 3D sculpt into the terrain files now"]]
	for t: Array in LiveSculpt3d.TOOLS:
		rows.append(["game.sculpt3d_tool." + t[0], "3D sculpt tool: %s" % str(t[1]).to_lower()])
	for f: Array in LiveSculpt3d.FALLOFFS:
		rows.append(["game.sculpt3d_falloff." + f[0], "3D sculpt falloff: %s" % str(f[1]).to_lower()])
	for k: Array in rows:
		if not ctx.shortcuts.has_action(k[0]):
			ctx.shortcuts.register(k[0], k[1], [], Shortcuts.GAME if str(k[0]).begins_with("game.") else Shortcuts.GLOBAL)


func _bind_actions() -> void:
	var need := func() -> String: return svc.reason()
	shell.bind_action("game.sculpt3d", func() -> void: svc.set_on(not svc.on), {"label": "3D sculpt", "icon": "sculpt3d", "available": need,
		"checked": func() -> bool: return svc.on,
		"keywords": ["tunnel", "cave", "overhang", "dig", "carve", "terrain", "sculpt", "3d"],
		"tooltip": "Sculpt the ground in the game in 3D: tunnels, caves, overhangs, arches. Drag on the terrain; every stroke is one undo step here " +
			"(Ctrl+Z in either window), stored in the project and baked into the terrain by the build. Off: the game goes back to normal controls"})
	shell.bind_action("game.sculpt3d_options", func() -> void: pop.open_at(more), {"label": "3D sculpt options...", "available": func() -> String: return "" if _connected() else svc.reason(),
		"tooltip": "The tool, brush radius, strength and falloff, clear a region, bake"})
	for t: Array in LiveSculpt3d.TOOLS:
		var id: String = t[0]
		shell.bind_action("game.sculpt3d_tool." + id, func() -> void: svc.set_tool(id), {"label": t[1], "tooltip": t[2],
			"checked": func() -> bool: return svc.tool == id, "keywords": ["3d sculpt", "tool"]})
	shell.bind_action("game.sculpt3d_inverse", func() -> void: svc.set_inverse(not svc.inv), {"label": "Inverse", "checked": func() -> bool: return svc.inv,
		"keywords": ["3d sculpt", "ctrl", "opposite"],
		"tooltip": "Flips the tool, like holding Ctrl in the game: extrude ⇄ dig, inflate ⇄ deflate, pinch → crease, tunnel ⇄ fill (a bore of rock), paint ⇄ erase"})
	for f: Array in LiveSculpt3d.FALLOFFS:
		var fid: String = f[0]
		shell.bind_action("game.sculpt3d_falloff." + fid, func() -> void: svc.set_falloff(fid), {"label": f[1], "checked": func() -> bool: return svc.falloff == fid,
			"keywords": ["3d sculpt", "falloff", "edge"], "tooltip": "How the brush fades towards its edge: %s (F in the game cycles them)" % str(f[1]).to_lower()})
	shell.bind_action("sculpt3d.clear_region", _start_clear, {"label": "Clear 3D sculpt in region...", "keywords": ["remove", "reset", "tunnel", "cave", "3d sculpt"],
		"available": func() -> String: return "" if svc.stroke_count() > 0 else "Nothing sculpted yet: drag on the terrain in the game with 3D sculpt on",
		"tooltip": "Drag a rectangle on the map: every 3D sculpt stroke that touches it is taken out, whole (one undo step; the game follows)"})
	shell.bind_action("sculpt3d.bake_now", _bake, {"label": "Bake 3D sculpt now", "keywords": ["build", "settle", "files", "patches", "3d sculpt"],
		"available": func() -> String: return svc.bake_reason(),
		"tooltip": "Builds the 3D sculpt into the terrain files now (ground patches, collision, plants, navmesh) instead of waiting: with the game and " +
			"Live terrain on, the changed patches reload in the game; otherwise a normal build runs"})


func _connected() -> bool:
	return svc.connected()


func _start_clear() -> void:
	map.set_tool(Sculpt3dRegionTool.make("Drag a rectangle over the 3D sculpt to clear", func(r: Rect2) -> void:
		var n := svc.clear_region(r)
		if n > 0:
			ctx.messages.post(Messages.INFO, "Cleared %d 3D sculpt stroke%s that touched that region (Ctrl+Z brings %s back)" % [n, "" if n == 1 else "s", "it" if n == 1 else "them"])))


func _bake() -> void:
	var how := svc.bake_now()
	match how:
		"settle":
			ctx.messages.post(Messages.INFO, "Baking the 3D sculpt: saved, built in the background, then the game reloads the changed patches")
		"build":
			ctx.messages.post(Messages.INFO, "Building the project with the 3D sculpt (no game running: nothing reloads)")
		_:
			ctx.messages.post(Messages.WARNING, "The 3D sculpt could not be baked: %s" % (svc.bake_reason() if svc.bake_reason() != "" else "a build or the game's start is already running (try again when it is done)"))


func _build_popover() -> void:
	pop = ActionPopover.new()
	pop.name = "sculpt3d_popover"
	pop.setup(ctx.actions)
	pop.add_title("3D sculpt")
	pop.add_line(func() -> String: return svc.chip_text(), func() -> String: return "warn" if svc.old_mod or svc.last_error != "" else "dim")
	pop.add_switch("game.sculpt3d")
	tool_combo = OptionButton.new()
	tool_combo.name = "tool"
	for t: Array in LiveSculpt3d.TOOLS:
		tool_combo.add_item(str(t[1]))
		tool_combo.set_item_metadata(tool_combo.item_count - 1, t[0])
		tool_combo.set_item_tooltip(tool_combo.item_count - 1, str(t[2]))
	tool_combo.item_selected.connect(func(i: int) -> void: svc.set_tool(str(tool_combo.get_item_metadata(i))))
	tool_combo.tooltip_text = "The sculpt tool; the same as the game's tool keys (the game's choice shows here too)"
	pop.add_control("Tool", tool_combo)
	radius_slider = _slider("Radius", RADIUS_DEF, 0.5, true, func(v: float) -> void: svc.set_radius(v),
		"Brush radius in the game (the mouse wheel there changes it too). Type any value")
	strength_slider = _slider("Strength", STRENGTH_DEF, 0.01, false, func(v: float) -> void: svc.set_strength(v),
		"How much one stroke moves the surface (Paint: how much of the layer one pass lays on)")
	pop.add_choice("Falloff", LiveSculpt3d.FALLOFFS.map(func(f: Array) -> String: return "game.sculpt3d_falloff." + f[0]))
	pop.add_switch("game.sculpt3d_inverse")
	pop.add_line(func() -> String: return paint_line(), func() -> String: return "dim")
	pop.add_separator()
	pop.add_action("sculpt3d.clear_region")
	pop.add_action("sculpt3d.bake_now")
	pop.add_line(func() -> String: return project_line(), func() -> String: return "dim")


func _slider(label: String, def: Dictionary, step: float, exp: bool, cb: Callable, tip: String) -> ValueSlider:
	var s := ValueSlider.new()
	s.min_value = float(def["min"])
	s.max_value = float(def["max"])
	s.step = step
	s.exp_edit = exp
	s.percent = bool(def.get("percent", false))
	s.unit = str(def.get("unit", ""))
	s.limits = def
	s.tooltip_text = tip
	s.value_changed.connect(cb)
	pop.add_control(label, s)
	return s


## With the Paint tool, for the popover: what it paints ("" with the other tools: no line).
func paint_line() -> String:
	return "Paints: %s (pick another in the game's list or in Paint mode)" % svc.paint.target_name() if svc.tool == LiveSculpt3d.PAINT else ""


## What the project holds, for the popover: "5 strokes in the project (saved)".
func project_line() -> String:
	var n := svc.stroke_count()
	if n == 0:
		return "Nothing sculpted in this project yet"
	return "%d stroke%s in the project (%s)" % [n, "" if n == 1 else "s", "not saved yet" if svc.any_unsaved() else "saved"]


func _build_toolbar() -> void:
	var on := controls.connected
	btn = Button.new()
	btn.name = "sculpt3d"
	btn.text = "3D sculpt"
	btn.icon = EditorIcons.icon("sculpt3d", EditorIcons.SIZE)
	btn.toggle_mode = true
	controls._violet(btn)
	btn.pressed.connect(func() -> void: ctx.actions.run("game.sculpt3d"))
	shell.add_toolbar_item(btn, 2, "game.sculpt3d", on)
	btn.set_meta("label_priority", 3)
	shell.register_action_button("game.sculpt3d", btn)
	more = Button.new()
	more.name = "sculpt3d_options"
	more.icon = EditorIcons.icon("arrow_down", EditorIcons.SIZE_SMALL)
	controls._violet(more)
	more.pressed.connect(func() -> void: ctx.actions.run("game.sculpt3d_options"))
	shell.add_toolbar_item(more, 2, "game.sculpt3d_options", on)
	more.add_child(pop)  # (the theme reaches a popup through its Control parent)
	shell.register_action_button("game.sculpt3d_options", more)


func _build_menus() -> void:
	shell.add_action_item("Game", "3D sculpt", "game.sculpt3d")
	shell.add_action_item("Game/3D sculpt", "Options...", "game.sculpt3d_options")
	for t: Array in LiveSculpt3d.TOOLS:
		shell.add_action_item("Game/3D sculpt/Tool", t[1], "game.sculpt3d_tool." + t[0])
	shell.add_action_item("Game/3D sculpt", "Inverse", "game.sculpt3d_inverse")
	for f: Array in LiveSculpt3d.FALLOFFS:
		shell.add_action_item("Game/3D sculpt/Falloff", f[1], "game.sculpt3d_falloff." + f[0])
	shell.add_action_item("Game/3D sculpt", "Clear 3D sculpt in region...", "sculpt3d.clear_region")
	shell.add_action_item("Game/3D sculpt", "Bake 3D sculpt now", "sculpt3d.bake_now")


## Runs on every change of the service: the controls show the game's tool row; the state problem of an old mod; the actions re-read.
func _on_changed() -> void:
	var at := -1
	for i in tool_combo.item_count:
		if tool_combo.get_item_metadata(i) == svc.tool:
			at = i
	if at < 0:  # a tool the game has and this list does not: shown under its own name
		tool_combo.add_item(svc.tool_label())
		tool_combo.set_item_metadata(tool_combo.item_count - 1, svc.tool)
		at = tool_combo.item_count - 1
	tool_combo.select(at)
	var def: Dictionary = PAINT_RADIUS_DEF if svc.tool == LiveSculpt3d.PAINT else RADIUS_DEF
	radius_slider.limits = def
	radius_slider.min_value = float(def["min"])
	radius_slider.max_value = float(def["max"])
	radius_slider.set_value_no_signal(svc.radius)
	strength_slider.set_value_no_signal(svc.strength)
	var items: Array = []
	if svc.connected() and svc.old_mod:
		items.append({"severity": "warning", "text": "The game's mod has no 3D sculpt yet: ▶ Play installs the current mod"})
	items.append_array(svc.store_problems())
	ctx.messages.set_problems("sculpt3d", items)
	ctx.actions.notify()
	shell.refresh_hints()


func hints() -> String:
	if not svc.connected() or not svc.on:
		return ""
	return "3D sculpt: drag in the game · wheel radius · Ctrl inverse · Ctrl+Z undo"
