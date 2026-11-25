extends SceneTree
## G3 tests (own file: run_tests.gd is shared). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_g3_tests.gd
## Exit code 0 = all passed.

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
	await test_default_region_border()
	test_traffic_rule_kind()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


## The plain island's region has no `points`: the map draws its default border (the layer's cell inset), not editable.
func test_default_region_border() -> void:
	print("G3: default region border in the map view")
	var doc: Document = JC3ProjLoader.new().load_project(JC3ProjLoader.new().default_path())
	var layer: String = doc.ids_of_kind("layer")[0]
	var origin := Document.xz(doc.get_entity(layer).props["origin"])
	var regs := doc.ids_of_kind("region")
	check(regs.size() >= 1, "the real project has a region")
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	map.setup(doc)
	map.focus_rect(Rect2(origin, Vector2(4096, 4096)))
	root.add_child(map)
	await process_frame
	await process_frame  # _draw runs once in the tree (errors would be printed above)
	var id: String = regs[0]
	check(not map.polygon_layer.is_polygon(map, id) and map.polygon_layer.has_default_border(map, id), "a region without points has a default border, no editable polygon")
	var w := map.polygon_layer.default_border_world(map, id)
	check(w.size() == 4 and w[0] == origin + Vector2(64, 64) and w[2] == origin + Vector2(4096 - 64, 4096 - 64),
		"default border = cell inset 64 m (%s .. %s)" % [str(w[0]), str(w[2])])
	doc.set_property(id, "inset", 128.0)
	check(map.polygon_layer.default_border_world(map, id)[0] == origin + Vector2(128, 128), "the inset prop moves it")
	var props: Dictionary = doc.get_entity(layer).props
	props["terrain"] = {"cells": [2, 3]}
	var w2 := map.polygon_layer.default_border_world(map, id)
	check(w2[2] == origin + Vector2(2 * 4096 - 128, 3 * 4096 - 128) and w2[1] == origin + Vector2(2 * 4096 - 128, 128), "terrain.cells [2, 3] stretches the default border over every cell")
	props.erase("terrain")
	doc.load_entity("region", "t_ptsreg", layer, {"name": "PtsReg", "label": "P", "pos": [0.0, 0.0, 0.0],
		"points": [[100.0, 0.0, 100.0], [900.0, 0.0, 100.0], [900.0, 0.0, 900.0], [100.0, 0.0, 900.0]]})
	check(not map.polygon_layer.has_default_border(map, "t_ptsreg") and map.polygon_layer.is_polygon(map, "t_ptsreg"), "a region with points keeps its own polygon")
	check(not map.polygon_layer.has_default_border(map, layer), "only regions")
	map.queue_free()


## The traffic_rule kind is in the schema folder with the fields the build step passes on.
func test_traffic_rule_kind() -> void:
	print("G3: traffic_rule kind")
	check(Schemas.kinds().has("traffic_rule"), "traffic_rule is a schema kind")
	for prop: String in ["vehicle_tags", "template", "spawn_weight", "max_num_vehicles", "own_provinces_only", "province_location", "time_start", "heat_level", "weather"]:
		check(not Schemas.prop_def("traffic_rule", prop).is_empty(), "traffic_rule.%s has a def" % prop)
	check(Schemas.prop_def("traffic_rule", "province_location").get("default") == 1, "province_location defaults to south (1)")
	check(Schemas.prop_def("traffic_rule", "own_provinces_only").get("default") == true, "own_provinces_only defaults to on")
	var d := Schemas.default_props("traffic_rule")
	check(not d.has("vehicle_tags") or d["vehicle_tags"] is String, "default props build")
