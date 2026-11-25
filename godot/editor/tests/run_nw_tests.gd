extends SceneTree
## NW tests: File > New Earth project... (W5 item 4 of build/reports/earth-dialog.md): the window choice (World greyed with its reason, Europe, a custom area on the map
## or on a place found by name), the picker, the job's arguments, and ONE real project made the way the editor makes it (a single cell, below-normal priority),
## opened by the loader and imported into with the Earth dialog. Never the whole window (a 4.3 GB file).
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_nw_tests.gd
## Writes only build/nw_test/.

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


func _run() -> void:
	tmp = Paths.workspace().path_join("build/nw_test")
	DirAccess.make_dir_recursive_absolute(tmp)
	OS.set_environment("JC3_EARTH_ROOT", Paths.workspace().path_join("build/earth"))
	test_helpers()
	test_picker()
	test_dialog()
	await test_menu()
	test_real_project()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _real() -> bool:
	return NewEarthDialog.europe_cells(EarthPlaces.earth_root()) > 0


func test_helpers() -> void:
	print("helpers")
	check(NewEarthDialog.europe_cells(tmp.path_join("nothing_here")) == 0, "no cells folder: 0")
	check(NewEarthDialog.summary_text(Vector2i(2, 2), Vector2i(4, 9), false) == "2 × 2 cells = 8 × 8 km, from cell x4 z9. The heightmap takes 64 MB on disk. A small area builds in minutes.",
		"summary of 2 x 2: " + NewEarthDialog.summary_text(Vector2i(2, 2), Vector2i(4, 9), false))
	var all := NewEarthDialog.summary_text(Vector2i(16, 16), Vector2i(0, 0), true)
	check(all.contains("16 × 16 cells = 64 × 64 km") and all.contains("4.0 GB") and all.contains("takes hours"), "summary of the whole window says GB and hours: " + all)
	check(NewEarthDialog.summary_text(Vector2i(5, 5), Vector2i(1, 1), false).contains("takes a long time"), "a 5 x 5 area is called big")
	check(ProjectMenu.earth_args("n", "europe65", "4,9,2,2", "/x") == ["create", "n", "--window", "europe65", "--cells", "4,9,2,2", "--out", "/x", "--priority", "below"], "the job's arguments")


func test_picker() -> void:
	print("the picker")
	var p := EarthWindowPicker.new()
	p.size = Vector2(384, 384)
	root.add_child(p)
	check(p.cell_at(Vector2(0, 0)) == Vector2i(0, 0) and p.cell_at(Vector2(383, 383)) == Vector2i(15, 15) and p.cell_at(Vector2(-50, 900)) == Vector2i(0, 15), "cells under the pointer, clamped")
	check(p.spec() == "4,9,2,2" and p.block_rect() == Rect2(-27648 + 4 * 4096, -39936 + 9 * 4096, 8192, 8192), "default block 4,9,2,2 and its world rectangle")
	var press := func(at: Vector2, down: bool) -> void:
		var e := InputEventMouseButton.new()
		e.button_index = MOUSE_BUTTON_LEFT
		e.pressed = down
		e.position = at
		p._gui_input(e)
	var cell_pos := func(c: Vector2i) -> Vector2: return Vector2(c) * 24.0 + Vector2(12, 12)
	press.call(cell_pos.call(Vector2i(7, 3)), true)
	press.call(cell_pos.call(Vector2i(7, 3)), false)
	check(p.spec() == "7,3,2,2", "a click puts the block around that cell: " + p.spec())
	press.call(cell_pos.call(Vector2i(15, 15)), true)
	press.call(cell_pos.call(Vector2i(15, 15)), false)
	check(p.spec() == "14,14,2,2", "at the corner the block stays on the map: " + p.spec())
	press.call(cell_pos.call(Vector2i(2, 2)), true)
	var m := InputEventMouseMotion.new()
	m.position = cell_pos.call(Vector2i(4, 3))
	p._gui_input(m)
	press.call(cell_pos.call(Vector2i(4, 3)), false)
	check(p.spec() == "2,2,3,2", "a drag draws the block: " + p.spec())
	p.interactive = false
	press.call(cell_pos.call(Vector2i(9, 9)), true)
	press.call(cell_pos.call(Vector2i(9, 9)), false)
	check(p.spec() == "2,2,3,2", "not interactive (the whole window chosen): clicks change nothing")
	p.interactive = true
	p.set_block(Vector2i(0, 0), Vector2i(2, 2))
	p.set_world_point(Vector2(-5472, 1128))
	check(p.spec() == "5,10,2,2", "a world point (Paris) centres the block on its cell: " + p.spec())
	p.queue_free()


