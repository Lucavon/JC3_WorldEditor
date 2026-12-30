extends SceneTree
## E3 placement tests (own file: run_tests.gd is shared). Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_e3_tests.gd
## Exit code 0 = all passed. Reads projects/hm_island.jc3proj into memory (never saves it).
## Scenario mode: `-- --scenario=<copy of a project>` places one entity of every point kind and draws a road, a rail loop, a sea
## lane, a patrol path, an air spline and a river through the map tool (simulated clicks), then saves that copy (the build check:
## python tools/editor/build.py build <copy> --out build/e3_<x>). It refuses to save projects/hm_island.jc3proj.

var fails := 0
var checks := 0
var loader := JC3ProjLoader.new()
var doc: Document
var map: MapView
var layer := ""
var origin := Vector2.ZERO
var opened: Array = []  # ids map.open_properties_requested asked for

## jc3proj.validate's required props (props.<k> missing = a build error).
const NEED := {"building": ["source", "boxes", "match", "src_axis", "ground_y"], "prop": ["asset"], "static": ["asset"],
	"rail": ["points", "segments", "half_width", "shoulder"], "road": ["points", "segments", "shoulder"],
	"sea_lane": ["points", "segments"], "patrol_path": ["points"], "air_spline": ["points"], "landmark": ["of"],
	"region": ["label", "province", "province_label"], "traffic_rule": ["vehicle_tags"]}
const STREETLIGHT := "models/jc_environments/structures/infrastructure/streetlight/streetlight_rural_a.lod"
const ROCK := "models/jc_environments/biome_global/rocks/rock_boulders/rock_boulder_03.lod"
const ARCHWAY := "models/jc_environments/structures/classical/ancient_ruins/ancient_ruins_buildings/ancient_ruins_buildings_archway_01.lod"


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
	ModelCatalog.use_house_lib("res://no_house_lib.json")  # the vanilla building selections only (the house library: run_hl_tests)
	var scenario := ""
	for a: String in OS.get_cmdline_user_args():
		if a.begins_with("--scenario="):
			scenario = a.trim_prefix("--scenario=")
	if scenario != "":
		await run_scenario(scenario)
	else:
		await test_catalogue()
		await test_heights()
		await test_place_every_kind()
		await test_repeat_and_escape()
		await test_draw_road()
		await test_draw_rail()
		await test_draw_sea_lane_closed()
		await test_draw_cancel_and_backspace()
		await test_junction_snap()
		await test_province_and_landmark()
		await test_palette_and_browser()
		await test_save_roundtrip()
		await test_main_shell()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


# --- helpers ---------------------------------------------------------------------------------

## R3: the schema rules over this suite's document (placements are marked, not refused).
func main_validator() -> Validator:
	var v := Validator.new()
	v.bind(doc)
	SchemaRules.register_all(v)
	return v


func fresh(path: String = "") -> void:
	if map != null:
		map.queue_free()
		await process_frame
	doc = loader.load_project(path if path != "" else loader.default_path())
	layer = doc.ids_of_kind("layer")[0]
	origin = Document.xz(doc.get_entity(layer).props["origin"])
	map = MapView.new()
	map.size = Vector2(1400, 1000)
	root.add_child(map)
	map.setup(doc)
	map.focus_rect(Rect2(origin, Vector2(4096, 4096)))
	opened = []
	map.open_properties_requested.connect(func(id: String) -> void: opened.append(id))
	await process_frame


func build_dir() -> String:
	return loader.manifest_path(doc).get_base_dir()


## Local layer coordinates -> world X/Z.
func W(x: float, z: float) -> Vector2:
	return origin + Vector2(x, z)


func click(w: Vector2, double := false) -> void:
	var ev := InputEventMouseButton.new()
	ev.button_index = MOUSE_BUTTON_LEFT
	ev.pressed = true
	ev.double_click = double
	ev.position = map.world_to_screen(w)
	map._gui_input(ev)
	var up := InputEventMouseButton.new()
	up.button_index = MOUSE_BUTTON_LEFT
	up.pressed = false
	up.position = ev.position
	map._gui_input(up)


func move(w: Vector2) -> void:
	var ev := InputEventMouseMotion.new()
	ev.position = map.world_to_screen(w)
	map._gui_input(ev)


