extends SceneTree
## HM tests: gap 2 of build/reports/stamp-gap-research.md, the island's heightmap from inside the editor (core/heightmap_job.gd, ui/heightmap_dialog.gd, tools/editor/heightmap_tools.py):
## Tools > Import heightmap... (an image or .npy, resampled, saved as a NEW file, `terrain.heightmap` points at it) and Tools > Bake sculpt into heightmap... (the strokes added to a new
## file, the sculpt reset, ONE undo step that gives the old file and the strokes back), the refusals (frozen, no sculpt, a layer over 8 cells) and the two actions in the Tools menu.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_hm_tests.gd
## Writes only build/hm_test/.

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
	tmp = Paths.workspace().path_join("build/hm_test")
	var out: Array = []
	OS.execute(Paths.python(), ["-X", "utf8", "-E", "-P", Paths.workspace().path_join("tools/editor/test_heightmap_tools.py"), "--fixture", tmp.path_join("fx")], out, true)
	var proj := "".join(PackedStringArray(out.map(func(x) -> String: return str(x)))).strip_edges()
	check(FileAccess.file_exists(proj.path_join("project.json")), "the fixture project is made: " + proj.right(40))
	var s := _scene(proj)
	test_job(proj, s)
	test_bake(proj, s)
	test_import(proj, s)
	test_refusals(proj, s)
	await test_actions()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _scene(proj: String) -> Dictionary:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	var ctx := EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(proj)
	ctx.messages = Messages.new()
	ctx.shortcuts = Shortcuts.new()
	ctx.actions = Actions.new(ctx.shortcuts)
	ctx.project = {"dir": proj, "build": tmp.path_join("bld")}
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	ctx.tools = map.tools
	var panel := BrushPanel.new()
	panel.cfg_path = tmp.path_join("ui.cfg")
	DirAccess.remove_absolute(panel.cfg_path)
	panel.install(ctx)
	root.add_child(panel)
	panel.set_active("height")
	panel.prepare()
	var dlg := HeightmapDialog.new()
	root.add_child(dlg)
	dlg.setup(ctx, panel)
	return {"ctx": ctx, "panel": panel, "dlg": dlg, "lid": panel.island_layer()}


func _hm(s: Dictionary) -> String:
	return str((s["ctx"].doc.get_entity(s["lid"]).props.get("terrain", {}) as Dictionary).get("heightmap", ""))


func test_job(proj: String, s: Dictionary) -> void:
	print("the tool's answer")
	var i := HeightmapJob.info(proj, s["lid"])
	check(bool(i.get("ok", false)) and int(i["cells"][0]) == 1 and int(i["cells"][1]) == 1 and int(i["tiles"]) == 1 and not bool(i["too_big"]), "info: one cell, one sculpt tile: %s" % str(i))
	check(not bool(HeightmapJob.run(["info", tmp.path_join("nothing.jc3proj")]).get("ok", true)), "a path that is no project: ok false with a message")
	var dlg: HeightmapDialog = s["dlg"]
	check(dlg.unavailable(false) == "" and dlg.unavailable(true) == "", "both actions are available on an island with a heightmap file and a sculpt")


func test_bake(proj: String, s: Dictionary) -> void:
	print("bake sculpt into heightmap")
	var ctx: EditorContext = s["ctx"]
	var dlg: HeightmapDialog = s["dlg"]
	var hc := (s["panel"] as BrushPanel).channel("height") as HeightChannel
	check(not hc.store.keys().is_empty(), "the editor holds the sculpt tile")
	dlg.job = "bake"
	var res := dlg.run()
	check(bool(res.get("ok", false)) and res["file"] == "heightmap_baked.npy" and int(res["tiles"]) == 1 and absf(float(res["max_delta"]) - 5.0) < 0.001, "baked: %s" % str(res))
	check(FileAccess.file_exists(proj.path_join("layers/earth/heightmap_baked.npy")) and FileAccess.file_exists(proj.path_join("layers/earth/heightmap.npy")), "a new file next to the old one, which is kept")
	check(_hm(s) == "heightmap_baked.npy", "the layer uses the new file")
	var zero := true
	for t: Vector2i in hc.store.keys():
		for v in (hc.store.get_tile(t) as PackedFloat32Array):
			if v != 0.0:
				zero = false
	check(zero, "and the sculpt is cleared")
	check(ctx.doc.can_undo("layer:" + s["lid"]) and ctx.doc.undo_label("layer:" + s["lid"]).contains("Bake"), "one undo step: " + ctx.doc.undo_label("layer:" + s["lid"]))
	ctx.doc.undo("layer:" + s["lid"])
	var back := false
	for t: Vector2i in hc.store.keys():
		if absf((hc.store.get_tile(t) as PackedFloat32Array)[0] - 5.0) < 0.001:
			back = true
	check(_hm(s) == "heightmap.npy" and back, "Undo gives the old heightmap file and the strokes back together")
	ctx.doc.redo("layer:" + s["lid"])
	check(_hm(s) == "heightmap_baked.npy", "Redo bakes again")
	ctx.doc.undo("layer:" + s["lid"])
	var again := dlg.run()
	check(bool(again.get("ok", false)) and again["file"] == "heightmap_baked_2.npy", "a second bake never overwrites the first file: " + str(again.get("file")))
	ctx.doc.undo("layer:" + s["lid"])


