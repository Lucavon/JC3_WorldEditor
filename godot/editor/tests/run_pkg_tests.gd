extends SceneTree
## PKG tests: File > Export map package... (docs/map-packages.md). The dialog (fields, reasons, remembered author and folder, other mods of
## the game profile), package.py's arguments, the result toast, the action and its menu item. No process is started. Run (from
## workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_pkg_tests.gd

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
	tmp = ProjectSettings.globalize_path("res://").path_join("../../build/godot_tests/pkg").simplify_path()
	DirAccess.make_dir_recursive_absolute(tmp.path_join("profiles"))
	test_helpers()
	test_dialog()
	await test_editor()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _put(path: String, body: String) -> void:
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(body)
	f.close()


func test_helpers() -> void:
	print("PKG: the dialog's rules, package.py's arguments, the result text")
	check(PackageDialog.name_error("") == "Type a name for the map" and PackageDialog.name_error("  Isla Nicla ") == "", "a name is needed, spaces are fine")
	check(PackageDialog.path_error("").begins_with("Type"), "no path: what to do next")
	check(PackageDialog.path_error("isle.zip").begins_with("Give the whole path"), "a relative path is refused with the reason")
	check(PackageDialog.path_error("C:/maps/isle.rar") == "The file name must end in .zip", "not a zip")
	check(PackageDialog.path_error("C:/maps/../isle!.zip").begins_with("Use letters"), "a name the merger could not take as a mod name")
	check(PackageDialog.path_error("C:/My maps/Isla Nicla v2.zip") == "", "spaces, dots and digits are fine")
	_put(tmp.path_join("profiles/editor.json"), JSON.stringify({"mods": ["jc3mod_live", "blank_world", "my_isle", "other_isle"], "picks": {}}))
	check(PackageDialog.other_mods(tmp.path_join("profiles/editor.json"), "my_isle") == ["blank_world", "other_isle"],
		"other mods of the profile: not the project, not the live files")
	check(PackageDialog.other_mods(tmp.path_join("profiles/none.json"), "my_isle") == [], "no profile: nothing to offer")
	var a := PackageDialog.args("C:/b/my_isle", {"name": "My Isle", "author": "", "description": "a test", "path": "C:/out/my_isle.zip",
		"with": ["blank_world"]}, "C:/b/my_isle/work/package/result.json")
	check(a == ["export", "C:/b/my_isle", "--out", "C:/out/my_isle.zip", "--name", "My Isle", "--json", "C:/b/my_isle/work/package/result.json",
		"--description", "a test", "--with", "blank_world"], "package.py arguments (an empty author is left out): %s" % str(a))
	var t := PackageDialog.result_text({"zip": "C:/out/my_isle.zip", "zip_bytes": 150e6, "requires": {"dll": "recommended"},
		"dlc": [{"dlc": "mech_land_assault"}], "warnings": []})
	check(t == "Map package saved: my_isle.zip (150 MB). Runs without the mod DLL; owners of mech_land_assault see it fully with it.", t)
	t = PackageDialog.result_text({"zip": "C:/out/my_isle.zip", "zip_bytes": 191e6, "requires": {"dll": "no"},
		"dlc": [{"dlc": "mech_land_assault", "archive": "dlc_win64/mech_land_assault/arc/game6"}], "warnings": []})
	check(t == "Map package saved: my_isle.zip (191 MB). Players need no mod DLL; owners of mech_land_assault also copy its dlc_win64 folder.", t)
	t = PackageDialog.result_text({"zip": "C:/out/eu.zip", "zip_bytes": 9e9, "requires": {"dll": "required"}, "warnings": ["a", "b"]})
	check(t.contains("need the mod DLL: it is a bigger world") and t.ends_with("2 warnings in the Output."), t)


