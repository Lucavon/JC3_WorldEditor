extends SceneTree
## FROZEN tests: a frozen document refuses every change and says what; the shell's banner line. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_fz_tests.gd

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


func _run() -> void:
	var doc: Document = StubProjectLoader.new().make_test_project()
	var refused: Array = []
	doc.bus.edit_refused.connect(func(w: String) -> void: refused.append(w))
	var h0 = doc.get_prop("ent_church", "height")
	doc.frozen = true
	doc.set_property("ent_church", "height", 99.0)
	check(doc.get_prop("ent_church", "height") == h0 and refused.size() == 1, "a frozen document keeps its value and reports the refusal: " + str(refused))
	check(doc.add_entity("light", "ent_island", {"name": "x", "pos": Vector3.ZERO}) == "" and refused.size() == 2, "adding is refused too")
	doc.remove_entity("ent_church")
	check(doc.has_entity("ent_church") and not doc.can_undo("layer:ent_island") and not doc.dirty, "removing is refused; no undo step, not dirty")
	doc.begin_interaction("Move x")
	doc.set_property("ent_church", "yaw", 5.0)
	doc.end_interaction()
	check(doc.get_prop("ent_church", "yaw") != 5.0 and not doc.can_undo("layer:ent_island"), "a drag (interaction) changes nothing")
	doc.frozen = false
	doc.set_property("ent_church", "height", 99.0)
	check(doc.get_prop("ent_church", "height") == 99.0, "unfrozen: edits work again")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 4:
		await process_frame
	check(not main.shell.banner_row.visible and not main.doc.frozen, "headless suites do not enforce the freeze (they edit hm_island in memory): no banner")
	var hit: Array = []
	main.shell.set_banner("frozen", "Save as copy...", func() -> void: hit.append(1))
	check(main.shell.banner_row.visible and main.shell.banner_button.visible, "the banner shows its button")
	main.shell.banner_button.pressed.emit()
	check(hit == [1], "the button runs its action")
	main.shell.set_banner("")
	check(not main.shell.banner_row.visible, "an empty text hides it")
	# P1 polish: a click on the map closes an open popup; the dock tab rows have big scroll arrows
	var pm := PopupMenu.new()
	pm.add_item("x")
	main.add_child(pm)
	pm.popup(Rect2i(10, 10, 80, 40))
	await process_frame
	check(pm.visible, "(a popup is open)")
	var b := InputEventMouseButton.new()
	b.button_index = MOUSE_BUTTON_LEFT
	b.pressed = true
	b.position = Vector2(300, 300)
	main.map._gui_input(b)
	check(not pm.visible, "a click on the map hides it")
	var tc: TabContainer = main.shell.slot_node("left")
	check(not tc.tabs_visible and main.shell.tab_strip("left") is DockTabStrip, "UI-1b: no scrolling tab row at all (the DockTabStrip falls back to icons, then a list)")
	host.queue_free()
	await process_frame
	# the real thing: hm_island is frozen (project.json), so Main shows the banner and refuses edits
	Engine.set_meta("jc3_enforce_frozen", true)
	var host2 := Control.new()
	host2.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host2)
	var m2: Control = load("res://main.tscn").instantiate()
	host2.add_child(m2)
	for i in 4:
		await process_frame
	Engine.remove_meta("jc3_enforce_frozen")
	check(m2.doc.frozen and m2.shell.banner_row.visible and m2.shell.banner_button.text.begins_with("Save as copy"), "hm_island opens frozen: banner with Save as copy")
	var first: String = m2.doc.ids_of_kind("prop")[0] if not m2.doc.ids_of_kind("prop").is_empty() else m2.doc.ids_of_kind("light")[0]
	var yaw0 = m2.doc.get_prop(first, "yaw")
	m2.doc.set_property(first, "yaw", 77.0)
	var fz_toasts: Array = m2.shell.message_center.toasts().filter(func(t: Toast) -> bool: return t.level == Messages.WARNING and t.button_ids() == ["action"])
	check(m2.doc.get_prop(first, "yaw") == yaw0 and not m2.doc.dirty and m2.status.text.contains("was not applied") and fz_toasts.size() == 1
		and (fz_toasts[0].buttons.get_child(0) as Button).text.begins_with("Save as copy"),
		"UI-2: an edit is refused: the status bar says so and a toast offers Save as copy: " + m2.status.text)
	host2.queue_free()
	await process_frame
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)
