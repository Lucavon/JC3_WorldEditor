extends SceneTree
## A2 tests: shell dock slots, EditorContext, the one shortcut table, menus. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_a2_tests.gd
## Exit code 0 = all passed. Writes only build/a2_test/ (a layout config); never saves a project.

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


## A 1280 x 800 parent: a headless script run has a 64 x 64 window that cannot be resized.
func host() -> Control:
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 800)
	root.add_child(h)
	return h


func _run() -> void:
	tmp = ProjectSettings.globalize_path("res://").path_join("../../build/a2_test").simplify_path()
	DirAccess.make_dir_recursive_absolute(tmp)
	test_shortcut_table()
	await test_shell_slots()
	await test_layout_memory()
	await test_main_shell()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func key_event(text: String) -> InputEventKey:
	var p := Shortcuts.parse(text)
	var e := InputEventKey.new()
	e.keycode = p["keycode"]
	e.ctrl_pressed = p["ctrl"]
	e.shift_pressed = p["shift"]
	e.alt_pressed = p["alt"]
	e.pressed = true
	return e


func make_ctx() -> EditorContext:
	var ctx := EditorContext.new()
	ctx.doc = StubProjectLoader.new().make_test_project()
	ctx.shortcuts = Shortcuts.new()
	return ctx


# ---------------------------------------------------------------------------------------------

func test_shortcut_table() -> void:
	print("A2: the shortcut table")
	var s := Shortcuts.new()
	check(s.conflicts().is_empty(), "the default table has no conflicts: " + str(s.conflicts()))
	for k: String in ["Ctrl+S", "Ctrl+Z", "Ctrl+Y", "Ctrl+Shift+Z", "Delete", "Home", "F1", "Ctrl+A"]:
		var found := false
		for r: Dictionary in s.rows():
			if (r["keys"] as Array).has(k):
				found = true
		check(found, "the table lists " + k)
	var bad := []
	for r: Dictionary in s.rows():
		if r["context"] == Shortcuts.MOUSE:
			continue
		for k: String in r["keys"]:
			if not s.matches(r["id"], key_event(k)):
				bad.append(r["id"] + " " + k)
	check(bad.is_empty(), "every key of every row parses and matches its own event: " + str(bad))
	check(s.matches("edit.redo", key_event("Ctrl+Shift+Z")) and s.matches("edit.redo", key_event("Ctrl+Y")) and not s.matches("edit.undo", key_event("Ctrl+Shift+Z")),
		"redo has two keys; Ctrl+Shift+Z is not undo")
	check(s.action_for(key_event("Home"), [Shortcuts.MAP]) == "view.fit_world" and s.action_for(key_event("Home")) == "view.fit_world", "Home = fit world in the map context")
	check(s.action_for(key_event("Escape"), ["place", Shortcuts.MAP]) == "place.cancel" and s.action_for(key_event("Escape"), [Shortcuts.MAP]) == "edit.deselect",
		"Esc: the active tool's context wins over the map's")
	check(Shortcuts.canonical("ctrl+shift+z") == "Ctrl+Shift+Z" and Shortcuts.canonical("nonsense+") == "" and Shortcuts.parse("Ctrl+").is_empty(), "key strings are normalised; garbage is refused")
	check(s.key_text("edit.redo") == "Ctrl+Y / Ctrl+Shift+Z" and s.first_key("file.save") == "Ctrl+S" and s.key_text("nope") == "", "key text for menus and help")
	# conflicts are detected
	check(s.register("t.clash", "x", ["Ctrl+S"], Shortcuts.MAP), "a feature can register a row")
	var cf := s.conflicts()
	check(cf.size() == 1 and cf[0][2] == "Ctrl+S", "a map row on a global key is a conflict: " + str(cf))
	var s2 := Shortcuts.new()
	s2.register("t.a", "a", ["F11"], Shortcuts.MAP)
	s2.register("t.b", "b", ["F11"], "brush")
	check(s2.conflicts().is_empty(), "the same key in two different non-global contexts is fine (tool wins while active)")
	s2.register("t.c", "c", ["F5"], "brush")
	check(s2.conflicts().size() == 1, "the same key twice in one context is a conflict")
	# help is generated from the table
	var help := ShortcutsHelp.new()
	root.add_child(help)
	help.fill(s)
	check(help.row_count() == s.rows().size() and s.rows().size() >= 20, "Help > Shortcuts lists every row of the table (%d)" % help.row_count())
	help.queue_free()


