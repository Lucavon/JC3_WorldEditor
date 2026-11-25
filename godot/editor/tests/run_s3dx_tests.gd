extends SceneTree
## S3D-X tests: File > Import model... (ModelImport, ModelImportDialog, Project models in the model browser's catalogue). The importer itself is
## tools/editor/import_mesh.py (python tests: tools/editor/test_s3dx.py); the test models are made by tools/editor/s3dx_testdata.py (no Blender).
## Run (from workspace/godot/editor): ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . --log-file <ABSOLUTE>/build/logs/s3dx__godot.log -s res://tests/run_s3dx_tests.gd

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


func _ctx(doc: Document) -> EditorContext:
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.messages = Messages.new()
	ctx.shortcuts = Shortcuts.new()
	ctx.actions = Actions.new(ctx.shortcuts)
	return ctx


func _run() -> void:
	tmp = ProjectSettings.globalize_path("user://s3dx_test").simplify_path()
	DirAccess.make_dir_recursive_absolute(tmp)
	DirAccess.make_dir_recursive_absolute(tmp.path_join("proj"))
	var out: Array = []
	var r := OS.execute(Paths.python(), ["-X", "utf8", "-E", "-P", Paths.workspace().path_join("tools/editor/s3dx_testdata.py"), tmp.path_join("data")], out, true)
	check(r == 0 and FileAccess.file_exists(tmp.path_join("data/rock_test.glb")), "the test models are made")
	test_helpers()
	test_plan()
	test_dialog()
	test_catalogue()
	test_terrain()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_helpers() -> void:
	print("helpers")
	check(ModelImport.default_name("C:/x/My Rock (2).glb") == "my_rock_2", "default name: " + ModelImport.default_name("C:/x/My Rock (2).glb"))
	check(ModelImport.default_name("E:/!!!.glb") == "model", "an unusable file name becomes model")
	check(ModelImport.valid_name("rock_1") and not ModelImport.valid_name("Rock") and not ModelImport.valid_name("") and not ModelImport.valid_name("a b"), "valid names")
	check(ModelImport.records(tmp.path_join("nothing")).is_empty(), "no models folder: no records")


func test_plan() -> void:
	print("plan")
	var p := ModelImport.plan(tmp.path_join("data/rock_test.glb"), "y", 1.0, tmp.path_join("plan.glb"))
	check(not p.has("error") and int(p["tris"]) == 1304 and (p["materials"] as Array).size() == 2, "the glb: 1304 triangles, 2 materials")
	check(str(p["materials"][0]["mode"]) == "own" and str(p["materials"][1]["mode"]) == "flat", "textured material -> own texture, plain colour -> flat")
	check(FileAccess.file_exists(tmp.path_join("plan.glb")), "a preview glb is written")
	var bad := ModelImport.plan(tmp.path_join("data/nothing.glb"), "y", 1.0, tmp.path_join("x.glb"))
	check(bad.has("error"), "a missing file is an error message: " + str(bad.get("error", "")).left(60))
	var o := ModelImport.plan(tmp.path_join("data/crate_test.obj"), "z", 0.01, tmp.path_join("o.glb"))
	check(not o.has("error") and absf(float(o["size"][1]) - 0.01) < 1e-6, "an OBJ, Z up, centimetres: 1 unit = 0.01 m tall")


