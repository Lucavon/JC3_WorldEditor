extends Control
## The editor's entry point: loads the project, builds the EditorContext and the Shell (docks, menus, status bar) and wires the
## features into them (A2). Layout and key handling live in ui/shell/*; this file only connects things.

var loader := ProjectLoader.create()
var doc: Document
var wm: WindowManager
var ctx: EditorContext
var shell: Shell
var map: MapView
var tree: EntityTree
var outliner: OutlinerPanel  # UI-7: the Outliner tab (filter + tree + context menu)
var status: Label  ## the shell's status line
var cursor_label: Label
var undo_btn: Button
var redo_btn: Button
var save_path := ""
var inspector: Inspector  # I1: right dock, the selection's properties
var history_panel: HistoryPanel  # A3: Edit > History, a tab of the left dock
var palette: AssetsPanel  # E3 / UI-6: the Assets panel of Objects mode (Add palette + model browser + search, merged; tab "add")
var build_play: BuildPlay
var mode_ctl: ModeController  # UI-4: the mode switch, mode keys, Tools menu, the tie between modes and tools


var _title_base := ""
var _title_dirty := false
var _close_dialog: ConfirmationDialog


func _ready() -> void:
	SessionLog.start()  # F5: this session's own log (user://logs/session-*.log): engine messages, errors with backtraces, the live chain; a headless run writes none
	save_path = Engine.get_meta(BuildPlay.OPEN_META, loader.default_path())  # Project > Open/New reloads the scene with this set
	var wanted := save_path
	doc = loader.load_project(save_path) if save_path != "" else null
	var refused: String = loader.why
	get_tree().set_auto_accept_quit(false)  # U1: closing the window asks first when there are unsaved changes (_notification)
	if doc == null:
		if save_path != "":
			push_warning("could not load %s, using the stub test project" % save_path)
		save_path = ""
		loader = StubProjectLoader.new()
		doc = loader.make_test_project()
	SessionLog.trace("session", "project %s" % (save_path if save_path != "" else "(none: the stub project)"))
	wm = WindowManager.new()
	wm.setup(doc, self)
	add_child(wm)
	_make_context()
	EditorTheme.apply(get_window(), ctx.prefs.interface_scale())  # UI-0: one theme for every window, the Interface scale
	ctx.prefs.changed.connect(func(names: Array) -> void:
		if names.is_empty() or names.has("interface_scale"):
			EditorTheme.set_scale(get_window(), ctx.prefs.interface_scale()))
	_build_ui()
	add_child(TooltipWrap.new())  # U1: tooltips wrap at 420 px in every window
	wm.register_shell(get_window(), map.undo_scope)
	doc.bus.undo_changed.connect(func(_s): _update_buttons())
	ctx.selection.changed.connect(func(_p, _i): _update_buttons())  # the selection decides which section the Undo button speaks for
	doc.bus.undo_performed.connect(shell.say)
	doc.bus.history_trimmed.connect(func(scope: String, n: int) -> void:
		ctx.messages.post(Messages.INFO, "The undo history of %s dropped its %d oldest steps (limit %d steps / %d MB)" % [
			doc.scope_label(scope), n, doc.history_max_steps, doc.history_max_bytes / 1048576]))
	_update_buttons()
	_load_detail_map()
	_focus_first_layer.call_deferred()
	_title_base = "JC3 Map Editor - " + str(doc.meta.get("project", {}).get("name", "stub project"))
	get_window().title = _title_base
	_close_dialog = ConfirmationDialog.new()
	_close_dialog.title = "Unsaved changes"
	_close_dialog.ok_button_text = "Save and quit"
	_close_dialog.cancel_button_text = "Cancel"
	_close_dialog.add_button("Discard and quit", true, "discard")
	_close_dialog.confirmed.connect(func() -> void:
		_save()
		if not doc.dirty:
			get_tree().quit())
	_close_dialog.custom_action.connect(func(_a: StringName) -> void: get_tree().quit())
	add_child(_close_dialog)
	if save_path == "" and DisplayServer.get_name() != "headless":
		build_play.show_start.call_deferred()  # no project to open: a start screen (New / Open / Recent)
		if wanted != "" and not JC3ProjLoader.format_status(wanted).is_empty():
			build_play.request_open.call_deferred(wanted)  # UP-5: the last project is in another format (after an update): offer to convert it
		elif refused != "":
			ctx.messages.post(Messages.ERROR, "Cannot open %s: %s" % [wanted.get_file().get_basename(), refused])


## The one EditorContext: document, the single game link and runner, the shortcut table, project paths.
func _make_context() -> void:
	ctx = EditorContext.new()
	ctx.doc = doc
	ctx.selection = Selection.new()
	ctx.selection.bind(doc)
	ctx.shortcuts = Shortcuts.new()
	if Engine.has_meta("jc3_shortcuts_path") or DisplayServer.get_name() != "headless":  # the user's own keys (not in headless suites)
		ctx.shortcuts.load_overrides(str(Engine.get_meta("jc3_shortcuts_path", Shortcuts.OVERRIDES_FILE)))
	ctx.prefs = EditorPrefs.new(str(Engine.get_meta("jc3_prefs_path", EditorPrefs.DEFAULT_PATH)))  # drivers / tests point it elsewhere
	if DisplayServer.get_name() != "headless":  # UI-12: the palette shows tool names for the first project (until the user decides)
		ctx.prefs.dynamic_defaults["palette_names"] = RecentProjects.load_list().size() <= 1
	ctx.tool_settings = ToolSettings.new()
	ctx.messages = Messages.new()
	ctx.validator = Validator.new()  # R3-a: project-state problems (schema rules + the editor's checks, registered in _build_ui)
	ctx.validator.bind(doc)
	SchemaRules.register_all(ctx.validator)
	BorderOverlap.register_all(ctx.validator)
	ctx.messages.attach_validator(ctx.validator)
	doc.bus.entity_changed.connect(func(i: String, _p: Array) -> void: ctx.messages.touch(i))  # the last build's rows of an edited entity: stale
	ctx.modes = EditorModes.new()  # UI-4: remembered per project (not in headless suites unless they ask, like the prefs)
	if Engine.has_meta("jc3_modes_path"):
		ctx.modes.path = str(Engine.get_meta("jc3_modes_path"))
	if DisplayServer.get_name() != "headless" or Engine.has_meta("jc3_modes_path"):
		ctx.modes.use_project(save_path)
	ctx.link = GameLink.new()
	add_child(ctx.link)
	ctx.runner = BuildRunner.new()
	add_child(ctx.runner)
	ctx.set_project(save_path)
	wm.shortcuts = ctx.shortcuts
	wm.ctx = ctx  # R3-g: pop-up Inspectors share the editor's context


