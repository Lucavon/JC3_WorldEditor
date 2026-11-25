extends SceneTree
## AC tests: props along a curve (core/along_curve.gd) and Align to curve, and the palette's "Along curve" entry
## (ui/palette.gd, ui/along_curve_dialog.gd). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_ac_tests.gd
## Exit code 0 = all passed. Writes nothing.

const BARREL := "models/jc_environments/props/barrels/barrel_oil_blue/barrel_oil_blue_01.lod"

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
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	test_samples()
	test_place()
	test_align()
	await test_palette()
	EditorTeardown.run()
	print("%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)


func make_doc() -> Document:
	var d := Document.new()
	d.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [1000.0, 2000.0]})
	# tester-b's kind of road: east 100 m, then a bend north-east (local points, y = world road height)
	d.load_entity("road", "ent_road", "L", {"name": "road_1", "pos": [0.0, 0.0, 0.0], "closed": false,
		"points": [[0.0, 1030.0, 0.0], [100.0, 1030.0, 0.0], [130.0, 1032.0, -30.0]]})
	d.load_entity("rail", "ent_rail", "L", {"name": "rail_1", "pos": [0.0, 0.0, 0.0],
		"points": [[0.0, 1030.0, 200.0], [100.0, 1030.0, 200.0], [100.0, 1030.0, 300.0], [0.0, 1030.0, 300.0]]})
	d.load_entity("prop", "ent_crate", "L", {"name": "crate", "pos": [30.0, 0.0, 7.0], "yaw": 37.0, "asset": BARREL})
	d.dirty = false
	return d


func test_samples() -> void:
	print("samples / placements (pure)")
	var line := PackedVector2Array([Vector2(0, 0), Vector2(100, 0)])
	var s := AlongCurve.samples(line, [], false, {"spacing": 10.0})
	check(s.size() == 11 and (s[10]["pos"] as Vector2).is_equal_approx(Vector2(100, 0)), "100 m at 10 m: 11 points, the last at the end")
	s = AlongCurve.samples(line, [], false, {"count": 5, "start": 10.0, "end": 10.0})
	check(s.size() == 5 and (s[0]["pos"] as Vector2).is_equal_approx(Vector2(10, 0)) and (s[4]["pos"] as Vector2).is_equal_approx(Vector2(90, 0)),
		"count 5 with 10 m insets: 10 .. 90 m")
	var sq := PackedVector2Array([Vector2(0, 0), Vector2(100, 0), Vector2(100, 100), Vector2(0, 100)])
	s = AlongCurve.samples(sq, [], true, {"spacing": 50.0})
	check(s.size() == 8, "a 400 m loop at 50 m: 8 points, none twice at the start (%d)" % s.size())
	s = AlongCurve.samples(sq, [], true, {"count": 4})
	check(s.size() == 4 and (s[1]["pos"] as Vector2).is_equal_approx(Vector2(100, 0)), "count 4 on the loop: every 100 m")
	check(AlongCurve.yaw_of(Vector2(1, 0)) == 0.0 and AlongCurve.yaw_of(Vector2(0, -1)) == 90.0 and AlongCurve.yaw_of(Vector2(-1, 0)) == 180.0,
		"yaw: +X along east = 0, north = 90")
	check(AlongCurve.left_of(Vector2(0, -1)).is_equal_approx(Vector2(-1, 0)), "heading north, left is west")
	var pl := AlongCurve.placements(AlongCurve.samples(line, [], false, {"spacing": 50.0}), {"side": "both", "offset": 4.0, "facing": "across"})
	check(pl.size() == 6 and (pl[0]["pos"] as Vector2).is_equal_approx(Vector2(0, -4)) and pl[0]["yaw"] == 270.0 and
		(pl[1]["pos"] as Vector2).is_equal_approx(Vector2(0, 4)) and pl[1]["yaw"] == 90.0, "both sides 4 m out, facing the road: %s" % str(pl.slice(0, 2)))
	var r1 := AlongCurve.placements(AlongCurve.samples(line, [], false, {"spacing": 10.0}), {"facing": "random", "side": "centre", "seed": 7})
	var r2 := AlongCurve.placements(AlongCurve.samples(line, [], false, {"spacing": 10.0}), {"facing": "random", "side": "centre", "seed": 7})
	var y1: Array = r1.map(func(p: Dictionary) -> float: return p["yaw"])
	check(y1 == r2.map(func(p: Dictionary) -> float: return p["yaw"]) and y1[0] != y1[1], "random facing: varied, the same again with the same seed")