func key(code: Key) -> void:
	var ev := InputEventKey.new()
	ev.keycode = code
	ev.pressed = true
	map._gui_input(ev)


func tool_for(kind: String, preset: Dictionary = {}) -> PlacementTool:
	var t := PlaceTool.place(doc, kind, preset)
	t.build_dir = build_dir()
	map.set_tool(t)
	return t


func new_ids(before: Array) -> Array:
	return doc.entities.keys().filter(func(i): return not before.has(i))


func preset_for(kind: String) -> Dictionary:
	match kind:
		"prop":
			return {"asset": STREETLIGHT, "_n": 10, "_col": true}
		"static":
			return {"asset": ARCHWAY}
		"building":
			return ModelCatalog.preset_of("building", ModelCatalog.entries("building")[3])
		"chaos_object":
			return ModelCatalog.preset_of(kind, ModelCatalog.entries(kind)[0])
	return {}


func missing_need(id: String) -> Array:
	var e := doc.get_entity(id)
	return NEED.get(e.kind, []).filter(func(k): return not e.props.has(k))


# --- tests -----------------------------------------------------------------------------------

func test_catalogue() -> void:
	print("E3: model catalogue + browser entries")
	await fresh()  # the real schemas (decal / plant ... options)
	check(ModelCatalog.available(), "build/cache/model_catalog.json exists (python tools/editor/model_catalog.py ensure)")
	var models := ModelCatalog.entries("prop")
	check(models.size() > 10000, "every vanilla model listed (%d)" % models.size())
	var lights := ModelCatalog.filter(models, "streetlight rural", "", true)
	check(lights.any(func(e): return e["v"] == STREETLIGHT), "search 'streetlight rural' (vanilla templates only) finds streetlight_rural_a")
	check(not ModelCatalog.filter(models, "rock_boulder_03", "", true).any(func(e): return e["v"] == ROCK),
		"rock_boulder_03 has no vanilla CRigidObject template (filtered out by 'vanilla')")
	check(ModelCatalog.filter(models, "rock_boulder_03").any(func(e): return e["v"] == ROCK and e["col"]), "but it is listed with its own collision")
	check(ModelCatalog.filter(models, "", "", false, true).all(func(e): return e["dlc"] == ""), "'no DLC' hides DLC models")
	var b := ModelCatalog.entries("building")
	check(b.size() == 5 and b.all(func(e): return (e["props"] as Dictionary).has("src_axis")), "5 checked building selections with their props")
	var decals := ModelCatalog.entries("decal")
	check(decals.size() == (Schemas.prop_def("decal", "texture")["options"] as Array).size() and decals[0]["n"] > 0,
		"decal entries = the schema's texture options with use counts (%d)" % decals.size())
	check(ModelCatalog.entries("plant").size() > 0 and ModelCatalog.entries("speaker").size() > 0 and ModelCatalog.entries("effect").size() > 0,
		"plant / speaker / effect entries from the schema options")
	check(not ModelCatalog.categories(models).is_empty(), "categories (%d)" % ModelCatalog.categories(models).size())


func test_heights() -> void:
	print("E3: heights from the last build's baked heightmap")
	await fresh()
	var hf := HeightField.for_layer(doc, layer, build_dir())
	check(hf != null, "baked heightmap of %s found" % build_dir())
	if hf == null:
		return
	# rail point [3274.472, 1048.595, 1919.697]: the rail bed sits 0.05 m over the baked ground
	var h := hf.height(W(3274.472, 1919.697))
	check(absf(h - 24.55) < 0.6, "ground under a rail point %.2f m (rail y 24.6 m above sea)" % h)
	check(is_nan(hf.height(W(-10, 10))), "outside the layer: NAN")


