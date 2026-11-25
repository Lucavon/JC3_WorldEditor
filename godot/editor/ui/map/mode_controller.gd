class_name ModeController
extends RefCounted
## UI-4: the editor's modes in the frame (docs/work-plans/ui-redesign.md §4.3 / §4.4): the segmented mode switch in the main toolbar
## (Objects · Terrain · Paint · Scatter; icons stay, labels go only when the bar really overflows), the mode actions with Shift+1..4,
## the Tools menu (the modes, then one submenu per mode with its palette tools and keys), and the two-way tie between modes and tools:
## activating a tool of another mode (palette, key, menu, a feature) enters that mode; entering a mode activates its last tool. The mode
## itself is ctx.modes (core/editor_modes.gd); the shell shows the mode's palette items and panel tabs (Shell.apply_mode).

var ctx: EditorContext
var shell: Shell
var tools  ## the map's ToolManager (bind_tools)
var buttons: Dictionary = {}  ## mode id -> its toolbar Button
var _syncing := false


## The toolbar segment and the mode actions (call where the segment belongs in the toolbar: after Undo / Redo).
func setup(p_ctx: EditorContext, p_shell: Shell) -> void:
	ctx = p_ctx
	shell = p_shell
	for m: Dictionary in EditorModes.MODES:
		var id: String = m["id"]
		var act := "mode." + id
		if ctx.shortcuts != null and not ctx.shortcuts.has_action(act):
			ctx.shortcuts.register(act, "%s mode: %s" % [m["label"], m["help"]], [m["key"]], Shortcuts.GLOBAL)
		shell.bind_action(act, ctx.modes.set_mode.bind(id), {"label": str(m["label"]), "icon": str(m["icon"]), "tooltip": "%s mode: %s" % [m["label"], m["help"]],
			"checked": func() -> bool: return ctx.modes.current == id, "keywords": ["mode", str(m["label"]).to_lower()]})
		var b := Button.new()
		b.name = "mode_" + id
		b.text = str(m["label"])
		b.icon = EditorIcons.icon(str(m["icon"]))
		b.theme_type_variation = "FlatButton"
		b.toggle_mode = true
		b.focus_mode = Control.FOCUS_NONE
		b.pressed.connect(func() -> void: shell.run_action(act))
		shell.bar.add_item(b, 1, act, 3)
		shell.register_action_button(act, b)
		buttons[id] = b
		shell.add_action_item("Tools", str(m["label"]), act)
	shell.menus.add_separator("Tools")
	for m: Dictionary in EditorModes.MODES:
		shell.menus.popup(_menu_of(str(m["id"])))  # filled by fill_tools_menu once every tool is registered
	shell.bind_action("tool.popup", show_tool_popup, {"label": "Tool popup", "keywords": ["tools", "pie", "quick menu"],
		"tooltip": "The current mode's tools as a small menu at the mouse"})
	shell.add_action_item("Tools", "Tool popup", "tool.popup")


## UI-9 (plan §9, Blender's Shift+Space): the current mode's palette tools as a menu at the mouse.
func show_tool_popup() -> void:
	const PATH := "@tool_popup"
	if not shell.menus.has_menu(PATH):
		var pm := PopupMenu.new()
		pm.name = "tool_popup"
		shell.add_child(pm)
		shell.menus.register_popup(PATH, pm)
	shell.menus.clear(PATH)
	for act: String in shell.palette_actions(ctx.modes.current) + shell.palette_actions(""):
		shell.add_action_item(PATH, ctx.actions.label(act), act)
	var pop := shell.menus.popup(PATH)
	shell.menus.refresh(pop)
	pop.position = Vector2i(shell.get_viewport().get_mouse_position()) + (shell.get_window().position if not shell.get_window().gui_embed_subwindows else Vector2i.ZERO)
	pop.reset_size()
	pop.popup()


static func _menu_of(mode: String) -> String:
	return "Tools/%s tools" % EditorModes.info(mode)["label"]


## The tie between modes and tools (the map's ToolManager): its tool keys go by mode, a tool activates its mode, a mode its last tool.
func bind_tools(p_tools) -> void:
	tools = p_tools
	tools.modes = ctx.modes
	tools.tool_changed.connect(_on_tool_changed)
	ctx.modes.mode_changed.connect(_on_mode_changed)


func _on_tool_changed(_id: String) -> void:
	var t: MapTool = tools.active
	if t.mode == "" or not EditorModes.is_mode(t.mode):
		return
	if t.mode != ctx.modes.current:
		_syncing = true
		ctx.modes.set_mode(t.mode)
		_syncing = false
	if tools.registered_ids().has(t.id):
		ctx.modes.note_tool(t.mode, t.id)
	ctx.actions.notify()


func _on_mode_changed(mode: String) -> void:
	ctx.actions.notify()
	if _syncing or tools == null or tools.active.mode == mode:
		return
	enter(mode)


## Activates the mode's last tool (its default when that one is gone; Objects falls back to Select).
func enter(mode: String) -> void:
	if not tools.set_tool_by_id(ctx.modes.last_tool(mode)):
		var own: Array = tools.tools_of(mode)
		if own.is_empty():
			tools.reset()
		else:
			tools.set_tool(own[0])


## Applies the remembered mode at start (the shell already shows its palette and tabs).
func start() -> void:
	shell.apply_mode(ctx.modes.current)
	if tools != null and tools.active.mode != ctx.modes.current:
		enter(ctx.modes.current)


## Tools menu: one submenu per mode with the tools of its palette (and their keys). Call after every tool and palette item exists.
func fill_tools_menu() -> void:
	for m: Dictionary in EditorModes.MODES:
		var path := _menu_of(str(m["id"]))
		shell.menus.clear(path)
		for act: String in shell.palette_actions(str(m["id"])):
			shell.add_action_item(path, ctx.actions.label(act), act)