func test_place() -> void:
	print("place along a road: 20 barrels at 10 m on both sides, one group, one undo")
	var d := make_doc()
	var n0 := d.entities.size()
	var r := AlongCurve.place(d, "ent_road", "prop", {"asset": BARREL}, {"spacing": 10.0, "side": "both", "offset": 4.0,
		"facing": "along", "end": 52.4})
	check(r.get("count") == 20 and d.entities.size() == n0 + 21, "20 barrels + their group (%s)" % str(r.get("count")))
	var g: String = r["group"]
	check(d.get_entity(g).kind == "group" and d.get_entity(g).parent == "L" and str(d.get_prop(g, "name")).begins_with("along_road_1"),
		"the group is named after the road, in its layer: %s" % d.get_prop(g, "name"))
	var all_in := true
	var near_line := true
	var names := {}
	for id: String in r["ids"]:
		var e: Entity = d.get_entity(id)
		all_in = all_in and e.parent == g and e.kind == "prop" and str(e.props["asset"]) == BARREL
		var w := d.world_pos(id) - Vector2(1000, 2000)
		near_line = near_line and absf(absf(w.y) - 4.0) < 0.05 and w.x >= -0.01 and w.x <= 90.01 and is_equal_approx(fmod(w.x + 0.001, 10.0), 0.001)
		names[str(e.props["name"])] = true
	check(all_in and names.size() == 20, "all under the group, the barrel model, 20 different names")
	check(near_line, "4 m either side of the first 90 m of the road, 10 m apart (the bend left out by the end inset)")
	var yaws := {}
	for id: String in r["ids"]:
		yaws[snappedf(float(d.get_prop(id, "yaw")), 0.01)] = true
	check(yaws.keys() == [0.0], "facing along the road (east): yaw 0 (%s)" % str(yaws.keys()))
	var bigr := AlongCurve.place(d, "ent_road", "prop", {"asset": BARREL, "with": "prefab"}, {"count": 30, "side": "centre"})
	var loc0 := str(d.get_prop(bigr["ids"][0], "location"))
	check(loc0.begins_with("along_road") and float(d.get_prop(bigr["ids"][29], "location_grid")) == AlongCurve.GRID,
		"bulk (>= %d): its own location %s, split into %s m cells" % [AlongCurve.BULK_MIN, loc0, AlongCurve.GRID])
	check(d.get_prop(bigr["ids"][0], "with") == "prefab", "bulk keeps the full prefab (\"with\": \"prefab\")")
	var few := AlongCurve.place(d, "ent_road", "prop", {"asset": BARREL}, {"count": 5, "side": "centre"})
	check(not d.entities[few["ids"][0]].props.has("location") and not d.entities[r["ids"][0]].props.has("location"),
		"5 props or 20: no own location")
	d.undo(d.scope_of("ent_road"))
	d.undo(d.scope_of("ent_road"))
	var sc := d.scope_of("ent_road")
	check(d.undo_label(sc).contains("20") and d.undo_label(sc).contains("road_1"), "one undo step: " + d.undo_label(sc))
	d.undo(sc)
	check(d.entities.size() == n0, "undo removes all of them and the group")
	d.redo(sc)
	check(d.entities.size() == n0 + 21, "redo: back")
	# ground off: the road's own heights; around the bend: along the second stretch
	var r2 := AlongCurve.place(d, "ent_road", "prop", {"asset": BARREL}, {"count": 3, "side": "centre", "ground": false, "start": 110.0})
	var last: String = r2["ids"][-1]
	check(d.get_prop(last, "ground") == false and absf(float(d.world_xf3(last)[0].y) - 1032.0) < 0.05,
		"ground off: at the curve's height (%.2f)" % float(d.world_xf3(last)[0].y))
	check(absf(float(d.get_prop(last, "yaw")) - 45.0) < 0.1, "after the bend: yaw 45 (north-east) (%s)" % str(d.get_prop(last, "yaw")))
	check(AlongCurve.place(d, "ent_crate", "prop", {"asset": BARREL}, {}).is_empty(), "not a curve: nothing")
	var rl := AlongCurve.place(d, "ent_rail", "prop", {"asset": BARREL}, {"count": 8, "side": "centre"})
	check(rl.get("count") == 8, "a loop (rail) takes count 8: every 50 m")


func test_align() -> void:
	print("Align to curve")
	var d := make_doc()
	var n := AlongCurve.align(d, ["ent_crate"])
	check(n == 1 and absf(float(d.get_prop("ent_crate", "yaw"))) < 0.01, "the crate 7 m off the road turns along it: yaw %s" % d.get_prop("ent_crate", "yaw"))
	d.undo(d.scope_of("ent_crate"))
	check(float(d.get_prop("ent_crate", "yaw")) == 37.0, "one undo")
	AlongCurve.align(d, ["ent_crate"], "across", 3.0)
	var w := d.world_pos("ent_crate") - Vector2(1000, 2000)
	check(w.is_equal_approx(Vector2(30, 3)) and float(d.get_prop("ent_crate", "yaw")) == 90.0,
		"with offset 3: 3 m out on its own side (south), facing the road (north): %s yaw %s" % [w, d.get_prop("ent_crate", "yaw")])
	d.load_entity("prop", "ent_far", "L", {"name": "far", "pos": [500.0, 0.0, 500.0], "yaw": 10.0, "asset": BARREL})
	check(AlongCurve.align(d, ["ent_far"]) == 0 and float(d.get_prop("ent_far", "yaw")) == 10.0, "no curve within 60 m: unchanged")


func test_palette() -> void:
	print("the palette entry")
	var ctx := EditorContext.new()
	ctx.doc = make_doc()
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.shortcuts = Shortcuts.new()
	var map := MapView.new()
	map.size = Vector2(800, 600)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	var pal := AssetsPanel.new()
	root.add_child(pal)
	pal.setup(ctx.doc, map, "")
	pal.start("prop")
	pal._on_chosen("prop", {"asset": BARREL}, "barrel")
	check(pal.along_reason() != "" and pal._tool.panel_actions().has("place.along_curve"), "no curve selected: Along a curve... is greyed (%s)" % pal.along_reason())
	ctx.selection.set_single("ent_road")
	await process_frame
	check(pal.along_reason() == "", "a road selected: Along a curve... can run")
	pal.open_along()
	var dlg: AlongCurveDialog = pal.along_dialog
	check(dlg != null and dlg.visible, "the dialog opens")
	dlg.spacing.value = 10.0
	dlg.count.value = 0
	dlg.side.select(3)  # both
	dlg.offset.value = 4.0
	dlg.end_inset.value = 52.4
	var n0 := ctx.doc.entities.size()
	dlg.confirmed.emit()
	check(ctx.doc.entities.size() == n0 + 21, "OK: 20 barrels + the group")
	check(ctx.doc.get_entity(ctx.selection.primary).kind == "group", "the new group is selected")
	map.queue_free()
	pal.queue_free()