func _build_ui() -> void:
	shell = Shell.new()
	add_child(shell)
	shell.setup(ctx)
	status = shell.status
	cursor_label = shell.cursor_label
	if DisplayServer.get_name() != "headless":
		get_window().min_size = Shell.MIN_WINDOW  # UI-1a: below this the layout is not supported (plan §8)
	SectionRules.register_all(ctx.validator)  # R3-a: the Inspector sections' checks (settlement chaos, population ...) as rules
	EventTargets.register(ctx.validator)  # R3-i: a vanilla event target in an event list is a warning
	InspectorWidgets.register("event_list", "res://ui/inspector/event_list_widget.gd")  # R3-i: event chips + picker
	InspectorWidgets.register("chaos_object", "res://ui/inspector/chaos_object_widget.gd")  # R3-j: the chaos field, no JSON
	InspectorWidgets.register("lamp_style", "res://ui/inspector/lamp_style_widget.gd")  # S3D-L: a road's street lights: style + presets
	InspectorWidgets.register("climate_zones", "res://ui/inspector/climate_zones_widget.gd")  # terrain.climate
	InspectorWidgets.register("ground_palette", "res://ui/inspector/ground_palette_widget.gd")  # terrain.palette (Schemas.EDITOR_WIDGETS)
	InspectorWidgets.register("dial_list", "res://ui/inspector/dial_list_widget.gd")  # detail_zone.dials: a form, no JSON
	InspectorWidgets.register("property_values", "res://ui/inspector/property_values_widget.gd")  # edit.values: a form, no JSON
	FixActions.install(ctx, shell)  # R3: the fixes problems offer (Create region around it, Add chaos objects...)
	FixActions.install_transform(ctx, shell)  # R3-c: bake / reset stored transform parts, rotate / move a border
	_register_actions()
	_build_menus()
	_build_toolbar()

	tree = EntityTree.new()
	tree.setup(doc, ctx.selection)
	tree.properties_requested.connect(func(id: String) -> void: wm.open_properties(id))
	map = MapView.new()
	map.setup(doc, ctx)
	var climate_layer := ClimateLayer.new(ctx)  # CZ2e: the climate zones, Layers ▾ > Climate zones
	map.add_layer(climate_layer)
	shell.add_legend_provider(func() -> Array: return ClimateZones.legend_rows() if climate_layer.visible else [])
	map.add_layer(ProblemLayer.new(ctx.validator))  # R3-b: problem badges, errors dashed
	ctx.validator.changed.connect(map.queue_redraw)
	MapCallout.install(ctx, map)  # R3-b: feedback of map actions at their point
	_build_layer_menu()
	shell.menus.popup("View/Detail map")  # filled by _load_detail_map (after a build: its dials)
	_build_snap_controls()
	map.world_cursor.connect(_on_world_cursor)
	map.open_properties_requested.connect(func(id: String) -> void: wm.open_properties(id))
	map.tools.tool_changed.connect(func(_id: String) -> void: _show_tool_hints())
	shell.set_centre(map)
	_show_tool_hints()
	palette = AssetsPanel.new()
	shell.add_tab("mode", "add", "Assets", palette, "", false, "add")  # (it scrolls its pages and tool sections itself)  # UI-6: Objects mode's panel (plan §4.7)
	BrushPanel.new().install(ctx)  # F1b / UI-4: the Tool tab of the Terrain / Paint / Scatter modes, their brush tools, the relief layer
	var tsb := ToolSettingsBar.new()  # UI-3 bar: the active tool's settings while the mode panel is collapsed
	shell.set_settings_bar(tsb)
	tsb.setup(shell, map.tools)
	outliner = OutlinerPanel.new()
	outliner.setup(ctx, tree)
	shell.add_tab("right_top", "tree", "Outliner", outliner, "view.outliner", false, "outliner")
	shell.bind_action("view.outliner", outliner.focus, {"label": "Outliner", "tooltip": "Show the Outliner and its filter",
		"keywords": ["tree", "hierarchy", "filter", "find"]})  # UI-1a: Outliner | History above the Inspector (plan §4.8, Q2)
	history_panel = HistoryPanel.new()
	history_panel.setup(doc, map.undo_scope)
	shell.bind_action("edit.history", func() -> void: shell.show_tab("history"), {"label": "History", "tooltip": "Show the undo history of every section"})
	shell.add_tab("right_top", "history", "History", history_panel, "edit.history", true, "history")
	inspector = Inspector.new()  # I1: the docked Inspector (right dock): follows the selection
	inspector.setup(ctx, func(id: String) -> void: wm.open_properties(id))
	shell.add_tab("right_bottom", "inspector", "Inspector", inspector, "", false, "info")
	shell.show_tab("tree")
	shell.show_tab("inspector")
	palette.setup(doc, map, (loader as JC3ProjLoader).manifest_path(doc).get_base_dir() if loader is JC3ProjLoader else "", ctx)  # MB: Models tab
	shell.set_tab_modes("add", ["objects"])  # UI-4 / UI-6: the Assets belong to Objects mode
	_transform_set()
	shell.menus.add_separator("Edit")
	shell.add_action_item("Edit", "History", "edit.history")
	shell.add_action_item("Edit", "Preferences...", "edit.preferences")
	shell.add_action_item("Edit", "Keyboard shortcuts...", "edit.key_bindings")
	shell.add_action_item("Edit", "Close gaps to neighbours", "edit.close_border_gaps")  # UF-7
	shell.add_action_item("Edit", "Trim border at its neighbour", "edit.trim_border_overlap")  # UF-6
	shell.add_action_item("Edit", "Bake border headings into their points", "transform.bake_all_headings")  # R3-Q4

	build_play = BuildPlay.new()  # E1: Project menu items, Build / Install / Play buttons, the Log dock tab
	add_child(build_play)
	build_play.setup(self, doc, map, ctx)
	shell.menus.add_separator("Game")
	shell.add_action_item("Game", "Pick from game", "game.pick")
	game_controls = GameControls.new()  # UI-8b: the live controls (violet group, Game camera, Map | Game, Drive here)
	add_child(game_controls)
	game_controls.setup(ctx, shell, map)
	view_3d = View3D.install(ctx, shell, map.game_overlay)  # S3D-V: the 3D view (View > 3D view, Ctrl+3)
	game_folder = GameFolderCheck.new()  # UF-3: other mods in the dropzone: a warning, in the background
	add_child(game_folder)
	game_folder.setup(ctx, shell)
	game_folder.start.call_deferred()
	build_play.runner.chain_finished.connect(func(_jobs: Array, _ok: bool) -> void: game_folder.start())
	shell.menus.add_separator("Window")
	shell.add_action_item("Window", "Shortcuts...", "help.shortcuts")
	shell.add_action_item("Window", "Reset layout", "view.reset_layout")
	shell.menus.add_separator("View")
	shell.add_action_item("View", "Mode panel", "view.mode_panel")
	shell.add_action_item("View", "Assets drawer", "view.assets_drawer")
	if ctx.actions.has_handler("find.focus"):
		shell.add_action_item("View", "Search the Assets", "find.focus")
	shell.add_action_item("View", "Snap to grid", "edit.snap_toggle")  # UI-9: every action has a menu item (also the header magnet)
	shell.add_action_item("Edit", "Properties...", "edit.properties")
	shell.add_action_item("View", "Reset layout", "view.reset_layout")
	_build_palette()
	mode_ctl.bind_tools(map.tools)
	mode_ctl.fill_tools_menu()
	for s: Array in BRUSH_STEPS:  # UI-9: the brush tools' keys as menu items (after the modes' tool lists)
		shell.add_action_item("Tools/Brush", s[1], s[0])
	mode_ctl.start()
	map.context_requested.connect(_map_context_menu)
	_empty_card()
	shell.problems_panel.located.connect(_locate_problem)
	inspector.locate_requested.connect(_locate_problem)
	if build_play.preflight != null:
		build_play.preflight.locate_requested.connect(_locate_problem)
	map.actions = ctx.actions
	map.backdrop.status_changed.connect(func(t: String) -> void:
		_backdrop_status.text = t
		_backdrop_status.visible = t != "")
	_backdrop_status = Label.new()
	_backdrop_status.theme_type_variation = "SmallLabel"
	_backdrop_status.visible = false
	shell.status_section("state").add_child(_backdrop_status)
	shell.status_section("state").move_child(_backdrop_status, 0)
	if map.game_overlay.get("terrain") != null:  # LT-5: the live edits settle by themselves (save + background --sync build + live install)
		map.game_overlay.terrain.settle_due.connect(func() -> void: build_play.settle_ctl.on_settle())
		map.game_overlay.terrain.building = func() -> bool: return build_play.runner.running  # RL-5 fixes: while a build chain runs, no live feed may reach the worker (it maps the build's files)
		ctx.settle_ctl = build_play.settle_ctl
		build_play.settle_ctl.watch(ctx.validator)  # RL-5 settle fix: the auto-settle does not start a build the road check already knows must fail
		if map.game_overlay.get("roads") != null:  # RL-5 fixes (P1): the live road / terrain state on the main screen while anything goes on, not only in the Live popover
			var live_status := LiveStatus.new()
			live_status.name = "live_status"
			shell.status_section("state").add_child(live_status)
			live_status.setup(map.game_overlay.roads, map.game_overlay.terrain)
	if bool((doc.meta.get("project", {}) as Dictionary).get("frozen", false)) and (DisplayServer.get_name() != "headless" or Engine.has_meta("jc3_enforce_frozen")):
		doc.frozen = true  # (headless suites edit hm_island in memory unless they ask for the real thing with the engine meta)
	if doc.frozen:
		_frozen_project()
	var turned := BorderOps.with_stored_heading(doc)  # R3-Q4: borders with a stored heading: offer the one-time bake
	if not turned.is_empty():
		ctx.messages.post(Messages.INFO, "%d border%s turned by a stored heading: bake into the points (Edit menu; the shapes stay)" % [
			turned.size(), " is" if turned.size() == 1 else "s are"], {"action": {"label": "Bake headings", "action": "transform.bake_all_headings"}})
	project_settings = ProjectSettingsDialog.new()  # File > Project settings... (plan §4.2)
	add_child(project_settings)
	project_settings.setup(ctx)
	shell.bind_action("file.project_settings", project_settings.open, {"label": "Project settings...",
		"tooltip": "The project's own settings: build folder, game world index, detail preset, read-only flag, and each layer's (cells, origin, vegetation ...)",
		"keywords": ["project", "settings", "frozen", "read-only", "build folder", "vegetation", "cells", "origin"]})
	doc.bus.project_changed.connect(_on_project_changed)