func test_place_every_kind() -> void:
	print("E3: one click adds one entity of every point kind (one undo step each)")
	await fresh()
	var before0 := doc.entities.keys()
	tool_for("audio_zone")
	click(W(2560, 3300))
	var az := new_ids(before0)  # R3 (plan §R3.1): placed and marked, never refused
	check(az.size() == 1 and main_validator().problems_of(az[0]).any(func(p: Dictionary) -> bool: return p["rule"] == "audio_zone.needs_terrain_audio"),
		"audio zone placed while the layer's terrain.audio is not auto, marked audio_zone.needs_terrain_audio")
	map.set_tool(null)
	if not az.is_empty():
		doc.undo(map.undo_scope())
	doc.set_property(layer, "terrain.audio", "auto", false)
	var at := W(2560, 3300)
	for sect: Array in Placement.SECTIONS:
		for kind: String in sect[1]:
			if Placement.is_drawn(kind) or kind == "landmark" or kind == "prefab" or not Placement.kind_available(kind):  # (a prefab needs one picked: run_pf_tests)
				continue
			var before := doc.entities.keys()
			tool_for(kind, preset_for(kind))
			click(at)
			var added := new_ids(before)
			if added.size() != 1:
				check(false, "%s: one entity added (got %d)" % [kind, added.size()])
				continue
			var id: String = added[0]
			var e := doc.get_entity(id)
			var lp: Array = e.props["pos"]
			var ok := e.kind == Placement.kind_of(kind) and e.parent == layer and str(e.props.get("name", "")) != "" and missing_need(id).is_empty()
			ok = ok and absf(lp[0] - 2560) < 0.02 and absf(lp[2] - 3300) < 0.02 and map.selected == id
			check(ok, "%s %s at %s, parent layer, selected, required props %s" % [kind, e.props.get("name"), str(lp), str(missing_need(id))])
			var scope := map.undo_scope()
			check(scope == "layer:" + layer, "%s: undo scope = its layer" % kind)
			doc.undo(scope)
			check(not doc.has_entity(id), "%s: Ctrl+Z removes it" % kind)
			doc.redo(scope)
			check(doc.has_entity(id), "%s: Ctrl+Y brings it back" % kind)
			map.set_tool(null)
	# ground kinds store height above ground; world-height kinds the ground's world y
	var wb := doc.ids_of_kind("water_box").back() as String
	check(float(doc.get_prop(wb, "pos")[1]) > 1024.0, "water box y = world surface height (%.1f)" % float(doc.get_prop(wb, "pos")[1]))
	var pr := doc.ids_of_kind("prop").back() as String
	check(float(doc.get_prop(pr, "pos")[1]) == 0.0 and doc.get_prop(pr, "ground") == true, "prop: ground true, y 0 above ground")
	var rk := doc.ids_of_kind("road").size()
	check(rk == 1, "no road added by a click (roads are drawn)")


func test_repeat_and_escape() -> void:
	print("E3: placement repeats until Esc; names stay unique")
	await fresh()
	var before := doc.entities.keys()
	var t := tool_for("prop", {"asset": ROCK, "_n": 0, "_col": true})
	click(W(2500, 3300))
	click(W(2510, 3300))
	click(W(2520, 3300))
	var added := new_ids(before)
	var names := {}
	for i in added:
		names[doc.get_prop(i, "name")] = true
	check(added.size() == 3 and names.size() == 3, "3 clicks = 3 props, names %s" % str(names.keys()))
	check(names.has("rock_boulder_03_2"), "name from the model stem, numbered (rock_boulder_03 exists already)")
	check(not doc.get_entity(added[0]).props.has("collision"), "model with its own _col.pfxc: no hull forced")
	key(KEY_ESCAPE)
	check(map.tools.is_default(), "Esc ends the tool")
	click(W(2530, 3300))
	check(new_ids(before).size() == 3, "after Esc a click places nothing")
	var t2 := tool_for("prop", {"asset": "models/x/no_col.lod", "_n": 0, "_col": false})
	click(W(2540, 3300))
	var last: String = new_ids(before).back()
	check(doc.get_prop(last, "collision") == "hull", "model without template and without _col: collision hull")
	map.set_tool(null)
	check(t2 != t, "tools are separate objects")