func test_dialog() -> void:
	print("the dialog")
	var doc := StubProjectLoader.new().make_test_project()
	var dir := tmp.path_join("proj")
	var ctx := _ctx(doc)
	var dlg := ModelImportDialog.new()
	root.add_child(dlg)
	dlg.setup(ctx, func() -> String: return dir)
	dlg._async = false
	check(dlg.get_ok_button().disabled, "Import is greyed before a file is chosen")
	check(ModelImportDialog.unavailable(doc, "").contains("Save"), "no saved project: " + ModelImportDialog.unavailable(doc, ""))
	check(dlg.open(tmp.path_join("data/rock_test.glb")), "opens with a file")
	check(dlg.name_edit.text == "rock_test", "the name comes from the file: " + dlg.name_edit.text)
	check(int(dlg.info.get("tris", 0)) == 1304 and dlg.table.get_root().get_child_count() == 2, "the plan shows 2 materials")
	check(dlg.up_value() == "y" and not dlg.get_ok_button().disabled, "glb: Y up, Import is enabled")
	var s := dlg.settings()
	check(s["pivot"] == "bottom" and s["collision"] == "decomp" and not s.has("scale") and not s.has("tris"), "settings: only what differs from the defaults: " + str(s))
	check(s["materials"]["checker_mat"]["mode"] == "own" and s["materials"]["red_mat"]["mode"] == "flat", "per-material modes are in the settings")
	dlg.sink_spin.value = 0.2
	dlg.collision_pick.select(1)
	dlg.name_edit.text = "Bad Name"
	dlg.name_edit.text_changed.emit("Bad Name")
	check(dlg.get_ok_button().disabled, "a bad name greys Import")
	dlg.name_edit.text = "rock_a"
	dlg.name_edit.text_changed.emit("rock_a")
	check(not dlg.get_ok_button().disabled, "a good name enables it")
	var rec := dlg.do_import()
	check(rec.get("name", "") == "rock_a" and str(rec.get("lod", "")).begins_with("models/jc3mod/imp/rock_a_"), "imported: " + str(rec.get("lod", "")))
	check(FileAccess.file_exists(dir.path_join("models/rock_a/mesh.glb")) and FileAccess.file_exists(dir.path_join("models/rock_a/model.json")), "the project folder holds mesh.glb + model.json")
	check(float(rec["settings"]["sink"]) == 0.2 and rec["settings"]["collision"] == "hull", "the settings are stored")
	check(ctx.messages.last()["level"] == Messages.SUCCESS, "a success message: " + str(ctx.messages.last()["text"]).left(80))
	check(dlg.name_taken("rock_a") and not dlg.name_taken("other"), "the name is taken now")
	dlg.name_edit.text_changed.emit("rock_a")
	check(dlg.status.text.contains("replaces"), "importing the same name says it replaces: " + dlg.status.text)
	var rec2 := dlg.do_import()
	check(rec2.get("name", "") == "rock_a", "importing it again replaces it")
	check(ModelImport.records(dir).size() == 1, "still one model")
	dlg.choose_file(tmp.path_join("data/crate_test.obj"))
	check(dlg.up_value() == "z", "an OBJ picks Z up on its own")
	dlg.hide()
	dlg.queue_free()
	var frozen := StubProjectLoader.new().make_test_project()
	frozen.frozen = true
	check(ModelImportDialog.unavailable(frozen, dir).contains("read-only"), "a frozen project cannot import")


func test_catalogue() -> void:
	print("Project models in the catalogue")
	var dir := tmp.path_join("proj")
	var es := ModelCatalog.project_entries("prop", dir)
	check(es.size() == 1 and es[0]["v"] == "project:rock_a" and es[0]["cat"] == "Project models", "the prop browser lists the project model")
	check(ModelCatalog.project_entries("static", dir).size() == 1 and ModelCatalog.project_entries("decal", dir).is_empty(), "props and statics only")
	check(ModelCatalog.project_entries("prop", "").is_empty(), "no project, no entries")
	var key := ModelCatalog.preview_key("prop", es[0])
	check(key.begins_with("models/jc3mod/imp/rock_a_") and key.ends_with(".lod"), "its preview key is the built path: " + key)
	var preset := ModelCatalog.preset_of("prop", es[0])
	check(str(preset.get("asset", "")) == "project:rock_a" and preset.get("_col", false), "placing it: asset project:<name>, collision handled by the build")
	if FileAccess.file_exists(ProjectSettings.globalize_path("res://").path_join("../../build/assets.db")):
		check(ModelCatalog.has_thumb(key), "the importer made its thumbnail")
		check(int(ModelCatalog.preview_meta(key).get("tris", 0)) > 0, "and its size / triangle meta")