## A project.json setting changed (Project settings, its undo / redo): the build paths follow; the read-only flag turns the frozen UI on / off.
func _on_project_changed(key: String) -> void:
	ctx.set_project(str(ctx.project.get("dir", "")))
	if key == "frozen":
		if doc.frozen:
			_frozen_project()
		else:
			_frozen_off()


## FROZEN: read-only; every refused edit points at Save as copy. UI-2: the banner + a lock in the status bar + a Project problem; each
## refused edit is a warning toast with "Save as copy..." as its fix; only a user who ignores FROZEN_TOASTS toasts gets the dialog (once).
const FROZEN_TOASTS := 3


func _frozen_project() -> void:
	var fix := {"label": "Save as copy...", "call": build_play._show_copy}
	if _frozen_built:  # (turned on again from Project settings: the pieces exist)
		shell.set_banner("This project is frozen (read-only): changes are not applied. Work on a copy.", "Save as copy...", build_play._show_copy)
		shell.status_section("state").get_node("frozen_lock").visible = true
		ctx.messages.set_problems("project", [{"severity": "info", "text": "This project is frozen (read-only): edits are not applied", "action": fix}])
		return
	_frozen_built = true
	shell.set_banner("This project is frozen (read-only): changes are not applied. Work on a copy.", "Save as copy...", build_play._show_copy)
	var lock := TextureRect.new()
	lock.name = "frozen_lock"
	lock.texture = EditorIcons.icon("lock", EditorIcons.SIZE_SMALL, EditorTheme.color("warn"))
	lock.stretch_mode = TextureRect.STRETCH_KEEP_CENTERED
	lock.tooltip_text = "This project is frozen (read-only): Save as copy to work on it"
	shell.status_section("state").add_child(lock)
	ctx.messages.set_problems("project", [{"severity": "info", "text": "This project is frozen (read-only): edits are not applied", "action": fix}])
	var frozen_dlg := ConfirmationDialog.new()
	frozen_dlg.title = "Frozen project"
	frozen_dlg.ok_button_text = "Save as copy..."
	frozen_dlg.cancel_button_text = "Keep looking"
	frozen_dlg.confirmed.connect(build_play._show_copy)
	add_child(frozen_dlg)
	var refused := [0]
	doc.bus.edit_refused.connect(func(what: String) -> void:
		refused[0] += 1
		ctx.messages.post(Messages.WARNING, "Frozen project: \"%s\" was not applied" % what, {"action": fix, "source": "project"})
		if refused[0] == FROZEN_TOASTS + 1 and DisplayServer.get_name() != "headless":
			frozen_dlg.dialog_text = "This project is frozen (read-only), so \"%s\" was NOT applied, and nothing you do here can be undone or saved.

Save a copy and work on that?" % what
			frozen_dlg.popup_centered())


