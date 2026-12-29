extends SceneTree
## MB tests: the model browser as its own dock tab (Models) opened by the Add palette's kind buttons, and the pop-out window
## clamped to the screen and remembered. Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_mb_tests.gd
## Exit code 0 = all passed. Writes only build/mb_test/ (the browser's ui cfg and the shell layout point there).

var fails := 0
var checks := 0


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _initialize() -> void:
	_run.call_deferred()


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/mb_test")
	DirAccess.make_dir_recursive_absolute(d)
	return d


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	ModelBrowser.ui_cfg = _tmp().path_join("editor_ui.cfg")
	DirAccess.remove_absolute(ModelBrowser.ui_cfg)
	test_window_rect()
	await test_dock_tab()
	await test_remembered_window()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_window_rect() -> void:
	print("window_rect: clamped to the usable screen")
	var screen := Rect2i(0, 0, 1920, 1040)  # 1080p minus a taskbar
	var r := ModelBrowser.window_rect(Rect2i(), screen)
	check(r.size == ModelBrowser.WINDOW_SIZE and screen.encloses(r) and r.get_center().distance_to(screen.get_center()) < 2,
		"nothing remembered: default size, centred (%s)" % r)
	r = ModelBrowser.window_rect(Rect2i(1500, 700, 1000, 720), screen)
	check(screen.encloses(r) and r.size == Vector2i(1000, 720) and r.position == Vector2i(920, 320), "half off the right/bottom: moved in (%s)" % r)
	r = ModelBrowser.window_rect(Rect2i(-400, -300, 900, 600), screen)
	check(r.position == Vector2i(0, 0) and r.size == Vector2i(900, 600), "off the top-left: moved in, size kept")
	r = ModelBrowser.window_rect(Rect2i(100, 100, 3000, 2000), screen)
	check(r == screen, "bigger than the screen: shrunk to it")
	r = ModelBrowser.window_rect(Rect2i(-1900, 50, 1000, 720), Rect2i(-1920, 0, 1920, 1080))
	check(r.position == Vector2i(-1900, 50), "a second monitor left of the main one: kept as it is")
	check(ModelBrowser.window_rect(Rect2i(5, 5, 900, 600), Rect2i()) == Rect2i(5, 5, 900, 600), "unknown screen (headless): left alone")
	check(ModelBrowser.window_rect(Rect2i(5, 5, 10, 10), screen).size == ModelBrowser.WINDOW_SIZE, "a degenerate remembered size: default")
	check(ModelWindow.window_rect(Rect2i(), Rect2i(0, 0, 3840, 2112), 1.75).size == Vector2i(1750, 1260), "Interface scale 175 %: the default size grows with the content")


func make_ui() -> Dictionary:
	var ctx := EditorContext.new()
	ctx.doc = StubProjectLoader.new().make_test_project()
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.shortcuts = Shortcuts.new()
	var shell := Shell.new()
	shell.layout_path = _tmp().path_join("layout.cfg")
	root.add_child(shell)
	shell.setup(ctx)
	var map := MapView.new()
	map.setup(ctx.doc, ctx)
	shell.set_centre(map)
	var pal := AssetsPanel.new()
	shell.add_tab("left", "add", "Add", pal)
	pal.setup(ctx.doc, map, "", ctx)
	return {"ctx": ctx, "shell": shell, "map": map, "pal": pal}