func test_draw_road() -> void:
	print("E3: draw a road: clicks, double click finishes, no property window pops up (POP)")
	await fresh()
	var before := doc.entities.keys()
	tool_for("road")
	click(W(2600, 3360))
	click(W(2700, 3260))
	click(W(2790, 3180))
	check(new_ids(before).is_empty(), "nothing added while drawing")
	click(W(2790, 3180), true)
	var added := new_ids(before)
	check(added.size() == 1, "double click adds the road")
	if added.size() != 1:
		return
	var id: String = added[0]
	var p := doc.get_entity(id).props
	check(p["points"].size() == 3 and p["closed"] == false and p["terrain"] == "follow" and p["preset"] == "Asphalt 2 Lanes",
		"3 points, open, terrain follow, preset Asphalt 2 Lanes")
	check(int(p["segments"]) >= 1 and missing_need(id).is_empty(), "segments %d, required props there" % int(p["segments"]))
	var hf := HeightField.for_layer(doc, layer, build_dir())
	var y0: float = p["points"][0][1]
	check(hf == null or absf(y0 - (1024.0 + hf.height(W(2600, 3360)))) < 0.01, "point y = world ground height (%.2f)" % y0)
	check(absf(float(p["points"][1][0]) - 2700) < 0.01 and absf(float(p["points"][1][2]) - 3260) < 0.01, "points in the layer frame")
	check(opened.is_empty(), "no property window pops up (POP): finishing a road only selects it")
	check(map.tools.is_default() and map.selected == id, "tool ended, road selected")
	doc.undo(map.undo_scope())
	check(not doc.has_entity(id), "one Ctrl+Z removes the whole road")


func test_draw_rail() -> void:
	print("E3: draw a rail (always a loop; graded, grade-limited heights)")
	await fresh()
	var before := doc.entities.keys()
	tool_for("rail")
	for k in 8:
		var a := TAU * k / 8.0
		click(W(2600 + 150 * cos(a), 800 + 150 * sin(a)))
	key(KEY_ENTER)
	var added := new_ids(before)
	check(added.size() == 1, "Enter finishes the rail")
	if added.size() != 1:
		return
	var p := doc.get_entity(added[0]).props
	check(not p.has("closed") and p["points"].size() == 8 and missing_need(added[0]).is_empty(), "loop of 8 points, required props")
	var pts: Array = p["points"]
	var worst := 0.0
	for i in pts.size():
		var a: Array = pts[i]
		var b: Array = pts[(i + 1) % pts.size()]
		worst = maxf(worst, absf(float(b[1]) - float(a[1])) / Vector2(a[0], a[2]).distance_to(Vector2(b[0], b[2])))
	check(worst <= Placement.RAIL_GRADE + 1e-4, "grade between points <= 3 %% (%.4f)" % worst)
	check(pts.all(func(q): return float(q[1]) >= 1024.0 + Placement.RAIL_MIN_Y - 0.01), "bed >= 8 m above sea")


func test_draw_sea_lane_closed() -> void:
	print("E3: sea lane: a click on the first point closes it; y = sea level")
	await fresh()
	var before := doc.entities.keys()
	tool_for("sea_lane")
	for w in [W(300, 800), W(250, 1600), W(300, 2400)]:
		click(w)
	click(W(300, 800))
	var added := new_ids(before)
	check(added.size() == 1, "closed on the first point")
	if added.size() != 1:
		return
	var p := doc.get_entity(added[0]).props
	check(p["closed"] == true and p["points"].size() == 3, "closed ring of 3 points")
	check(p["points"].all(func(q): return float(q[1]) == 1024.0), "every point at sea level (1024)")


func test_draw_cancel_and_backspace() -> void:
	print("E3: Esc cancels a drawing, Backspace drops the last point, too few points refuse")
	await fresh()
	var before := doc.entities.keys()
	var t := tool_for("road")
	click(W(2600, 3360))
	click(W(2650, 3300))
	click(W(2700, 3260))
	key(KEY_BACKSPACE)
	check(t.points.size() == 2, "Backspace: 2 points left")
	key(KEY_ESCAPE)
	check(new_ids(before).is_empty() and map.tools.is_default(), "Esc: nothing added, tool ended")
	t = tool_for("rail")
	click(W(2600, 800))
	click(W(2700, 800))
	key(KEY_ENTER)
	check(new_ids(before).is_empty() and map.tool == t, "rail with 2 points: refused, still drawing")
	map.set_tool(null)


func test_junction_snap() -> void:
	print("E3: a road starting on another road's control point becomes a junction")
	await fresh()
	var islet := ""
	for r: String in doc.ids_of_kind("road"):
		islet = r
	var p1: Array = doc.get_entity(islet).props["points"][1]
	var before := doc.entities.keys()
	tool_for("road")
	click(W(float(p1[0]) + 1.0, float(p1[2]) - 1.0))  # within the snap radius
	click(W(1400, 700))
	click(W(1450, 800), true)
	var added := new_ids(before)
	check(added.size() == 1, "road added")
	if added.size() != 1:
		return
	var p := doc.get_entity(added[0]).props
	var j: Array = p.get("junctions", [])
	check(j.size() == 1 and j[0]["at"] == "start" and j[0]["to"]["road"] == "jc3mod_islet_road" and j[0]["to"]["point"] == 1,
		"junction start -> jc3mod_islet_road point 1: %s" % str(j))
	check(absf(float(p["points"][0][0]) - float(p1[0])) < 0.01 and absf(float(p["points"][0][2]) - float(p1[2])) < 0.01,
		"the start snapped onto that point")