## Project settings switched the read-only flag off: no banner, lock or Project problem.
func _frozen_off() -> void:
	shell.set_banner("")
	var lock := shell.status_section("state").get_node_or_null("frozen_lock")
	if lock != null:
		lock.visible = false
	ctx.messages.clear("project")


## UI-2: a row of the Problems tab: select + frame the entity it names, else centre the map on its spot.
func _locate_problem(p: Dictionary) -> void:
	var eid := str(p.get("entity", ""))
	if eid != "" and doc.has_entity(eid):
		ctx.selection.set_single(eid)
		map.frame_selection()
	elif p.get("pos") is Vector2:
		map.focus_rect(Rect2(p["pos"] - Vector2.ONE * ErrorLayer.PIN_ZOOM_M * 0.5, Vector2.ONE * ErrorLayer.PIN_ZOOM_M))
	map.queue_redraw()


## Action id -> what it does. Keys (Shell), menu items and toolbar buttons all run these (UI-1a: ctx.actions, with availability reasons).
func _register_actions() -> void:
	var has_sel := func() -> String: return "" if not ctx.selection.is_empty() else "Nothing is selected"
	shell.bind_action("file.save", _save, {"label": "Save", "tooltip": "Save the project",
		"available": func() -> String: return "" if save_path != "" else "The stub project has no file: use File > Save as copy"})
	shell.bind_action("file.quit", func() -> void: _notification(NOTIFICATION_WM_CLOSE_REQUEST), {"label": "Quit"})
	shell.bind_action("edit.undo", func() -> void:  # keys: the WindowManager (window_input) already handles them
		wm.focus(WindowManager.SHELL)
		wm.undo_focused(), {"from_keys": false, "available": func() -> String:
			return "Nothing to undo" if map == null else ("" if doc.can_undo(map.undo_scope()) else doc.undo_label(map.undo_scope()))})
	shell.bind_action("edit.redo", func() -> void:
		wm.focus(WindowManager.SHELL)
		wm.redo_focused(), {"from_keys": false, "available": func() -> String:
			return "Nothing to redo" if map == null else ("" if doc.can_redo(map.undo_scope()) else doc.redo_label(map.undo_scope()))})
	shell.bind_action("edit.copy", func() -> void: SelectionOps.copy(doc, ctx.selection), {"available": has_sel})
	shell.bind_action("edit.paste", _paste)
	shell.bind_action("edit.duplicate", func() -> void: SelectionOps.duplicate_selection(doc, ctx.selection, map.scale_px), {"available": has_sel})
	shell.bind_action("edit.group", func() -> void: SelectionOps.group(doc, ctx.selection), {"available": has_sel})
	shell.bind_action("edit.ungroup", func() -> void: SelectionOps.ungroup(doc, ctx.selection), {"available": has_sel})
	shell.bind_action("edit.delete", _delete_selected, {"available": has_sel, "tooltip": "Delete the selection (children go with their parent)"})
	shell.bind_action("edit.select_all", func() -> void: SelectionOps.select_all(doc, ctx.selection))
	shell.bind_action("edit.select_in_view", func() -> void: SelectTool.select_in_rect(map, Rect2(Vector2.ZERO, map.size)))
	shell.bind_action("edit.deselect", func() -> void: ctx.selection.clear(), {"label": "Deselect", "available": has_sel})
	shell.bind_action("edit.properties", func() -> void: wm.open_properties(ctx.selection.primary), {"label": "Properties...",
		"tooltip": "Open the selection's properties in their own window", "available": has_sel})
	shell.bind_action("select.children", func() -> void: SelectionOps.select_children(doc, ctx.selection), {"label": "Select children",
		"available": func() -> String: return "" if SelectionOps.children_of_selection(doc, ctx.selection).size() > 0 else "The selection has no children"})
	shell.bind_action("select.parent", func() -> void: SelectionOps.select_parent(doc, ctx.selection), {"label": "Select parent",
		"available": func() -> String: return "" if SelectionOps.parents_of_selection(doc, ctx.selection).size() > 0 else "The selection has no parent group or building"})
	shell.bind_action("view.fit_world", func() -> void: map.fit_world(), {"label": "Fit world", "icon": "fit_world", "tooltip": "Show the whole world"})
	shell.bind_action("view.frame_selection", func() -> void: map.frame_selection(), {"label": "Frame selection", "icon": "frame_selection",
		"available": has_sel, "tooltip": "Zoom to the selection"})
	shell.bind_action("view.reset_layout", shell.reset_layout, {"label": "Reset layout", "tooltip": "Default panel widths"})
	shell.bind_action("tool.select", func() -> void: map.tools.reset(), {"label": "Select", "icon": "tool_select",
		"tooltip": "Select, move and turn things on the map (leave placing / drawing / brushing)"})
	_bind_tool_keys()
	shell.bind_action("edit.preferences", _show_preferences, {"label": "Preferences...", "keywords": ["settings", "interface scale", "options"]})
	shell.bind_action("edit.key_bindings", show_key_bindings, {"label": "Keyboard shortcuts...",
		"tooltip": "See and change the key of any action (kept for you)", "keywords": ["keys", "hotkeys", "bindings", "keyboard", "shortcuts"]})