func test_dock_tab() -> void:
	print("Models dock tab")
	var ui := make_ui()
	var shell: Shell = ui["shell"]
	var pal: AssetsPanel = ui["pal"]
	await process_frame
	check(pal.browser.get_parent() == pal.model_page and not shell.has_tab("models"), "UI-6: the browser is the Assets' model page (no Models tab)")
	check(not pal.model_page.visible and pal.home.visible, "the Assets open on the kinds (home)")
	check(shell.tab_ids("left") == ["add"] and not shell.has_tab("find"), "one Assets tab (Add, Models and Find merged)")
	shell.show_tab("add")
	pal.start("prop")
	await process_frame
	check(pal.page == "models" and pal.model_page.visible and pal.browser.kind == "prop", "Add > Prop opens the model page for props")
	check(pal.crumb.text == "Assets › " + AssetsPanel.short_label("prop"), "the breadcrumb says where you are: %s" % pal.crumb.text)
	pal.show_home()
	pal.start("light")
	await process_frame
	check(pal.page == "home" and shell.current_tab("left") == "add", "a kind without models (light) stays on the kinds")
	pal.start("plant")
	await process_frame
	check(pal.page == "models" and pal.browser.kind == "plant", "Add > Plant: the model page shows plants")
	# MB2: typing does not rebuild the list per key (that dropped characters); it rebuilds once typing pauses, Enter at once
	pal.start("prop")
	await process_frame
	var b := pal.browser
	if b._entries.is_empty():
		print("  skip  no model catalogue")
	else:
		var before := b.count_label.text
		for t in ["s", "st", "str", "stre", "streetlight_rural"]:
			b.search.text = t
			b.search.text_changed.emit(t)
		check(b.count_label.text == before and not b._search_wait.is_stopped(), "5 keys: the list waits (%s)" % b.count_label.text)
		var t0 := Time.get_ticks_msec()
		while b.count_label.text == before and Time.get_ticks_msec() - t0 < 2000:
			await process_frame
		check(b.count_label.text != before and Time.get_ticks_msec() - t0 >= int(ModelBrowser.SEARCH_DEBOUNCE_S * 1000) - 50,
			"then one rebuild after the pause: %s" % b.count_label.text)
		var mid := b.count_label.text
		b.search.text = "barrel"
		b.search.text_changed.emit(b.search.text)
		b.search.text_submitted.emit(b.search.text)
		check(b.count_label.text != mid and b._search_wait.is_stopped(), "Enter: at once (%s)" % b.count_label.text)
	shell.queue_free()
	await process_frame
	# a bare palette (tests, old callers): the browser stays under the buttons
	var p2 := AssetsPanel.new()
	root.add_child(p2)
	var map2 := MapView.new()
	map2.setup(StubProjectLoader.new().make_test_project())
	p2.setup(map2.doc, map2, "")
	check(p2.browser.get_parent() == p2.model_page and not p2.model_page.visible, "without ctx: the model page, hidden until a model kind")
	p2.queue_free()
	map2.free()


func test_remembered_window() -> void:
	print("pop-out window: remembered, on screen")
	var ui := make_ui()
	var pal: AssetsPanel = ui["pal"]
	var shell: Shell = ui["shell"]
	pal.start("prop")
	await process_frame
	var b := pal.browser
	b.set_windowed(true)
	await process_frame
	check(b.window != null and pal.model_page != null, "popped out into its own window")
	var usable := b.usable_rect()
	if usable.size.x >= ModelBrowser.WINDOW_MIN.x and usable.size.y >= ModelBrowser.WINDOW_MIN.y:
		check(usable.encloses(Rect2i(b.window.position, b.window.size)), "the window lies inside the usable area %s" % usable)
	b.window.position = Vector2i(40, 30)
	b.window.size = Vector2i(800, 600)
	b.set_windowed(false)
	await process_frame
	check(b.window == null and b.get_parent() != null, "docked back into the model page")
	check(ModelBrowser.saved_window_rect() == Rect2i(40, 30, 800, 600), "position and size remembered (%s)" % ModelBrowser.saved_window_rect())
	check(not ModelBrowser.windowed_pref(), "docked state remembered")
	b.set_windowed(true)
	await process_frame
	var want := ModelBrowser.window_rect(Rect2i(40, 30, 800, 600), b.usable_rect())
	check(b.opened_rect == want and want == Rect2i(40, 30, 800, 600), "opens again where it was (%s)" % b.opened_rect)
	b.set_windowed(false)
	shell.queue_free()
	await process_frame