func test_province_and_landmark() -> void:
	print("E3: province (child of a region, border filled in), landmark (child of the selected building)")
	await fresh()
	var region: String = doc.ids_of_kind("region")[0]
	doc.bus.selection_changed.emit(region)
	var before := doc.entities.keys()
	tool_for("province")
	for w in [W(1500, 1500), W(2300, 1500), W(2300, 2300), W(1500, 2300)]:
		click(w)
	key(KEY_ENTER)
	var added := new_ids(before)
	check(added.size() == 1 and doc.get_entity(added[0]).parent == region, "province under the region")
	if added.size() == 1:
		var pts: Array = doc.get_entity(added[0]).props["points"]
		var longest := 0.0
		for i in pts.size():
			longest = maxf(longest, Document.xz(pts[i]).distance_to(Document.xz(pts[(i + 1) % pts.size()])))
		check(pts.size() == 16 and longest <= Placement.MAX_BORDER_EDGE + 0.01, "4 corners -> %d points, longest edge %.0f m" % [pts.size(), longest])
		check(str(doc.get_prop(added[0], "label")) != "", "label set")
	var church: String = doc.ids_of_kind("building")[0]
	doc.bus.selection_changed.emit(church)
	var pal := AssetsPanel.new()
	root.add_child(pal)
	pal.setup(doc, map, build_dir())
	before = doc.entities.keys()
	pal.start("landmark")
	added = new_ids(before)
	check(added.size() == 1 and doc.get_entity(added[0]).parent == church and doc.get_prop(added[0], "of") == church,
		"landmark: parent and of = the selected building")
	check(added.size() == 1 and doc.get_prop(added[0], "name") == "island_church_landmark_2", "named <building>_landmark (numbered)")
	doc.undo(map.undo_scope())
	check(new_ids(before).is_empty(), "one undo step")
	doc.bus.selection_changed.emit("")
	before = doc.entities.keys()
	pal.start("landmark")
	check(new_ids(before).is_empty() and map.tool is PlaceTool, "no building selected: the place tool runs (a click places it, marked for its building)")
	map.set_tool(null)
	pal.queue_free()


