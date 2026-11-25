extends SceneTree
## PAD tests: the `pad` kind on the map (ui/map/layers/pad_layer.gd) and in the schema (kinds/pad.json).
## Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_pad_tests.gd
## Exit code 0 = all passed. Uses hm_island's project files copied to build/pad_gd_test/; the builder side is tools/editor/test_pad.py.

var fails := 0
var checks := 0
var ws := ""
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
	ws = ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	tmp = ws.path_join("build/pad_gd_test")
	var dst := tmp.path_join("proj.jc3proj")
	for rel in ["project.json", "layers/island/layer.json", "layers/island/entities.json", "layers/island/heightmap.png"]:
		DirAccess.make_dir_recursive_absolute(dst.path_join(rel).get_base_dir())
		DirAccess.copy_absolute(ws.path_join("projects/hm_island.jc3proj").path_join(rel), dst.path_join(rel))
	var ctx := EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(dst)
	ctx.doc.frozen = false  # hm_island is frozen now (FROZEN): the copy is a scratch project
	ctx.shortcuts = Shortcuts.new()
	ctx.project = {"dir": dst, "build": ws.path_join("build/verify_n")}
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	ctx.tools = map.tools
	ctx.selection = map.selection
	var panel := BrushPanel.new()
	panel.cfg_path = tmp.path_join("ui.cfg")
	panel.install(ctx)
	root.add_child(panel)
	await process_frame
	var lid: String = ctx.doc.ids_of_kind("layer")[0]
	var o := Document.xz(ctx.doc.get_entity(lid).props["origin"])
	map.focus_rect(Rect2(o + Vector2(1300, 2500), Vector2(400, 400)))
	test_schema()
	test_layer(ctx, map, lid, o)
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_schema() -> void:
	print("schema")
	var names := Schemas.props_of("pad").map(func(x: Dictionary) -> String: return x["name"])
	for n: String in ["size", "surface", "blend", "clear", "pad_y", "pos", "yaw"]:
		check(names.has(n), "pad has %s" % n)
	check(Schemas.prop_def("pad", "yaw").get("label") == "Heading", "yaw is called Heading (kind override)")
	check(Schemas.prop_def("pad", "pos").get("show_axes") == "xz", "pos shows x and z only")
	check(((Schemas.prop_def("pad", "surface").get("options", []) as Array).size()) == 3, "three surfaces")


func test_layer(ctx: EditorContext, map: MapView, lid: String, o: Vector2) -> void:
	print("map layer")
	var doc: Document = ctx.doc
	check(map.layer("pads") != null and map.layer("pads").toggle_label() == "Pads", "the pad layer is on the map")
	var id := doc.add_entity("pad", lid, {"name": "carpark", "pos": [1500.0, 0.0, 2700.0], "yaw": 0, "size": [40, 20], "surface": "gravel", "blend": 10})
	var c: Vector2 = doc.world_pos(id)
	check(c.is_equal_approx(o + Vector2(1500, 2700)), "the pad is at its place")
	var q := PadLayer.corners(doc, id)
	check(q.size() == 4 and q[0].is_equal_approx(c + Vector2(-20, -10)) and q[2].is_equal_approx(c + Vector2(20, 10)), "yaw 0: 40 along X, 20 along Z")
	doc.set_property(id, "yaw", 90.0)
	q = PadLayer.corners(doc, id)
	var xs := [q[0].x, q[1].x, q[2].x, q[3].x]
	check(is_equal_approx(xs.max() - xs.min(), 20.0), "heading 90: the length runs along Z (x extent %.1f)" % (xs.max() - xs.min()))
	doc.set_property(id, "yaw", 30.0)
	q = PadLayer.corners(doc, id)
	var along := (q[1] - q[0])
	var builder := Vector2(cos(deg_to_rad(-30.0)), sin(deg_to_rad(-30.0)))  # the builder's site yaw = -entity yaw, from +X towards +Z
	check(is_equal_approx(along.length(), 40.0) and along.normalized().is_equal_approx(builder), "heading 30 = the builder's site yaw -30 (%s)" % along.normalized())
	check(PadLayer.corners(doc, id, 10.0)[0].distance_to(c) > q[0].distance_to(c), "the blend ring is wider")
	var pl: PadLayer = map.layer("pads")
	var edge := map.world_to_screen((q[0] + q[1]) / 2.0)
	check(pl.pick(map, edge) == id, "the outline picks the pad")
	check(pl.pick(map, map.world_to_screen(c)) == "", "the inside stays free")
	check(map.pick(edge) == id, "the map's pick finds it through the layer")
	map.queue_redraw()
	await process_frame
	check(PadLayer.surface_of(doc, id) == "gravel", "surface read")
