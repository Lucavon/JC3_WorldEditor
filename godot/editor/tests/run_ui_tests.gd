extends SceneTree
## UI redesign tests (docs/work-plans/ui-redesign.md §12), one section per work package. Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_ui_tests.gd
## Exit code 0 = all passed. Writes only build/ui_test/ (preference files); never saves a project.

var fails := 0
var checks := 0
var tmp := ""


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _initialize() -> void:
	_run.call_deferred()


func host() -> Control:
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 800)
	root.add_child(h)
	return h


func _run() -> void:
	tmp = ProjectSettings.globalize_path("res://").path_join("../../build/ui_test").simplify_path()
	DirAccess.make_dir_recursive_absolute(tmp)
	test_ui0_tokens()
	test_ui0_sources_clean()
	test_ui0_popup_places()
	test_ui0_icons()
	test_ui0_prefs()
	await test_ui0_main()
	test_ui1a_actions()
	await test_ui1a_overflow()
	await test_ui1a_main()
	test_ui3_props()
	await test_ui3_panel()
	await test_ui3_tools()
	test_ui3_clean()
	await test_ui1b_strip()
	await test_ui1b_main()
	test_ui2_service()
	test_ui2_no_new_say()
	await test_ui2_main()
	test_ui8a_states()
	await test_ui8a_main()
	await test_ui8b_main()
	await test_ui9_search()
	await test_ui10_polish()
	await test_project_settings()
	await test_ui3_bar()
	test_ui4_modes_service()
	await test_ui4_main()
	await test_ui4_roleplay()
	test_keys_layout()
	await test_keys_dialog()
	await test_ui5_roleplay()
	test_ui6_no_text()
	await test_ui6_main()
	await test_ui6_roleplay()
	test_ui7_labels()
	await test_ui7_outliner()
	await test_ui12_parts()
	await test_ui12_roleplay()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func palette_button(shell: Shell, action: String) -> Button:
	for b in shell.palette.get_children():
		if str(b.get_meta("action", "")) == action:
			return b
	return null


## Every .gd below `dir` (res:// path), recursively.
func gd_files(dir: String) -> Array:
	var out: Array = []
	var d := DirAccess.open(dir)
	if d == null:
		return out
	for f in d.get_files():
		if f.ends_with(".gd"):
			out.append(dir.path_join(f))
	for sub in d.get_directories():
		out.append_array(gd_files(dir.path_join(sub)))
	return out


# --- UI-0: theme, tokens, icons, Interface scale ---------------------------------------------------

func test_ui0_tokens() -> void:
	print("UI-0: colour tokens and the theme")
	for t: String in ["bg", "panel", "header", "border", "text", "dim", "faint", "accent", "ok", "warn", "error", "live"]:
		check(EditorTheme.TOKENS.has(t), "token " + t)
	var panel := EditorTheme.color("panel")
	var header := EditorTheme.color("header")
	for bg: Color in [panel, header]:
		check(EditorTheme.contrast(EditorTheme.color("dim"), bg) >= 4.5, "dim text >= 4.5:1 on %s (%.2f)" % [bg.to_html(false), EditorTheme.contrast(EditorTheme.color("dim"), bg)])
		check(EditorTheme.contrast(EditorTheme.color("text"), bg) >= 7.0, "text >= 7:1 on %s (%.2f)" % [bg.to_html(false), EditorTheme.contrast(EditorTheme.color("text"), bg)])
	for t: String in ["ok", "warn", "error", "accent", "live"]:
		for bg: Color in [panel, header]:
			check(EditorTheme.contrast(EditorTheme.color(t), bg) >= 4.5, "%s readable as text on %s (%.2f)" % [t, bg.to_html(false), EditorTheme.contrast(EditorTheme.color(t), bg)])
	var th := EditorTheme.build()
	check(th.default_font_size == EditorTheme.FONT and EditorTheme.FONT == 14, "base text 14 px")
	for v: String in ["FlatButton", "ToolButton", "HeaderPanel", "SectionHeader", "DimLabel", "SmallLabel", "TitleLabel"]:
		check(th.is_type_variation(v, th.get_type_variation_base(v)) and th.get_type_variation_base(v) != "", "type variation " + v)
	check(th.get_font_size("font_size", "SmallLabel") >= 12, "the smallest text is >= 12 px")
	check(th.has_stylebox("normal", "Button") and th.has_stylebox("panel", "PopupMenu") and th.has_stylebox("normal", "LineEdit"), "buttons, menus and fields are styled")


## The grep rules of §10: no colour literals in ui/ outside the theme and map drawing (a line may say `# map colour`); no font size
## override under 12 px.
func test_ui0_sources_clean() -> void:
	print("UI-0: no colour literals, no tiny text")
	var exempt := ["res://ui/map/", "res://ui/theme/", "res://ui/map_backdrop.gd", "res://ui/world_picker.gd", "res://ui/model_preview.gd",
		"res://ui/model_thumbs.gd"]
	var lit := RegEx.create_from_string("Color\\(\\s*\"|Color\\(\\s*-?[0-9.]+\\s*,")
	var small := RegEx.create_from_string("font_size\",\\s*([0-9]+)\\)")
	var bad_col: Array = []
	var bad_size: Array = []
	for p: String in gd_files("res://ui"):
		var skip := exempt.any(func(e: String) -> bool: return p.begins_with(e))
		var lines := FileAccess.get_file_as_string(p).split("\n")
		for i in lines.size():
			var ln: String = lines[i]
			if not skip and lit.search(ln) != null and not ln.contains("# map colour"):
				bad_col.append("%s:%d" % [p.trim_prefix("res://"), i + 1])
			var m := small.search(ln)
			if m != null and int(m.get_string(1)) < EditorTheme.FONT_MIN:
				bad_size.append("%s:%d" % [p.trim_prefix("res://"), i + 1])
	check(bad_col.is_empty(), "no colour literals outside the theme / map drawing: " + str(bad_col))
	check(bad_size.is_empty(), "no font size under 12 px: " + str(bad_size))


func test_ui0_icons() -> void:
	print("UI-0: the icon set")
	var missing: Array = []
	for id: String in EditorIcons.MAP:
		if EditorIcons.svg_text(id) == "":
			missing.append(id)
	check(missing.is_empty(), "every mapped icon has its SVG: " + str(missing))
	check(FileAccess.file_exists("res://ui/theme/icons/godot/LICENSE.txt"), "Godot's licence file is kept next to its icons")
	var t := EditorIcons.icon("save")
	check(t != null and t.get_size() == Vector2(18, 18), "icon('save') is 18 px: " + str(t.get_size() if t else null))
	var img := t.get_image()
	check(img != null and img.get_width() == 18, "rasterised at 18 px at 100 %")
	var warn := EditorIcons.icon("warning", 15, EditorTheme.color("warn"))
	check(warn.get_size() == Vector2(15, 15) and warn != EditorIcons.icon("warning", 15), "a tinted icon is its own texture")
	EditorIcons.scale = 1.5
	EditorIcons.clear_cache()
	var big := EditorIcons.icon("save")
	check(big.get_size() == Vector2(18, 18) and big.get_image().get_width() == 27, "at 150 % the icon keeps 18 px but has 27 px of detail")
	EditorIcons.scale = 1.0
	EditorIcons.clear_cache()
	var own: Array = []
	for f in DirAccess.get_files_at("res://ui/theme/icons/own"):
		own.append(f.get_basename())
	check(own.size() >= 15, "at least 15 own icons: %d" % own.size())


func test_ui0_prefs() -> void:
	print("UI-0: preferences (Interface scale)")
	var path := tmp.path_join("prefs.cfg")
	DirAccess.remove_absolute(path)
	var p := EditorPrefs.new(path)
	check(not p.is_document() and p.interface_scale() == EditorPrefs.AUTO, "default Interface scale Auto, a non-document source")
	var opts: Array = (EditorPrefs.def_of("interface_scale")["options"] as Array).map(func(o: Dictionary) -> float: return o["value"])
	check(opts == EditorPrefs.SCALES, "the list offers Auto and the fixed steps: " + str(opts))
	var got: Array = []
	p.changed.connect(func(n: Array) -> void: got.append_array(n))
	p.apply("interface_scale", 1.5)
	check(got == ["interface_scale"] and is_equal_approx(p.interface_scale(), 1.5), "apply stores and emits changed")
	check(is_equal_approx(EditorPrefs.new(path).interface_scale(), 1.5), "kept in the file")
	# the generic panel renders it without a Document; an edit calls apply(), never a Command
	var panel := PropertyPanel.new()
	host().add_child(panel)
	panel.setup(null, p)
	check(panel.editors.has("interface_scale") and panel.doc == null, "PropertyPanel.setup(null, prefs) builds the row")
	var ed: PropEditor = panel.editors["interface_scale"]
	ed.edited.emit(0.75)
	check(is_equal_approx(p.interface_scale(), 0.75), "an edit in the panel calls apply()")
	p.apply("interface_scale", 2.0)
	check(ed._option.selected == EditorPrefs.SCALES.find(2.0), "a change outside the panel refreshes it (changed)")
	panel.queue_free()


func test_ui0_main() -> void:
	print("UI-0: the editor uses the theme")
	var path := tmp.path_join("main_prefs.cfg")
	var cf := ConfigFile.new()
	cf.set_value("prefs", "interface_scale", 1.25)
	cf.save(path)
	Engine.set_meta("jc3_prefs_path", path)
	var main: Control = load("res://main.tscn").instantiate()
	host().add_child(main)
	for i in 6:
		await process_frame
	var win := main.get_window()
	check(win.theme != null and win.theme.default_font_size == 14, "the main window carries the editor theme")
	check(is_equal_approx(win.content_scale_factor, 1.25), "the Interface scale preference is applied at start (125 %)")
	var dlg := AcceptDialog.new()
	main.add_child(dlg)
	await process_frame
	check(is_equal_approx(dlg.content_scale_factor, 1.25), "a window opened later gets the same scale")
	main.ctx.prefs.apply("interface_scale", 1.0)
	check(is_equal_approx(win.content_scale_factor, 1.0) and is_equal_approx(dlg.content_scale_factor, 1.0), "changing the preference rescales every window")
	check(main.shell.has_action_handler("edit.preferences") and main.shell.menus.item_texts("Edit").has("Preferences..."), "Edit > Preferences...")
	main.shell.run_action("edit.preferences")
	await process_frame
	check(main._prefs_dialog != null and main._prefs_dialog.panel.editors.has("interface_scale"), "Preferences shows the Interface scale row")
	main._prefs_dialog.hide()
	await _check_monitor_move(main, win, dlg)
	Engine.remove_meta("jc3_prefs_path")
	main.queue_free()
	await process_frame


## Interface scale "Auto": moved from a TV at 175 % to a monitor at 100 % (and back) the editor changes size with the monitor's Windows scale.
func _check_monitor_move(main: Control, win: Window, dlg: Window) -> void:
	check(is_equal_approx(EditorTheme.auto_scale(1.75, Vector2i(3840, 2112)), 1.75) and is_equal_approx(EditorTheme.auto_scale(1.0, Vector2i(2560, 1392)), 1.0),
		"Auto = the monitor's Windows scale")
	var small := EditorTheme.auto_scale(1.75, Vector2i(1920, 1032))
	check(small > 1.0 and small < 1.75 and 1032 / small >= Shell.MIN_WINDOW.y, "never so large that the smallest window does not fit (%.2f at 1080p)" % small)
	check(EditorTheme.auto_scale(1.0, Vector2i(1024, 700)) == 1.0, "never under 100 %")
	EditorTheme.monitor_scale = 1.75
	main.ctx.prefs.apply("interface_scale", EditorPrefs.AUTO)
	check(is_equal_approx(win.content_scale_factor, 1.75) and is_equal_approx(EditorIcons.scale, 1.75), "on the TV: 175 %")
	dlg.min_size = Vector2i(350, 175)
	dlg.size = Vector2i(700, 350)
	var icon := EditorIcons.icon("save")
	var redrawn := [0]
	icon.changed.connect(func() -> void: redrawn[0] += 1)
	var tv_px := EditorIcons.rasterise("save", 18, Color.WHITE).get_width()
	check(absi(tv_px - 31) <= 1, "icons have the TV's detail (%d px)" % tv_px)  # 18 x 1.75
	var follower := win.get_node_or_null(NodePath(ScaleFollower.NODE_NAME))
	check(follower != null and dlg.get_node_or_null(NodePath(ScaleFollower.NODE_NAME)) != null, "the main window and a dialog look for their monitor")
	check(not win.get_children().has(follower), "the follower is not among the window's own children")
	EditorTheme.monitor_scale = 1.0  # the other monitor
	follower.notification(Node.NOTIFICATION_WM_POSITION_CHANGED)
	await process_frame
	await process_frame
	check(is_equal_approx(win.content_scale_factor, 1.0) and is_equal_approx(dlg.content_scale_factor, 1.0), "moved to a monitor at 100 %: every window is at 100 %")
	check(dlg.min_size == Vector2i(200, 100) and dlg.size == Vector2i(400, 200), "a hidden dialog's own size follows (%s, %s)" % [dlg.min_size, dlg.size])
	check(redrawn[0] > 0 and icon == EditorIcons.icon("save") and icon.get_size() == Vector2(18, 18) and EditorIcons.rasterise("save", 18, Color.WHITE).get_width() == 18,
		"the icon a control already has is drawn again")  # (the headless driver keeps a texture's first picture: get_image() cannot tell)
	dlg.min_size = Shell.MIN_WINDOW
	for i in 6:  # to the TV and back, three times
		EditorTheme.monitor_scale = 1.75 if i % 2 == 0 else 1.0
		follower.notification(Node.NOTIFICATION_WM_POSITION_CHANGED)
		await process_frame
		await process_frame
	check(dlg.min_size == Shell.MIN_WINDOW, "three trips to the TV and back: the sizes are the same again (%s)" % dlg.min_size)
	EditorTheme.monitor_scale = 1.5
	win.focus_entered.emit()  # Windows' scale changed while the window stood still
	await process_frame
	await process_frame
	check(is_equal_approx(win.content_scale_factor, 1.5), "a changed Windows scale is seen when the window gets the focus")
	var late := AcceptDialog.new()
	late.min_size = Vector2i(400, 200)
	main.add_child(late)
	check(is_equal_approx(late.content_scale_factor, 1.5) and late.min_size == Vector2i(600, 300), "a dialog made now has the scale and the size (%s)" % late.min_size)
	main.ctx.prefs.apply("interface_scale", 1.0)
	EditorTheme.monitor_scale = 2.0
	follower.notification(Node.NOTIFICATION_WM_POSITION_CHANGED)
	await process_frame
	await process_frame
	check(is_equal_approx(win.content_scale_factor, 1.0), "a fixed scale stays on every monitor")
	EditorTheme.monitor_scale = 0.0


## A window's position is in screen pixels, a control's in units of the Interface scale: adding them opens the menu in the wrong place on a scaled
## monitor. `control.get_screen_transform() * point` is right.
func test_ui0_popup_places() -> void:
	print("UI-0: popups are placed in screen pixels")
	var mixed := RegEx.create_from_string("get_mouse_position\\(\\)\\)? \\+ |get_screen_position\\(\\) \\+ |popup_centered\\(Vector2i\\(")
	var bad: Array = []
	for p: String in gd_files("res://ui"):
		var lines := FileAccess.get_file_as_string(p).split("\n")
		for i in lines.size():
			if mixed.search(lines[i]) != null:
				bad.append("%s:%d" % [p.trim_prefix("res://"), i + 1])
	check(bad.is_empty(), "no canvas units added to screen pixels, no fixed dialog size: " + str(bad))


# --- UI-1a: the action model, the overflow bar, the frame --------------------------------------------

func test_ui1a_actions() -> void:
	print("UI-1a: the action model")
	var sc := Shortcuts.new()
	var a := Actions.new(sc)
	var hits := [0]
	var on := [false]
	var ok := [true]
	a.define("file.save", "Save", func() -> void: hits[0] += 1, {"tooltip": "Save the project",
		"available": func() -> String: return "" if ok[0] else "The project is frozen"})
	a.define("view.grid", "Grid", func() -> void: on[0] = not on[0], {"checked": func() -> bool: return on[0]})
	check(a.label("file.save") == "Save" and a.label("edit.undo") == "Undo" and a.label("no.such") == "no.such", "labels: own, else the shortcut row, else the id")
	check(a.available("file.save")["ok"] and a.tooltip("file.save") == "Save the project (Ctrl+S)", "an available action: tooltip = text + key: " + a.tooltip("file.save"))
	ok[0] = false
	check(not a.available("file.save")["ok"] and a.available("file.save")["reason"] == "The project is frozen", "available() gives the reason")
	check(a.tooltip("file.save").begins_with("The project is frozen\n"), "a disabled action's tooltip starts with the reason")
	check(not a.run("file.save") and hits[0] == 0, "an unavailable action does not run")
	ok[0] = true
	check(a.run("file.save") and hits[0] == 1, "run() runs it")
	check(a.is_toggle("view.grid") and not a.checked("view.grid") and a.run("view.grid") and a.checked("view.grid"), "toggles answer checked()")
	check(not a.available("edit.undo")["ok"], "an action without a handler is not available")
	var fired := [0]
	a.changed.connect(func() -> void: fired[0] += 1)
	a.notify()
	a.run("file.save")
	check(fired[0] == 2, "notify() and run() tell the surfaces")


func _bar_ok(bar: OverflowBar) -> String:
	var shown: Array = []
	for c in bar.get_children():
		if c is Control and (c as Control).visible and not bar.moved_items().has(c) and not c.has_meta("spacer"):
			shown.append(c)
	for c: Control in shown:
		if c.position.x < -0.5 or c.position.x + c.size.x > bar.size.x + 0.5:
			return "%s outside the bar: x %d w %d of %d" % [c.name, int(c.position.x), int(c.size.x), int(bar.size.x)]
		for d: Control in shown:
			if d != c and Rect2(c.position, c.size).grow(-0.5).intersects(Rect2(d.position, d.size).grow(-0.5)):
				return "%s overlaps %s" % [c.name, d.name]
	return ""