func test_palette_and_browser() -> void:
	print("E3: palette buttons from the schema, model browser -> place")
	await fresh()
	var pal := AssetsPanel.new()
	root.add_child(pal)
	pal.setup(doc, map, build_dir())
	var n := 0
	for sect: Array in Placement.SECTIONS:
		n += (sect[1] as Array).filter(func(k): return Placement.kind_available(k)).size()
	check(pal.buttons.size() == n and n >= 25, "one Add button per kind (%d)" % n)
	pal.start("prop")
	check(pal.browser.visible and map.tools.is_default(), "prop: browser shown, no tool until a model is picked")
	pal.browser.search.text = "streetlight_rural_a"
	pal.browser.refresh()
	check(pal.browser.list.item_count >= 1, "search lists it (%d)" % pal.browser.list.item_count)
	check(pal.browser.choose_value(STREETLIGHT), "pick streetlight_rural_a")
	check(not map.tools.is_default() and map.tool.preset.get("asset") == STREETLIGHT, "tool active with that asset")
	var before := doc.entities.keys()
	click(W(2550, 3330))
	var added := new_ids(before)
	check(added.size() == 1 and doc.get_prop(added[0], "asset") == STREETLIGHT and doc.get_prop(added[0], "name") == "streetlight_rural_a_2",
		"placed streetlight_rural_a_2")
	# a chaos object is picked and placed directly (not another prop turned into one): whole, with the game's points
	pal.start("chaos_object")
	check(pal.browser.visible and map.tools.is_default() and pal.crumb.text == "Assets › Chaos object", "chaos object: its own list, no tool until one is picked (%s)" % pal.crumb.text)
	check(pal.browser.list.item_count == ModelCatalog.chaos_options().filter(func(o: Dictionary) -> bool: return o.has("model") and not o["value"] in ModelCatalog.BURIED).size() and pal.browser.list.item_count >= 15,
		"it lists every whole vanilla chaos object (%d)" % pal.browser.list.item_count)
	pal.browser.search.text = "sphere"
	pal.browser.refresh()
	check(pal.browser.list.item_count == 1 and pal.browser.list.get_item_text(0) == "Sphere tank", "search finds the sphere tank by its name")
	var sphere := (ModelCatalog.chaos_objects().filter(func(o: Dictionary) -> bool: return o["label"] == "Sphere tank")[0] as Dictionary)
	pal.browser._on_item(0)
	check(map.tool is PlaceTool and map.tool.kind == "prop" and pal._what() == "Sphere tank (Chaos object)" and map.tool.hint().begins_with("Placing Sphere tank:"),
		"picked: the place tool says so (%s | %s)" % [pal._what(), map.tool.hint()])
	before = doc.entities.keys()
	click(W(2560, 3340))
	added = new_ids(before)
	var ch: Dictionary = doc.get_prop(added[0], "chaos") if added.size() == 1 else {}
	check(added.size() == 1 and doc.get_entity(added[0]).kind == "prop" and doc.get_prop(added[0], "asset") == sphere["v"] and doc.get_prop(added[0], "name") == "sphere_tank",
		"one click places a prop named sphere_tank with the sphere tank's own model")
	check(ch.get("type") == "SPHERE_TANK" and int(ch.get("amount", 0)) == int(sphere["props"]["chaos"]["amount"]) and ch.get("required") == true and doc.get_prop(added[0], "with") == "prefab",
		"its type, points and required flag are set, and it comes whole: %s" % str(ch))
	check(ModelCatalog.chaos_objects().all(func(o: Dictionary) -> bool: return ModelCatalog.chaos_capable(o["v"]) == 1), "every one of them can be destroyed")
	doc.set_property(added[0], "yaw", 5)
	check(sphere["props"]["chaos"] == ModelCatalog.chaos_objects().filter(func(o: Dictionary) -> bool: return o["label"] == "Sphere tank")[0]["props"]["chaos"], "the list itself is not changed by what was placed")
	check(pal.matching_kinds("radar").any(func(r: Array) -> bool: return r[0] == "kind:chaos_object") and pal.matching_kinds("chaos").size() >= 1, "the search finds the entry by radar / chaos")
	pal.start("decal")
	check(not map.tools.is_default() and map.tool.kind == "decal" and map.tool.preset.has("texture"), "decal: tool at once with the default texture")
	pal.start("building")
	check(pal.browser.list.item_count == 5, "building browser: 5 selections")
	pal.browser.choose_value("ridge_house")
	before = doc.entities.keys()
	click(W(2470, 3350))
	added = new_ids(before)
	check(added.size() == 1 and doc.get_prop(added[0], "name") == "ridge_house" and missing_need(added[0]).is_empty(),
		"building ridge_house placed with source / boxes / match / src_axis / ground_y")
	pal.stop()
	check(map.tools.is_default() and pal._tool == null, "Stop ends the tool")
	pal.queue_free()


func test_save_roundtrip() -> void:
	print("E3: added entities save and load back")
	await fresh()
	tool_for("prop", {"asset": STREETLIGHT, "_n": 1, "_col": true})
	click(W(2550, 3330))
	map.set_tool(null)
	tool_for("road")
	click(W(2600, 3360))
	click(W(2700, 3260))
	click(W(2700, 3260), true)  # a double click = its first press (adds the point) + the double press (finishes)
	var n := doc.entities.size()
	var tmp := ProjectSettings.globalize_path("res://").path_join("../../build/e3_tmp/rt.jc3proj").simplify_path()
	check(loader.save_project(doc, tmp) == OK, "saved to " + tmp)
	var back := loader.load_project(tmp)
	check(back != null and back.entities.size() == n, "loads back with %d entities" % n)
	var last: Entity = back.entities.values().back()
	check(last.kind == "road" and last.props["points"].size() == 2 and last.props["closed"] == false, "the drawn road is last (file order)")