# ---------------------------------------------------------------------------------------------

func test_shell_slots() -> void:
	print("A2: dock slots")
	var ctx := make_ctx()
	ctx.shortcuts.register("panel.test", "Show the test panel", ["F9"], "global")
	var shell := Shell.new()
	shell.layout_path = tmp.path_join("slots.cfg")
	host().add_child(shell)
	shell.setup(ctx)
	await process_frame
	check(ctx.shell == shell, "setup() puts the shell into the context")
	for slot: String in Shell.SLOTS:
		check(shell.slot_node(slot) != null and not shell.is_slot_visible(slot), "slot %s exists and is hidden while empty" % slot)
	var a := Label.new()
	a.text = "alpha"
	shell.add_tab("right_top", "alpha", "Alpha", a, "panel.test")
	check(shell.is_slot_visible("right_top") and not shell.is_slot_visible("right_bottom"), "a tab shows its slot")
	check(not shell.tab_strip("right_top").visible and not shell.slot_node("right_top").tabs_visible, "a slot with one tab shows no tab strip (UI-1b: the DockTabStrip; the TabContainer row is always hidden)")
	var b := Label.new()
	shell.add_tab("right_top", "beta", "Beta", b)
	check(shell.tab_strip("right_top").visible and shell.tab_ids("right_top") == ["alpha", "beta"], "two tabs: strip visible, order kept")
	check(shell.current_tab("right_top") == "alpha", "the first tab is current")
	shell.show_tab("beta")
	check(shell.current_tab("right_top") == "beta" and shell.tab_control("beta") == b, "show_tab brings it to the front; tab_control returns the registered control")
	var seen := []
	shell.tab_shown.connect(func(id: String) -> void: seen.append(id))
	shell.set_slot_visible("right_top", false)
	check(not shell.is_slot_visible("right_top"), "a slot can be hidden")
	shell._unhandled_key_input(key_event("F9"))
	check(shell.is_slot_visible("right_top") and shell.current_tab("right_top") == "alpha" and seen.has("alpha"), "a tab's shortcut key shows the slot and the tab")
	check(shell.menus.item_texts("Window") == ["Problems", "Alpha", "Beta"], "tabs are listed in the Window menu (UI-2: the shell's own Problems first): " + str(shell.menus.item_texts("Window")))
	# actions
	var hits := [0]
	shell.bind_action("file.save", func() -> void: hits[0] += 1)
	shell._unhandled_key_input(key_event("Ctrl+S"))
	check(hits[0] == 1, "Ctrl+S runs the bound action")
	shell._unhandled_key_input(key_event("Home"))
	check(hits[0] == 1, "a map-context key is not dispatched by the shell")
	check(shell.run_action("file.save") and hits[0] == 2 and not shell.run_action("no.such"), "run_action")
	var btn := shell.add_action_button("Save", "file.save", "tip")
	btn.pressed.emit()
	check(hits[0] == 3, "a toolbar button runs the same action")
	shell.set_action_enabled("file.save", false)
	check(btn.disabled, "disabling an action disables its button")
	shell.say("hello")
	check(shell.status.text == "hello", "say() writes the status line")
	shell.queue_free()
	await process_frame