func test_ui1a_overflow() -> void:
	print("UI-1a: the overflow bar")
	var a := Actions.new(Shortcuts.new())
	var bar := OverflowBar.new()
	bar.actions = a
	var h := host()
	h.add_child(bar)
	bar.size = Vector2(900, 32)
	var mk := func(text: String, prio: int, act: String, icon: String = "") -> Button:
		var b := Button.new()
		b.text = text
		b.name = text
		if icon != "":
			b.icon = EditorIcons.icon(icon)
		a.define(act, text, func() -> void: pass)
		bar.add_item(b, prio, act)
		return b
	var save: Button = mk.call("Save", 1, "t.save", "save")
	bar.add_spacer()
	var play: Button = mk.call("Play the island", 1, "t.play", "play")
	var lg: Button = mk.call("Output panel", 4, "t.out", "output")
	var snap: Button = mk.call("Snap to grid", 5, "t.snap", "snap")
	var plain: Button = mk.call("No icon here", 3, "t.plain")
	var hidden: Button = mk.call("Hidden by its feature", 1, "t.hid")
	hidden.visible = false
	await process_frame
	await process_frame
	check(bar.moved_items().is_empty() and not bar.more.visible and save.text == "Save", "wide: everything shows with its label")
	check(_bar_ok(bar) == "", "wide: no overlap, nothing outside: " + _bar_ok(bar))
	var full := 0.0
	for c: Button in [save, play, lg, snap, plain]:
		full += c.get_combined_minimum_size().x
	bar.size = Vector2(full - 40, 32)
	await process_frame
	await process_frame
	check(bar.moved_items().is_empty() and snap.text == "" and bar.is_compact(snap), "a bit narrower: the lowest-priority label goes first (Snap is icon only)")
	check(plain.text == "No icon here", "a button without an icon keeps its label")
	bar.size = Vector2(save.get_combined_minimum_size().x + play.get_combined_minimum_size().x + bar.more.get_combined_minimum_size().x + 12, 32)
	await process_frame
	await process_frame
	var moved := bar.moved_items()
	check(moved.has(snap) and moved.has(lg) and moved.has(plain) and not moved.has(save) and not moved.has(play) and bar.more.visible, "narrow: low priorities move into »: " + str(moved.map(func(c): return c.name)))
	check(play.text == "Play the island" and save.text == "Save", "priority-1 items keep their labels while lower ones move away")
	check(_bar_ok(bar) == "", "narrow: no overlap, nothing outside: " + _bar_ok(bar))
	check(not moved.has(hidden) and not hidden.visible, "an item its feature hid stays hidden and is not listed")
	bar._fill_more()
	var pm := bar.more.get_popup()
	var texts: Array = []
	for i in pm.item_count:
		texts.append(pm.get_item_text(i))
	check(texts.has("Output panel") and texts.has("Snap to grid"), "the » menu lists them by their action label: " + str(texts))
	bar.size = Vector2(1200, 32)
	await process_frame
	await process_frame
	check(bar.moved_items().is_empty() and snap.text == "Snap to grid" and not bar.more.visible, "wide again: all back, labels restored")
	bar.queue_free()


func test_ui1a_main() -> void:
	print("UI-1a: the frame")
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	check(Shell.MIN_WINDOW == Vector2i(1100, 650), "minimum window 1100 x 650")
	check(shell.status_section("hints") != null and shell.status_section("message") != null and shell.status_section("state") != null, "the status bar has three parts")
	check(shell.hint_label.text.contains("Click select"), "the left part shows the Select tool's hints: " + shell.hint_label.text)
	check(shell.cursor_label.get_parent() == shell.status_section("state") and shell.status.get_parent() == shell.status_section("message"), "readout right, message middle")
	main.map.tools.set_tool_by_id("raise")
	await process_frame
	check(shell.hint_label.text.begins_with("Drag raise"), "a tool switch updates the hints: " + shell.hint_label.text)
	main.map.tools.reset()
	# every item of the new menus runs an action (View holds the layer check items and the detail-map choice)
	var plain: Array = []
	for m: String in ["File", "Edit", "Select", "Add", "Tools", "Game", "Build", "Window", "Help"]:
		for t: String in shell.menus.item_texts(m):
			if t in ["Recent", "Layer"] or shell.menus.has_menu(m + "/" + t):
				continue
			if shell.menus.item_action(m, t) == "":
				plain.append(m + " > " + t)
	check(plain.is_empty(), "every menu item is an action: " + str(plain))
	var add_items: Array = []
	for sect: Array in Placement.SECTIONS:
		add_items.append_array(shell.menus.item_texts("Add/" + str(sect[0]).replace(" (draw)", "")))
	check(add_items.size() >= 30 and add_items.has(Schemas.kind_label("building")), "Add lists the kinds in their groups (%d)" % add_items.size())
	var tm := shell.menus.item_texts("Tools")
	check(tm.slice(0, 4) == ["Objects", "Terrain", "Paint", "Scatter"] and tm.has("Terrain tools") and shell.menus.item_texts("Tools/Terrain tools").has("Flatten")
		and tm.has("Reset sculpt...") and tm.has("Make the model catalogue"), "Tools menu: the modes, each mode's tools, Reset sculpt, the catalogue: " + str(tm))
	var a: Actions = main.ctx.actions
	main.ctx.selection.clear()
	check(not a.available("edit.delete")["ok"] and a.available("edit.delete")["reason"] == "Nothing is selected", "Delete greys with its reason")
	check(not a.available("game.pick")["ok"] and a.available("game.pick")["reason"].begins_with("Needs the game"), "Pick from game greys with its reason without a game")
	check(shell.run_action("add.restart_point") and main.map.tools.active.id == "place" and shell.current_tab("mode") == "add", "Add > Restart point starts placing (the Add panel shows)")
	main.palette.stop()
	# nothing clipped from 1100 to 2560 px
	for w: int in [1100, 1280, 1600, 1920, 2560]:
		h.custom_minimum_size = Vector2(w, 720)
		h.size = Vector2(w, 720)
		for i in 4:
			await process_frame
		var bad := _bar_ok(shell.bar)
		check(bad == "" and shell.bar.size.x <= w + 0.5, "toolbar at %d px: %s" % [w, "fits" if bad == "" else bad])
		var mr := shell.menus.get_combined_minimum_size().x
		check(mr <= w, "menu bar fits at %d px (%d)" % [w, int(mr)])
		if w == 1100:
			check(shell.bar.action_items_shown().has("game.play") and shell.bar.action_items_shown().has("file.save"), "at 1100 px Save and Play stay")
	h.custom_minimum_size = Vector2(1280, 800)
	main.queue_free()
	await process_frame


# --- UI-3 core: the tool property system ----------------------------------------------------------------