func test_dialog() -> void:
	print("the dialog")
	var d := NewEarthDialog.new()
	root.add_child(d)
	d.open(tmp.path_join("projects"))
	if not _real():
		print("  skip (no build/earth/europe65/cells)")
		d.queue_free()
		return
	check(d.world_btn.disabled and d.world_btn.tooltip_text.contains("not generated yet"), "World is greyed, with the reason in its tooltip")
	check(not d.europe_btn.disabled and not d.custom_btn.disabled and d.custom_btn.button_pressed and d.window_id == "custom", "Europe and Custom area are open, Custom is chosen")
	check(d.picker.spec() == "4,9,2,2" and d.w_cells.value == 2 and d.h_cells.value == 2, "a 2 x 2 area around London to start with")
	check(d.get_ok_button().disabled and d.msg_label.text == "Type a name for the project.", "Create waits for a name")
	d.name_edit.text = "proof_area"
	d.name_edit.text_changed.emit("proof_area")
	check(not d.get_ok_button().disabled and d.path_label.text.contains("proof_area.jc3proj"), "a good name enables Create and shows the folder")
	d.name_edit.text = "Bad Name"
	d.name_edit.text_changed.emit("Bad Name")
	check(d.get_ok_button().disabled and d.msg_label.text.contains("must start with a letter"), "a bad name is explained: " + d.msg_label.text)
	d.name_edit.text = "proof_area"
	d.name_edit.text_changed.emit("proof_area")
	check(d.window_spec() == {"window": "europe65", "cells": "4,9,2,2"}, "the window spec for the job")
	d.place_edit.text_submitted.emit("paris")
	check(d.picker.spec() == "5,10,2,2" and d.place_msg.text.begins_with("Paris: city"), "'paris' puts the area on Paris: %s / %s" % [d.picker.spec(), d.place_msg.text])
	d.place_edit.text_submitted.emit("london")
	check(d.picker.spec() == "4,9,2,2", "'london' puts it on London (which holds Paris too)")
	d.place_edit.text_submitted.emit("Frankreich")
	check(d.place_msg.text.contains("country in"), "a country by its German name is found: " + d.place_msg.text)
	d.place_edit.text_submitted.emit("atlantis")
	check(d.place_msg.text.contains("No place called 'atlantis'"), "no such place: " + d.place_msg.text)
	d.picker.set_block(Vector2i(4, 9), Vector2i(2, 2))
	d.w_cells.value = 3
	d.h_cells.value = 1
	check(d.picker.cells == Vector2i(3, 1) and d.window_spec()["cells"] == "4,9,3,1" and d.summary.text.begins_with("3 × 1 cells = 12 × 4 km"), "the size boxes change the area: " + d.summary.text)
	d.w_cells.value = 2
	d.h_cells.value = 2
	d.europe_btn.pressed.emit()
	check(d.window_id == "europe65" and d.window_spec() == {"window": "europe65", "cells": "all"} and d.picker.cells == Vector2i(16, 16) and not d.picker.interactive, "Europe: all 16 x 16 cells, the map is not clickable")
	check(d.summary.text.contains("4.0 GB") and d.summary.text.contains("takes hours") and not d.w_cells.editable, "and the summary says what it costs: " + d.summary.text)
	d.custom_btn.pressed.emit()
	check(d.picker.spec() == "4,9,2,2" and d.picker.interactive, "back to Custom: the area is back")
	var got: Array = []
	d.create_requested.connect(func(path: String, nm: String, w: String, c: String) -> void: got.append_array([path, nm, w, c]))
	d._on_confirmed()
	check(got.size() == 4 and got[1] == "proof_area" and got[2] == "europe65" and got[3] == "4,9,2,2" and str(got[0]).ends_with("projects/proof_area.jc3proj"), "Create asks for the project: " + str(got))
	d.world_btn.disabled = false
	d.world_btn.pressed.emit()
	got.clear()
	d._on_confirmed()
	check(got.is_empty() and d.get_ok_button().disabled, "World cannot be created (nothing is emitted)")
	d.queue_free()