## UI-9: the keys the active tool matches itself (the Select tool's nudge / turn, the brush tools' size / strength / falloff steps) are
## actions too, so menus and the command search reach them; from_keys false: the tool keeps handling the key.
const NUDGES := [["up", "north", KEY_UP], ["down", "south", KEY_DOWN], ["left", "west", KEY_LEFT], ["right", "east", KEY_RIGHT]]
const BRUSH_STEPS := [["brush.larger", "Brush larger"], ["brush.smaller", "Brush smaller"], ["brush.stronger", "Brush stronger"],
	["brush.weaker", "Brush weaker"], ["brush.harder", "Brush harder"], ["brush.softer", "Brush softer"]]


func _bind_tool_keys() -> void:
	var has_sel := func() -> String: return "" if not ctx.selection.is_empty() else "Nothing is selected"
	for n: Array in NUDGES:
		for big: bool in [false, true]:
			var code: int = n[2]
			var b := big
			shell.bind_action("edit.nudge_%s%s" % [n[0], "_big" if big else ""], func() -> void:
				SelectionOps.nudge(doc, ctx.selection, Snapping.nudge_delta(code, b, map.snap.step if map.snap.on else 1.0)),
				{"label": "Nudge %s%s" % [n[1], " ×10" if big else ""], "available": has_sel, "from_keys": false, "keywords": ["move", "arrow"]})
	shell.bind_action("edit.turn_left", func() -> void: SelectionOps.turn(doc, ctx.selection, 90.0), {"label": "Turn 90° anticlockwise",
		"available": has_sel, "from_keys": false, "keywords": ["rotate"]})
	shell.bind_action("edit.turn_right", func() -> void: SelectionOps.turn(doc, ctx.selection, -90.0), {"label": "Turn 90° clockwise",
		"available": has_sel, "from_keys": false, "keywords": ["rotate"]})
	for s: Array in BRUSH_STEPS:
		var id: String = s[0]
		shell.bind_action(id, func() -> void: map.tools.active.run_set_key(id), {"label": s[1], "from_keys": false,
			"keywords": ["brush", "size", "strength", "falloff"], "available": func() -> String:
				return "" if map != null and map.tools.active.has_set_key(id) else "Needs a brush tool (Terrain, Paint or Scatter mode)"})


## UI-1a: the menus of plan §4.2. Features add their own items (File: BuildPlay's New / Open / Recent / Save as copy; Add: the palette's
## kinds; Game / Build: BuildPlay; Window: one item per dock tab).
func _build_menus() -> void:
	var m := shell.menus
	for name_: String in ShellMenus.ORDER:
		m.add_menu(name_)
	shell.add_action_item("File", "Save", "file.save")
	m.add_separator("File")
	shell.add_action_item("Edit", "Undo", "edit.undo")
	shell.add_action_item("Edit", "Redo", "edit.redo")
	m.add_separator("Edit")
	shell.add_action_item("Edit", "Copy", "edit.copy")
	shell.add_action_item("Edit", "Paste", "edit.paste")
	shell.add_action_item("Edit", "Duplicate", "edit.duplicate")
	shell.add_action_item("Edit", "Delete", "edit.delete")
	m.add_separator("Edit")
	shell.add_action_item("Edit", "Group", "edit.group")
	shell.add_action_item("Edit", "Ungroup", "edit.ungroup")
	shell.add_action_item("Select", "Select all", "edit.select_all")
	shell.add_action_item("Select", "Select all in view", "edit.select_in_view")
	shell.add_action_item("Select", "Deselect", "edit.deselect")
	m.add_separator("Select")
	shell.add_action_item("Select", "Select children", "select.children")
	shell.add_action_item("Select", "Select parent", "select.parent")
	for n: Array in NUDGES:  # UI-9: the Select tool's keys as menu items
		shell.add_action_item("Edit/Move the selection", "Nudge %s" % n[1], "edit.nudge_" + n[0])
	for n: Array in NUDGES:
		shell.add_action_item("Edit/Move the selection", "Nudge %s ×10" % n[1], "edit.nudge_%s_big" % n[0])
	m.add_separator("Edit/Move the selection")
	shell.add_action_item("Edit/Move the selection", "Turn 90° anticlockwise", "edit.turn_left")
	shell.add_action_item("Edit/Move the selection", "Turn 90° clockwise", "edit.turn_right")
	m.add_separator("Select")
	shell.add_action_item("Select", "Frame selection", "view.frame_selection")
	shell.add_action_item("View", "Fit world", "view.fit_world")
	shell.add_action_item("View", "Frame selection", "view.frame_selection")
	m.add_separator("View")
	shell.add_action_item("Help", "Shortcuts...", "help.shortcuts")
	shell.bind_action("help.handbook", func() -> void:
		var dir := BuildRunner.workspace().path_join("docs/handbook")
		if not DirAccess.dir_exists_absolute(dir):
			ctx.messages.post(Messages.INFO, "The handbook is not part of this installation (docs/handbook)")
		elif DisplayServer.get_name() != "headless":
			OS.shell_open(dir), {"label": "Handbook", "tooltip": "Open the handbook folder (docs/handbook)"})
	shell.add_action_item("Help", "Handbook", "help.handbook")
	shell.menus.add_separator("Help")
	shell.add_action_item("Help", "Licences...", "help.licenses")


## UI-1a: the main toolbar (plan §4.3): Save / Undo / Redo as icons, then (right) Play and the game items BuildPlay adds. Delete, Fit world
## and Detail map left it (Edit menu / Delete key, View menu / Home, View > Detail map).
func _build_toolbar() -> void:
	shell.add_action_button("", "file.save", "", -1, "save", 1)
	undo_btn = shell.add_action_button("", "edit.undo", "", -1, "undo", 1)
	redo_btn = shell.add_action_button("", "edit.redo", "", -1, "redo", 1)
	mode_ctl = ModeController.new()  # UI-4: Objects · Terrain · Paint · Scatter (Shift+1..4)
	mode_ctl.setup(ctx, shell)
	shell.bar.add_spacer()