func test_terrain() -> void:
	print("terrain target")
	var dir := tmp.path_join("proj")
	var doc := StubProjectLoader.new().make_test_project()
	var ctx := _ctx(doc)
	ctx.project = {"dir": dir, "build": ""}
	ctx.ground = SculptGround.new()
	var dlg := ModelImportDialog.new()
	root.add_child(dlg)
	dlg.setup(ctx, func() -> String: return dir)
	dlg._async = false
	dlg.open(tmp.path_join("data/rock_test.glb"))
	check(not dlg.is_terrain() and dlg.table.visible and not dlg.x_spin.get_parent().visible and dlg.tris_spin.get_parent().visible, "model target: material table and detail shown, no place fields")
	dlg.target_pick.select(1)
	dlg.target_pick.item_selected.emit(1)
	check(dlg.is_terrain() and dlg.x_spin.get_parent().visible and not dlg.tris_spin.get_parent().visible, "terrain target: place and mode shown, detail hidden")
	check(dlg.table.visible and dlg.table.get_column_title(3) == "Ground" and dlg.settings().get("terrain_looks") == null, "terrain target: the material table asks for the ground; untouched = auto, nothing stored")
	var first: TreeItem = dlg.table.get_root().get_first_child()
	first.set_range(3, 5.0)                                          # Beach sand
	check(str(dlg.settings().get("terrain_looks", {}).get(str(first.get_metadata(0)), "")) == "beach", "a chosen ground is stored as terrain_looks")
	dlg.target_pick.select(0)
	dlg.target_pick.item_selected.emit(0)
	check(dlg.table.get_column_title(3) == "Becomes" and int(first.get_range(3)) == 0 and str(dlg.settings()["materials"][str(first.get_metadata(0))]["mode"]) == "own",
		"back to the model target: the texture mode is where it was, the look stays remembered")
	dlg.target_pick.select(1)
	dlg.target_pick.item_selected.emit(1)
	check(dlg.do_import().is_empty() and ctx.messages.last()["level"] == Messages.WARNING, "no known ground height: it says so and imports nothing: " + str(ctx.messages.last()["text"]).left(60))
	var layer := EarthImport.target_layer(doc)
	var st := Sculpt3dStore.of(doc, layer, "")
	var rec := ModelImport.terrain_record(dir, "rock_a", [10.0, 5.0, 20.0], 90.0, "add", 0.5)
	check(not rec.has("error") and rec["tool"] == "stamp" and rec["op"] == "add" and int(rec["nt"]) == 1304 and int(rec["nv"]) > 600, "the record: a stamp of 1304 triangles")
	check((rec["bbox"] as Array).size() == 4 and float(rec["m"][3]) == 10.0 and float(rec["m"][7]) == 5.0 and float(rec["m"][11]) == 20.0, "its matrix carries the position")
	rec["n"] = Sculpt3dStore.next_n(doc)
	doc.execute(Sculpt3dEdit.new(st, Sculpt3dStore.normalised(rec), "Import terrain: rock_a", false))
	check(st.count() == 1 and str(st.records[0]["tool"]) == "stamp", "the stamp is in the sculpt log")
	var back = JSON.parse_string(Sculpt3dStore.line_of(st.records[0]))
	check(back is Dictionary and back["verts"] == rec["verts"] and int(back["n"]) == 1, "the log line keeps the mesh")
	doc.undo(doc.scope_of(layer))
	check(st.count() == 0, "one undo takes it back out")
	var bad := ModelImport.terrain_record(dir, "nothing", [0, 0, 0], 0.0, "add", 0.5)
	check(bad.has("error"), "an unknown model is an error")
	dlg.hide()
	dlg.queue_free()

