extends SceneTree
## CZ2e tests: the climate zones in the editor (docs/work-plans/europe-biomes.md): ClimateZones (order, colours, where a project's raster lives), ClimateLayer
## (off by default, no raster = nothing to draw, a click says the zone), the map overlay's picture read back, and the Inspector's zone table: the default
## table, one edit per change, nothing the form does not show gets lost, every palette form reads, an emptied zone leaves the table.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_climate_tests.gd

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
	test_zones()
	test_layer()
	test_widget()
	print("%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)


## A raster folder as earth_climate.py writes it: meta.json and overlay.png, the west half temperate, the east half desert.
func _fixture() -> String:
	var dir := OS.get_temp_dir().path_join("jc3_climate_test")
	DirAccess.make_dir_recursive_absolute(dir)
	var im := Image.create(16, 16, false, Image.FORMAT_RGB8)
	im.fill_rect(Rect2i(0, 0, 8, 16), ClimateZones.COLOURS["temperate"])
	im.fill_rect(Rect2i(8, 0, 8, 16), ClimateZones.COLOURS["desert"])
	im.save_png(dir.path_join("overlay.png"))
	var f := FileAccess.open(dir.path_join("meta.json"), FileAccess.WRITE)
	f.store_string(JSON.stringify({"ox": -1000.0, "oz": -2000.0, "size": 4000.0, "texel": 32, "zones": ClimateZones.ZONES}))
	f.close()
	return dir


func _doc(raster: String) -> Document:
	Schemas.use_builtin()
	var doc := Document.new()
	var props := {"name": "L", "kind": "island"}
	if raster != "":
		props["terrain.climate"] = {"raster": raster}
	doc.load_entity("layer", "lay", "", props)
	return doc


func test_zones() -> void:
	print("the zones")
	check(ClimateZones.ZONES.size() == 8, "eight zones")
	for z: String in ClimateZones.ZONES:
		check(ClimateZones.LABELS.has(z) and ClimateZones.COLOURS.has(z), "%s has a label and a colour" % z)
		check(ClimateZones.zone_of_colour(ClimateZones.COLOURS[z]) == z, "%s's colour reads back as %s" % [z, z])
	check(ClimateZones.legend_rows().size() == 9 and str(ClimateZones.legend_rows()[0][0]).begins_with("##"), "the legend: a title and a row per zone")
	check(ClimateZones.folder_of(_doc("")) == "", "a project without climate zones has no raster")
	check(ClimateZones.folder_of(_doc("build/x/climate")) == Paths.workspace().path_join("build/x/climate"), "a relative raster path is from the workspace")
	check(ClimateZones.folder_of(_doc("C:/abs/climate")) == "C:/abs/climate", "an absolute one stays")
	var nested := Document.new()
	nested.load_entity("layer", "lay", "", {"name": "L", "kind": "island", "terrain": {"climate": {"raster": "C:/n"}}})
	check(ClimateZones.folder_of(nested) == "C:/n", "a nested terrain row works like a flat one")


func test_layer() -> void:
	print("the map overlay")
	var layer := ClimateLayer.new()
	check(not layer.visible and layer.toggle_label() == "Climate zones", "off until asked for, under Layers")
	check(not layer.refresh(_doc("")), "no raster: nothing to draw")
	check(not layer.refresh(_doc("C:/does/not/exist")), "a missing raster folder: nothing to draw, no error")
	var dir := _fixture()
	check(layer.refresh(_doc(dir)), "the raster loads")
	check(layer.zone_at(Vector2(-500, 0)) == "temperate", "the west half reads temperate")
	check(layer.zone_at(Vector2(2500, 0)) == "desert", "the east half reads desert")
	check(layer.zone_at(Vector2(-5000, 0)) == "", "outside the raster: no zone")
	check(not layer.refresh(_doc("")) and layer.zone_at(Vector2(-500, 0)) == "", "a project without zones drops the picture")


func _widget(value) -> Array:
	var script: GDScript = load("res://ui/inspector/climate_zones_widget.gd")
	var w: Control = script.new({"options": [{"value": 210, "label": "Forest oak (210)"}, {"value": 74, "label": "Grass (74)"}]})
	root.add_child(w)
	var out: Array = []
	w.edited.connect(func(v) -> void:
		out.append(v)
		w.set_value(v))
	w.set_value(value)
	return [w, out]


func test_widget() -> void:
	print("the zone table")
	var t := _widget(null)
	var w: Control = t[0]
	var out: Array = t[1]
	check(w.empty.visible and not w.rows.visible, "no table: the offer to start, no rows")
	w.use_defaults()
	check(out.size() == 1 and out[0].get("zones") is Dictionary and out[0]["zones"].size() == 8, "Use the default zones: all eight in one edit")
	check(str(out[0].get("raster", "")) == "build/earth/europe65/climate", "the defaults name the Europe zone map")
	check(not w.empty.visible and w.rows.get_child_count() == 8, "one closed row per zone")
	var before: int = out.size()
	w.toggle_zone("steppe")
	check(out.size() == before and w.rows.get_child_count() == 9, "opening a zone is no edit")
	check(w.rows.get_node_or_null("form_steppe") != null, "the open zone shows its form")
	check(w.get_combined_minimum_size().x <= 268.0, "the open table fits the Inspector at 1280 x 720: %d px" % w.get_combined_minimum_size().x)
	w.set_trees("steppe", "oak")
	check(out[-1]["zones"]["steppe"]["trees"] == {"species": "oak"} and out.size() == before + 1, "trees: one edit")
	check(w.rows.get_node_or_null("form_steppe") != null, "the zone stays open across the edit")
	w.set_trees("steppe", "none")
	check(out[-1]["zones"]["steppe"]["trees"] == "none", "No trees is the word the format wants")
	w.set_trees("steppe", "")
	check(not out[-1]["zones"]["steppe"].has("trees"), "From the forest materials = no key")
	w.set_pair("steppe", "treeline", [100.0, 200.0])
	check(out[-1]["zones"]["steppe"]["treeline"] == [100.0, 200.0], "the treeline")
	w.set_pair("steppe", "forest", [0.0, 3.0])
	check(out[-1]["zones"]["steppe"]["lowland"] == {"forest": [0.0, 3.0]}, "forest from: under lowland")
	w.set_pair("steppe", "forest", null)
	check(not out[-1]["zones"]["steppe"].has("lowland"), "unchecked: an empty lowland leaves")
	w.set_number("steppe", "canopy", 0.3)
	check(is_equal_approx(float(out[-1]["zones"]["steppe"]["canopy"]), 0.3), "a number")
	w.set_number("steppe", "canopy", null)
	check(not out[-1]["zones"]["steppe"].has("canopy"), "unchecked: the layer's value")
	w.set_canopy_colour("steppe", Color8(10, 20, 30))
	check(out[-1]["zones"]["steppe"]["canopy_rgb"] == [10, 20, 30], "the far colour as bytes")
	var t2 := _widget({"raster": "r", "extra": 1, "zones": {"temperate": {"palette": {"flat": 74, "mid": [74, 210], "rock": [[210, 0.5, [1, 2, 3]]]}, "ridge_trees": "none", "trees": {"mix": [[1, 1.0]]}}}})
	var w2: Control = t2[0]
	var out2: Array = t2[1]
	check(w2.palette_rows(74) == [[74, 1.0]] and w2.palette_rows([74, 210]) == [[74, 1.0], [210, 1.0]], "every palette form reads")
	w2.toggle_zone("temperate")
	check(w2.summary("temperate").contains("own tree mix") and w2.summary("temperate").contains("3 ground types"), "the closed row says what is set: " + w2.summary("temperate"))
	check(w2.summary("desert") == "as the layer", "a zone with nothing set says so")
	w2.set_weight("temperate", "rock", 210, 0.75)
	var z: Dictionary = out2[-1]["zones"]["temperate"]
	check(z["palette"]["rock"] == [[210, 0.75, [1, 2, 3]]], "a weight edit keeps the material's far colour")
	check(z["ridge_trees"] == "none" and z["trees"].has("mix") and out2[-1]["extra"] == 1, "keys the form does not show stay")
	w2.add_material("temperate", "rock", 74)
	check(out2[-1]["zones"]["temperate"]["palette"]["rock"].size() == 2, "+ Add")
	var n: int = out2.size()
	w2.add_material("temperate", "rock", 74)
	check(out2[-1]["zones"]["temperate"]["palette"]["rock"].size() == 2 and out2.size() == n + 1, "the same material twice stays one row")
	check(w2.material_label(210) == "Forest oak (210)" and w2.material_label(5) == "Material 5", "materials have names")
	w2.remove_material("temperate", "rock", 74)
	w2.remove_material("temperate", "rock", 210)
	check(not out2[-1]["zones"]["temperate"]["palette"].has("rock"), "the last one out: the surface uses the layer's again")
	var t3 := _widget({"raster": "r", "zones": {"steppe": {"canopy": 0.5}}})
	t3[0].set_number("steppe", "canopy", null)
	check(not t3[1][-1]["zones"].has("steppe"), "an emptied zone leaves the table")
	var t4 := _widget({"raster": "r", "zones": {"boreal": {"canopy": 0.5}}})
	t4[0].set_raster("other")
	check(t4[1][-1]["raster"] == "other" and t4[1][-1]["zones"]["boreal"]["canopy"] == 0.5, "the zone map's folder")
	var t5 := _widget({"raster": "r", "zones": {"boreal": {"canopy": 0.5}}})
	var steps := [0]
	t5[0].next_step.connect(func() -> void: steps[0] += 1)
	t5[0].set_number("boreal", "canopy", 0.4)
	t5[0].set_number("boreal", "canopy", 0.3)
	check(steps[0] == 1, "scrubbing one number is one undo step")
	t5[0].set_number("boreal", "tree_density", 2.0)
	t5[0].set_trees("steppe", "none")
	check(steps[0] == 3, "another field or zone is a step of its own")
	t5[0].add_material("boreal", "rock", 74)
	t5[0].add_material("boreal", "rock", 210)
	check(steps[0] == 5, "every material added is a step of its own")
	var bad := _widget({"raster": "r", "zones": {"nonsense": {}}})
	check(bad[0].rows.get_child_count() == 9, "a name that is no zone shows a row, not silence")
	for k in [t, t2, t3, t4, t5, bad]:
		k[0].queue_free()
