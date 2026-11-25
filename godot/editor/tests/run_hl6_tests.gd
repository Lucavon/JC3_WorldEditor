extends SceneTree
## HL-6 tests: a dropped house gets the ground under it levelled (core/house_pads.gd through LiveObjects.on_drop), one undo step,
## a second drop replaces the first pad, Esc / undo do not level. Uses a copy of hm_island's island layer + heightsrc.py export, no game.
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_hl6_tests.gd

var ws := ""
var tmp := ""
var fails := 0
var checks := 0


func check(cond: bool, msg: String) -> void:
	checks += 1
	print(("  ok   " if cond else "  FAIL ") + msg)
	if not cond:
		fails += 1


func _initialize() -> void:
	ws = ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	tmp = ws.path_join("build/hl6_test")
	DirAccess.make_dir_recursive_absolute(tmp)
	_run.call_deferred()


func copy_project() -> String:
	var src := ws.path_join("projects/hm_island.jc3proj")
	var dst := tmp.path_join("proj.jc3proj")
	for rel in ["project.json", "layers/island/layer.json", "layers/island/entities.json", "layers/island/heightmap.png"]:
		DirAccess.make_dir_recursive_absolute(dst.path_join(rel).get_base_dir())
		DirAccess.copy_absolute(src.path_join(rel), dst.path_join(rel))
	var sd := dst.path_join("layers/island/sculpt")
	if DirAccess.dir_exists_absolute(sd):
		for fn in DirAccess.get_files_at(sd):
			DirAccess.remove_absolute(sd.path_join(fn))
	return dst


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	if not FileAccess.file_exists(ws.path_join("build/house_lib/units/rural_building_side_a_roof_01_714b35.json")):
		print("skip: no house library")
		quit(0)
		return
	var proj := copy_project()
	var bdir := tmp.path_join("build")
	var out: Array = []
	check(OS.execute("python", [ws.path_join("tools/editor/heightsrc.py"), "export", proj, "--out", bdir, "--json"], out, true) == 0,
		"heightsrc.py export for the fixture")
	var ctx := EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(proj)
	ctx.doc.frozen = false
	ctx.shortcuts = Shortcuts.new()
	ctx.project = {"dir": proj, "build": bdir}
	ctx.selection = Selection.new()
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	ctx.tools = map.tools
	var panel := BrushPanel.new()
	panel.cfg_path = tmp.path_join("ui.cfg")
	panel.install(ctx)
	root.add_child(panel)
	panel.prepare()
	await process_frame
	var live := LiveObjects.new()
	root.add_child(live)
	live.setup(ctx)
	live.pads.panel_finder = func(): return panel
	var doc := ctx.doc
	var lid := ""
	for id: String in doc.ids_of_kind("layer"):
		if str(doc.get_entity(id).props.get("kind", "")) == "island":
			lid = id
	var o := Document.xz(doc.get_entity(lid).props["origin"])
	# a library house, as if it stood live in the game (LiveHouses state "added")
	doc.execute(Commands.AddEntity.new("building", lid, {"name": "hl6_house", "pos": [1600.0, 0.0, 1500.0], "yaw": 20.0,
		"unit": "rural_building_side_a_roof_01_714b35"}, "ent_hl6"))
	live.houses.houses["ent_hl6"] = {"name": "lh", "title": "t", "unit": "rural_building_side_a_roof_01_714b35", "state": "added", "f": Transform3D()}
	var hc := panel.channel("height") as HeightChannel
	var scope := doc.scope_of(lid)
	var c1 := o + Vector2(1600, 1500)
	var corners := [Vector2(-8, -8), Vector2(8, -8), Vector2(8, 8), Vector2(-8, 8)]
	var spread := func(c: Vector2) -> float:
		var lo := INF
		var hi := -INF
		for d: Vector2 in corners:
			var h := hc.height_at(c + d)
			lo = minf(lo, h)
			hi = maxf(hi, h)
		return hi - lo
	var s0: float = spread.call(c1)
	var fp := live.pads.footprint("ent_hl6")
	check(not fp.is_empty() and (fp["size"] as Vector2).x > 5.0, "footprint from the library unit: %s" % str(fp.get("size")))
	var n0 := live.pads.levelled
	live.on_drop(["ent_hl6"])
	check(live.pads.levelled == n0 + 1, "a drop of a live house levels its ground (%s)" % live.pads.last_info)
	var s1: float = spread.call(c1)
	check(s1 < 0.3, "the footprint is flat now (spread %.2f m, was %.2f m)" % [s1, s0])
	check(doc.undo_label(scope).contains("Level ground under"), "one undo step: %s" % doc.undo_label(scope))
	live.on_drop(["ent_hl6"])
	check(live.pads.levelled == n0 + 1, "a drop in the same place does not level again")
	# move 40 m and drop: the new place is levelled and the first pad is gone (replaced in the same step)
	var h_old_before := hc.height_at(c1 + Vector2(6, 0))
	doc.execute(Commands.SetProperty.new("ent_hl6", "pos", [1640.0, 0.0, 1500.0]))
	live.on_drop(["ent_hl6"])
	var c2 := o + Vector2(1640, 1500)
	var s2: float = spread.call(c2)
	check(s2 < 0.3 and live.pads.last_info.contains("replaced"), "moved and dropped: levelled there (spread %.2f m), previous pad replaced (%s)" % [s2, live.pads.last_info])
	var s_old: float = spread.call(c1)
	check(absf(s_old - s0) < 0.05, "the old place has its ground back (spread %.2f m, original %.2f m)" % [s_old, s0])
	doc.undo(scope)  # the second pad step: back to the first pad
	var s3: float = spread.call(c1)
	check(s3 < 0.3 and absf(hc.height_at(c1 + Vector2(6, 0)) - h_old_before) < 0.05, "undo restores the first pad (spread %.2f m, %.2f vs %.2f)" % [s3, hc.height_at(c1 + Vector2(6, 0)), h_old_before])
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)