## SN: the grid-snap toggle and its step in the toolbar (key G toggles it too).
## UI-1b: the viewport header (plan §4.5): Layers ▾ (the shell's), Snap (magnet, G) + its step ▾, Frame selection, Fit world; the
## compass at the right end. Every item is an action, also in the View menu.
func _build_snap_controls() -> void:
	shell.bind_action("edit.snap_toggle", func() -> void: map.snap.set_grid(not map.snap.on), {"label": "Snap to grid", "icon": "snap",
		"tooltip": "Grid snap: moves land on the grid, yaw turns snap to 15° (Shift = free); arrow keys nudge one step",
		"checked": func() -> bool: return map.snap.on})
	shell.add_view_item("left", "edit.snap_toggle", "snap", 2)
	shell.bind_action("edit.snap_borders", func() -> void: map.snap.borders = not map.snap.borders, {"label": "Snap borders to neighbours", "keywords": ["province", "region", "gap", "shared border", "adjacent"],
		"tooltip": "A drawn or dragged border point lands on a neighbouring border within reach, and a point they share moves with both; Alt while doing it = not this time",
		"checked": func() -> bool: return map.snap.borders})
	shell.add_action_item("View", "Snap borders to neighbours", "edit.snap_borders")
	var step := MenuButton.new()
	step.flat = true
	step.tooltip_text = "Grid step"
	for v: float in Snapping.STEPS:
		var vv := v
		shell.menus.add_radio_item("View/Snap step", "%s m" % String.num(v), func() -> void: map.snap.set_grid(map.snap.on, vv),
			func() -> bool: return is_equal_approx(map.snap.step, vv))
	shell.menus.register_popup("@snap_step", step.get_popup())
	for v: float in Snapping.STEPS:
		var vv := v
		shell.menus.add_radio_item("@snap_step", "%s m" % String.num(v), func() -> void: map.snap.set_grid(map.snap.on, vv),
			func() -> bool: return is_equal_approx(map.snap.step, vv))
	step.text = "%s m" % String.num(map.snap.step)
	map.snap.changed.connect(func() -> void:
		step.text = "%s m" % String.num(map.snap.step)
		ctx.actions.notify()
		map.queue_redraw())
	shell.add_view_control("left", step, 3)
	shell.add_view_item("left", "view.frame_selection", "frame_selection", 2)
	shell.add_view_item("left", "view.fit_world", "fit_world", 2)
	var north := Label.new()
	north.text = "N ↑"
	north.theme_type_variation = "DimLabel"
	north.tooltip_text = "North is up (world -Z)"
	shell.add_view_control("right", north, 9)


## View > Map layers and the header's Layers ▾: one toggle action per backdrop and map layer (view.backdrop.<id>, view.layer.<id>), so
## both menus show the same state; Layers ▾ also holds the legend and the detail map.
func _build_layer_menu() -> void:
	shell.menus.add_separator(Shell.LAYERS_MENU, "Backdrop")
	for t: Array in MapBackdrop.TOGGLES:
		var key: String = t[0]
		var id := "view.backdrop." + key
		shell.bind_action(id, func() -> void: map.backdrop.set_layer(key, not bool(map.backdrop.show[key])), {"label": t[1], "tooltip": t[2],
			"checked": func() -> bool: return bool(map.backdrop.show[key]),
			"available": func() -> String:  # the vanilla map and roads are the vanilla world's: not part of a project with its own world
				return "" if map.backdrop.vanilla_world or key == "hillshade" else "This project has its own world: the vanilla map and roads do not apply to it"})
		shell.add_action_item("View/Map layers", t[1], id)
		shell.add_action_item(Shell.LAYERS_MENU, t[1], id)
	shell.menus.add_separator(Shell.LAYERS_MENU, "Map layers")
	for l: MapLayer in map.layers:
		if l.toggle_label() != "":
			var id := "view.layer." + l.id
			shell.bind_action(id, func() -> void:
				l.visible = not l.visible
				map.queue_redraw(), {"label": l.toggle_label(), "checked": func() -> bool: return l.visible})
			shell.add_action_item("View/Map layers", l.toggle_label(), id)
			shell.add_action_item(Shell.LAYERS_MENU, l.toggle_label(), id)
	shell.menus.add_separator(Shell.LAYERS_MENU)
	shell.menus.popup(Shell.LAYERS_MENU + "/Detail map")
	shell.add_layers_legend()
	shell.add_legend_provider(func() -> Array:
		var dl := map.detail_layer
		if dl.data == null or dl.dial == "":
			return []
		var rows: Array = [["## Detail map: " + dl.dial]]
		for v in dl.data.values(dl.dial):
			rows.append([str(v), dl.data.colour(dl.dial, v)])
		return rows)


var _prefs_dialog: PreferencesDialog
var project_settings: ProjectSettingsDialog
var _frozen_built := false
var game_controls: GameControls
var view_3d: View3D  ## S3D-V
var game_folder: GameFolderCheck
var _backdrop_status: Label
var _context_menu: PopupMenu