func test_menu() -> void:
	print("File menu")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var acts: Actions = main.ctx.actions
	check(acts.has_handler("file.new_earth") and acts.label("file.new_earth") == "New Earth project..." and acts.available("file.new_earth")["ok"], "File > New Earth project... is an action")
	check(main.shell._action_items.has("File|file.new_earth") and main.ctx.shortcuts.conflicts().is_empty(), "a menu item of File; no key conflicts")
	host.queue_free()


func test_real_project() -> void:
	print("one real project, made the editor's way")
	if not _real() or not FileAccess.file_exists(Paths.workspace().path_join("build/earth/europe65/cells/4_9.npy")):
		print("  skip (no Europe cells)")
		return
	var projects := tmp.path_join("projects")
	DirAccess.make_dir_recursive_absolute(projects)
	var pdir := projects.path_join("nw_proof.jc3proj")
	if DirAccess.dir_exists_absolute(pdir):
		OS.execute("cmd", ["/c", "rmdir", "/s", "/q", pdir.replace("/", "\\")], [], true)
	var args: Array = ["-X", "utf8", "-E", "-P", Paths.workspace().path_join("tools/editor/new_earth.py")]
	args.append_array(ProjectMenu.earth_args("nw_proof", "europe65", "4,9,1,1", projects))
	var out: Array = []
	var t0 := Time.get_ticks_msec()
	var code := OS.execute(Paths.python(), args, out, true)
	print("  made in %d ms" % (Time.get_ticks_msec() - t0))
	check(code == 0 and FileAccess.file_exists(pdir.path_join("project.json")), "new_earth.py made the project: exit %d" % code)
	var doc := JC3ProjLoader.new().load_project(pdir)
	check(doc != null and not WorldBounds.of_doc(doc).is_vanilla() and WorldBounds.of_doc(doc).rect == Rect2(-27648, -39936, 65536, 65536), "it opens, on Europe's 65 km world")
	check(ProjectMenu.cells_of(doc) == ["12_04_09"], "its one cell is 12_04_09: " + str(ProjectMenu.cells_of(doc)))
	var info := EarthImport.info(pdir)
	check(not info.has("error") and (info["sources"] as Array).size() >= 1, "the Earth data fits its world (Import Earth data finds it)")
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.messages = Messages.new()
	ctx.shortcuts = Shortcuts.new()
	ctx.actions = Actions.new(ctx.shortcuts)
	var dlg := EarthImportDialog.new()
	root.add_child(dlg)
	dlg.setup(ctx, func() -> String: return pdir)
	dlg._async = false
	check(dlg.open(), "the Import dialog opens on it")
	check(not (dlg.city_checks["london"] as CheckBox).disabled and (dlg.city_checks["paris"] as CheckBox).disabled and (dlg.city_checks["paris"] as CheckBox).text.contains("outside this project's area"),
		"London is inside the one cell, Paris is greyed: outside this project's area")
	(dlg.city_checks["london"] as CheckBox).button_pressed = true
	dlg.regions_check.button_pressed = false
	dlg.plan_now()
	check(bool(dlg.plan.get("ok", false)) and int(dlg.plan["summary"]["total"]["added"]) == 84, "importing London alone: 84 entities added: %s" % str(dlg.plan.get("summary", {}).get("total", {})))
	check(dlg.do_import() != null and EarthImport.imported(doc, EarthImport.target_layer(doc))["cities"] == ["london"], "London is in the project")
	dlg.queue_free()
