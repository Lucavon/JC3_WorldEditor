extends SceneTree
## PFMT tests (updater plan UP-5): opening a project of another format. JC3ProjLoader.format_status (asks tools/editor/project_migrate.py only
## when the schema differs), and File > Open's answer: convert an older project, open the earlier copy of one a newer editor converted, say
## to update for one made by a newer editor. Stand-in projects under build/godot_tests/pfmt; no conversion is run here (the Python suite
## tools/editor/test_project_migrate.py runs them). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_pfmt_tests.gd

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
	tmp = ProjectSettings.globalize_path("res://").path_join("../../build/godot_tests/pfmt").simplify_path()
	DirAccess.make_dir_recursive_absolute(tmp)
	test_status()
	await test_open()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _put(path: String, body: String) -> void:
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(body)
	f.close()


## A stand-in project of `schema`; `record` = the record a newer editor writes when it converts (before-schema-<schema>.json).
func _project(name: String, schema: int, record: bool) -> String:
	var p := tmp.path_join(name + ".jc3proj")
	_put(p.path_join("project.json"), JSON.stringify({"format": "jc3proj", "schema": schema, "name": name, "layers": []}))
	if FileAccess.file_exists(p.path_join("before-schema-%d.json" % schema)):
		DirAccess.remove_absolute(p.path_join("before-schema-%d.json" % schema))
	if record:
		_put(p.path_join("before-schema-%d.json" % schema), JSON.stringify({"format": 1, "from": schema - 1, "to": schema, "made": "2027-01-02 10:00:00",
			"editor": "1.4.0", "changed": ["project.json"], "created": [], "removed": [], "notes": []}))
	return p


func test_status() -> void:
	print("EXPECTED-ENGINE-ERRORS: 1")  # the unreadable project.json below: JsonIn reports its parse error
	print("PFMT: the format of a project")
	var mine := JC3ProjLoader.SCHEMA
	check(JC3ProjLoader.format_status(_project("current", mine, false)).is_empty(), "this editor's format: {} (no process started)")
	var st := JC3ProjLoader.format_status(_project("converted", mine + 1, true))
	check(str(st.get("state")) == "restorable" and int(st.get("schema", 0)) == mine + 1 and str(st.get("by")) == "1.4.0",
		"converted by a newer editor, copies kept: restorable (%s)" % str(st))
	st = JC3ProjLoader.format_status(_project("newer", mine + 1, false))
	check(str(st.get("state")) == "newer", "made by a newer editor: newer (%s)" % str(st))
	st = JC3ProjLoader.format_status(_project("ancient", mine - 1, false))
	check(str(st.get("state")) in ["older", "bad"], "an older format: older, or bad when no conversion exists (%s)" % str(st))
	_put(tmp.path_join("broken.jc3proj/project.json"), "{ not json")
	st = JC3ProjLoader.format_status(tmp.path_join("broken.jc3proj"))
	check(str(st.get("state")) == "bad" and str(st.get("why", "")) != "", "an unreadable project.json: bad, with the reason (%s)" % str(st))


func test_open() -> void:
	print("PFMT: File > Open on another format")
	var main: Control = load("res://main.tscn").instantiate()
	root.add_child(main)
	await process_frame
	var bp: BuildPlay = main.build_play
	var menu: ProjectMenu = bp.menu_ctl
	var mine := JC3ProjLoader.SCHEMA
	var conv := _project("converted", mine + 1, true)
	bp.request_open(conv)
	check(menu.format_dialog.visible and menu.format_dialog.ok_button_text == "Open the earlier copy", "a converted project: the dialog offers the earlier copy")
	check(menu.format_dialog.dialog_text.contains("converted by a newer version of the editor (1.4.0)") and menu.format_dialog.dialog_text.contains(".schema-%d" % (mine + 1)),
		"it says who converted it and where the newer files stay: %s" % menu.format_dialog.dialog_text)
	menu.format_dialog.hide()
	menu.offer_format(tmp.path_join("old.jc3proj"), {"state": "older", "schema": mine - 1})
	check(menu.format_dialog.visible and menu.format_dialog.ok_button_text == "Convert" and menu.format_dialog.dialog_text.contains("A copy of every file"),
		"an older project: Convert, and the copies are promised")
	check(menu._format_action.is_valid(), "Convert has its job")
	menu.format_dialog.hide()
	var n0: int = bp.ctx.messages.history().size()
	bp.request_open(_project("newer", mine + 1, false))
	var hist: Array = bp.ctx.messages.history()
	var last: Dictionary = hist[hist.size() - 1] if hist.size() > n0 else {}
	check(not menu.format_dialog.visible and str(last.get("text", "")).contains("made with a newer version of the editor"),
		"made by a newer editor: no dialog, a warning to update: %s" % str(last.get("text", "")))
	main.queue_free()
	await process_frame