func test_layout_memory() -> void:
	print("A2: column widths are fixed and remembered")
	var path := tmp.path_join("layout.cfg")
	DirAccess.remove_absolute(path)
	var shell := _layout_shell(path)
	host().add_child(shell)
	shell.setup(make_ctx())
	var c := Control.new()
	shell.set_centre(c)
	var fat := Label.new()
	fat.text = "x".repeat(300)  # much wider than the column: must scroll, not widen it
	shell.add_tab("left", "tree", "Tree", fat)
	shell.add_tab("left", "add", "Add", Label.new())
	shell.add_tab("right_top", "insp", "Inspector", Label.new())
	for i in 8:
		await process_frame
	var l0 := shell.dock_width("left")
	check(abs(l0 - Shell.DEFAULT_LEFT_W) <= 2, "default left width %d (wanted %d) although the content is wider" % [l0, Shell.DEFAULT_LEFT_W])
	var want_r := Shell.NARROW_RIGHT_W if shell.size.x < Shell.WIDE_W else Shell.DEFAULT_RIGHT_W  # UI-10: plan §8, 280 px below 1400
	check(abs(shell.dock_width("right") - want_r) <= 2, "default right width %d (wanted %d at %d px)" % [shell.dock_width("right"), want_r, int(shell.size.x)])
	shell.set_dock_width("left", 410)
	shell.set_dock_width("right", 380)
	for i in 8:
		await process_frame
	check(abs(shell.dock_width("left") - 410) <= 2 and abs(shell.dock_width("right") - 380) <= 2, "set_dock_width: left %d, right %d" % [shell.dock_width("left"), shell.dock_width("right")])
	check(c.size.x > 300, "the centre keeps the rest (%d px)" % int(c.size.x))
	shell._split_left.drag_ended.emit()  # what ends a divider drag: the widths are saved
	check(FileAccess.file_exists(path), "ending a divider drag saves the layout file")
	shell.queue_free()
	await process_frame
	var again := _layout_shell(path)
	host().add_child(again)
	again.setup(make_ctx())
	again.set_centre(Control.new())
	again.add_tab("left", "tree", "Tree", Label.new())
	again.add_tab("right_top", "insp", "Inspector", Label.new())
	for i in 8:
		await process_frame
	check(abs(again.dock_width("left") - 410) <= 2 and abs(again.dock_width("right") - 380) <= 2, "a new shell restores %d / %d" % [again.dock_width("left"), again.dock_width("right")])
	again.reset_layout()
	for i in 8:
		await process_frame
	check(abs(again.dock_width("left") - Shell.DEFAULT_LEFT_W) <= 2 and not FileAccess.file_exists(path), "Reset layout: default widths, saved file gone")
	again.queue_free()
	await process_frame


func _layout_shell(path: String) -> Shell:
	var s := Shell.new()
	s.layout_path = path
	return s


# ---------------------------------------------------------------------------------------------

