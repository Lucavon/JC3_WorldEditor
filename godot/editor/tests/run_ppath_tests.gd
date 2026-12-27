extends SceneTree
## PPATH tests: a project made by a stranger. ProjectPaths (the rules of tools/editor/schema/paths.json; tools/editor/test_project_paths.py runs the
## same examples through the builder's reader), JC3ProjLoader's refusal to open one that names a place outside itself or the build folder, and to
## save a setting that would make one. Stand-in projects under build/godot_tests/ppath. Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_ppath_tests.gd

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
	tmp = ProjectSettings.globalize_path("res://").path_join("../../build/godot_tests/ppath").simplify_path()
	test_examples()
	test_real_projects()
	test_open()
	test_save()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _put(path: String, obj) -> void:
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(JSON.stringify(obj))
	f.close()


func _project(meta := {}, layer := {}, ents := []) -> String:
	var p := tmp.path_join("work/x.jc3proj")
	var pj := {"format": "jc3proj", "schema": JC3ProjLoader.SCHEMA, "name": "x", "layers": ["island"]}
	pj.merge(meta, true)
	var ly := {"id": "lyr_1", "kind": "island", "name": "isle", "origin": [0, 0], "terrain": {}}
	ly.merge(layer, true)
	_put(p.path_join("project.json"), pj)
	_put(p.path_join("layers/island/layer.json"), ly)
	_put(p.path_join("layers/island/entities.json"), {"entities": ents})
	return p


func test_examples() -> void:
	print("PPATH: the shared examples")
	var ex: Dictionary = ProjectPaths.rules()["examples"]
	for rule: String in ex:
		var wrong := []
		for v in ex[rule]["good"]:
			if not ProjectPaths.fits(v, rule):
				wrong.append(v)
		for v in ex[rule]["bad"]:
			if ProjectPaths.fits(v, rule):
				wrong.append(v)
		check(wrong.is_empty(), "%s: %d examples%s" % [rule, ex[rule]["good"].size() + ex[rule]["bad"].size(), "" if wrong.is_empty() else ", wrong: " + str(wrong)])
	check(ProjectPaths.fits(Paths.workspace().path_join("build/x"), "build") and not ProjectPaths.fits(Paths.workspace().path_join("mod"), "build"), "an absolute build folder counts when it is in build/")


func test_real_projects() -> void:
	print("PPATH: projects of the workspace open as before")
	var dir := Paths.workspace().path_join("projects")
	var list := []
	for d: String in [dir, dir.path_join("_examples")]:
		for f in DirAccess.get_directories_at(d):
			if f.ends_with(".jc3proj"):
				list.append(d.path_join(f))
	for p: String in list:
		var pj = JsonIn.parse(FileAccess.get_file_as_string(p.path_join("project.json")))
		var why := JC3ProjLoader.refusal(p, pj) if pj is Dictionary else ""
		check(why == "", "%s %s" % [p.get_file(), why])


func test_open() -> void:
	print("EXPECTED-ENGINE-ERRORS: 40")  # every refusal below is a push_error
	print("PPATH: a project that names a place outside itself is not opened")
	var l := JC3ProjLoader.new()
	check(l.load_project(_project()) != null and l.why == "", "the stand-in itself opens")
	for m: Dictionary in [{"name": "../../x"}, {"layers": ["../../.."]}, {"build": {"out": "projects/x.jc3proj/b"}}, {"build": {"out": "build/../mod"}}, {"build": {"index": "../../x.bin"}}]:
		var p := _project(m)
		check(l.load_project(p) == null and l.why.begins_with("project.json: "), "project.json %s: %s" % [m, l.why])
		check(JC3ProjLoader.format_status(p).get("state") == "bad", "  and File > Open says so")
	for m: Dictionary in [{"id": "../../x"}, {"entities": "../../../x.cmd"}, {"entities": "x.cmd"}, {"locations": {"folder": "../../x/"}}, {"locations": {"props": "../x"}}, {"landmarks": {"tag": "../x"}}]:
		var p := _project({}, m)
		check(l.load_project(p) == null and l.why.begins_with("layers/island/layer.json: "), "layer.json %s: %s" % [m, l.why])
		check(JC3ProjLoader.format_status(p).get("state") == "bad", "  and File > Open says so")
	var pf := tmp.path_join("work/x.prefab.json")
	for id: String in ["house_1", "../../x"]:
		_put(pf, {"format": 1, "id": id, "uid": "u", "version": 1, "entities": []})
		check(PrefabLibrary.read_item(pf).is_empty() == (id != "house_1"), "a prefab file with the id %s" % id)
	check(l.load_project(_project({}, {}, [{"id": "../../../x", "kind": "group", "name": "g", "parent": "lyr_1"}])) == null and l.why.contains("entity id"), "an entity id that is a path: " + l.why)


func test_save() -> void:
	print("PPATH: a setting that would leave the project unopenable is not saved")
	var l := JC3ProjLoader.new()
	var p := _project()
	var doc := l.load_project(p)
	var before := FileAccess.get_file_as_string(p.path_join("project.json"))
	check(l.save_project(doc, p) == OK and l.why == "", "a good project is saved")
	doc.execute(Commands.SetProjectMeta.new("build.out", "../x"), "project")
	check(l.save_project(doc, p) == ERR_INVALID_DATA and l.why.contains("build.out"), "build.out ../x: " + l.why)
	doc.undo("project")
	check(l.save_project(doc, p) == OK, "saved again after the undo")
	var le: Entity = doc.get_entity("lyr_1")
	for m: Array in [["entities", "../../../x.cmd"], ["locations", {"props": "../x"}], ["locations.folder", "../x/"]]:
		var old = le.props.duplicate(true)
		le.props[m[0]] = m[1]
		check(l.save_project(doc, p) == ERR_INVALID_DATA and l.why.contains("isle"), "layer %s: %s" % [m[0], l.why])
		le.props = old
	check(not FileAccess.file_exists(tmp.path_join("x.cmd")) and not FileAccess.file_exists(tmp.path_join("work/x.cmd")), "nothing was written outside the project")
	check(JSON.parse_string(before)["name"] == JSON.parse_string(FileAccess.get_file_as_string(p.path_join("project.json")))["name"], "the project is as it was")