## UI-1b: the tool palette strip (plan §4.4): the Objects mode's tools (UI-4: the Terrain / Paint / Scatter tools are the BrushPanel's).
## Tools that only run while started elsewhere (Place, Draw, Bridge, Water level) are greyed with the reason.
func _build_palette() -> void:
	var active := func(tid: String) -> bool: return map.tools.active.id == tid
	shell.bind_action("tool.select", func() -> void: map.tools.reset(), {"checked": active.bind("select")})
	shell.bind_action("tool.place", func() -> void: shell.show_tab("add"), {"label": "Place", "icon": "tool_place", "checked": active.bind("place"),
		"tooltip": "Place what you picked in Add, one per click",
		"available": func() -> String: return "" if map.tools.active.id == "place" else "Pick a kind in Add (or the Add menu) to start placing"})
	shell.bind_action("tool.draw", func() -> void: shell.show_tab("add"), {"label": "Draw", "icon": "tool_draw", "checked": active.bind("draw_curve"),
		"tooltip": "Draw a road, rail, river or border point by point",
		"available": func() -> String: return "" if map.tools.active.id == "draw_curve" else "Pick a curve or area kind in Add to start drawing"})
	shell.bind_action("tool.bridge", func() -> void: shell.run_action("add.bridge"), {"label": "Bridge", "icon": "tool_bridge", "checked": active.bind("bridge"),
		"tooltip": "Click two banks; then pick a bridge that spans the gap",
		"available": func() -> String: return "" if ctx.actions.has_handler("add.bridge") else "Bridges need schema/kinds/bridge.json"})
	shell.bind_action("tool.water_level", func() -> void: pass, {"label": "Water level", "icon": "tool_water", "checked": active.bind("water_level"),
		"tooltip": "Set a water box's level by clicking the ground",
		"available": func() -> String: return "" if map.tools.active.id == "water_level" else "Start it from a water box's Inspector (Pick level on map)"})
	for t: Array in [["tool.select", "tool_select"], ["tool.place", "tool_place"], ["tool.draw", "tool_draw"], ["tool.bridge", "tool_bridge"],
			["tool.water_level", "tool_water"], ["game.pick", "pick_game"]]:
		if ctx.actions.has_handler(t[0]):
			shell.add_palette_item(t[0], t[1], "objects")
	map.tools.tool_changed.connect(func(_id: String) -> void: ctx.actions.notify())


## UI-1b: right click (press and release without dragging) on the map: Frame, Properties, Duplicate, Delete for what is under the pointer
## (it is selected first). A right drag still pans.
func _map_context_menu(at: Vector2) -> void:
	var hit := map.pick(at)
	if hit != "" and not ctx.selection.has(hit):
		ctx.selection.set_single(hit)
	if _context_menu == null:
		_context_menu = PopupMenu.new()
		add_child(_context_menu)
		shell.menus.register_popup("@map_context", _context_menu)
		for a: Array in [["view.frame_selection", "Frame selection"], ["edit.properties", "Properties..."], ["edit.duplicate", "Duplicate"],
				["edit.delete", "Delete"]]:
			shell.add_action_item("@map_context", a[1], a[0])
		shell.menus.add_separator("@map_context")
		shell.add_action_item("@map_context", "Select all in view", "edit.select_in_view")
		if ctx.actions.has_handler("game.drive_here"):  # UI-8b: plan §4.11, its home (Game camera ▾ and the Game menu are indexes)
			shell.menus.add_separator("@map_context")
			shell.add_action_item("@map_context", "Drive here", "game.drive_here")
	shell.menus.refresh(_context_menu)
	_context_menu.position = Vector2i(map.get_screen_transform() * at)
	_context_menu.reset_size()
	_context_menu.popup()


## UI-6: the Select tool's Transform set (plan §5.3): grid snap and its step, the same values as the viewport header's Snap.
func _transform_set() -> void:
	var defs := [{"name": "on", "type": "bool", "label": "Grid snap", "tooltip": "Moves land on the grid; yaw turns snap to 15° (Shift = free). Key G"},
		{"name": "step", "type": "enum", "label": "Step", "options": Snapping.STEPS.map(func(v: float) -> Dictionary: return {"value": v, "label": "%s m" % String.num(v)})}]
	var tr := CallbackProps.new("transform", "Transform", defs, func(n: String) -> Variant: return map.snap.on if n == "on" else map.snap.step,
		func(n: String, v) -> void: map.snap.set_grid(bool(v) if n == "on" else map.snap.on, map.snap.step if n == "on" else float(v)))
	map.snap.changed.connect(tr.notify)
	map.select_tool.transform_sets = [{"set": tr}]
	map.select_tool.sets_changed.emit()  # a panel bound to Select before (the Assets' tool section) shows it


func _show_preferences() -> void:
	if _prefs_dialog == null:
		_prefs_dialog = PreferencesDialog.new()
		_prefs_dialog.setup(ctx.prefs, show_key_bindings)
		add_child(_prefs_dialog)
	_prefs_dialog.popup_centered()


var key_dialog: KeyBindingsDialog


## Edit > Keyboard shortcuts...: rebind any action's key (kept per user); menus, tooltips and hints follow at once.
func show_key_bindings() -> void:
	if key_dialog == null:
		key_dialog = KeyBindingsDialog.new()
		key_dialog.setup(ctx.shortcuts)
		key_dialog.keys_changed.connect(func() -> void:
			shell.menus.refresh_shortcuts()
			ctx.actions.notify()
			_show_tool_hints())
		add_child(key_dialog)
	key_dialog.fill()
	key_dialog.popup_centered()


func reload_detail_map() -> void:
	_load_detail_map()


## View > Detail map: off + the dials of the last build's manifest (a disabled "no build" line without a build).
func _load_detail_map() -> void:
	map.detail_layer.data = DetailMap.new()
	map.detail_layer.data.origin = WorldBounds.of_doc(doc).rect.position  # a project with its own world: the unit keys count from its corner
	var ok := loader is JC3ProjLoader and map.detail_layer.data.load_manifest((loader as JC3ProjLoader).manifest_path(doc))
	var set_dial := func(d: String) -> void:
		map.detail_layer.dial = d
		map.queue_redraw()
	for path: String in ["View/Detail map", Shell.LAYERS_MENU + "/Detail map"]:  # the same radio items in both places (they read the dial)
		shell.menus.clear(path)
		shell.menus.add_radio_item(path, "Off", set_dial.bind(""), func() -> bool: return map.detail_layer.dial == "")
		for d: String in map.detail_layer.data.dials():
			shell.menus.add_radio_item(path, d, set_dial.bind(d), func() -> bool: return map.detail_layer.dial == d)
		if not ok:
			var id := shell.menus.add_item(path, "No build with a detail block yet", func() -> void: pass)
			shell.menus.set_disabled(path, id, true)


func _focus_first_layer() -> void:
	var layers := doc.ids_of_kind("layer")
	if not layers.is_empty():
		var o := doc.world_pos(layers[0])
		var cells := map.polygon_layer.layer_cells(map, layers[0])  # the island's whole extent (terrain.cells), not just one cell
		map.focus_rect(Rect2(o, Vector2(MapView.CELL * cells.x, MapView.CELL * cells.y)))