func test_main_shell() -> void:
	print("E3: the shell (main.tscn) has the palette under the tree, wired to its map")
	var main: Control = load("res://main.tscn").instantiate()
	root.add_child(main)
	await process_frame
	await process_frame
	var pal: AssetsPanel = main.get("palette")
	check(pal != null and pal.is_inside_tree() and pal.map == main.get("map"), "palette built and wired to the shell's map")
	check(pal != null and (main.get("shell") as Shell).tab_ids("mode")[0] == "add" and (main.get("shell") as Shell).tab_control("add") == pal, "UI-1a: the palette is the first tab of the mode slot (the Outliner moved right)")
	check(pal != null and pal.build_dir.ends_with("build/hm_island"), "build dir from project.json build.out: " + (pal.build_dir if pal else ""))
	if pal != null:
		pal.start("road")
		check((main.get("map") as MapView).tool != null, "Road button activates the map tool")
		pal.stop()
	main.queue_free()
	await process_frame


# --- scenario: everything once, for the build check -------------------------------------------

func run_scenario(path: String) -> void:
	print("E3 scenario: placing every kind into ", path)
	if path.simplify_path().replace("\\", "/").ends_with("projects/hm_island.jc3proj"):
		check(false, "refusing to edit the frozen island project")
		return
	await fresh(path)
	doc.set_property(layer, "terrain.audio", "auto", false)  # audio zones need it (T5)
	var spots := {
		"prop": [W(2540, 3300), {"asset": STREETLIGHT, "_n": 10, "_col": true}],
		"static": [W(2600, 3220), {"asset": ARCHWAY}],
		"building": [W(2470, 3350), ModelCatalog.preset_of("building", ModelCatalog.entries("building")[3])],
		"plant": [W(2520, 3290), {}], "light": [W(2545, 3305), {}], "decal": [W(2530, 3320), {}],
		"effect": [W(2550, 3325), {}], "speaker": [W(2560, 3290), {}], "ao_volume": [W(2570, 3300), {}],
		"occluder": [W(2470, 3350), {}], "restart_point": [W(2600, 3260), {}], "traffic_zone": [W(2650, 3250), {}],
		"road_obstacle": [W(2660, 3280), {}], "traffic_rule": [W(2660, 3260), {}], "group": [W(2680, 3270), {}],
		"water_box": [W(2880, 2920), {}], "water_area": [W(500, 2000), {}], "audio_zone": [W(2600, 3300), {}],
		"detail_zone": [W(2600, 3300), {}],
	}
	for kind: String in spots:
		var before := doc.entities.keys()
		tool_for(kind, spots[kind][1])
		click(spots[kind][0])
		check(new_ids(before).size() == 1, "added " + kind)
		map.set_tool(null)
	# a second prop without a vanilla template (generic template + its own collision)
	tool_for("prop", {"asset": ROCK, "_n": 0, "_col": true})
	click(W(2560, 3310))
	map.set_tool(null)
	# landmark of the new building
	var bld: String = doc.ids_of_kind("building").back()
	doc.bus.selection_changed.emit(bld)
	var pal := AssetsPanel.new()
	root.add_child(pal)
	pal.setup(doc, map, build_dir())
	pal.start("landmark")
	check(doc.ids_of_kind("landmark").size() == 5, "landmark of the new building")
	doc.bus.selection_changed.emit("")
	var curves := {
		"road": [W(2600, 3360), W(2700, 3260), W(2790, 3180)],
		"sea_lane": [W(300, 800), W(250, 1600), W(300, 2400), W(350, 3200)],
		"patrol_path": [W(2600, 3240), W(2620, 3270), W(2645, 3250)],
		"air_spline": [W(1000, 1000), W(2000, 800), W(3000, 1500), W(3500, 2500)],
		"river": [W(1600, 3100), W(1650, 3200), W(1700, 3300)],
	}
	var rail: Array = []
	for k in 8:
		var a := TAU * k / 8.0
		rail.append(W(2600 + 150 * cos(a), 800 + 150 * sin(a)))
	curves["rail"] = rail
	for kind: String in curves:
		var before := doc.entities.keys()
		tool_for(kind)
		for w: Vector2 in curves[kind]:
			click(w)
		key(KEY_ENTER)
		check(new_ids(before).size() == 1, "drew " + kind)
	check(loader.save_project(doc, path) == OK, "saved " + path)
	pal.queue_free()