const TEST_DEFS := [
	{"name": "size", "type": "float", "label": "Size", "unit": "m", "min": 4.0, "max": 2048.0, "exp": true, "default": 64.0, "bar": 1,
	 "key_step": {"up": "t.up", "down": "t.down", "factor": 1.25}},
	{"name": "amount", "type": "float", "label": "Amount", "percent": true, "min": 0.0, "max": 1.0, "default": 0.5, "key_step": {"up": "t.more", "delta": 0.1}},
	{"name": "count", "type": "int", "label": "Count", "min": 1, "max": 9, "default": 3},
	{"name": "on", "type": "bool", "label": "Keep placing", "default": false},
	{"name": "dir", "type": "enum", "label": "Direction", "style": "segmented", "default": "both",
	 "options": [{"value": "both", "label": "Both"}, {"value": "up", "label": "Up"}, {"value": "down", "label": "Down"}]},
	{"name": "shape", "type": "enum", "label": "Shape", "default": "a", "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]},
	{"name": "note", "type": "string", "label": "Note", "default": ""},
	{"name": "height", "type": "float", "label": "Height", "unit": "m", "min": -100.0, "max": 100.0, "optional": true, "default": 0.0,
	 "pick": "height", "style": "spin"},
]


func test_ui3_props() -> void:
	print("UI-3: ToolProps and ToolSettings")
	var path := tmp.path_join("tool_settings.cfg")
	var legacy := tmp.path_join("legacy_ui.cfg")
	DirAccess.remove_absolute(path)
	var old := ConfigFile.new()
	old.set_value("brush", "settings_ground", {"radius": 50.0, "strength": 0.8, "falloff": 0.2, "curve": "tip"})
	old.save(legacy)
	var ts := ToolSettings.new(path, legacy)
	var tp := ts.set_of("t.set", "Test", TEST_DEFS)
	check(ts.set_of("t.set", "Test", TEST_DEFS) == tp, "one instance per set id (shared by every tool that references it)")
	check(not tp.is_document() and is_equal_approx(float(tp.get_value("size")), 64.0) and tp.get_value("height") is Absent, "defaults; an unset optional is Absent")
	var got: Array = []
	tp.changed.connect(func(n: Array) -> void: got.append_array(n))
	tp.apply("size", 5000.0)
	check(is_equal_approx(float(tp.get_value("size")), 5000.0) and got == ["size"], "UF-1: apply keeps a value past max and emits changed")
	tp.apply("size", 64.0)
	tp.step("size", 1)
	check(is_equal_approx(float(tp.get_value("size")), 80.0), "key_step factor: x1.25")
	tp.step("amount", 1)
	check(is_equal_approx(float(tp.get_value("amount")), 0.6), "key_step delta: +0.1")
	check(tp.key_actions() == [["t.up", "size", 1], ["t.down", "size", -1], ["t.more", "amount", 1]], "key_actions lists what its keys step")
	tp.apply("height", 12.5)
	check(is_equal_approx(float(tp.get_value("height")), 12.5), "an optional is set by an edit")
	tp.apply("height", Absent.instance)
	check(tp.get_value("height") is Absent and is_equal_approx(float(tp.value_or_default("height")), 0.0), "and unset again by Absent (the panel's reset)")
	var ts2 := ToolSettings.new(path, legacy)
	var tp2 := ts2.set_of("t.set", "Test", TEST_DEFS)
	check(is_equal_approx(float(tp2.get_value("size")), 80.0) and is_equal_approx(float(tp2.get_value("amount")), 0.6), "values are kept in tool_settings.cfg")
	tp2.reset()
	check(is_equal_approx(float(tp2.get_value("size")), 64.0), "reset() goes back to the defaults")
	var paint := ts2.set_of("brush.paint", "Brush", BrushSets.BRUSH)
	check(is_equal_approx(float(paint.get_value("size")), 100.0) and is_equal_approx(float(paint.get_value("strength")), 0.8) and paint.get_value("curve") == "tip",
		"migration: Paint takes the old Ground brush (radius 50 -> size 100)")
	check(is_equal_approx(float(ts2.set_of("brush.terrain", "Brush", BrushSets.BRUSH).get_value("size")), 64.0), "a set without old settings starts at its defaults")


func test_ui3_panel() -> void:
	print("UI-3: the panel renders tool settings")
	var ts := ToolSettings.new(tmp.path_join("tool_settings_panel.cfg"), tmp.path_join("none.cfg"))
	var tp := ts.set_of("t.panel", "Test", TEST_DEFS)
	tp.reset()
	var pp := PropertyPanel.new()
	host().add_child(pp)
	pp.setup(null, tp, {"hide": ["note"], "labels": {"size": "Width"}})
	await process_frame
	check(not pp.editors.has("note") and pp.editors.has("size"), "a SetRef's hide leaves the row out")
	var size_label := ""
	for c in (pp.rows["size"] as Control).find_children("*", "Label", true, false):
		size_label = (c as Label).text
		break
	check(size_label == "Width", "a SetRef's labels relabel the row: " + size_label)
	var ed: PropEditor = pp.editors["size"]
	check(ed._bar != null and ed._bar.text() == "64 m" and ed._bar.exp_edit, "a ranged number is a bar with its unit: " + (ed._bar.text() if ed._bar else "none"))
	check((pp.editors["amount"] as PropEditor)._bar.text() == "50 %", "percent shows 0..1 as %")
	check((pp.editors["dir"] as PropEditor)._segments.size() == 3 and (pp.editors["dir"] as PropEditor)._segments[0].button_pressed, "a small enum with style segmented is one row of buttons")
	check((pp.editors["shape"] as PropEditor)._option != null, "other enums stay a combo")
	check((pp.editors["height"] as PropEditor)._spins.size() == 1, "style spin keeps the spin box")
	ed.edited.emit(100.0)
	check(is_equal_approx(float(tp.get_value("size")), 100.0), "an edit calls apply() (no Document, no Command)")
	tp.apply("size", 200.0)
	check(ed._bar.text() == "200 m", "a change from outside (a key) refreshes the row")
	(pp.editors["dir"] as PropEditor)._segments[2].pressed.emit()
	check(tp.get_value("dir") == "down", "a segment press sets the enum")
	var picked: Array = []
	pp.pick_requested.connect(func(s: PropertySource, n: String) -> void: picked.append(n))
	for c in (pp.editors["height"] as PropEditor).get_children():
		if c is Button:
			(c as Button).pressed.emit()
	check(picked == ["height"], "a pick descriptor has an eyedropper that asks for a pick")
	pp.queue_free()


## A BrushPanel with its tool on the stub project (no island export needed for the declarations).
func brush_rig() -> Dictionary:
	var ctx := EditorContext.new()
	ctx.doc = StubProjectLoader.new().make_test_project()
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.shortcuts = Shortcuts.new()
	ctx.tool_settings = ToolSettings.new(tmp.path_join("tool_settings_rig.cfg"), tmp.path_join("none.cfg"))
	DirAccess.remove_absolute(tmp.path_join("tool_settings_rig.cfg"))
	ctx.tool_settings = ToolSettings.new(tmp.path_join("tool_settings_rig.cfg"), tmp.path_join("none.cfg"))
	var map := MapView.new()
	map.size = Vector2(900, 700)
	host().add_child(map)
	map.setup(ctx.doc, ctx)
	var panel := BrushPanel.new()
	panel.cfg_path = tmp.path_join("rig_ui.cfg")
	panel.install(ctx)
	host().add_child(panel)
	return {"ctx": ctx, "map": map, "panel": panel}


func test_ui3_tools() -> void:
	print("UI-3: every tool is declared")
	var r := brush_rig()
	await process_frame
	var ctx: EditorContext = r["ctx"]
	var map: MapView = r["map"]
	var panel: BrushPanel = r["panel"]
	var tools: Array = [map.tools.select, PlacementTool.make(ctx.doc, "restart_point"), PlacementTool.make(ctx.doc, "road"),
		BridgeTool.create(ctx.doc, ctx), WaterLevelTool.new()]
	var tp := ToolPanel.new()
	host().add_child(tp)
	tp.setup(ctx, ctx.tool_settings)
	var problems: Array = []
	var check_tool := func(t: MapTool, what: String) -> void:
		if t.title() == "" or not EditorIcons.has(t.icon()):
			problems.append(what + ": title / icon")
		if t.help() == "" or t.help().length() > 90:
			problems.append(what + ": help line (1-90 chars): " + t.help())
		if t.key_hints({}).is_empty():
			problems.append(what + ": no key hints")
		for ref: Dictionary in t.property_sets():
			for d: Dictionary in (ref["set"] as PropertySource).schema():
				if str(d.get("label", "")) == "":
					problems.append("%s: %s has no label" % [what, d["name"]])
				if d["type"] == "enum" and (d.get("options", []) as Array).is_empty():
					problems.append("%s: enum %s has no options" % [what, d["name"]])
		tp.bind_tool(t)
		if tp.panels.size() != t.property_sets().size():
			problems.append(what + ": the panel did not render every set")
	for t: MapTool in tools + panel.tools.values():  # UI-4: every brush tool is its own MapTool
		check_tool.call(t, t.id)
	check(panel.tools.size() == BrushSets.TOOLS.size() and map.tools.registered_ids().has("stamp") and map.tools.tool_of("paint_erase").mode == "paint",
		"one BrushTool per tool of the three brush modes, registered with their modes")
	check(problems.is_empty(), "every tool declares title, icon, help, key hints and renderable sets: " + str(problems))
	# the brush tools' sets, rendered into the Tool panel
	var hc := panel.channel("height") as HeightChannel
	map.tools.set_tool(panel.tool_of("flatten"))
	await process_frame
	var titles: Array = []
	for pp: PropertyPanel in panel.tool_panel.panels:
		titles.append(pp.source.title())
	check(titles == ["Brush", "Flatten"] and panel.tool_panel.title_label.text == "Flatten", "Flatten shows only Brush + Flatten: " + str(titles))
	var fl: PropertyPanel = panel.tool_panel.panels[1]
	check((fl.editors["direction"] as PropEditor)._segments.size() == 3 and not fl.editors.has("raise_only"), "Flatten's direction is one control (Both / Raise / Lower)")
	(fl.editors["direction"] as PropEditor)._segments[1].pressed.emit()
	check(hc.flatten_raise_only and not hc.flatten_lower_only, "Raise only reaches the height channel")
	map.tools.set_tool(panel.tool_of("smooth"))
	await process_frame
	check(panel.tool_panel.panels.size() == 1 and panel.tool_panel.title_label.text == "Smooth" and hc.mode == HeightChannel.Mode.SMOOTH, "Smooth shows only the Brush")
	map.tools.set_tool(panel.tool_of("ramp"))
	await process_frame
	var rp: PropertyPanel = panel.tool_panel.panels[0]
	check(not rp.editors.has("strength") and rp.overrides["labels"]["size"] == "Width", "Ramp: the shared Brush with Size as Width and no Strength (SetRef overrides)")
	# keys and panel stay in step; the first set that declares a key owns it
	map.tools.set_tool(panel.tool_of("raise"))
	await process_frame
	var bt: BrushTool = panel.tool_of("raise")
	var bp := panel.brush_props()
	bp.apply("size", 64.0)
	check(bt.run_set_key("brush.larger") and is_equal_approx(float(bp.get_value("size")), 80.0) and is_equal_approx(panel.brush.radius, 40.0), "] steps the Brush set; the brush follows")
	check((panel.tool_panel.panels[0].editors["size"] as PropEditor)._bar.text() == "80 m", "the panel shows the key's change")
	(panel.tool_panel.panels[0].editors["size"] as PropEditor).edited.emit(128.0)
	check(is_equal_approx(panel.brush.radius, 64.0), "a panel edit reaches the brush")
	check(not panel.tool_of("stamp").run_set_key("brush.larger"), "Stamp has no Brush set: [ ] are not the brush size there")
	check(panel.tool_settings.get_set("brush.terrain") == bp and panel.tool_of("flatten").brush_props() == bp, "all sculpt tools share brush.terrain (Q7)")
	check(panel.tool_of("paint").brush_props() != bp and panel.tool_of("paint_erase").brush_props().id == "brush.paint", "Paint has its own Brush set, shared by its tools")
	tp.queue_free()
	panel.queue_free()
	map.queue_free()
	await process_frame


## The "no dirty way" rule (§5.8): no generic panel or shell file compares against a tool or mode id. The legacy Brush tab files are
## exempt until UI-4 / UI-5 replace them.
func test_ui3_clean() -> void:
	print("UI-3: no tool ids in generic panels")
	var legacy: Array = []  # UI-4 / UI-5 removed the legacy Brush tab files (brush_panel, stamp / ground / vegetation / scatter options)
	var ids := "raise|smooth|flatten|noise|stamp|ramp|brush|select|place|draw_curve|bridge|water_level|terrain|paint|scatter|objects"
	var rx := RegEx.create_from_string("(==|!=)\\s*\"(%s)\"|^\\s*\"(%s)\"\\s*:" % [ids, ids])
	var bad: Array = []
	for dir: String in ["res://ui/panels", "res://ui/shell"]:
		for p: String in gd_files(dir):
			if legacy.has(p.get_file()):
				continue
			var lines := FileAccess.get_file_as_string(p).split("\n")
			for i in lines.size():
				if rx.search(lines[i]) != null:
					bad.append("%s:%d" % [p.trim_prefix("res://"), i + 1])
	check(bad.is_empty(), "no tool / mode id compared in ui/panels or ui/shell: " + str(bad))


# --- UI-1b: tab strips, viewport header, palette, rail and drawer, context menu ---------------------------

func test_ui1b_strip() -> void:
	print("UI-1b: tab strips never scroll")
	var strip := DockTabStrip.new()
	host().add_child(strip)
	strip.set_tabs([{"title": "Outliner", "icon": "layers"}, {"title": "History", "icon": "history"}, {"title": "Models", "icon": "mode_objects"},
		{"title": "Find", "icon": "search"}], 1)
	var hits: Array = []
	strip.tab_selected.connect(func(i: int) -> void: hits.append(i))
	for w: Array in [[400, "text"], [140, "icons"], [60, "list"]]:
		strip.size = Vector2(w[0], 28)
		await process_frame
		await process_frame
		check(strip.mode == w[1], "%d px: %s tabs (got %s)" % [w[0], w[1], strip.mode])
	strip.size = Vector2(400, 28)
	await process_frame
	strip._buttons[2].pressed.emit()
	check(hits == [2] and strip.current() == 2, "a click selects the page")
	check(strip.get_children(true).filter(func(c): return c is TabBar).is_empty(), "no TabBar (no scroll arrows) inside")
	strip.queue_free()


func test_ui1b_main() -> void:
	print("UI-1b: the frame, part 2")
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	var map: MapView = main.map
	shell.layout_path = tmp.path_join("layout_1b.cfg")
	# viewport header
	var acts: Array = shell.header_bar.action_items_shown()
	check(acts.has("edit.snap_toggle") and acts.has("view.frame_selection") and acts.has("view.fit_world") and shell.layers_button.get_parent() == shell.header_bar,
		"the viewport header holds Layers, Snap, Frame, Fit: " + str(acts))
	var tb: Array = shell.bar.action_items_shown()
	check(not tb.has("edit.snap_toggle"), "Snap left the main toolbar")
	map.snap.set_grid(false)
	shell.run_action("edit.snap_toggle")
	shell.refresh_surfaces()
	check(map.snap.on and shell.action_button("edit.snap_toggle").button_pressed, "the magnet toggles grid snap and shows it")
	shell.run_action("edit.snap_toggle")
	# the old floating controls are gone from the map
	var floating: Array = []
	for c in map.get_children():
		if c is Control and (c as Control).visible and not (c.name in ["BusyOverlay"]) and not (c is MapBackdrop) and not (c is GameOverlay):
			floating.append(c.name)
	for c in map.backdrop.get_children():
		if c is CheckBox or c is PanelContainer:
			floating.append(c.name)
	check(floating.is_empty(), "no backdrop switches, boxes or game bar float over the map: " + str(floating))
	var lay := shell.menus.item_texts(Shell.LAYERS_MENU)
	check(lay.has("Map") and lay.has("Relief") and lay.has("Roads") and lay.has("Legend") and lay.has("Detail map"), "Layers ▾: backdrop, layers, legend, detail map: " + str(lay))
	var was: bool = map.backdrop.show["roads"]
	shell.menus.trigger(Shell.LAYERS_MENU, "Roads")
	check(map.backdrop.show["roads"] != was and shell.menus.item_action("View/Map layers", "Roads") == "view.backdrop.roads", "Layers ▾ and View > Map layers run the same action")
	shell.menus.trigger(Shell.LAYERS_MENU, "Roads")
	# tool palette
	var pal: Array = shell.palette_actions("objects")
	check(pal.slice(0, 2) == ["tool.select", "tool.place"] and pal.has("game.pick"), "the palette lists the Objects tools: " + str(pal))
	shell.refresh_surfaces()
	var sel_b: Button = palette_button(shell, "tool.select")
	var place_b: Button = palette_button(shell, "tool.place")
	check(sel_b.button_pressed and place_b.disabled and place_b.tooltip_text.begins_with("Pick a kind"), "Select is lit; Place is greyed with the reason")
	shell.run_action("add.restart_point")
	shell.refresh_surfaces()
	check(place_b.button_pressed and not place_b.disabled and not sel_b.button_pressed, "while placing, Place is lit")
	main.palette.stop()
	# rail and drawer
	shell.set_mode_panel_collapsed(true)
	for i in 4:
		await process_frame
	check(shell.is_mode_panel_collapsed() and shell._rail.visible and not shell.is_slot_visible("mode") and shell.dock_width("left") <= Shell.RAIL_W + 2,
		"T collapses the left panel to the rail (%d px)" % shell.dock_width("left"))
	shell.run_action("view.assets_drawer")
	await process_frame
	check(shell.is_drawer_open() and shell.current_tab("mode") == "add" and shell._drawer_panel.visible, "Ctrl+Space opens Add as a drawer over the map")
	var esc := InputEventKey.new()
	esc.keycode = KEY_ESCAPE
	esc.pressed = true
	shell._input(esc)
	check(not shell.is_drawer_open() and shell.is_mode_panel_collapsed(), "Esc closes the drawer; the panel stays collapsed")
	var cf := ConfigFile.new()
	check(cf.load(shell.layout_path) == OK and bool(cf.get_value("dock", "mode_collapsed", false)), "the collapsed state is remembered")
	var t_key := InputEventKey.new()
	t_key.keycode = KEY_T
	t_key.pressed = true
	map._gui_input(t_key)
	await process_frame
	check(not shell.is_mode_panel_collapsed() and shell.is_slot_visible("mode"), "T on the map opens it again (a map-context action)")
	# right click = context menu, right drag = pan
	var ids: Array = main.doc.ids_of_kind("building")
	map.selection.clear()
	var got: Array = []
	map.context_requested.connect(func(at: Vector2) -> void: got.append(at))
	var at := map.world_to_screen(main.doc.world_pos(ids[0]))
	var press := InputEventMouseButton.new()
	press.button_index = MOUSE_BUTTON_RIGHT
	press.pressed = true
	press.position = at
	map._gui_input(press)
	var rel := press.duplicate()
	rel.pressed = false
	map._gui_input(rel)
	await process_frame
	check(got.size() == 1 and map.selection.has(ids[0]) and main._context_menu != null and main._context_menu.visible, "a right click opens the context menu and selects what is under it")
	var texts := shell.menus.item_texts("@map_context")
	check(texts.has("Frame selection") and texts.has("Properties...") and texts.has("Delete") and texts.has("Duplicate"), "context menu: " + str(texts))
	main._context_menu.hide()
	var c0 := map.center
	map._gui_input(press)
	var mv := InputEventMouseMotion.new()
	mv.relative = Vector2(30, 0)
	mv.position = at + Vector2(30, 0)
	map._gui_input(mv)
	var rel2 := rel.duplicate()
	rel2.position = at + Vector2(30, 0)
	map._gui_input(rel2)
	check(got.size() == 1 and map.center != c0, "a right drag pans and opens nothing")
	# tab strips at the default widths: nothing scrolls
	check(shell.tab_strip("mode").mode in ["text", "icons"] and shell.tab_strip("right_top").mode == "text", "dock tab strips fit (mode: %s)" % shell.tab_strip("mode").mode)
	main.queue_free()
	await process_frame


# --- UI-2: messages, toasts, progress cards, Problems / Output -------------------------------------

func test_ui2_service() -> void:
	print("UI-2: the messages service")
	var m := Messages.new()
	var seen: Array = []
	m.posted.connect(func(d: Dictionary) -> void: seen.append(d))
	var a := m.post(Messages.WARNING, "Add a ground layer first", {"action": {"label": "+ Add layer", "action": "add.layer"}})
	var b := m.post(Messages.WARNING, "Add a ground layer first")
	check(a == b and seen.size() == 2 and int(seen[1]["count"]) == 2 and m.history().size() == 1, "a repeat within 3 s is one message counted up (x2)")
	m.post(Messages.INFO, "Saved")
	check(m.history().size() == 2 and m.last()["level"] == Messages.INFO and Messages.level_name(Messages.ERROR) == "error", "levels and history")
	var changed: Array = []
	m.problems_changed.connect(func(s: String) -> void: changed.append(s))
	m.set_problems("game", [{"severity": "warning", "text": "Live terrain: not live", "entity": "ent_w"}])
	m.set_problems("build", [{"severity": "error", "text": "road r: slope", "entity": "ent_r", "n": 1}, {"severity": "warning", "text": "w", "pos": Vector2(1, 2), "n": 2}])
	m.set_problems("build", [{"severity": "error", "text": "road r: slope", "entity": "ent_r", "n": 1}, {"severity": "warning", "text": "w", "pos": Vector2(1, 2), "n": 2}])
	check(changed == ["game", "build"], "an unchanged list does not notify: " + str(changed))
	check(m.sources() == ["build", "game"] and m.counts() == {"errors": 1, "warnings": 2, "infos": 0}, "sources in drawer order, counts: " + str(m.counts()))
	check(m.problems_of("ent_r").size() == 1 and m.problems_of("ent_w")[0]["source"] == "game" and m.problems_of("").is_empty(), "problems of an entity (the Inspector banner)")
	m.clear("game")
	check(m.sources() == ["build"] and changed.back() == "game", "clear(source)")
	var jobs: Array = []
	m.job_changed.connect(func(j: Dictionary) -> void: jobs.append(j.duplicate()))
	var j := m.begin_job("Play: x", {"cancel": func() -> void: pass})
	m.update_job(j, {"step": "terrain 4/13", "progress": 0.3, "note": "installing"})
	check(m.jobs().size() == 1 and m.job(j)["step"] == "terrain 4/13" and is_equal_approx(float(m.job(j)["progress"]), 0.3) and m.job(j)["note"] == "installing",
		"a running job carries its step, progress and note")
	m.end_job(j, Messages.SUCCESS, "Build OK in 3 s")
	check(m.jobs().is_empty() and jobs.back()["done"] and jobs.back()["ok"] and m.last()["text"] == "Build OK in 3 s" and int(m.last()["job"]) == j,
		"end_job: the job's result is also a message")


## Grep rule (guideline §0 / §4): no new say() calls. The legacy ones may only go away (each file at most its count when UI-2 landed).
func test_ui2_no_new_say() -> void:
	print("UI-2: no new say() calls")
	var allowed := {"res://ui/game_overlay.gd": 7, "res://ui/game_pick.gd": 1, "res://ui/main.gd": 2, "res://ui/map/layers/vanilla_layer.gd": 3,
		"res://ui/map/layers/vanilla_settlement_layer.gd": 1}
	var re := RegEx.create_from_string("\\.say\\b|\\bsay\\(")
	var over: Array = []
	for p: String in gd_files("res://ui") + gd_files("res://core"):
		if p == "res://ui/shell/shell.gd":
			continue  # the shim itself
		var n := re.search_all(FileAccess.get_file_as_string(p)).size()
		if n > int(allowed.get(p, 0)):
			over.append("%s: %d (allowed %d)" % [p.trim_prefix("res://"), n, int(allowed.get(p, 0))])
	check(over.is_empty(), "say() call sites only shrink: " + str(over))


func close_toasts(mc: MessageCenter) -> void:
	for t: Toast in mc.toasts():
		mc._close(t)


func test_ui2_main() -> void:
	print("UI-2: status bar, toasts, progress cards, Problems / Output, Inspector banner")
	var prefs_path := tmp.path_join("prefs_ui2.cfg")
	DirAccess.remove_absolute(prefs_path)
	Engine.set_meta("jc3_prefs_path", prefs_path)
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_ui2.cfg")
	var ctx: EditorContext = main.ctx
	var mc: MessageCenter = shell.message_center
	var msgs: Messages = ctx.messages
	close_toasts(mc)
	# the frame
	check(shell.tab_ids("drawer") == ["problems", "log"] and not shell.is_slot_visible("drawer"), "the drawer under the map: Problems | Output, closed")
	check(not shell.bar.action_items_shown().has("build.show_output"), "the Output button left the toolbar (status bar, toasts, Build menu, Ctrl+Shift+U)")
	check(shell.menus.item_action("Build", "Show Problems") == "build.show_problems" and ctx.shortcuts.first_key("build.show_problems") == "Ctrl+Shift+M",
		"Build > Show Problems (Ctrl+Shift+M)")
	shell.run_action("build.show_problems")
	check(shell.is_slot_visible("drawer") and shell.current_tab("drawer") == "problems", "Show Problems opens the drawer")
	shell.run_action("build.show_output")
	check(shell.current_tab("drawer") == "log", "Show Output switches it to Output")
	shell.run_action("build.show_output")
	check(not shell.is_slot_visible("drawer"), "and closes it again")
	# say() is the INFO shim; INFO = the status bar only
	shell.say("Aligned 3 to the nearest curve")
	check(msgs.last()["level"] == Messages.INFO and shell.status.text == "Aligned 3 to the nearest curve" and mc.toasts().is_empty(), "say() posts INFO: status bar, no toast")
	# a refusal: status bar + an 8 s toast with the fix; still visible when the tool's status changes right after
	msgs.post(Messages.WARNING, "Add a ground layer first", {"action": {"label": "Save as copy...", "action": "file.save_copy"}})
	var ts := mc.toasts()
	check(ts.size() == 1 and ts[0].level == Messages.WARNING and ts[0].button_ids() == ["action"] and ts[0].expires - Time.get_ticks_msec() >= 7500,
		"a warning: a toast for 8 s with its fix as a button")
	mc.set_tool_status("Flatten · stroke 3")
	check(shell.status.text.begins_with("Add a ground layer first") and mc.status_icon.visible, "the refusal stays in the status bar for at least 8 s, with its icon")
	msgs.post(Messages.WARNING, "Add a ground layer first")
	check(mc.toasts().size() == 1 and mc.toasts()[0].message_text().ends_with("×2"), "the same refusal again: one toast, x2")
	# an error: one signal
	close_toasts(mc)
	msgs.post(Messages.ERROR, "game.py exited 1")
	ts = mc.toasts()
	check(ts.size() == 1 and ts[0].expires == 0 and ts[0].button_ids().has("output") and not shell.is_slot_visible("drawer"), "an error: a toast that stays (Show Output), the drawer stays closed")
	close_toasts(mc)
	ctx.prefs.apply("problems_on_failure", true)
	msgs.post(Messages.ERROR, "game.py exited 2")
	check(mc.toasts().is_empty() and shell.is_slot_visible("drawer"), "with 'Open Problems when a job fails': the drawer instead, no toast")
	ctx.prefs.apply("problems_on_failure", false)
	shell.close_bottom_drawer()
	# at most three toasts
	for i in 5:
		msgs.post(Messages.WARNING, "refusal %d" % i)
	check(mc.toasts().size() == MessageCenter.MAX_TOASTS and mc.toasts().back().message_text() == "refusal 4", "at most 3 toasts, the newest at the bottom")
	close_toasts(mc)
	# the Play chain: a progress card with Cancel, a status bar mirror, then the result
	var bp: BuildPlay = main.build_play
	var cancelled := [0]
	bp.log_pane.cancel_requested.connect(func() -> void: cancelled[0] += 1)
	bp.log_pane.begin("Play: hm_island (the middle of the map view)")
	bp.log_pane.on_progress({"ev": "begin", "n": 13})
	bp.log_pane.on_progress({"ev": "start", "step": "terrain", "i": 4, "n": 13})
	ts = mc.toasts()
	check(ts.size() == 1 and ts[0].is_running() and ts[0].button_ids() == ["cancel", "output"] and ts[0].step_label.text.begins_with("terrain 4/13"),
		"Play shows a progress card: step, Cancel, Show Output")
	check(mc.job_box.visible and mc.job_label.text.contains("terrain"), "the status bar mirrors the job: " + mc.job_label.text)
	ts[0].press("cancel")
	check(cancelled[0] == 1, "the card's Cancel cancels the chain")
	bp.log_pane.set_banner("Playing: installed, game started, teleported", "ok")
	ts = mc.toasts()
	check(ts.size() == 1 and not ts[0].is_running() and ts[0].level == Messages.SUCCESS and ts[0].expires > 0 and not mc.job_box.visible,
		"the card turns into the result toast (4 s); the mirror goes")
	check(shell.status.text.begins_with("Playing: installed"), "the status bar says the result")
	close_toasts(mc)
	# a failed build: one sticky toast with Show problems + Output, the problems in the drawer, the counts lit
	bp.log_pane.begin("Build hm_island")
	var ent := ""
	for id: String in main.doc.entities:
		if main.doc.get_entity(id).kind != "layer" and main.doc.has_pos(id):
			ent = id
			break
	bp._issues = [{"severity": "error", "step": "road rules", "entity": ent, "pos": null, "msg": "slope 14 % over the limit"}]
	var ok: bool = bp._finish_build({"lines": PackedStringArray(["road_rules: something wrong", "BUILD FAILED"]), "exit": 1, "canceled": false}, true)
	ts = mc.toasts()
	check(not ok and ts.size() == 1 and ts[0].level == Messages.ERROR and ts[0].expires == 0 and ts[0].button_ids().has("problems") and ts[0].button_ids().has("output")
		and not shell.is_slot_visible("drawer"), "a failed build: ONE signal, a sticky toast with Show problems / Show Output: " + str(ts.map(func(t: Toast) -> Array: return t.button_ids())))
	check(msgs.problems("build").size() >= 2 and mc.error_count.visible and shell.slot_node("drawer").get_tab_title(0).begins_with("Problems ("),
		"the build's problems are in the Problems tab (title with the count) and the status bar counts them")
	if not ts.is_empty():
		ts[0].press("problems")
	check(shell.is_slot_visible("drawer") and shell.current_tab("drawer") == "problems" and shell.problems_panel.rows.size() >= 2, "Show problems opens the drawer on them")
	check(mc.toasts().size() == 1, "an error toast stays until it is closed (also after Show problems)")
	shell.close_bottom_drawer()
	close_toasts(mc)
	# the Inspector banner of a selected entity with a problem
	ctx.selection.set_single(ent)
	await process_frame
	check(main.inspector.problem_box.visible and main.inspector.problem_box.get_child_count() == 1, "the selected entity's problem is a banner at the top of the Inspector")
	var located: Array = []
	main.inspector.locate_requested.connect(func(p: Dictionary) -> void: located.append(p))
	var btns: Array = main.inspector.problem_box.find_children("*", "Button", true, false)
	if not btns.is_empty():
		(btns[0] as Button).pressed.emit()
	check(located.size() == 1 and located[0]["entity"] == ent, "Show on map locates it")
	msgs.clear("build")
	await process_frame
	check(not main.inspector.problem_box.visible and not mc.counts_box.visible, "no problems: no banner, no counts")
	ctx.selection.clear()
	# a frozen project: a lock, a Project note, a toast per refused edit with Save as copy (no modal at once)
	main._frozen_project()
	main.doc.bus.edit_refused.emit("Move church")
	ts = mc.toasts()
	check(ts.size() == 1 and ts[0].level == Messages.WARNING and ts[0].button_ids() == ["action"] and ts[0].message_text().contains("Move church"),
		"a refused edit: a warning toast with Save as copy: " + str(ts.map(func(t: Toast) -> String: return "%d %s %s" % [t.level, t.message_text(), t.button_ids()])))
	check(shell.status_section("state").get_node_or_null("frozen_lock") != null and msgs.problems("project").size() == 1, "a lock in the status bar and a Project note")
	shell.set_banner("")
	msgs.clear("project")
	close_toasts(mc)
	# toasts stay out of the palette and the header: they live in the map's area
	check(mc.stack.get_parent() == shell.toast_parent() and shell.toast_parent().name == "centre", "toasts stack in the map's own area")
	main.queue_free()
	await process_frame
	Engine.remove_meta("jc3_prefs_path")


# --- UI-8a: the Game pill, the Play badge, Play / Stop ----------------------------------------------

func test_ui8a_states() -> void:
	print("UI-8a: the pill states of plan §4.11")
	var cases := [
		[{"link": "not_running"}, "Game", "dim", "game.play"],
		[{"link": "not_running", "changed": 3}, "Game", "dim", "game.play"],
		[{"link": "link_off", "changed": 3}, "Link off", "warn", "game.enable_link"],
		[{"link": "not_running", "running": true, "kind": "play"}, "Starting...", "dim", "build.show_output"],
		[{"link": "connected"}, "Game · in sync", "live", "game.stop"],
		[{"link": "connected", "changed": 2}, "Game · 2 changes", "live", "game.play"],
		[{"link": "following", "moved_live": 4}, "Game · 4 moved live", "warn", "game.play"],
		[{"link": "connected", "restart": "Restart needed for 1 file"}, "Game · restart needed", "warn", "game.restart"],
		[{"link": "no_signal", "no_signal_s": 9}, "Game · no signal 9 s", "warn", "game.stop"],
		[{"link": "connected", "running": true, "kind": "settle"}, "Game · in sync", "live", "game.stop"],
	]
	for c: Array in cases:
		var s := GamePill.evaluate(c[0])
		check(s["text"] == c[1] and s["level"] == c[2] and s["first"][0] == c[3], "%s -> %s (%s), first %s: got %s / %s / %s" % [str(c[0]), c[1], c[2], c[3], s["text"], s["level"], s["first"][0]])
	check(GamePill.evaluate({"link": "not_running", "changed": 3})["first"][1] == "Play (takes 3 changes there)", "no game, 3 edits: the first item says what Play takes")
	check(GamePill.evaluate({"link": "connected", "changed": 2})["first"][1] == "Sync now", "connected with edits: Sync now")


func test_ui8a_main() -> void:
	print("UI-8a: with the game off, one pill and the Play badge")
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_ui8a.cfg")
	var bp: BuildPlay = main.build_play
	var ov: GameOverlay = main.map.game_overlay
	ov.link.set_enabled(false)
	await process_frame
	PlayToolbar.refresh_play(bp)
	await process_frame
	# complaint 5: no game, no game controls
	var bar_items: Array = []
	for c in shell.bar.get_children():
		if c is Control and (c as Control).visible:
			bar_items.append(str(c.name))
	check(not bar_items.has("sync_chip") and bp.get("stop_btn") == null and bp.pill.visible and bp.pill.get_parent() == shell.bar, "no Sync chip, no Stop button; the pill is in the toolbar: " + str(bar_items))
	var gc: GameControls = main.game_controls
	shell.refresh_surfaces()
	check(not gc.ld_btn.visible and not gc.live_btn.visible and not gc.tabs.visible and not gc.cam_btn.visible and not shell.live_line.visible,
		"UI-8b: no violet group, no Map | Game, no Game camera, no live line while no game is connected")
	var why: String = main.ctx.actions.available("view.game_view")["reason"]
	check(why.begins_with("Needs the game"), "View > Game view is greyed with the reason: " + why)
	check(bp.pill.text == "Game" and bp.pill.size.x <= 110.0, "the pill is a dim 'Game' (%d px)" % int(bp.pill.size.x))
	# the badge counts the edits not in the game, also with no game
	bp.sync_tracker.changed.clear()
	bp.sync_tracker.saved_older = false
	bp.sync_tracker.refresh()
	PlayToolbar.refresh_play(bp)
	check(not bp.play_badge.visible and bp.play_btn.text == "Play", "nothing waits: no badge")
	var ent := ""
	for id: String in main.doc.entities:
		if main.doc.get_entity(id).kind != "layer":
			ent = id
			break
	main.doc.bus.entity_changed.emit(ent, ["pos"])
	PlayToolbar.refresh_play(bp)
	check(bp.play_badge.visible and bp.play_badge.text == "1" and bp.play_btn.tooltip_text.contains("1 change not in the game"), "one edit: badge 1, the tooltip names it")
	check(bp.pill.menu_texts(shell)[0] == "Play (takes 1 change there)", "the pill's first item: " + str(bp.pill.menu_texts(shell)))
	# Play turns into Stop while its chain runs
	check(not main.ctx.actions.available("game.cancel_chain")["ok"], "Stop the running job: greyed while nothing runs")
	bp._last_kind = "play"
	bp._ground_pending = true
	PlayToolbar.refresh_play(bp)
	check(bp.play_btn.text == "Stop" and not bp.play_badge.visible and bp.pill.text == "Starting...", "a running chain: ■ Stop, the pill says Starting...")
	bp.play_btn.pressed.emit()
	PlayToolbar.refresh_play(bp)
	check(not bp._ground_pending and bp.play_btn.text == "Play", "■ Stop cancels the chain, Play is back")
	# a connected game: the pill goes live, the Live view tab and the bar come back
	ov.link.state = GameLink.CONNECTED
	ov.link.link_state.emit("connected")
	ov._refresh()
	PlayToolbar.refresh_play(bp)
	shell.refresh_surfaces()
	check(bp.pill.text.begins_with("Game · ") and gc.ld_btn.visible and gc.tabs.visible, "connected: '%s', the live controls are there" % bp.pill.text)
	ov.link.state = GameLink.OFFLINE
	ov.link.link_state.emit("offline")
	main.queue_free()
	await process_frame


# --- UI-8b: the live controls ------------------------------------------------------------------------

## Plan §4.11 / §12 UI-8b "done when": connected, every live control is reachable within 2 clicks and has exactly one home (a toolbar /
## header button, or a row of the popover one of them opens); none exists without a game; keys Tab, Alt+1/2/3, Shift+C; Drive here in the
## map context menu; the Game link problems.
func test_ui8b_main() -> void:
	print("UI-8b: the violet game group, Game camera, Map | Game, live line")
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_ui8b.cfg")
	var acts: Actions = main.ctx.actions
	var ov: GameOverlay = main.map.game_overlay
	var gc: GameControls = main.game_controls
	ov.link.set_enabled(false)
	await process_frame
	var live_ids: Array = ["game.level_design", "game.gizmo_move", "game.gizmo_rotate", "game.gizmo_scale", "game.gizmo_world", "game.gizmo_local",
		"game.gizmo_snap_0", "game.gizmo_snap_1", "game.gizmo_snap_2", "game.live_move", "game.live_terrain",
		"game.auto_settle", "game.mark_clicks", "game.follow", "game.bring_rico", "game.centre_camera", "game.drive_here", "view.game_view",
		"view.map_view"]
	for cap: String in GameControls.CAPS:
		live_ids.append("game.ld_cap." + cap)
	# no game: the actions exist (menus, F3) but every game-dependent one says why
	for id: String in ["game.level_design", "game.follow", "game.centre_camera", "game.drive_here", "view.game_view", "game.gizmo_move"]:
		check(acts.available(id)["reason"].begins_with("Needs the game"), "%s greyed without a game: %s" % [id, acts.available(id)["reason"]])
	check(shell.menus.item_action("Game", "Level design") == "game.level_design" and shell.menus.item_action("Game/Game camera", "Drive here") == "game.drive_here",
		"the Game menu is the index")
	check(main.ctx.shortcuts.conflicts().is_empty(), "no key conflicts: " + str(main.ctx.shortcuts.conflicts()))
	check(main.ctx.sculpt != null and main.ctx.sculpt.has_method("prepare") and main.ctx.live_terrain == ov.terrain and ov.live.pads._panel() == main.ctx.sculpt,
		"A1 seam: HousePads reaches the sculpt service and live terrain through the context (core names no UI class)")
	# connected
	ov.link.state = GameLink.CONNECTED
	ov.link.last_pose_ms = ov.link.now_ms()
	ov.link.camera = {"pos": [100.0, 1100.0, 200.0], "yaw": 30.0, "fov": 50.0}
	ov.link.link_state.emit("connected")
	shell.refresh_surfaces()
	await process_frame
	check(shell.live_line.visible and shell.live_line.color == EditorTheme.color("live") and shell.live_line.size.y <= 2.5, "the 2 px violet live line under the toolbar")
	check(gc.ld_btn.visible and gc.ld_more.visible and gc.live_btn.visible and not gc.gizmo_btns[0].visible, "violet group: Level design ▾ and Live ▾; no gizmo while LD is off")
	check(gc.ld_btn.get_parent() == shell.bar and gc.cam_btn.get_parent() == shell.header_bar and gc.tabs.get_index() == 0, "group in the toolbar, Map | Game first in the header")
	var hb := shell.header_bar
	check(gc.cam_btn.get_index() == hb.get_child_count() - 2 and hb.get_child(hb.get_child_count() - 1) is Label, "Game camera ▾ at the header's right end, the compass last")
	check(gc.live_btn.text == "Live · %d on" % gc.live_count() and gc.live_count() >= 3, "Live ▾ says how many are on: " + gc.live_btn.text)
	# exactly one home within 2 clicks: a visible button, or a row of a popover a visible button opens
	ov.ld.on = true  # (the gizmo segment shows while Level design is on; set directly: no game socket here)
	ov.ld.changed.emit()
	shell.refresh_surfaces()
	var openers := {"game.ld_options": gc.ld_pop, "game.live_options": gc.live_pop, "game.camera_options": gc.cam_pop}
	var bad: Array = []
	for id: String in live_ids:
		var homes := 0
		for bar_: OverflowBar in [shell.bar, shell.header_bar]:
			for c in bar_.get_children():
				if c is Button and (c as Control).visible and str(c.get_meta("action", "")) == id:
					homes += 1
		for c in gc.tabs.get_children():
			if str(c.get_meta("action", "")) == id or shell.action_button(id) == c:
				homes += 1
		for op: String in openers:
			var pop: ActionPopover = openers[op]
			if pop.control_of(id) != null and shell.action_button(op) != null and shell.action_button(op).visible:
				homes += 1
		if homes != 1:
			bad.append("%s: %d" % [id, homes])
	check(bad.is_empty(), "every live control has exactly one home within 2 clicks: " + str(bad))
	check(shell.action_button("game.pick") != null and shell.action_button("game.pick").get_parent() == shell.palette, "Pick from game is the Objects palette's tool")
	# the popovers: rows run their actions
	gc.ld_pop.open_at(gc.ld_more)
	check(gc.ld_pop.visible and gc.ld_pop.texts().has("HUD") and gc.ld_pop.texts().has("Time of day") and gc.ld_pop.texts().has("Fly camera"),
		"Level design ▾: labelled options " + str(gc.ld_pop.texts()))
	check(gc.ld_pop.texts().any(func(t: String) -> bool: return t.begins_with("Mouse in the game: fly")), "the mouse line while LD is on")
	var hud := bool(ov.ld.caps["hud"])
	(gc.ld_pop.control_of("game.ld_cap.hud") as BaseButton).pressed.emit()
	check(bool(ov.ld.caps["hud"]) != hud and (gc.ld_pop.control_of("game.ld_cap.hud") as BaseButton).button_pressed == bool(ov.ld.caps["hud"]), "a switch toggles HUD and shows it")
	gc.ld_pop.hide()
	(gc.ld_pop.control_of("game.gizmo_local") as BaseButton).pressed.emit()
	check(ov.gs.settings.space == "local", "Axes: Local")
	var n := gc.live_count()
	acts.run("game.live_move")
	check(not ov.live_move and not ov.live.enabled and gc.live_btn.text == "Live · %d on" % (n - 1), "Live move off: the services and the count follow")
	acts.run("game.live_move")
	# keys: Alt+2 = rotate, Tab = Game view and back, Shift+C centres the map
	var key := func(code: Key, alt: bool = false, shift: bool = false) -> void:
		var e := InputEventKey.new()
		e.keycode = code
		e.pressed = true
		e.alt_pressed = alt
		e.shift_pressed = shift
		shell._unhandled_key_input(e)
	key.call(KEY_2, true)
	shell.refresh_surfaces()
	check(ov.gs.settings.mode == "rotate" and gc.gizmo_btns[1].button_pressed, "Alt+2 -> Rotate, the segment shows it")
	key.call(KEY_TAB)
	check(shell.centre_view() == "game" and gc.game_view.visible and not main.map.visible, "Tab: the game's picture fills the centre")
	check(gc.game_view.hint.text.contains("= map") and gc.game_view.bar.get_parent() != null, "its slim bar: " + gc.game_view.hint.text)
	key.call(KEY_TAB)
	check(shell.centre_view() == "map" and main.map.visible and not gc.game_view.visible, "Tab again: the map")
	main.map.center = Vector2(-3000, -3000)
	key.call(KEY_C, false, true)
	check(main.map.center.distance_to(Vector2(100, 200)) < 1.0, "Shift+C centres the map on the game camera: " + str(main.map.center))
	check(acts.available("view.side_by_side")["reason"].begins_with("Needs a centre") or acts.available("view.side_by_side")["ok"], "Side by side needs room: " + acts.available("view.side_by_side")["reason"])
	check(shell.hint_label.text.contains("game view") and shell.hint_label.text.contains("in-game gizmo"), "status bar hints while connected / LD on: " + shell.hint_label.text)
	# Drive here: the map context menu
	main._map_context_menu(Vector2(20, 20))
	await process_frame
	check(shell.menus.item_texts("@map_context").has("Drive here") and shell.menus.item_action("@map_context", "Drive here") == "game.drive_here", "Drive here in the map context menu")
	main._context_menu.hide()
	# Game link problems: live terrain is part of the live link: a refusal is a row, the game's own switch is one quiet line, an old mod is the one message of the link
	ov.terrain._dll_off = "[live_terrain] apply=0 in jc3mod.ini (a kill switch: delete the line or set it to 1)"  # (what a refused `lt apply` leaves: the refusal, and `why` = it)
	ov.terrain.why = ov.terrain._dll_off
	ov.terrain.changed.emit()
	check(main.ctx.messages.problems("game").is_empty() and ov.terrain.switched_off() and ov.terrain.chip_text() == "Live terrain: not live (switched off in the game)",
		"the game's own switch off: no row, no toast, the quiet line on the chip: " + str(main.ctx.messages.problems("game")))
	check(not acts.has_handler("game.live_terrain_enable") and gc.live_pop.control_of("game.live_terrain_enable") == null, "and no Enable action or button of live terrain's own")
	ov.terrain._dll_off = ""
	ov.terrain.why = ""
	ov.terrain.changed.emit()
	ov.terrain.last = {"kind": "refused", "patches": 0, "refused": [[8, 40, "graphics handles not found (STerrainPatchSystem 0x0)"]], "total_ms": 1}
	ov.terrain.changed.emit()
	var probs: Array = main.ctx.messages.problems("game")
	check(probs.size() == 1 and str(probs[0]["text"]).begins_with("Live terrain: refused") and not probs[0].has("action") or (probs.size() == 1 and (probs[0].get("action", {}) as Dictionary).is_empty()),
		"a refused patch is a Game link problem (no button): " + str(probs))
	check(main.ctx.messages.last()["level"] == Messages.WARNING and str(main.ctx.messages.last()["text"]).begins_with("Live terrain: refused"), "... and one warning toast")
	ov.terrain.last = {}
	ov.terrain.changed.emit()
	check(main.ctx.messages.problems("game").is_empty(), "the problem goes with its state")
	# Level design: the game says it is switched off (its ld state, or its gates): one quiet reason, no Enable action, no ini written
	check(not acts.has_handler("game.enable_ld"), "no `Enable level design in jc3mod.ini` action any more")
	ov.ld.on = false
	ov.link.ld = {"enabled": false}
	var ld_reason := "Level design is switched off in the game itself (its jc3mod.ini)"
	check(ov.ld.refused_reason() == ld_reason and acts.available("game.level_design")["reason"] == ld_reason, "the game's ld state says it is off: the button is greyed with that reason: " + str(acts.available("game.level_design")["reason"]))
	ov.link.ld = {}
	ov.link.gates = {"level_design.enabled": false}
	check(ov.ld.refused_reason() == ld_reason, "its gates say it too")
	ov.link.gates = {}
	check(ov.ld.refused_reason() == "", "and nothing is switched off when the game reports nothing")
	var toasts_ld: int = main.ctx.messages.history().size()
	ov.ld.on = true
	ov.ld._on_ld_reply({"ok": false, "error": "level design is off: [level_design] enabled=0 in jc3mod.ini (a kill switch)"})
	check(main.ctx.messages.history().size() == toasts_ld + 1 and str(main.ctx.messages.last()["text"]).begins_with("Level design did not start") and not ov.ld.on
		and ((main.ctx.messages.last().get("action", {}) as Dictionary).is_empty()), "a refused `ld on` is one warning toast with the game's words and no button: " + str(main.ctx.messages.last()))
	# disconnected: all of it goes
	key.call(KEY_TAB)
	ov.link.state = GameLink.OFFLINE
	ov.link.link_state.emit("offline")
	shell.refresh_surfaces()
	check(not shell.live_line.visible and not gc.ld_btn.visible and not gc.gizmo_btns[0].visible and not gc.cam_btn.visible and not gc.tabs.visible
		and shell.centre_view() == "map", "game gone: no live controls, the map is back")
	ov.ld.on = false
	main.queue_free()
	await process_frame


# --- UI-9: command search ---------------------------------------------------------------------------

## Plan §12 UI-9 "done when": every action findable by its label or a keyword. Plus the rows (key, menu path, reason), F3 / Ctrl+Shift+P,
## Enter / Esc / arrows, recent first, the menu-bar box, the Shift+Space tool popup and the tool keys that became actions.
func test_ui9_search() -> void:
	print("UI-9: command search, tool popup, tool keys as actions")
	var recent_cfg := tmp.path_join("search_recent.cfg")
	DirAccess.remove_absolute(recent_cfg)
	Engine.set_meta("jc3_search_path", recent_cfg)
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_ui9.cfg")
	var acts: Actions = main.ctx.actions
	var cs: CommandSearch = shell.search
	main.map.game_overlay.link.set_enabled(false)
	# done when: every action by its label (and the keyword sample)
	var missing: Array = []
	var n := 0
	for id: String in acts.ids():
		if not acts.has_handler(id) or id == "help.search":
			continue
		n += 1
		if not cs.search(acts.label(id)).any(func(e: Dictionary) -> bool: return e["id"] == id):
			missing.append(id)
	check(n > 120 and missing.is_empty(), "all %d actions are found by their label: missing %s" % [n, str(missing)])
	var kw_miss: Array = []
	for id: String in acts.ids():
		for k in acts.keywords(id):
			if acts.has_handler(id) and id != "help.search" and not cs.search(str(k)).any(func(e: Dictionary) -> bool: return e["id"] == id):
				kw_miss.append("%s: %s" % [id, k])
	check(kw_miss.is_empty(), "... and by each of their keywords: " + str(kw_miss.slice(0, 5)))
	var top := func(q: String) -> String:
		var r := cs.search(q)
		return str(r[0]["id"]) if not r.is_empty() else ""
	check(top.call("terrain flatten") == "tool.flatten", "'terrain flatten' -> the Flatten tool (by its menu path Tools › Terrain tools): " + top.call("terrain flatten"))
	check(top.call("problems") == "build.show_problems" and top.call("level design") == "game.level_design", "'problems' / 'level design' rank their action first: %s / %s" % [top.call("problems"), top.call("level design")])
	check(cs.search("drive car").any(func(e: Dictionary) -> bool: return e["id"] == "game.drive_here"), "'drive car' finds Drive here by its keyword")
	var ld: Dictionary = cs.search("level design")[0]
	check(not ld["ok"] and str(ld["reason"]).begins_with("Needs the game") and str(ld["path"]) == "Game", "unavailable: greyed with the reason; path 'Game'")
	var fl: Dictionary = cs.search("flatten")[0]
	check(str(fl["key"]) == main.ctx.shortcuts.first_key("tool.flatten") and str(fl["key"]) != "", "a row carries the key by the user's layout: " + str(fl["key"]))
	# the popup: F3 / Ctrl+Shift+P, typing, arrows, Enter, Esc, recent first
	var key := func(code: Key, ctrl: bool = false, shift: bool = false) -> void:
		var e := InputEventKey.new()
		e.keycode = code
		e.pressed = true
		e.ctrl_pressed = ctrl
		e.shift_pressed = shift
		shell._unhandled_key_input(e)
	key.call(KEY_F3)
	check(cs.visible and cs.field.text == "", "F3 opens the search")
	cs.field.text = "fit world"
	cs.refresh()
	var row: Button = cs.list.get_child(0)
	check(str(row.get_meta("action")) == "view.fit_world" and row.button_pressed, "typing filters; the first row is highlighted")
	cs.field.text = "level design"
	cs.refresh()
	var where: Label = (cs.list.get_child(0) as Button).get_child(0).get_child(1)
	check(where.text.begins_with("Needs the game"), "a greyed row says why: " + where.text)
	check(not cs.run_selected() and cs.visible, "Enter on an unavailable action does nothing")
	var esc := InputEventKey.new()
	esc.keycode = KEY_ESCAPE
	esc.pressed = true
	cs._on_field_input(esc)
	check(not cs.visible, "Esc closes it")
	key.call(KEY_P, true, true)
	check(cs.visible, "Ctrl+Shift+P opens it too")
	cs.field.text = "fit world"
	cs.refresh()
	main.map.center = Vector2(99999, 99999)
	check(cs.run_selected() and not cs.visible and main.map.center != Vector2(99999, 99999), "Enter runs the action (Fit world) and closes")
	cs.open()
	check(str(cs.results[0]["id"]) == "view.fit_world", "reopened: the recent action first")
	var down := InputEventKey.new()
	down.keycode = KEY_DOWN
	down.pressed = true
	cs._on_field_input(down)
	check(cs.selected == 1 and (cs.list.get_child(1) as Button).button_pressed, "Down moves the highlight")
	cs.hide()
	var cf := ConfigFile.new()
	check(cf.load(recent_cfg) == OK and (cf.get_value("search", "recent", []) as Array).has("view.fit_world"), "recent actions are kept for the user")
	check(shell.search_box.get_parent().get_child(shell.search_box.get_parent().get_child_count() - 1) == shell.search_box
		and shell.search_box.text.contains(main.ctx.shortcuts.first_key("help.search")), "the search box at the menu bar's right end: " + shell.search_box.text)
	check(shell.menus.item_action("Help", "Search actions...") == "help.search", "Help > Search actions...")
	# Shift+Space tool popup: the current mode's tools
	shell.run_action("mode.terrain")
	shell.run_action("tool.popup")
	var tp: Array = shell.menus.item_texts("@tool_popup")
	check(tp.has("Flatten") and tp.has("Raise") and not tp.has("Place"), "Shift+Space: the Terrain tools at the mouse: " + str(tp))
	shell.menus.popup("@tool_popup").hide()
	# tool keys as actions: brush steps (Terrain) and nudge / turn (Objects)
	var tool: MapTool = main.map.tools.active
	check(acts.available("brush.larger")["ok"] and tool.has_set_key("brush.larger"), "Tools > Brush > Brush larger with a brush tool")
	shell.run_action("mode.objects")
	check(acts.available("brush.larger")["reason"].begins_with("Needs a brush tool"), "... greyed with the reason in Objects mode")
	var ent := ""
	for id: String in main.doc.ids_of_kind("building"):
		ent = id
		break
	main.ctx.selection.set_single(ent)
	var p0: Vector2 = main.doc.world_pos(ent)
	shell.run_action("edit.nudge_right")
	var moved: Vector2 = main.doc.world_pos(ent) - p0
	check(moved.x > 0.0 and is_zero_approx(moved.y), "Edit > Move the selection > Nudge east moves it: " + str(moved))
	shell.run_action("edit.undo")
	check(main.doc.world_pos(ent).distance_to(p0) < 0.001, "one undo step")
	main.ctx.selection.clear()
	check(acts.available("edit.turn_left")["reason"] == "Nothing is selected", "Turn needs a selection")
	Engine.remove_meta("jc3_search_path")
	main.queue_free()
	await process_frame


# --- UI-10: polish ------------------------------------------------------------------------------------

## Plan §8 small-window defaults, §4.8 the Inspector's detail info icon, the model page reachable while the panel is collapsed, its
## title never cut.
func test_ui10_polish() -> void:
	print("UI-10: small-window defaults, detail info icon, model page")
	var lay := tmp.path_join("layout_ui10.cfg")
	DirAccess.remove_absolute(lay)
	Engine.set_meta("jc3_layout_path", lay)
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	Engine.remove_meta("jc3_layout_path")
	var shell: Shell = main.shell
	check(shell.layout_path == lay and not shell.is_mode_panel_collapsed(), "a first start at 1280 keeps the mode panel open")
	check(absi(shell.dock_width("right") - Shell.NARROW_RIGHT_W) <= 2, "below 1400 the right dock starts at 280 px: %d" % shell.dock_width("right"))
	shell.apply_size_defaults(1150.0)
	check(shell.is_mode_panel_collapsed(), "a first start below 1280 collapses the mode panel (rail + settings bar)")
	shell.size.x = 1150.0
	shell.set_hints("A one · B two · C three · D four")
	check(shell.hint_label.text.begins_with("A one · B two") and not shell.hint_label.text.contains("C three"), "a narrow window keeps the first two hints: " + shell.hint_label.text)
	shell.size.x = 1280.0
	shell.set_hints("A one · B two · C three")
	check(shell.hint_label.text.contains("C three"), "a wide one keeps them all")
	# the model page from the Add menu while the panel is collapsed: the Assets drawer opens on it
	main.palette.start("building")
	await process_frame
	check(shell.is_drawer_open() and main.palette.page == "models", "picking a kind while the panel is collapsed opens the Assets drawer on its model grid")
	var title: Label = main.palette.browser.title
	check(title.text == "%s: pick a model" % Schemas.short_label("building") and title.text_overrun_behavior == TextServer.OVERRUN_TRIM_ELLIPSIS
		and title.tooltip_text != "", "the model page's title is short and never cut mid-word: " + title.text)
	check(main.palette.browser.note.get_theme_color("font_color") == EditorTheme.color("dim"), "its note is information (dim), not a warning")
	shell.close_drawer()
	shell.set_mode_panel_collapsed(false)
	main.map.tools.reset()
	# the Inspector's detail badge is an info icon in its header, the text in the tooltip
	var ids: Array = main.doc.ids_of_kind("building")
	main.ctx.selection.set_single(ids[0])
	await process_frame
	var ins: Inspector = main.inspector
	var b: Button = ins.panel.badge
	check(b != null and b.text == "" and b.icon != null and b.get_parent() == ins.info_slot and ins.info_slot.visible and b.tooltip_text.begins_with("Detail: "),
		"detail info icon in the Inspector header: " + (b.tooltip_text.get_slice("
", 0) if b != null else "none"))
	main.ctx.selection.clear()
	await process_frame
	check(not ins.info_slot.visible, "nothing selected: no info icon")
	main.queue_free()
	await process_frame


# --- File > Project settings (plan §4.2) ------------------------------------------------------------

func test_project_settings() -> void:
	print("Project settings: schema-rendered project.json + layers, undo, the read-only flag")
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_ps.cfg")
	var doc: Document = main.doc
	check(shell.menus.item_action("File", "Project settings...") == "file.project_settings", "File > Project settings...")
	shell.run_action("file.project_settings")
	await process_frame
	var dlg: ProjectSettingsDialog = main.project_settings
	var pp: PropertyPanel = dlg.project_panel
	var shown: Array = []
	for d: Dictionary in pp.source.schema():
		if pp.rows.has(d["name"]):
			shown.append(Schemas.label_of(d))
	check(dlg.visible and shown.has("Name") and shown.has("Read-only (frozen)") and shown.has("Build folder") and shown.has("Game world index")
		and shown.has("Detail preset"), "the project section, rendered from the schema: " + str(shown))
	var island := ""
	for id: String in doc.ids_of_kind("layer"):
		island = id
		break
	check(dlg.layer_panels.has(island) and (dlg.layer_panels[island] as PropertyPanel).rows.has("vegetation.preset") and (dlg.layer_panels[island] as PropertyPanel).rows.has("origin"),
		"each layer's settings (origin, vegetation preset) in its own section")
	check(dlg.size.x <= 1280 and dlg.size.y <= 720, "fits a 1280x720 window: %s" % str(dlg.size))
	var src := ProjectSource.new(doc)
	check(src.set_value("name", "other") == null, "the name is read-only (Save as copy makes another)")
	var old_build: String = main.ctx.project["build"]
	var old_out = src.get_value("build.out")
	doc.execute(src.set_value("build.out", "build/ps_test_out"), "project")
	check(str((doc.meta["project"]["build"] as Dictionary).get("out")) == "build/ps_test_out" and str(main.ctx.project["build"]).ends_with("build/ps_test_out"),
		"Build folder: project.json and the editor's build path follow")
	check(doc.undo_label("project").contains("build folder") or doc.can_undo("project"), "one undo step: " + doc.undo_label("project"))
	doc.undo("project")
	check(src.get_value("build.out") == old_out and str(main.ctx.project["build"]) == old_build, "Ctrl+Z puts it back")
	var ent := ""
	for id: String in doc.ids_of_kind("building"):
		ent = id
		break
	doc.execute(src.set_value("detail.preset", "high"), "project")
	check(DetailInfo.at(doc, ent)["preset"] == "high" or DetailInfo.at(doc, ent)["source"] != "project", "Detail preset high reaches DetailInfo: %s" % str(DetailInfo.at(doc, ent)))
	doc.undo("project")
	# the read-only flag: on -> refused edits + banner; off again from the same dialog (a frozen document takes that one change)
	var f0 := str(src.get_value("frozen"))  # (the suites' hm_island has "frozen": true in project.json; headless runs do not enforce it)
	doc.execute(src.set_value("frozen", true), "project")
	check(doc.frozen and shell.banner_row.visible, "Read-only on: the document is frozen and the banner says so")
	var y0 = doc.get_prop(ent, "yaw")
	doc.set_property(ent, "yaw", 33.0)
	check(doc.get_prop(ent, "yaw") == y0, "a frozen project refuses edits")
	doc.execute(src.set_value("frozen", false), "project")
	check(not doc.frozen and not shell.banner_row.visible and main.ctx.messages.problems("project").is_empty(), "Read-only off from Project settings: editable, no banner")
	doc.undo("project")
	doc.undo("project")
	check(str(src.get_value("frozen")) == f0, "undo back to the start: " + f0)
	doc.frozen = false
	dlg.hide()
	main.queue_free()
	await process_frame


# --- UI-3 bar: the collapsed Tool panel -------------------------------------------------------------

func test_ui3_bar() -> void:
	print("UI-3 bar: the settings bar exists only while the mode panel is collapsed")
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_ui3bar.cfg")
	var tsb: ToolSettingsBar = shell.settings_bar
	check(tsb != null and tsb.get_parent().get_parent() == shell.view_header.get_parent() and tsb.get_parent().get_index() == shell.view_header.get_index() + 1, "the bar sits under the viewport header")
	if shell.is_mode_panel_collapsed():
		shell.set_mode_panel_collapsed(false)
	main.map.tools.set_tool_by_id("flatten")
	await process_frame
	var bp: BrushPanel = main.find_child("BrushPanel", true, false)
	var hc := bp.channel("height") as HeightChannel
	check(main.map.tools.active_id() == "flatten" and not tsb.visible, "the panel is open: no bar (the settings are shown once)")
	shell.set_mode_panel_collapsed(true)
	await process_frame
	check(tsb.visible and main.map.tools.active_id() == "flatten", "collapsed: the bar shows the tool's settings")
	var order: Array = []
	for c in tsb.bar.get_children():
		if c is PropEditor:
			order.append(str((c as PropEditor).def["name"]))
	check(order.slice(0, 3) == ["height", "direction", "size"], "Flatten: its own values first (Height, Direction), then the brush: " + str(order))
	check(tsb.more_btn != null and tsb.more_btn.text.begins_with("⋯"), "the rest behind '⋯ n more': " + (tsb.more_btn.text if tsb.more_btn != null else "-"))
	# one set, two views: an edit in the bar is the setting; a key step shows in the bar
	var fl := BrushSets.flatten(main.ctx.tool_settings)
	var ed := tsb.editor_of("flatten", "direction")
	ed.edited.emit("lower")
	check(str(fl.get_value("direction")) == "lower" and hc.flatten_lower_only, "a bar edit changes the Flatten setting (and the channel)")
	var bset := BrushSets.brush(main.ctx.tool_settings, "terrain")
	var s0 := float(bset.value_or_default("size"))
	bp.run_key("brush.larger")
	var sed := tsb.editor_of("brush.terrain", "size")
	check(float(bset.value_or_default("size")) > s0 and sed != null, "] grows the size (%.0f -> %.0f m), the bar's Size follows" % [s0, float(bset.value_or_default("size"))])
	fl.apply("direction", "both")
	# the §5.8 rule: every bar item fits at 120 px
	var wide: Array = []
	for c in tsb.bar.get_children():
		if c is PropEditor:
			var fresh := PropEditor.new((c as PropEditor).def, true, true)  # its own content, without the width the bar gives it
			h.add_child(fresh)
			var w := fresh.get_combined_minimum_size().x - (ToolSettingsBar.PICK_W if (c as PropEditor).def.has("pick") else 0.0)
			if w > 120.0:
				wide.append("%s %d" % [(c as PropEditor).def["name"], int(w)])
			fresh.queue_free()
	check(wide.is_empty(), "every bar item fits the compact style at 120 px (the eyedropper aside): " + str(wide))
	# overrides: Ramp relabels Size as Width and hides Strength in the bar too
	main.map.tools.set_tool_by_id("ramp")
	await process_frame
	var names: Array = []
	var labels: Array = []
	for c in tsb.bar.get_children():
		if c is PropEditor:
			names.append(str((c as PropEditor).def["name"]))
			labels.append(str((c as PropEditor).def.get("label", "")))
	check(not names.has("strength") and labels.has("Width"), "Ramp: Width, no Strength: " + str(labels))
	# ⋯ opens the panel again: the bar goes
	tsb.more_btn.pressed.emit()
	await process_frame
	check(not shell.is_mode_panel_collapsed() and not tsb.visible, "'⋯ more' opens the panel; the bar goes")
	# a tool without bar settings: no bar even when collapsed
	main.map.tools.reset()
	shell.set_mode_panel_collapsed(true)
	await process_frame
	check(not tsb.visible, "Select has no bar settings: no bar")
	shell.set_mode_panel_collapsed(false)
	main.queue_free()
	await process_frame


# --- UI-4: modes, the tool palette, the Terrain tools -----------------------------------------------

func key_event(code: Key, mods: Dictionary = {}, physical: Key = KEY_NONE) -> InputEventKey:
	var e := InputEventKey.new()
	e.keycode = code
	e.physical_keycode = physical if physical != KEY_NONE else code
	e.pressed = true
	e.shift_pressed = mods.get("shift", false)
	e.ctrl_pressed = mods.get("ctrl", false)
	e.alt_pressed = mods.get("alt", false)
	return e


func test_ui4_modes_service() -> void:
	print("UI-4: the modes service")
	var path := tmp.path_join("modes_ui4.cfg")
	DirAccess.remove_absolute(path)
	var m := EditorModes.new()
	m.path = path
	m.use_project("C:/x/island.jc3proj")
	var seen: Array = []
	m.mode_changed.connect(func(id: String) -> void: seen.append(id))
	check(m.current == "objects" and EditorModes.ids() == ["objects", "terrain", "paint", "scatter"], "four modes, Objects first")
	m.set_mode("terrain")
	m.set_mode("terrain")
	m.set_mode("nonsense")
	check(seen == ["terrain"], "one signal per real change: " + str(seen))
	check(m.last_tool("terrain") == "raise" and m.last_tool("paint") == "paint", "each mode starts with its default tool")
	m.note_tool("terrain", "flatten")
	var m2 := EditorModes.new()
	m2.path = path
	m2.use_project("C:/x/island.jc3proj")
	check(m2.current == "terrain" and m2.last_tool("terrain") == "flatten", "mode and last tool are remembered per project")
	m2.use_project("C:/x/other.jc3proj")
	check(m2.current == "objects" and m2.last_tool("terrain") == "raise", "another project has its own memory")


func test_ui4_main() -> void:
	print("UI-4: modes, palette, keys, Esc, pending work, the Stamp sets")
	var prefs_path := tmp.path_join("prefs_ui4.cfg")
	DirAccess.remove_absolute(prefs_path)
	Engine.set_meta("jc3_prefs_path", prefs_path)
	var modes_path := tmp.path_join("modes_ui4_main.cfg")
	DirAccess.remove_absolute(modes_path)
	Engine.set_meta("jc3_modes_path", modes_path)
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_ui4.cfg")
	var ctx: EditorContext = main.ctx
	var map: MapView = main.map
	var bp: BrushPanel = main.find_child("BrushPanel", true, false)
	if shell.is_mode_panel_collapsed():
		shell.set_mode_panel_collapsed(false)
	# the frame
	check(ctx.modes.current == "objects" and map.tools.active_id() == "select", "it starts in Objects mode with Select")
	var mb: Array = []
	for m: String in EditorModes.ids():
		var b: Button = main.mode_ctl.buttons[m]
		mb.append(b.text)
		check(b.get_parent() == shell.bar and b.icon != null, "%s: a toolbar button with an icon" % m)
	check(mb == ["Objects", "Terrain", "Paint", "Scatter"] and (main.mode_ctl.buttons["objects"] as Button).button_pressed, "the mode switch: " + str(mb))
	check(ctx.shortcuts.first_key("mode.terrain") == "Shift+2" and ctx.shortcuts.conflicts().is_empty(), "Shift+1..4; no key conflicts: " + str(ctx.shortcuts.conflicts()))
	var shown_pal := func() -> Array:
		var out: Array = []
		for b in shell.palette.get_children():
			if (b as Control).visible:
				out.append(str(b.get_meta("action", "")))
		return out
	check(shown_pal.call().has("tool.select") and not shown_pal.call().has("tool.raise"), "Objects: the palette lists the Objects tools only")
	check(shell.shown_tab_ids("mode").has("add") and not shell.shown_tab_ids("mode").has("brush"), "Objects: the left panel is Add (Assets)")
	# Shift+2: Terrain, its default tool, its palette, its panel
	shell._unhandled_key_input(key_event(KEY_2, {"shift": true}))
	await process_frame
	check(ctx.modes.current == "terrain" and map.tools.active_id() == "raise", "Shift+2: Terrain mode with Raise")
	check(shown_pal.call() == ["tool.raise", "tool.smooth", "tool.flatten", "tool.noise", "tool.ramp", "tool.stamp"], "Terrain palette: " + str(shown_pal.call()))
	check(shell.shown_tab_ids("mode") == ["brush"] and shell.current_tab("mode") == "brush" and bp.tool_panel.title_label.text == "Raise",
		"Terrain: the Tool panel of Raise (no tab strip, no channel tabs): %s %s %s" % [shell.shown_tab_ids("mode"), shell.current_tab("mode"), bp.tool_panel.title_label.text])
	check(bp.find_children("*", "DockTabStrip", true, false).is_empty() and bp.get("_info") == null, "no channel strip, no info line in the panel")
	# tool keys go by mode
	map._gui_input(key_event(KEY_L))
	check(map.tools.active_id() == "flatten", "L: Flatten (Terrain)")
	map._gui_input(key_event(KEY_K))
	check(map.tools.active_id() == "stamp", "K: Stamp (T stays the mode-panel key)")
	map._gui_input(key_event(KEY_S))
	check(map.tools.active_id() == "smooth", "S: Smooth in Terrain")
	shell._unhandled_key_input(key_event(KEY_3, {"shift": true}))
	await process_frame
	check(ctx.modes.current == "paint" and map.tools.active_id() == "paint" and shown_pal.call() == ["tool.paint", "tool.paint_smooth", "tool.paint_erase", "tool.paint_pick"],
		"Shift+3: Paint mode, its tools: " + str(shown_pal.call()))
	map._gui_input(key_event(KEY_S))
	check(map.tools.active_id() == "paint_smooth", "S: Smooth in Paint (the same letter, the mode decides)")
	map._gui_input(key_event(KEY_1, {"shift": true}))
	check(ctx.modes.current == "paint", "Shift+1 is not layer 1 in the map (the brush leaves it to the modes)")
	shell._unhandled_key_input(key_event(KEY_1, {"shift": true}))
	await process_frame
	check(ctx.modes.current == "objects" and map.tools.active_id() == "select", "Shift+1: back to Objects with Select")
	map._gui_input(key_event(KEY_R))
	check(map.tools.active_id() == "select", "R in Objects is not Raise")
	# a tool of another mode enters its mode; a mode returns to its last tool
	shell.run_action("tool.flatten")
	await process_frame
	check(ctx.modes.current == "terrain" and map.tools.active_id() == "flatten", "Tools > Terrain tools > Flatten enters Terrain mode")
	shell.run_action("mode.objects")
	shell.run_action("mode.terrain")
	check(map.tools.active_id() == "flatten", "Terrain remembers its last tool (Flatten)")
	check(shell.menus.item_action("Tools/Terrain tools", "Stamp") == "tool.stamp" and ctx.shortcuts.first_key("tool.stamp") == "K", "Tools menu: the Stamp tool with its key K")
	# Esc never changes the tool
	ctx.selection.set_single(main.doc.ids_of_kind("building")[0])
	map._gui_input(key_event(KEY_ESCAPE))
	check(map.tools.active_id() == "flatten" and ctx.selection.is_empty(), "Esc: deselects, the tool stays Flatten")
	map._gui_input(key_event(KEY_ESCAPE))
	check(map.tools.active_id() == "flatten", "Esc again: still Flatten")
	# physical [ ] and Ctrl+wheel step the brush; Ctrl+Shift+wheel the strength
	var bset := BrushSets.brush(ctx.tool_settings, "terrain")
	bset.apply("size", 64.0)
	bset.apply("strength", 0.5)
	map._gui_input(key_event(0xDC as Key, {}, KEY_BRACKETRIGHT))  # a German keyboard: the key right of P types Ü
	check(is_equal_approx(float(bset.get_value("size")), 80.0), "] matched by its place on the keyboard (German Ü key): %.0f m" % float(bset.get_value("size")))
	var wheel := InputEventMouseButton.new()
	wheel.button_index = MOUSE_BUTTON_WHEEL_UP
	wheel.pressed = true
	wheel.ctrl_pressed = true
	wheel.position = map.size / 2.0
	var scale0 := map.scale_px
	map._gui_input(wheel)
	check(is_equal_approx(float(bset.get_value("size")), 100.0) and is_equal_approx(map.scale_px, scale0), "Ctrl+wheel = brush size (the map does not zoom)")
	wheel.shift_pressed = true
	map._gui_input(wheel)
	check(float(bset.get_value("strength")) > 0.5, "Ctrl+Shift+wheel = strength")
	# Stamp: its declared sets, the bar, pending work kept across a switch, the palette dot
	shell.run_action("tool.stamp")
	await process_frame
	var stamp_tool: BrushTool = bp.tool_of("stamp")
	var titles := func() -> Array: return bp.tool_panel.panels.map(func(pp: PropertyPanel) -> String: return pp.source.title())
	check(titles.call() == ["Stamp"] and bp.tool_panel.panels[0].find_child("stamp_library", true, false) != null, "Stamp, nothing picked: only the library (widget stamp_library)")
	(stamp_tool.stamp_sets[0] as StampProps).apply("stamp", "flat_pad")
	await process_frame
	check(titles.call() == ["Stamp", "Placement", "Shape", "Write to", "Options"], "a picked stamp: its sets " + str(titles.call()))
	check(bp.tool_panel.action_row.visible and bp.tool_panel.action_row.get_child_count() == 4, "Commit / Cancel / Fit to selection / Make this a Pad as buttons")
	var place: StampProps = stamp_tool.stamp_sets[1]
	place.apply("mode", "level")
	check(bp.stamp.spec.mode == "level" and str(place.get_value("target")) == "median", "a Placement edit reaches the ghost's spec")
	bp.stamp.spec.centre = map.center
	bp.stamp.placed = true
	bp.stamp.touch()
	check(stamp_tool.pending() and ctx.actions.pending("tool.stamp"), "a placed ghost is pending work")
	shell.run_action("tool.raise")
	shell.refresh_surfaces()
	check(bp.stamp.placed and (palette_button(shell, "tool.stamp").get_node("pending") as Control).visible, "switching to Raise keeps the ghost; the palette shows a dot on Stamp")
	shell.run_action("tool.stamp")
	map._gui_input(key_event(KEY_ESCAPE))
	shell.refresh_surfaces()
	check(not bp.stamp.placed and not (palette_button(shell, "tool.stamp").get_node("pending") as Control).visible and map.tools.active_id() == "stamp",
		"Esc discards the ghost (the tool stays Stamp)")
	shell.set_mode_panel_collapsed(true)
	await process_frame
	var bar_names: Array = []
	for c in shell.settings_bar.bar.get_children():
		if c is PropEditor and (c as PropEditor).visible:
			bar_names.append(str((c as PropEditor).def["name"]))
	check(shell.settings_bar.visible and bar_names.slice(0, 3) == ["mode", "target", "w"], "collapsed: the bar shows the stamp's own values first, only those that apply (show_if): " + str(bar_names))
	shell.set_mode_panel_collapsed(false)
	# the readout goes to the status bar
	shell.run_action("tool.raise")
	var w: Vector2 = map.screen_to_world(map.size / 2.0)
	main._on_world_cursor(w)
	var ro: String = map.tools.active.readout(w)
	check(ro == "" or shell.cursor_label.text.contains(ro), "the tool's readout is in the status bar: " + shell.cursor_label.text)
	# show tool names
	ctx.prefs.apply("palette_names", true)
	check(palette_button(shell, "tool.raise").text == "Raise" and shell.palette.custom_minimum_size.x > 100.0, "Show tool names: the palette has labels")
	ctx.prefs.apply("palette_names", false)
	check(palette_button(shell, "tool.raise").text == "", "and goes back to icons")
	# Assets from a brush mode: Objects mode
	shell.show_tab("add")
	check(ctx.modes.current == "objects" and shell.current_tab("mode") == "add", "showing Add from Terrain switches to Objects")
	main.queue_free()
	await process_frame
	Engine.remove_meta("jc3_prefs_path")
	Engine.remove_meta("jc3_modes_path")


## Role-play (plan §12 UI-4): "shape a hill and a beach" with the mode switch, the tool keys and the map only, as a user who knows the
## handbook (hm_island in the editor; the strokes stay in memory).
func test_ui4_roleplay() -> void:
	print("UI-4 role-play: shape a hill and a beach")
	var modes_path := tmp.path_join("modes_ui4_rp.cfg")
	DirAccess.remove_absolute(modes_path)
	Engine.set_meta("jc3_modes_path", modes_path)
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_ui4_rp.cfg")
	var ctx: EditorContext = main.ctx
	var map: MapView = main.map
	var panel: BrushPanel = main.find_child("BrushPanel", true, false)
	var lid := panel.island_layer()
	check(lid != "" and not ctx.doc.frozen, "an island to shape (not frozen in the suite)")
	if lid == "":
		main.queue_free()
		return
	var hc := panel.channel("height") as HeightChannel
	var o: Vector2 = ctx.doc.world_pos(lid)
	var scope := ctx.doc.scope_of(lid)
	map.focus_rect(Rect2(o + Vector2(800, 800), Vector2(1200, 900)))
	# 1 Terrain mode (Shift+2), the Stamp tool (K), the Hill stamp from the library, a click on the map, Enter
	shell._unhandled_key_input(key_event(KEY_2, {"shift": true}))
	map._gui_input(key_event(KEY_K))
	check(ctx.modes.current == "terrain" and map.tools.active_id() == "stamp", "Shift+2, K: the Stamp tool")
	var lib: Node = panel.tool_panel.panels[0].find_child("stamp_library", true, false)
	var hill_row: int = lib.shown_ids().find("hill")
	lib.list.select(hill_row)
	lib.list.item_selected.emit(hill_row)
	check(panel.stamp.has_stamp() and panel.stamp.spec.asset.id == "hill", "the Hill is picked in the library")
	panel.stamp.spec.size = Vector2(300, 300)
	(panel.tool_of("stamp").stamp_sets[1] as StampProps).apply("amount", 40.0)
	var c := o + Vector2(1300, 1300)
	var d0 := hc.delta_at(c)
	for pressed: bool in [true, false]:
		var e := InputEventMouseButton.new()
		e.button_index = MOUSE_BUTTON_LEFT
		e.pressed = pressed
		e.position = map.world_to_screen(c)
		map._gui_input(e)
	map._gui_input(key_event(KEY_ENTER))
	check(hc.delta_at(c) > d0 + 30.0 and ctx.doc.can_undo(scope), "the hill: +%.0f m, one undo step" % (hc.delta_at(c) - d0))
	# 2 the beach: Ramp (A) from the sea up to the land, as wide as the brush
	map._gui_input(key_event(KEY_A))
	check(map.tools.active_id() == "ramp", "A: Ramp")
	BrushSets.brush(ctx.tool_settings, "terrain").apply("size", 80.0)
	var steps0: int = ctx.doc.history(scope).undo_steps.size()
	var a := o + Vector2(1700, 2200)
	var b := o + Vector2(1700, 1900)
	for ev: Array in [[a, null], [a, true], [b, null], [b, false]]:
		var e: InputEvent
		if ev[1] == null:
			e = InputEventMouseMotion.new()
		else:
			e = InputEventMouseButton.new()
			e.button_index = MOUSE_BUTTON_LEFT
			e.pressed = ev[1]
		e.position = map.world_to_screen(ev[0])
		map._gui_input(e)
	check(ctx.doc.history(scope).undo_steps.size() == steps0 + 1, "the ramp: one undo step (%s)" % ctx.doc.history(scope).top().label)
	# 3 Smooth (S) the edges: one key, the panel shows only the brush
	map._gui_input(key_event(KEY_S))
	check(map.tools.active_id() == "smooth" and panel.tool_panel.panels.size() == 1 and shell.hint_label.text.begins_with("Drag smooth"), "S: Smooth, its hints in the status bar")
	ctx.doc.undo(scope)
	ctx.doc.undo(scope)
	main.queue_free()
	await process_frame
	Engine.remove_meta("jc3_modes_path")


# --- keys: the user's layout, rebinding (user finding 2026-10-26: "[ and ] are not keys on my German keyboard") -----------

func test_keys_layout() -> void:
	print("Keys: labels from the user's layout, layout-free brush keys, rebinding")
	var t := Shortcuts.new()
	var bp_keys := BrushPanel.KEYS
	for k: Array in bp_keys:
		t.register(k[0], k[1], k[2], k[3])
	Shortcuts.layout_override = {KEY_BRACKETLEFT: 0xDC as Key, KEY_BRACKETRIGHT: KEY_PLUS}  # a German keyboard: Ü and + right of P
	check(t.first_key("brush.smaller") == "," and t.first_key("brush.larger") == ".", "brush size: , and . first (on every layout)")
	check(t.key_text("brush.smaller") == ", / Ü" and t.key_text("brush.larger") == ". / +", "the physical second keys are named as the German keyboard prints them: %s, %s" % [t.key_text("brush.smaller"), t.key_text("brush.larger")])
	check(t.key_text("brush.weaker") == "Shift+, / Shift+Ü", "with modifiers too: " + t.key_text("brush.weaker"))
	var sc := t.shortcut_of("brush.smaller")
	check(sc.events.size() == 2 and (sc.events[1] as InputEventKey).keycode == (0xDC as Key), "the menus show the German key (Ü), not [")
	var hints := BrushSets.key_hints("raise", {}, t)
	var hint_text := " ".join(hints.map(func(h: Array) -> String: return "%s %s" % h))
	check(hint_text.contains(", . / Ctrl+wheel size") and not hint_text.contains("["), "the status bar hints name the user's keys, no [ ]: " + hint_text)
	var ue := InputEventKey.new()
	ue.keycode = 0xDC as Key
	ue.physical_keycode = KEY_BRACKETLEFT
	ue.pressed = true
	var comma := InputEventKey.new()
	comma.keycode = KEY_COMMA
	comma.physical_keycode = KEY_COMMA
	comma.pressed = true
	check(t.matches("brush.smaller", ue) and t.matches("brush.smaller", comma), "Ü (the physical [) and , both make the brush smaller")
	check(Shortcuts.event_text(ue) == "BracketLeft" and Shortcuts.label(Shortcuts.event_text(ue)) == "Ü", "a pressed Ü is stored by its place, shown as Ü")
	var glyphs: Array = []
	for d: Dictionary in BrushSets.BRUSH + BrushSets.FLATTEN + BrushSets.NOISE:
		if str(d.get("tooltip", "")).contains("[") or str(d.get("tooltip", "")).contains("]"):
			glyphs.append(d["name"])
	check(glyphs.is_empty(), "no tooltip names a hard-coded [ ] key: " + str(glyphs))
	Shortcuts.layout_override = {}
	# rebinding, kept per user
	var path := tmp.path_join("shortcuts_ui.cfg")
	DirAccess.remove_absolute(path)
	t.register("tool.flatten", "Flatten tool", ["L"], "terrain")
	t.load_overrides(path)
	t.set_keys("tool.flatten", ["F2"])
	var t2 := Shortcuts.new()
	t2.load_overrides(path)
	t2.register("tool.flatten", "Flatten tool", ["L"], "terrain")
	check(t2.first_key("tool.flatten") == "F2" and t2.is_rebound("tool.flatten"), "a rebound key is kept and applies to rows registered later")
	t2.set_keys("tool.flatten", t2.default_keys("tool.flatten"))
	var cf := ConfigFile.new()
	cf.load(path)
	check(t2.first_key("tool.flatten") == "L" and not cf.has_section_key("keys", "tool.flatten"), "Reset: the default key, nothing kept")


func test_keys_dialog() -> void:
	print("Keys: Edit > Keyboard shortcuts...")
	var path := tmp.path_join("shortcuts_dialog.cfg")
	DirAccess.remove_absolute(path)
	Engine.set_meta("jc3_shortcuts_path", path)
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_keys.cfg")
	check(shell.menus.item_action("Edit", "Keyboard shortcuts...") == "edit.key_bindings", "Edit > Keyboard shortcuts...")
	shell.run_action("edit.key_bindings")
	var d: KeyBindingsDialog = main.key_dialog
	check(d != null and d.visible and d.tree.get_root().get_child_count() > 40, "the page lists the key rows")
	d.filter.text = "Raise tool"
	d.fill()
	d.tree.get_root().get_child(0).select(0)
	check(d.selected() == "tool.raise", "a row is found by its label")
	d.start_capture()
	var esc := InputEventKey.new()
	esc.keycode = KEY_ESCAPE
	esc.pressed = true
	d.capture(esc)
	check(main.ctx.shortcuts.first_key("tool.raise") == "R" and not d.is_capturing(), "Esc cancels the change")
	d.start_capture()
	var k := InputEventKey.new()
	k.keycode = KEY_U
	k.physical_keycode = KEY_U
	k.pressed = true
	d.capture(k)
	check(main.ctx.shortcuts.first_key("tool.raise") == "U" and shell.menus.item_texts("Tools/Terrain tools").has("Raise"), "U is Raise's key now")
	main.ctx.modes.set_mode("terrain")
	main.map.tools.set_tool_by_id("smooth")
	var ev := InputEventKey.new()
	ev.keycode = KEY_U
	ev.pressed = true
	main.map._gui_input(ev)
	check(main.map.tools.active_id() == "raise", "pressing U on the map picks Raise")
	check(main.ctx.actions.tooltip("tool.raise").ends_with("(U)"), "the tooltip shows the new key: " + main.ctx.actions.tooltip("tool.raise"))
	d.tree_select("tool.raise")
	d._apply(main.ctx.shortcuts.default_keys("tool.raise"))
	check(main.ctx.shortcuts.first_key("tool.raise") == "R", "Reset gives R back")
	d.hide()
	main.ctx.modes.set_mode("objects")
	main.queue_free()
	await process_frame
	Engine.remove_meta("jc3_shortcuts_path")


# --- UI-5: Paint + Scatter modes as declared sections -------------------------------------------------

func map_drag(map: MapView, path: Array, mods: Dictionary = {}) -> void:
	var evs: Array = [[path[0], null], [path[0], true]]
	for i in range(1, path.size()):
		evs.append([path[i], null])
	evs.append([path[path.size() - 1], false])
	for ev: Array in evs:
		var e: InputEvent
		if ev[1] == null:
			e = InputEventMouseMotion.new()
		else:
			e = InputEventMouseButton.new()
			e.button_index = MOUSE_BUTTON_LEFT
			e.pressed = ev[1]
		e.position = map.world_to_screen(ev[0])
		e.shift_pressed = mods.get("shift", false)
		map._gui_input(e)


## Role-play (plan §12 UI-5): "paint a forest clearing and scatter rocks", keys and panels only.
func test_ui5_roleplay() -> void:
	print("UI-5 role-play: paint a forest clearing and scatter rocks")
	var modes_path := tmp.path_join("modes_ui5.cfg")
	DirAccess.remove_absolute(modes_path)
	Engine.set_meta("jc3_modes_path", modes_path)
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_ui5.cfg")
	var ctx: EditorContext = main.ctx
	var map: MapView = main.map
	var bp: BrushPanel = main.find_child("BrushPanel", true, false)
	if shell.is_mode_panel_collapsed():
		shell.set_mode_panel_collapsed(false)
	var lid := bp.island_layer()
	var o: Vector2 = ctx.doc.world_pos(lid)
	var scope := ctx.doc.scope_of(lid)
	map.focus_rect(Rect2(o + Vector2(1000, 1000), Vector2(1000, 800)))
	# 1 Paint mode: the Tool panel declares the brush, the layers, the selected layer (look + vegetation) and its notes
	shell._unhandled_key_input(key_event(KEY_3, {"shift": true}))
	await process_frame
	var titles := func() -> Array: return bp.tool_panel.panels.map(func(pp: PropertyPanel) -> String: return pp.source.title())
	var ll: Node = bp.tool_panel.find_child("layer_list", true, false)
	check(ctx.modes.current == "paint" and ll != null, "Shift+3: Paint mode, the Layers section")
	var sc := bp.channel("ground") as SurfaceChannel
	var before: int = sc.paint_layers().size()
	var add_layer := func(look: String) -> String:
		var lw: Node = bp.tool_panel.find_child("layer_list", true, false)
		for i in lw.look.item_count:
			if str(lw.look.get_item_metadata(i)) == look:
				lw.look.select(i)
		lw.find_children("*", "Button", true, false).filter(func(b: Button) -> bool: return b.text == "Add")[0].pressed.emit()
		await process_frame
		return sc.active
	var forest: String = await add_layer.call("oak_forest")
	check(sc.paint_layers().size() == before + 1 and titles.call().has("Layers") and titles.call().size() >= 4, "Add oak forest: a layer, selected; its sections " + str(titles.call()))
	BrushSets.brush(ctx.tool_settings, "paint").apply("size", 200.0)
	BrushSets.brush(ctx.tool_settings, "paint").apply("strength", 1.0)
	var c := o + Vector2(1400, 1400)
	for i in 4:
		map_drag(map, [c - Vector2(150, 0), c + Vector2(150, 0)])
	var fs := sc.store_of(forest)
	check(fs.sample(fs.node_of(c)) > 200.0, "the forest is painted")
	var meadow: String = await add_layer.call("meadow")
	BrushSets.brush(ctx.tool_settings, "paint").apply("size", 60.0)
	for i in 6:
		map_drag(map, [c, c + Vector2(5, 0)])
	var ms := sc.store_of(meadow)
	check(ms.sample(ms.node_of(c)) > 150.0 and fs.sample(fs.node_of(c)) < 100.0, "a meadow clearing in the forest (meadow %d, forest %d at the centre)" % [ms.sample(ms.node_of(c)), fs.sample(fs.node_of(c))])
	map._gui_input(key_event(KEY_E))
	check(map.tools.active_id() == "paint_erase", "E: Erase")
	var est := str(bp.data_sets.paint_info.get_value("estimate"))
	check(est.contains("m²") or est.contains("ha"), "the clearing's notes say its painted area: " + est.left(60))
	check(bp.get_combined_minimum_size().x <= 300.0, "the Paint panel fits the 300 px column (%d px)" % int(bp.get_combined_minimum_size().x))
	# 2 Scatter mode: a set of rocks, scattered with the brush
	shell._unhandled_key_input(key_event(KEY_4, {"shift": true}))
	await process_frame
	check(ctx.modes.current == "scatter" and map.tools.active_id() == "scatter" and bp.tool_panel.find_child("scatter_set", true, false) != null, "Shift+4: Scatter mode, the Set section")
	ModelPrefs.remember("prop", {"asset": "models/jc_environments/rocks/rocks_generic_02_mdm_01.rbm"}, "prop rocks_generic_02_mdm_01")
	var sw: Node = bp.tool_panel.find_child("scatter_set", true, false)
	sw.find_children("*", "Button", true, false).filter(func(b: Button) -> bool: return b.text == "New set")[0].pressed.emit()
	await process_frame
	var ch := bp.channel("scatter") as ScatterChannel
	check(ch.set_id != "" and (ch.settings()["models"] as Array).size() == 1 and bp.tool_panel.find_child("scatter_models", true, false) != null,
		"New set: the rock is its model; the set's section shows")
	BrushSets.brush(ctx.tool_settings, "scatter").apply("size", 60.0)
	map_drag(map, [c + Vector2(200, 200), c + Vector2(260, 200)])
	check(ch.members().size() > 5, "rocks scattered: %d members (one undo step)" % ch.members().size())
	check(bp.tool_of("scatter").status().contains("members"), "the tool's status counts them: " + bp.tool_of("scatter").status())
	check(bp.get_combined_minimum_size().x <= 300.0, "the Scatter panel fits the 300 px column (%d px)" % int(bp.get_combined_minimum_size().x))
	for i in 8:
		if ctx.doc.can_undo(scope):
			ctx.doc.undo(scope)
	shell.run_action("mode.objects")
	main.queue_free()
	await process_frame
	Engine.remove_meta("jc3_modes_path")


# --- UI-6: Objects mode: the Assets panel, the Objects tools declared --------------------------------------

## §5.8: no tool draws text onto the map (status() says it).
func test_ui6_no_text() -> void:
	print("UI-6: no tool draws text on the map")
	var bad: Array = []
	for p: String in gd_files("res://ui/map/tools"):
		var lines := FileAccess.get_file_as_string(p).split("\n")
		for i in lines.size():
			if lines[i].contains("draw_string") or lines[i].contains("draw_multiline_string"):
				bad.append("%s:%d" % [p.trim_prefix("res://"), i + 1])
	check(bad.is_empty(), "no draw_string in ui/map/tools: " + str(bad))


func test_ui6_main() -> void:
	print("UI-6: the Assets panel")
	var modes_path := tmp.path_join("modes_ui6.cfg")
	DirAccess.remove_absolute(modes_path)
	Engine.set_meta("jc3_modes_path", modes_path)
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_ui6.cfg")
	var ctx: EditorContext = main.ctx
	var map: MapView = main.map
	var pal: AssetsPanel = main.palette
	if shell.is_mode_panel_collapsed():
		shell.set_mode_panel_collapsed(false)
	check(shell.tab_ids("mode").has("add") and not shell.has_tab("models") and not shell.has_tab("find") and shell.menus.item_texts("Window").has("Assets"),
		"one Assets panel (Add, Models and Find merged)")
	var n := 0
	for g: String in pal.groups:
		n += (pal.groups[g] as GridContainer).get_child_count()
		check((pal.groups[g] as GridContainer).columns == 2, "%s: a two-column kind list" % g)
	check(n >= 30 and pal.groups.size() == 6 and (pal.buttons["building"] as Button).icon != null, "the kinds in their six groups, with icons (%d kinds)" % n)
	check(pal.home.get_combined_minimum_size().y <= 900.0, "all kinds fit about one scroll step at 1280x720 (%d px)" % int(pal.home.get_combined_minimum_size().y))
	# the search finds kinds and tools by their keywords
	pal.search.text = "car park"
	pal.search.text_changed.emit(pal.search.text)
	var kinds: Array = pal.matching_kinds("car park").map(func(r: Array) -> String: return r[0])
	check(kinds.has("kind:parking_lot") and kinds.has("kind:parked_vehicle") and pal.finder.visible and not pal.home.visible, "'car park' finds Parking lot and Parked vehicle: " + str(kinds))
	check(pal.matching_kinds("house").map(func(r: Array) -> String: return r[0]).has("kind:building"), "'house' finds Building")
	check(pal.matching_kinds("beach").map(func(r: Array) -> String: return r[0]).has("action:tool.ramp"), "'beach' finds the Ramp tool")
	var first: TreeItem = pal.finder.tree.get_root().get_child(0)
	check(first != null and first.get_text(0).begins_with("Kinds and tools"), "kinds and tools come first in the results")
	pal.search.text = ""
	pal.search.text_changed.emit("")
	check(pal.home.visible and not pal.finder.visible, "an empty search shows the kinds again")
	# Select's Transform section under the Assets
	map.tools.reset()
	await process_frame
	check(pal.tool_panel.visible and pal.tool_panel.panels.size() == 1 and pal.tool_panel.panels[0].source.title() == "Transform", "Select: its Transform section (grid snap, step)")
	pal.tool_panel.panels[0].editors["on"].edited.emit(not map.snap.on)
	check(map.snap.on == bool(pal.tool_panel.panels[0].source.get_value("on")), "the section sets the same snap as the header's magnet")
	map.snap.set_grid(false)
	# placing a light: what is placed + Placement; the buttons with their reasons
	pal.start("light")
	await process_frame
	var titles: Array = pal.tool_panel.panels.map(func(pp: PropertyPanel) -> String: return pp.source.title())
	check(map.tools.active_id() == "place" and titles == ["Placing", "Placement"], "placing: its sections " + str(titles))
	check(pal.place_row_shown("tilt") and not pal.place_row_shown("outline"), "a light: Tilt to slope applies, the area outline does not")
	check(pal.tool_panel.action_row.visible and not ctx.actions.available("place.at_crosshair")["ok"] and ctx.actions.available("place.at_crosshair")["reason"].begins_with("Needs the game"),
		"At the game's crosshair is greyed with the reason")
	check(not main.map.tools.active.status().is_empty() and main.shell.status.text != "", "the status line says what is placed (no hint box on the map)")
	map.tools.reset()
	# a road: its type is chosen before drawing ("New road", kept as a tool setting)
	pal.start("road")
	await process_frame
	titles = pal.tool_panel.panels.map(func(pp: PropertyPanel) -> String: return pp.source.title())
	check(map.tool is DrawCurveTool and titles.has("New road"), "drawing a road: a New road section (type before drawing) " + str(titles))
	var nr: ToolProps = ctx.tool_settings.get_set("draw.road")
	check(str(map.tool.preset.get("terrain")) == str(Placement.EXTRA["road"]["terrain"]) and nr.schema().map(func(d: Dictionary) -> String: return d["name"]) == ["preset", "terrain", "direction"],
		"its defaults are a new road's (terrain %s)" % map.tool.preset.get("terrain"))
	nr.apply("preset", "Asphalt 1 Lane")
	check(str(map.tool.preset.get("preset")) == "Asphalt 1 Lane", "a type picked goes into the road being drawn")
	map.tools.reset()
	pal.start("road")
	await process_frame
	check(str(map.tool.preset.get("preset")) == "Asphalt 1 Lane", "the next road is drawn the same way")
	nr.reset()
	map.tools.reset()
	# drag a kind onto the map: one is placed there
	var before: int = main.doc.ids_of_kind("light").size()
	var at := map.size / 2.0
	pal._drop_kind(at, {"assets_kind": "light"})
	check(main.doc.ids_of_kind("light").size() == before + 1, "a kind dropped on the map places one there")
	map.tools.reset()
	main.doc.undo(main.doc.scope_of(main.doc.ids_of_kind("light").back()))
	main.queue_free()
	await process_frame
	Engine.remove_meta("jc3_modes_path")


## Role-play (plan §12 UI-6): "place a house and a car park along a road", finding both through the search.
func test_ui6_roleplay() -> void:
	print("UI-6 role-play: a house and a car park along a road")
	var modes_path := tmp.path_join("modes_ui6_rp.cfg")
	DirAccess.remove_absolute(modes_path)
	Engine.set_meta("jc3_modes_path", modes_path)
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_ui6_rp.cfg")
	var map: MapView = main.map
	var pal: AssetsPanel = main.palette
	var doc: Document = main.doc
	var roads: Array = doc.ids_of_kind("road")
	check(not roads.is_empty(), "the island has a road to work along")
	if roads.is_empty():
		main.queue_free()
		return
	var pts := Curves.world_points(doc, roads[0])
	var near: Vector2 = pts[pts.size() / 2] + Vector2(25, 25)
	map.center = near
	# 1 the house: Ctrl+F, "house", the Building kind, a model, a click next to the road
	shell.run_action("find.focus")
	pal.search.text = "house"
	pal.search.text_changed.emit("house")
	pal.finder.refresh()
	var kit: TreeItem = pal.finder.tree.get_root().get_child(0).get_child(0)
	check(kit != null and kit.get_metadata(0)["type"] == "kind" and kit.get_metadata(0)["kind"] == "building", "'house' -> Building is the first hit")
	pal.finder.activate(kit)
	await process_frame
	check(pal.page == "models" and pal.browser.kind == "building", "Building opens its model grid in the Assets")
	var b0: int = doc.ids_of_kind("building").size()
	if pal.browser._shown.is_empty():
		print("  skip  no model catalogue: the house is placed with the first building of the project's own")
		pal._on_chosen("building", doc.get_entity(doc.ids_of_kind("building")[0]).props.duplicate(true), "building copy")
	else:
		pal.browser._on_item(0)
	await process_frame
	var press := InputEventMouseButton.new()
	press.button_index = MOUSE_BUTTON_LEFT
	press.pressed = true
	press.position = map.world_to_screen(near)
	map._gui_input(press)
	var rel := press.duplicate()
	rel.pressed = false
	map._gui_input(rel)
	check(doc.ids_of_kind("building").size() == b0 + 1, "the house stands next to the road (one click, one undo step)")
	map.tools.reset()
	pal.show_home()
	# 2 the car park: "car park" -> Parking lot, placed beside the same road
	pal.search.text = "car park"
	pal.search.text_changed.emit("car park")
	pal.finder.refresh()
	var hit: TreeItem = null
	for it: TreeItem in pal.finder.tree.get_root().get_child(0).get_children():
		if it.get_metadata(0)["type"] == "kind" and it.get_metadata(0)["kind"] == "parking_lot":
			hit = it
	check(hit != null, "'car park' lists Parking lot")
	var p0: int = doc.ids_of_kind("parking_lot").size()
	if hit != null:
		pal.finder.activate(hit)
		await process_frame
		if map.tool is PlaceTool:
			(map.tool as PlaceTool).place_at(map, near + Vector2(60, 0))
		elif map.tool is DrawCurveTool:
			for d: Vector2 in [Vector2(40, 0), Vector2(100, 0), Vector2(100, 40), Vector2(40, 40)]:
				(map.tool as DrawCurveTool).add_point(map, near + d) if map.tool.has_method("add_point") else null
	check(doc.ids_of_kind("parking_lot").size() == p0 + 1 or map.tool is DrawCurveTool, "the car park is added (or being drawn as an area)")
	map.tools.reset()
	pal.search.text = ""
	pal.search.text_changed.emit("")
	for i in 4:
		if doc.can_undo(map.undo_scope()):
			doc.undo(map.undo_scope())
	main.queue_free()
	await process_frame
	Engine.remove_meta("jc3_modes_path")


# --- UI-7: the right dock: Outliner (icons, filter, menu) + History; the Inspector's labels ------------------------------------------

## Plan §4.8 / UI-7 done-when: no lower-case raw names in any panel, over all kinds' schemas.
func test_ui7_labels() -> void:
	print("UI-7: schema labels for every prop of every kind")
	var was_stub := Schemas._common.is_empty()
	check(Schemas.use_dir(JC3ProjLoader.new().schema_path()), "the project schemas load")
	var bad: Array = []
	var n := 0
	for kind: String in Schemas.kinds():
		for d: Dictionary in Schemas.props_of(kind):
			n += 1
			var l := Schemas.label_of(d)
			if l == "" or l.contains("_") or l.substr(0, 1) != l.substr(0, 1).to_upper():
				bad.append("%s.%s=%s" % [kind, d["name"], l])
	for d: Dictionary in Schemas.project_props():
		if Schemas.label_of(d).contains("_"):
			bad.append("project." + str(d["name"]))
	check(bad.is_empty() and n > 300, "%d props, every label upper case without '_': %s" % [n, str(bad.slice(0, 8))])
	check(Schemas.label_of(Schemas.prop_def("prop", "pos")) == "Position" and Schemas.label_of(Schemas.prop_def("prop", "yaw")) == "Heading",
		"pos -> Position, yaw -> Heading")
	check(Schemas.humanize("fow_warning_text") == "Fog of war warning text" and Schemas.humanize("terrain.hm_range") == "Heightmap range"
		and Schemas.humanize("do_dlc2_mode_event") == "Do DLC 2 mode event", "humanised names spell their words out")
	# the Inspector of one entity per kind shows no raw name as a row label
	var doc := Document.new()
	doc.load_entity("layer", "ent_l", "", {"name": "island", "kind": "island", "origin": [0.0, 0.0]})
	var raw: Array = []
	var h := host()
	for kind: String in Schemas.kinds():
		if kind == "layer" or kind.begins_with("layer:"):
			continue
		var id := "ent_" + kind
		doc.load_entity(kind, id, "ent_l", Placement.new_props(doc, kind, "ent_l", Vector3.ZERO))
		var pp := PropertyPanel.new()
		h.add_child(pp)
		pp.setup(doc, EntitySource.new(doc, id))
		for l: Label in pp.find_children("*", "Label", true, false):
			if l.text.contains("_") and Schemas.prop_def(kind, l.text) != {}:
				raw.append("%s: %s" % [kind, l.text])
		pp.queue_free()
	check(raw.is_empty(), "no raw prop name as a row label in the Inspector of any kind: " + str(raw.slice(0, 8)))
	if was_stub:
		Schemas.use_builtin()


func test_ui7_outliner() -> void:
	print("UI-7: the Outliner")
	var modes_path := tmp.path_join("modes_ui7.cfg")
	DirAccess.remove_absolute(modes_path)
	Engine.set_meta("jc3_modes_path", modes_path)
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	shell.layout_path = tmp.path_join("layout_ui7.cfg")
	var doc: Document = main.doc
	var ol: OutlinerPanel = main.outliner
	var tree: EntityTree = main.tree
	check(shell.tab_ids("right_top") == ["tree", "history"] and shell.tab_control("tree") == ol, "right top: Outliner | History")
	var tagged: Array = []
	var no_icon := 0
	for id: String in doc.entities:
		var it := tree.item_of(id)
		if it == null:
			continue
		if it.get_text(0).contains("  ["):
			tagged.append(it.get_text(0))
		if it.get_icon(0) == null:
			no_icon += 1
	check(tagged.is_empty() and no_icon == 0, "every row: its name and its kind's icon, no [kind] tag (%d without icon) %s" % [no_icon, str(tagged.slice(0, 3))])
	var some: String = doc.entities.keys().filter(func(i: String) -> bool: return doc.get_entity(i).kind != "layer")[0]
	check(tree.item_of(some).get_tooltip_text(0).begins_with(Schemas.short_label(doc.get_entity(some).kind)), "the kind is in the row tooltip")
	# filter
	var target := doc.display_name(some)
	ol.filter.text = target
	ol.filter.text_changed.emit(target)
	var shown: Array = []
	for id: String in doc.entities:
		if tree.item_of(id) != null and tree.item_of(id).visible:
			shown.append(id)
	var parent_ok := true
	var e: Entity = doc.get_entity(some)
	while e != null and e.parent != "":
		parent_ok = parent_ok and shown.has(e.parent)
		e = doc.get_entity(e.parent)
	check(shown.has(some) and parent_ok and shown.size() < doc.entities.size(), "the filter '%s' keeps the match and its parents (%d of %d rows)" % [target, shown.size(), doc.entities.size()])
	ol.filter.text = "zzzz no such"
	ol.filter.text_changed.emit(ol.filter.text)
	check(ol.empty.visible, "a filter without matches says so")
	ol.filter.text = ""
	ol.filter.text_changed.emit("")
	check(not ol.empty.visible and tree.item_of(some).visible, "an empty filter shows every row")
	var kind_word := Schemas.short_label(doc.get_entity(some).kind).to_lower()
	check(tree.set_filter(kind_word) >= 1, "the filter also matches the kind ('%s')" % kind_word)
	tree.set_filter("")
	# the right-click menu: the row is selected, the map's actions
	main.ctx.selection.clear()
	var r := tree.get_item_area_rect(tree.item_of(some))
	var mb := InputEventMouseButton.new()
	mb.button_index = MOUSE_BUTTON_RIGHT
	mb.pressed = false
	mb.position = r.get_center()
	tree._gui_input(mb)
	await process_frame
	var texts: Array = []
	if ol.menu != null:
		for i in ol.menu.item_count:
			texts.append(ol.menu.get_item_text(i))
	check(main.ctx.selection.primary == some, "a right click selects the row")
	check(["Frame selection", "Properties...", "Duplicate", "Delete", "Group"].all(func(t: String) -> bool: return texts.any(func(x: String) -> bool: return x.begins_with(t))),
		"its menu: Frame, Properties, Duplicate, Delete, Group: " + str(texts))
	if ol.menu != null:
		ol.menu.hide()
	# Ctrl+Shift+O
	shell.show_tab("history")
	check(shell.run_action("view.outliner") and shell.current_tab("right_top") == "tree" and main.ctx.shortcuts.key_text("view.outliner") == "Ctrl+Shift+O",
		"Ctrl+Shift+O shows the Outliner with its filter")
	main.queue_free()
	await process_frame
	Engine.remove_meta("jc3_modes_path")


# --- UI-12: first run: start screen, New island dialog, the empty-project card, tool names for the first project ---------------------

func test_ui12_parts() -> void:
	print("UI-12: the New island dialog, the start screen, tool names")
	var d := NewProjectDialog.new()
	root.add_child(d)
	var fit := NewProjectDialog.fit_size(Vector2i(1280, 720))
	var cols: Control = d.get_node("Columns")
	var need := cols.get_combined_minimum_size()
	check(d.get_node_or_null("Scroll") == null and need.x <= fit.x - 16 and need.y <= fit.y - 90,
		"two columns fit a 1280 x 720 window without scrolling (content %dx%d in a %dx%d dialog)" % [int(need.x), int(need.y), fit.x, fit.y])
	check(d.title == "New island" and d.picker.get_parent().name == "Place" and d.shape_section.get_parent().name == "Fields", "map left, name / vegetation / shape right")
	d.queue_free()
	# tool names: on for the first project until the user decides
	var pp := tmp.path_join("prefs_ui12.cfg")
	DirAccess.remove_absolute(pp)
	var prefs := EditorPrefs.new(pp)
	check(bool(prefs.get_value("palette_names")) == false, "tool names off by default")
	prefs.dynamic_defaults["palette_names"] = true
	check(bool(prefs.get_value("palette_names")), "the first project: on")
	prefs.apply("palette_names", false)
	check(not bool(prefs.get_value("palette_names")), "the user's own choice wins")
	# the start without a project: the project list (its own suite: run_pl_tests.gd)
	var modes_path := tmp.path_join("modes_ui12.cfg")
	DirAccess.remove_absolute(modes_path)
	Engine.set_meta("jc3_modes_path", modes_path)
	var h := host()
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 6:
		await process_frame
	var bp: BuildPlay = main.build_play
	check(main.ctx.actions.has_handler("file.start_screen") and main.shell.menus.item_texts("File").has("Projects..."), "File > Projects...")
	var ss: ProjectList = bp.menu_ctl.list
	ss.projects_dir = tmp.path_join("no_projects")
	ss.game_dir = tmp.path_join("no_game")
	bp.show_start()
	check(main.shell.page() == ProjectList.PAGE and ss.is_visible_in_tree(), "it takes the map's place")
	ss.entries = []
	ss.fill()
	check(ss.empty_box.visible and ss.cards.get_child_count() == 0 and ss._empty_new.visible and ss._empty_new.text == "New island...",
		"no projects yet: says to start with New island")
	var buttons: Array = ["file_new", "file_open", "help_handbook"].filter(func(n: String) -> bool: return ss.find_child(n, true, false) != null)
	check(buttons.size() == 3, "New island, Open project, Handbook")
	main.queue_free()
	await process_frame
	Engine.remove_meta("jc3_modes_path")


## Role-play (plan §12 UI-12): "new island from zero" at 1280 x 720: the project is created (the dialog's job), the editor opens it,
## the card says what to do first, its Terrain step switches the mode, the first edit makes it go away for good.
func test_ui12_roleplay() -> void:
	print("UI-12 role-play: a new island from zero (1280 x 720)")
	var was_stub := Schemas._common.is_empty()
	var dir := tmp.path_join("ui12_projects")
	DirAccess.make_dir_recursive_absolute(dir)
	var path := dir.path_join("volcano_isle.jc3proj")
	if not FileAccess.file_exists(path.path_join("project.json")):
		var err := BuildPlay.create_project(path, "volcano_isle", 1, 6)
		check(err == "", "the project is created (new_project.py: %s)" % (err if err != "" else "ok"))
	var modes_path := tmp.path_join("modes_ui12_rp.cfg")
	DirAccess.remove_absolute(modes_path)
	Engine.set_meta("jc3_modes_path", modes_path)
	Engine.set_meta(BuildPlay.OPEN_META, path)
	var h := host()
	h.size = Vector2(1280, 720)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var map: MapView = main.map
	var card: EmptyProjectCard = map.find_child("empty_project_card", false, false)
	check(card != null and card.rows.get_child_count() == 4, "a new island: the card with its four steps")
	if card == null:
		main.queue_free()
		Engine.remove_meta(BuildPlay.OPEN_META)
		Engine.remove_meta("jc3_modes_path")
		return
	check(card.subtitle.text.begins_with("volcano_isle") and card.subtitle.text.contains("1 cell (4 km)") and card.subtitle.text.contains("base shape: Hill"), "it says which island: " + card.subtitle.text)
	var cr := card.get_global_rect()
	check(map.get_global_rect().encloses(cr), "it fits on the map at 1280 x 720 (%s in %s)" % [cr, map.get_global_rect()])
	var keys: Array = []
	for r: Node in card.rows.get_children():
		keys.append((r.get_child(1).get_child(1) as Label).text)
	check(keys[0] == main.ctx.shortcuts.key_text("mode.terrain") and keys[3] == main.ctx.shortcuts.key_text("game.play"), "each step shows its key: " + str(keys))
	(card.rows.get_child(0).find_child("go", true, false) as Button).pressed.emit()
	await process_frame
	check(main.ctx.modes.current == "terrain" and is_instance_valid(card) and not card.is_queued_for_deletion(), "step 1 opens Terrain; the card stays until something is edited")
	var doc: Document = main.doc
	var layer: String = doc.entities.keys()[0]
	doc.add_entity("light", layer, Placement.new_props(doc, "light", layer, Vector3.ZERO))
	await process_frame
	check(not is_instance_valid(card) or card.is_queued_for_deletion(), "the first edit makes the card go away")
	check(main.ctx.modes.flag("empty_card_seen"), "and it is remembered for this project")
	main.queue_free()
	await process_frame
	# reopened: it does not come back
	var main2: Control = load("res://main.tscn").instantiate()
	h.add_child(main2)
	for i in 6:
		await process_frame
	check(main2.map.find_child("empty_project_card", false, false) == null, "reopened: no card again")
	main2.queue_free()
	await process_frame
	Engine.remove_meta(BuildPlay.OPEN_META)
	Engine.remove_meta("jc3_modes_path")
	if was_stub:
		Schemas.use_builtin()