func test_main_shell() -> void:
	print("A2: the real shell (main.tscn)")
	var main: Control = load("res://main.tscn").instantiate()
	host().add_child(main)
	for i in 8:
		await process_frame
	var ctx: EditorContext = main.ctx
	var shell: Shell = main.shell
	check(ctx != null and ctx.doc == main.doc and ctx.shell == shell and ctx.shortcuts is Shortcuts and ctx.runner is BuildRunner, "ctx has doc, shell, shortcuts, runner")
	check(ctx.link is GameLink and main.map.game_overlay.link == ctx.link, "ctx.link is the one GameLink the map's overlay shows")
	check(main.build_play.runner == ctx.runner and main.build_play.game_link() == ctx.link, "BuildPlay uses ctx.runner and ctx.link")
	check(ctx.selection == main.map.selection and main.tree.selection == ctx.selection and ctx.tools == main.map.tools, "ctx.selection and ctx.tools are the ones the map and the tree use")
	check(ctx.project.get("build", "").ends_with("build/hm_island") and ctx.project.get("workspace", "") == BuildRunner.workspace() and ctx.project.get("game", "") != "",
		"ctx.project paths: " + str(ctx.project))
	check(main.wm.shortcuts == ctx.shortcuts and main.map.shortcuts == ctx.shortcuts, "the window manager and the map read the one table")
	check(shell.tab_ids("left") == shell.tab_ids("mode") and shell.tab_ids("mode")[0] == "add" and not shell.tab_ids("mode").has("tree") and shell.current_tab("left") == "add",
		"UI-1a mode slot (old name left): Add first, no Outliner: " + str(shell.tab_ids("mode")))
	check(shell.tab_ids("right_top") == ["tree", "history"] and shell.current_tab("right_top") == "tree", "UI-1a right_top: Outliner | History: " + str(shell.tab_ids("right_top")))
	check(shell.tab_control("tree") == main.outliner and main.outliner.tree == main.tree and shell.tab_control("add") == main.palette, "the tabs hold the Outliner (UI-7: filter + entity tree) and the Assets")
	check(shell.tab_ids("bottom") == ["problems", "log"] and shell.tab_ids("drawer") == ["problems", "log"] and not shell.is_slot_visible("bottom"), "drawer (old name bottom): Problems | Output, hidden until needed")
	check(shell.tab_ids("right_bottom").has("inspector") and shell.current_tab("right_bottom") == "inspector" and shell.is_slot_visible("right_bottom"), "UI-1a right_bottom: the Inspector in front (the Live view may share it until UI-8b)")
	main.build_play._show_log(true)
	check(shell.is_slot_visible("bottom") and shell.current_tab("drawer") == "log", "Show Output opens the drawer on the Output")
	main.build_play._show_log(false)
	# every global row has a handler (the table and the dispatchers cannot drift apart)
	var unbound := []
	for r: Dictionary in ctx.shortcuts.rows_of(Shortcuts.GLOBAL):
		if not shell.has_action_handler(r["id"]):
			unbound.append(r["id"])
	check(unbound.is_empty(), "every global shortcut has a handler: " + str(unbound))
	check(ctx.shortcuts.conflicts().is_empty(), "no shortcut conflicts in the running editor")
	# menus and toolbar
	check(shell.menus.menu_names() == ShellMenus.ORDER, "UI-1a menu bar: " + str(shell.menus.menu_names()))
	var edit: Array = shell.menus.item_texts("Edit")
	check(edit[0].begins_with("Nothing to undo in") and edit[1].begins_with("Nothing to redo in") and ["Copy", "Paste", "Duplicate", "Group", "Ungroup", "Delete", "History", "Preferences..."].all(func(t): return edit.has(t)), "Edit menu (undo / redo name the action and the section, A3): " + str(edit))
	check(["Select all", "Select all in view", "Deselect", "Select children", "Select parent", "Frame selection"].all(func(t): return shell.menus.item_texts("Select").has(t)), "Select menu: " + str(shell.menus.item_texts("Select")))
	var proj: Array = shell.menus.item_texts("File")
	check(proj[0] == "Save" and proj.has("New island...") and proj.has("Open project...") and proj.has("Save as copy...") and proj.has("Recent") and proj.has("Quit"), "File menu: " + str(proj))
	check(shell.menus.item_texts("Help").has("Shortcuts...") and shell.menus.item_texts("View").has("Fit world") and shell.menus.item_texts("View").has("Detail map"), "View and Help menus")
	check(["Play", "Play without building", "Restart game", "Stop game", "Pick from game"].all(func(t): return shell.menus.item_texts("Game").has(t)), "Game menu: " + str(shell.menus.item_texts("Game")))
	check(["Build only", "Install the last build", "Show Output"].all(func(t): return shell.menus.item_texts("Build").has(t)), "Build menu: " + str(shell.menus.item_texts("Build")))
	check(["Outliner", "History", "Inspector", "Assets"].all(func(t): return shell.menus.item_texts("Window").has(t)), "Window menu lists the panels: " + str(shell.menus.item_texts("Window")))
	var acts: Array = []
	for c in shell.bar.get_children():
		if c.has_meta("action"):
			acts.append(str(c.get_meta("action")))
	check(acts.slice(0, 3) == ["file.save", "edit.undo", "edit.redo"] and acts.has("game.play") and acts.find("game.play") > 2 and not acts.has("edit.delete") and not acts.has("view.fit_world"),
		"UI-1a toolbar by action: Save / Undo / Redo first, Play right; Delete and Fit world left it: " + str(acts))
	check(shell.action_button("edit.undo").disabled and shell.action_button("edit.redo").disabled, "Undo / Redo start disabled")
	check(shell.action_button("edit.undo").tooltip_text.begins_with("Nothing to undo"), "a disabled action says why: " + shell.action_button("edit.undo").tooltip_text)
	# Edit menu -> action -> document
	var props: Array = main.doc.ids_of_kind("prop")
	var victim: String = props[0] if not props.is_empty() else main.doc.ids_of_kind("building")[0]
	main.map.selection.set_single(victim)
	var n: int = main.doc.entities.size()
	check(shell.menus.trigger("Edit", "Delete") and not main.doc.has_entity(victim), "Edit > Delete removes the selection")
	check(shell.run_action("edit.undo") and main.doc.has_entity(victim) and main.doc.entities.size() == n, "Edit > Undo brings it back")
	check(shell.menus.trigger("Select", "Select all in view") and main.map.selection.size() >= 0, "Select > Select all in view runs")
	# Help > Shortcuts
	check(shell.menus.trigger("Help", "Shortcuts...") and shell._help != null and shell._help.row_count() == ctx.shortcuts.rows().size(), "Help > Shortcuts opens the generated list")
	shell._help.hide()
	# Help > Licences
	check(shell.menus.item_action("Help", "Licences...") == "help.licenses", "Help > Licences... is an action's item")
	check(shell.menus.trigger("Help", "Licences...") and shell._licenses != null and shell._licenses.entry_count() >= 4, "Help > Licences opens the list")
	check(shell._licenses.text.text.contains("MIT License") and shell._licenses.text.text.contains("JC3 Map Editor"), "it opens on this editor's own licence")
	check(shell._licenses.show_title("Godot Engine") and shell._licenses.text.text.contains("Godot Engine contributors"), "the engine's licence is the running engine's own answer")
	check(shell._licenses.show_title("Components inside Godot") and shell._licenses.text.text.length() > 5000, "and so are the licences of the components inside it")
	check(not shell._licenses.show_title("no such entry"), "an unknown title selects nothing")
	shell._licenses.hide()
	# Ctrl+Z through the real input path undoes ONE step (the window manager routes it; the shell's key dispatch must not run it again)
	var tgt: String = main.doc.ids_of_kind("prop")[0]
	var mover: String = main.doc.ids_of_kind("prop")[1]
	var tilt0 = main.doc.get_entity(tgt).props.get("tilt", 0.0)
	var pos0 = main.doc.get_entity(mover).props["pos"]
	main.map.selection.set_single(mover)
	main.doc.set_property(tgt, "tilt", 12.5, false)  # "the property window's edit"
	main.doc.break_merge()
	main.doc.set_property(mover, "pos", Vector3(pos0[0] + 5.0, pos0[1], pos0[2]) if pos0 is Vector3 else [pos0[0] + 5.0, pos0[1], pos0[2]], false)  # "the map drag"
	var ev := key_event("Ctrl+Z")
	ev.window_id = root.get_window_id()
	Input.parse_input_event(ev)
	Input.flush_buffered_events()
	await process_frame
	check(Schemas.same(main.doc.get_entity(mover).props["pos"], pos0), "Ctrl+Z on the map undid the drag")
	check(is_equal_approx(float(main.doc.get_entity(tgt).props.get("tilt", 0.0)), 12.5) and tilt0 != 12.5, "...and only the drag: the earlier tilt edit stays (one undo per key press)")
	# the left column keeps its width when the model browser opens
	for i in 6:
		await process_frame
	var w0 := shell.dock_width("left")
	shell.show_tab("add")
	main.palette.start("prop")
	for i in 8:
		await process_frame
	check(main.palette.browser.visible, "the model browser is open")
	check(abs(shell.dock_width("left") - w0) <= 1, "left column width %d -> %d when the browser opens" % [w0, shell.dock_width("left")])
	main.palette.stop()
	main.queue_free()
	await process_frame