func test_dialog() -> void:
	print("PKG: the dialog")
	var dlg := PackageDialog.new()
	dlg.cfg_path = tmp.path_join("package.cfg")
	dlg.profiles_dir = tmp.path_join("profiles")
	DirAccess.remove_absolute(dlg.cfg_path)
	root.add_child(dlg)
	dlg.open("my_isle")
	check(dlg.name_edit.text == "my_isle" and dlg.path_edit.text.ends_with("JC3 map packages/my_isle.zip"), "defaults: the project's name, Documents\\JC3 map packages")
	check(not dlg.get_ok_button().disabled, "the defaults can be exported at once")
	check(dlg.with_checks.keys() == ["blank_world", "other_isle"] and not dlg.with_checks["blank_world"].button_pressed, "other mods offered, all off")
	dlg.name_edit.text = ""
	dlg.refresh()
	check(dlg.get_ok_button().disabled and DialogReason.label_of(dlg).text == "Type a name for the map", "no name: OK grey, the line says what to do")
	dlg.name_edit.text = "My Isle"
	dlg.author_edit.text = "someone"
	dlg.path_edit.text = tmp.path_join("out/My Isle.zip")
	dlg.with_checks["blank_world"].button_pressed = true
	dlg.refresh()
	var got: Array = []
	dlg.export_requested.connect(func(o: Dictionary) -> void: got.append(o))
	dlg._on_confirmed()
	check(got.size() == 1 and got[0]["name"] == "My Isle" and got[0]["with"] == ["blank_world"] and got[0]["path"].ends_with("out/My Isle.zip"),
		"export_requested carries the options: %s" % str(got))
	dlg.open("second")
	check(dlg.author_edit.text == "someone" and dlg.path_edit.text == tmp.path_join("out/second.zip"), "author and folder remembered")
	dlg.free()


func test_editor() -> void:
	print("PKG: the action and its menu item")
	var main: Control = load("res://main.tscn").instantiate()
	root.add_child(main)
	await process_frame
	var bp: BuildPlay = main.build_play
	check(bp.ctx.shell.menus.item_action("File", "Export map package...") == "file.export_package", "File > Export map package... runs file.export_package")
	var texts: Array = bp.ctx.shell.menus.item_texts("File")
	check(texts.find("Export map package...") == texts.find("Save as copy...") + 1, "right after Save as copy...")
	check(bp.ctx.actions.label("file.export_package") == "Export map package...", "the action's label")
	var av: Dictionary = bp.ctx.actions.available("file.export_package")
	check(av["ok"] or str(av["reason"]) in ["Open or create a project first", "Wait for the running command to finish"], "available, or greyed with a reason: %s" % str(av))
	# the result of a finished export: the toast and the banner
	var res := tmp.path_join("result.json")
	_put(res, JSON.stringify({"ok": true, "zip": tmp.path_join("out/My Isle.zip"), "zip_bytes": 2e6, "requires": {"dll": "no"}, "warnings": ["w1"]}))
	bp._ctx = {"package_json": res}
	var n0: int = bp.ctx.messages.history().size()
	bp.menu_ctl.job_finished("package")
	var hist: Array = bp.ctx.messages.history()
	var last: Dictionary = hist[hist.size() - 1] if hist.size() > n0 else {}
	check(str(last.get("text", "")).begins_with("Map package saved: My Isle.zip") and last["action"]["label"] == "Show in folder", "result toast with Show in folder")
	check(bp.log_pane.banner.text.begins_with("Exported My Isle.zip"), "the Output's banner: %s" % bp.log_pane.banner.text)
	bp.log_pane.begin("Export map package: My Isle")  # as in a real run: its progress card turns into the result
	bp._ctx = {"package_json": res}
	bp.menu_ctl.job_finished("package")
	var cards: Array = bp.ctx.shell.message_center.toasts().filter(func(t: Toast) -> bool: return t.message_text().begins_with("Map package saved: My Isle.zip"))
	check(not cards.is_empty() and cards.back().button_ids().has("action"), "the export's card says where it went, with its button: %s" % str(cards.map(func(t: Toast) -> Array: return t.button_ids())))
	check(not cards.is_empty() and cards.back().expires == 0, "it waits for the user (a build takes longer than one watches)")
	bp.log_pane.begin("Another job")
	bp.log_pane.set_banner("Another job done", "ok", "", {"label": "Undo", "action": "edit.undo"})
	cards = bp.ctx.shell.message_center.toasts().filter(func(t: Toast) -> bool: return t.message_text().begins_with("Another job done"))
	check(cards.size() == 1 and cards[0].expires > 0, "a button that goes stale (Undo) leaves by itself")
	_put(res, JSON.stringify({"ok": false, "error": "the build's checks did not pass"}))
	bp.menu_ctl.job_finished("package")
	check(bp.log_pane.banner.text == "Export FAILED: the build's checks did not pass", "a failed export says why: %s" % bp.log_pane.banner.text)
	main.queue_free()
	await process_frame