func test_import(proj: String, s: Dictionary) -> void:
	print("import heightmap")
	var ctx: EditorContext = s["ctx"]
	var dlg: HeightmapDialog = s["dlg"]
	var img := Image.create(4, 4, false, Image.FORMAT_L8)
	img.fill(Color(0, 0, 0))
	img.set_pixel(0, 0, Color(1, 1, 1))
	var png := tmp.path_join("in.png")
	img.save_png(png)
	dlg.open_import()
	check(dlg.get_ok_button().disabled, "no file chosen: Import is greyed")
	dlg.path_edit.text = png
	dlg.path_edit.text_changed.emit(png)
	check(not dlg.get_ok_button().disabled and dlg.low_spin.get_parent().visible and dlg.north_check.visible, "a PNG: Import is open, the range and the north box show")
	dlg.low_spin.value = 0.0
	dlg.high_spin.value = 100.0
	var res := dlg.run()
	check(bool(res.get("ok", false)) and res["file"] == "heightmap_import.npy" and int(res["shape"][0]) == 2049 and int(res["shape"][1]) == 2049 and bool(res["resampled"]) and absf(float(res["max"]) - 100.0) < 0.01, "imported and resampled to the island's grid: %s" % str(res))
	check(_hm(s) == "heightmap_import.npy" and ctx.doc.undo_label("layer:" + s["lid"]).contains("Import"), "the layer uses it, one undo step")
	ctx.doc.undo("layer:" + s["lid"])
	check(_hm(s) == "heightmap.npy", "Undo points the layer at the old file again")
	dlg.path_edit.text = "C:/does/not/exist.png"
	dlg.path_edit.text_changed.emit("x")
	check(dlg.get_ok_button().disabled, "a file that is not there: greyed")
	dlg.path_edit.text = png.replace(".png", ".npy")
	dlg.path_edit.text_changed.emit("x")
	check(not dlg.low_spin.get_parent().visible, "a .npy is metres: no range boxes")
	var bad := dlg.run()
	check(not bool(bad.get("ok", true)) and str(ctx.messages.last()["text"]) != "", "a missing file is an error message, nothing changes: " + str(bad.get("error")).left(60))
	check(_hm(s) == "heightmap.npy", "and the layer is as it was")


func test_refusals(proj: String, s: Dictionary) -> void:
	print("refusals")
	var ctx: EditorContext = s["ctx"]
	var dlg: HeightmapDialog = s["dlg"]
	var lid: String = s["lid"]
	var old = ctx.doc.get_prop(lid, "terrain.cells")
	ctx.doc.set_prop_raw(lid, "terrain.cells", [9, 1])
	check(dlg.unavailable(false).contains("stop at 8 cells") and dlg.unavailable(true).contains("stop at 8 cells"), "a layer over 8 cells: both greyed with the reason (the height brush's own guard)")
	ctx.doc.set_prop_raw(lid, "terrain.cells", old)
	ctx.doc.frozen = true
	check(dlg.unavailable(false).contains("frozen") and HeightmapJob.apply(ctx.doc, lid, "x.npy", "t") == null, "a frozen project: refused")
	ctx.doc.frozen = false
	var h = ctx.doc.get_prop(lid, "terrain.heightmap")
	ctx.doc.set_prop_raw(lid, "terrain.heightmap", "")
	check(dlg.unavailable(true).contains("base shape") and dlg.unavailable(false) == "", "an island made from a base shape: bake explains, import is fine")
	ctx.doc.set_prop_raw(lid, "terrain.heightmap", h)


func test_actions() -> void:
	print("the Tools menu")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var acts: Actions = main.ctx.actions
	for a: Array in [["terrain.import_heightmap", "Import heightmap..."], ["terrain.bake_sculpt", "Bake sculpt into heightmap..."]]:
		check(acts.has_handler(a[0]) and acts.label(a[0]) == a[1] and main.shell._action_items.has("Tools|" + a[0]), "%s is an action and a Tools item" % a[1])
	check(main.ctx.shortcuts.conflicts().is_empty(), "no key conflicts")
	var av: Dictionary = acts.available("terrain.bake_sculpt")
	check(bool(av["ok"]) == (str(av["reason"]) == ""), "available, or greyed with a reason: " + str(av))
	host.queue_free()