func _on_world_cursor(w: Vector2) -> void:
	var ro: String = map.tools.active.readout(w)  # UI-4: the tool's own readout (height, slope, painted layer) instead of an info line
	cursor_label.text = "X %.0f  Z %.0f" % [w.x, w.y] + ("  ·  " + ro if ro != "" else "")
	cursor_label.tooltip_text = "World X / Z of the cursor (north = -Z)" + ("; " + ro if ro != "" else "")


func _delete_selected() -> void:
	if map.handles.delete_hovered(map.get_local_mouse_position()):  # the cursor on a point of the selected line: that point, not the line
		return
	SelectionOps.delete(doc, ctx.selection)  # the whole multi-selection (E4)


## Paste at the mouse when it is over the map, else at the view centre.
func _paste() -> void:
	var local := map.get_local_mouse_position()
	var at := map.screen_to_world(local) if Rect2(Vector2.ZERO, map.size).has_point(local) else map.center
	SelectionOps.paste_at(doc, ctx.selection, at)


## Undo / Redo name the step and the section they act on (menu text, tooltip); availability comes from the actions' available().
func _update_buttons() -> void:
	var s := map.undo_scope()  # the section Ctrl+Z acts on: the selection's layer (a property window: its target's)
	shell.set_action_text("edit.undo", doc.undo_label(s))
	shell.set_action_text("edit.redo", doc.redo_label(s))
	ctx.actions.define("edit.undo", "", Callable(), {"tooltip": "%s. Undo works per section: see the History tab." % doc.undo_label(s)})
	ctx.actions.define("edit.redo", "", Callable(), {"tooltip": doc.redo_label(s)})
	shell.refresh_surfaces()


## The status bar's left part: the active tool's key hints (UI-3: its declared modifier map).
func _show_tool_hints() -> void:
	var t: MapTool = map.tools.active
	if not t.status_changed.is_connected(_show_tool_hints):  # a tool's sub-mode (Flatten -> Ramp) changes its keys too
		t.status_changed.connect(_show_tool_hints)
	var kh: Array = t.key_hints({})
	shell.set_hints(" · ".join(kh.map(func(h: Array) -> String: return "%s %s" % [h[0], h[1]])) if not kh.is_empty() else t.hint())
	shell.set_tool_status(t.status())  # UI-2: the status bar middle, while no newer message is up


func _save() -> void:
	if save_path == "":
		ctx.messages.post(Messages.WARNING, "No project path (stub project): not saved", {"action": {"label": "Save as copy...", "action": "file.save_copy"}})
		return
	var err := loader.save_project(doc, save_path)
	if err == OK:
		ctx.messages.post(Messages.INFO, "Saved %s" % save_path)
		_save_thumb()
	else:
		ctx.messages.post(Messages.ERROR, "Save failed: %s" % (loader.why if loader.why != "" else error_string(err)))


## UI-12: the map as saved becomes the project's picture on the start screen (windowed only: headless has no pixels).
func _save_thumb() -> void:
	if DisplayServer.get_name() == "headless" or map == null or not map.is_visible_in_tree():
		return
	var img := get_viewport().get_texture().get_image()
	var r := Rect2i(map.get_global_rect())
	if img != null and Rect2i(Vector2i.ZERO, img.get_size()).encloses(r) and r.size.x > 16 and r.size.y > 16:
		RecentProjects.save_thumb(save_path, img.get_region(r))


## UI-12: the "Your new island" card over the map of a project with nothing on it yet (once per project).
func _empty_card() -> void:
	if not EmptyProjectCard.wanted(doc) or (ctx.modes != null and ctx.modes.flag("empty_card_seen")):
		return
	var card := EmptyProjectCard.new()
	card.setup(ctx, _project_about())
	map.add_child(card)
	card.set_anchors_and_offsets_preset(Control.PRESET_CENTER, Control.PRESET_MODE_MINSIZE)
	card.resized.connect(func() -> void: card.set_anchors_and_offsets_preset(Control.PRESET_CENTER, Control.PRESET_MODE_MINSIZE))


## "volcano_isle · 1 cell (4 km) · base shape: Volcano" for the card.
func _project_about() -> String:
	var parts: Array = [str(doc.meta.get("project", {}).get("name", "island"))]
	for id: String in doc.entities:
		var e: Entity = doc.get_entity(id)
		if e.kind != "layer":
			continue
		var cells = doc.get_prop(id, "terrain.cells")
		if not (cells is Array and cells.size() >= 2):
			cells = [1, 1]  # new_project.py writes terrain.cells only when it is not one cell
		parts.append("1 cell (4 km)" if int(cells[0]) * int(cells[1]) == 1 else "%d × %d cells (%d × %d km)" % [int(cells[0]), int(cells[1]),
			int(cells[0]) * 4, int(cells[1]) * 4])
		var shape = doc.get_prop(id, "terrain.shape")
		if shape is Dictionary and shape.has("preset"):
			parts.append("base shape: " + str(ShapeSection.NAMES.get(shape["preset"], shape["preset"])))
		break
	return " · ".join(parts)


func _process(_dt: float) -> void:
	if doc != null and doc.dirty != _title_dirty:  # "*" in the window title while there are unsaved changes
		_title_dirty = doc.dirty
		get_window().title = _title_base + (" *" if _title_dirty else "")


func _exit_tree() -> void:
	if doc != null:
		for st: Sculpt3dStore in doc.sculpt3d.values():
			st.discard_journal()  # S3D-E: a clean end drops what was not saved, on purpose; only a crash leaves the journal for the next open
	if ctx != null:
		EditorTeardown.run(ctx.vanilla_index)  # waits for the tile loads and lets go of every static cache: they crashed the engine at exit


func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_CLOSE_REQUEST:
		SessionLog.trace("session", "close requested (unsaved changes: %s)" % str(doc != null and doc.dirty))
		if doc != null and doc.dirty and _close_dialog != null:
			_close_dialog.dialog_text = "%s has unsaved changes." % str(doc.meta.get("project", {}).get("name", "The project"))
			_close_dialog.popup_centered()
		else:
			get_tree().quit()
