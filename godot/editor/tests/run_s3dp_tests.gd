extends SceneTree
## S3D-P tests: GamePlace (core/game_place.gd), the editor side of the in-game click-to-place, without a game: its `send` is replaced by a list.
## Checks: the catalogue page for a query (search words, category, recents, an exact key) in the format place_tool_math.h ParseEntry reads, the
## thumbnail mosaic, `add` events = ONE undo step with unique names, the ground rule (ground vs world height), yaw / tilt / roll, a refused add.
## Run (from workspace/godot/editor):  ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_s3dp_tests.gd

const MODEL := "models/jc_environments/structures/military/sandbags/sandbags_sandbag01.lod"
const MODEL2 := "models/jc_environments/structures/military/walkways/walkways_railing_cover_01_cover_2m.lod"

var fails := 0
var checks := 0


class TestPlace:
	extends GamePlace
	var sent: Array = []

	func _send(line: String) -> void:
		sent.append(line)

	func connected() -> bool:
		return true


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
	test_catalogue()
	test_prefabs()
	test_add()
	test_roads()
	test_road_on_rock()
	EditorTeardown.run()
	print("%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)


func make() -> TestPlace:
	var ctx := EditorContext.new()
	var d := Document.new()
	d.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [1000.0, 2000.0], "terrain": {"cells": [2, 2]}})
	d.dirty = false
	ctx.doc = d
	ctx.selection = Selection.new()
	var p := TestPlace.new()
	p.ctx = ctx
	p.ground_y = func(_w: Vector2) -> float: return 50.0
	return p


func fields(tok: String) -> PackedStringArray:
	return tok.split("|")


func test_catalogue() -> void:
	print("catalogue pages")
	if not ModelCatalog.available():
		print("  (no build/cache/model_catalog.json here: catalogue checks skipped)")
		return
	var p := make()
	var cats := p.matches("", "", false, "")
	check(cats.size() > 50 and cats.all(func(e: Dictionary) -> bool: return e.get("kind") == "cat"), "the default view is categories first (%d rows)" % cats.size())
	check(cats[0]["v"] == "cat:roads", "roads before the model categories")
	cats = cats.slice(1)
	if not GamePlace.chaos_entries().is_empty():
		check(cats[0]["v"] == "cat:chaos", "then the chaos objects")
		cats = cats.slice(1)
	check(int(cats[0]["uses"]) >= int(cats[1]["uses"]) and str(cats[0]["v"]).begins_with("cat:"), "most used category first: %s" % str(cats[0]["label"]))
	var first_cat := str(cats[0]["v"]).trim_prefix("cat:")
	var in_cat := p.matches("", first_cat, false, "")
	check(in_cat.size() > 20 and in_cat.all(func(e: Dictionary) -> bool: return GamePlace.cat3(e) == first_cat), "a category lists its models (%d)" % in_cat.size())
	var popular := true
	for i in range(1, in_cat.size()):
		popular = popular and int(in_cat[i - 1].get("n", 0)) >= int(in_cat[i].get("n", 0))
	check(popular, "popular first within a category")
	check(in_cat.filter(func(e: Dictionary) -> bool: return ModelCatalog.is_piece(e)).is_empty(), "no destruction pieces in the list")
	var tk := p.token(cats[0])
	check(tk.split("|").size() == 8 and tk.split("|")[7] == "cat" and tk.split("|")[0].uri_decode().begins_with("cat:"), "a category row is a token of kind cat: %s" % tk.left(80))
	var rank_hits := p.matches("sandbag 01", "", false, "")
	check(not rank_hits.is_empty() and ModelCatalog.pretty_name(str(rank_hits[0]["label"])).to_lower().contains("sandbag 01"), "search ranking: the closest name first (%s)" % str(rank_hits[0]["label"]))
	check(GamePlace.pretty_cat("jc_environments/structures/military") == "Military (structures)" and GamePlace.strip_cat("jc_environment/structures/eden") == "structures/eden", "category names are readable")
	var sand := p.matches("sandbag", "", false, "")
	check(not sand.is_empty() and sand.all(func(e: Dictionary) -> bool: return str(e["v"]).to_lower().contains("sandbag")), "search: every hit names a sandbag (%d)" % sand.size())
	var exact := p.matches("", "", false, MODEL)
	check(exact.size() == 1 and str(exact[0]["v"]) == MODEL, "an exact key finds that model")
	check(p.matches("", "", false, "models/none.lod").is_empty(), "an unknown key finds nothing")
	var cat := GamePlace.cat3(sand[0])
	check(p.matches("sandbag", cat, false, "").all(func(e: Dictionary) -> bool: return GamePlace.cat3(e) == cat), "category filter")
	p.note_pick(MODEL)
	p.note_pick(MODEL2)
	p.note_pick(MODEL)
	check(p.recent == [MODEL, MODEL2], "recent picks: newest first, no doubles")
	var rec := p.matches("", "", true, "")
	check(rec.size() == 2 and str(rec[0]["v"]) == MODEL, "the recent tab lists them in that order")
	check(p.matches("railing", "", true, "").size() == 1, "search inside the recent tab")
	# the query -> `place list`
	p.sent.clear()
	p.query({"seq": 7, "q": "sandbag", "cat": "", "recent": 0, "off": 0, "lim": 5, "key": ""})
	var lines: Array = p.sent
	check(lines.size() >= 2 and str(lines[0]).begins_with("place cats "), "the first query also sends the categories")
	var lst := ""
	for l: String in lines:
		if l.begins_with("place list "):
			lst = l
	var w := lst.split(" ")
	check(w.size() == 5 + 5 and w[2] == "7" and int(w[3]) == sand.size() and w[4] == "0", "place list SEQ TOTAL OFFSET + 5 tokens: %s" % " ".join(w.slice(0, 5)))
	var f := fields(w[5])
	check(f.size() == 8 and f[0].uri_decode().ends_with(".lod") and int(f[3]) >= 0 and f[7] == "prop", "a token has 8 fields (key, name, category, uses, box, mosaic, png, kind): %s" % str(f.slice(0, 4)))
	check(f[6] == "-" or f[6].uri_decode().ends_with(".png"), "field 7 is the preview PNG path or '-'")
	check(not lst.contains("  ") and not w[5].contains(" "), "no blank inside a token")
	p.sent.clear()
	p.query({"seq": 8, "q": "sandbag", "cat": "", "recent": 0, "off": 5, "lim": 5, "key": ""})
	check(not p.sent.any(func(l: String) -> bool: return l.begins_with("place cats")), "the categories are sent once")
	check(p.sent.any(func(l: String) -> bool: return l.begins_with("place list 8 %d 5 " % sand.size())), "page 2 starts at offset 5")
	p._on_link_state(GameLink.CONNECTED)
	p.sent.clear()
	p.query({"seq": 9, "q": "", "cat": "", "recent": 0, "off": 0, "lim": 3, "key": MODEL})
	check(p.sent.any(func(l: String) -> bool: return l.begins_with("place cats")), "a new game process gets the categories again")
	# thumbnail mosaic
	var png := ModelCatalog.preview_file(MODEL, ".png")
	if FileAccess.file_exists(png):
		var m := GamePlace.mosaic(MODEL)
		check(m.begins_with("8x8:") and m.length() == 4 + 8 * 8 * 8, "thumbnail mosaic 8x8 RGBA hex (%d chars)" % m.length())
	else:
		check(GamePlace.mosaic("models/none.lod") == "-", "no thumbnail: '-'")
	check(GamePlace.enc("a b|c%") == "a%20b%7Cc%25", "text is percent-encoded: %s" % GamePlace.enc("a b|c%"))
	p.release()


## A click of the game's placer while a road is drawn, as its `place` event brings it.
func click(p: TestPlace, x: float, y: float, z: float, preset := "Asphalt 2 Lanes") -> void:
	p._on_event({"ev": "place", "act": "add", "kind": "road", "key": "road:" + preset, "items": [{"pos": [x, y, z], "yaw": 0.0, "hit": [x, y, z], "kind": "terrain"}]})


func make_roads() -> TestPlace:
	var p := make()
	p.setup(p.ctx, null)
	p._on_event({"ev": "place", "act": "pick", "key": "road:Asphalt 2 Lanes"})
	p._on_event({"ev": "place", "act": "state", "on": 1})
	return p


func last_line(p: TestPlace) -> String:
	var l: Array = p.sent.filter(func(s: String) -> bool: return s.begins_with("place line"))
	return l[l.size() - 1] if not l.is_empty() else ""


func test_roads() -> void:
	print("drawing a road in the game: every click a point, every point an undo step")
	var p := make_roads()
	var d := p.ctx.doc
	if ModelCatalog.available():
		check(p.matches("", "", false, "").any(func(e: Dictionary) -> bool: return e["label"] == "Roads"), "Roads is a category of the selector")
		check(p.matches("", "roads", false, "").size() == GamePlace.road_entries().size(), "its page lists every road type")
	if not GamePlace.chaos_entries().is_empty():  # the whole vanilla chaos objects: a category of their own, found by name, placed with type and points
		check(p.matches("", "", false, "").any(func(e: Dictionary) -> bool: return e["label"] == "Chaos objects"), "Chaos objects is a category of the selector")
		check(p.matches("", "chaos", false, "").size() == GamePlace.chaos_entries().size(), "its page lists every whole chaos object")
		var st: Dictionary = p.matches("", "", false, "chaos:SPHERE_TANK")[0]
		check(p.matches("sphere tank", "", false, "")[0]["v"] == "chaos:SPHERE_TANK" and GamePlace.thumb_key_of(st) == "chaos:SPHERE_TANK" and p.token(st).ends_with("|chaos"),
			"the sphere tank comes first in its search, with the picture of the whole object")
		var pre := GamePlace.preset_for(str(st["v"]), st)
		check(str(pre["asset"]).ends_with("spheretank_spheretank.lod") and pre["chaos"]["type"] == "SPHERE_TANK" and not GamePlace.preset_for("models/x.lod", {}).has("chaos"), "a click gives the model, type and points")
		check(p.matches("highway", "", false, "").any(func(e: Dictionary) -> bool: return e.get("kind") == "road"), "a search finds a road type too")
	check(GamePlace.road_entries().size() >= 10 and p.token(GamePlace.road_entries()[0]).split("|")[7] == "road", "a token of kind road")
	check(not p.entry_of("road:Asphalt 2 Lanes").is_empty(), "a road type is an entry of its own (recent picks)")
	click(p, 1100, 1060, 2100)
	check(d.ids_of_kind("road").is_empty() and last_line(p) == "place line 1100.00 1060.00 2100.00", "the first click is no road yet, the game shows the point")
	click(p, 1200, 1061, 2100)
	var id: String = d.ids_of_kind("road")[0] if d.ids_of_kind("road").size() == 1 else ""
	check(id != "", "the second click makes the road")
	if id == "":
		return
	var pr: Dictionary = d.get_entity(id).props
	check(pr["preset"] == "Asphalt 2 Lanes" and pr["terrain"] == "follow" and pr["closed"] == false, "the picked type, following the ground, open")
	check(p.ctx.selection.primary == id, "the new road is selected (its handles show in the game)")
	check(last_line(p) == "place line 1100.00 1060.00 2100.00 1200.00 1061.00 2100.00", "the line has both points: %s" % last_line(p))
	check(not pr.has("pins"), "no 3D sculpt: no pins")
	for x in [1500, 1800, 2100]:
		click(p, x, 1062, 2100)
	check((d.get_entity(id).props["points"] as Array).size() == 5 and int(d.get_entity(id).props["segments"]) == 4, "three more points, the segments grow with the length (%s)" % str(d.get_entity(id).props["segments"]))
	var sc := d.scope_of(id)
	d.undo(sc)
	check((d.get_entity(id).props["points"] as Array).size() == 4 and int(d.get_entity(id).props["segments"]) == 3, "one undo = one click")
	check(last_line(p).split(" ").size() == 2 + 3 * 4, "the game's line follows the undo")
	d.redo(sc)
	p._on_event({"ev": "place", "act": "back"})
	check((d.get_entity(id).props["points"] as Array).size() == 4, "Backspace takes the last point away")
	for i in 3:
		d.undo(sc)
	d.undo(sc)
	d.undo(sc)
	check(not d.has_entity(id) and last_line(p) == "place line 1100.00 1060.00 2100.00", "undone to before the second click: the first point is still there (%s)" % last_line(p))
	click(p, 1150, 1060, 2200)
	check(d.ids_of_kind("road").size() == 1, "and the next click makes a road again")
	id = d.ids_of_kind("road")[0]
	p.sent.clear()
	click(p, 1150.3, 1060, 2200)
	check(p.sent == ["place end"], "a double click ends the line: %s" % str(p.sent))
	p._on_event({"ev": "place", "act": "state", "on": 0})
	check(not p.draw.active() and "place line" in p.sent and p.sent.any(func(s: String) -> bool: return s.begins_with("place notice Road drawn")), "the line goes, the game says when the surface comes")
	check((d.get_entity(id).props["points"] as Array).size() == 2, "no point from the double click")
	# joins and a loop
	p._on_event({"ev": "place", "act": "pick", "key": "road:Highway 4 Lanes"})
	click(p, 1152, 1060, 2202, "Highway 4 Lanes")
	click(p, 1300, 1060, 2300, "Highway 4 Lanes")
	var two: String = d.ids_of_kind("road").filter(func(i: String) -> bool: return i != id)[0]
	var js := Junctions.entries(d, two)
	check(js.size() == 1 and js[0]["at"] == "start" and js[0]["to"]["road"] == d.get_entity(id).props["name"], "a first click on another road's end joins it: %s" % str(js))
	check(Curves.world_points(d, two)[0].distance_to(Vector2(1150, 2200)) < 0.01, "and lies on it")
	click(p, 1400, 1060, 2100, "Highway 4 Lanes")
	p.sent.clear()
	click(p, 1151, 1060, 2201, "Highway 4 Lanes")
	check(Curves.is_closed(d, two) and (d.get_entity(two).props["points"] as Array).size() == 3 and "place end" in p.sent and Junctions.entries(d, two).is_empty(),
		"a click on its own first point closes the loop (no ends, no joins)")
	# refusals
	var p2 := make_roads()
	click(p2, 1100, 1060, 2100)
	p2.sent.clear()
	p2._on_event({"ev": "place", "act": "state", "on": 0})
	check(p2.ctx.doc.ids_of_kind("road").is_empty() and p2.sent.any(func(s: String) -> bool: return s.contains("at least 2 points")), "one point only: said, nothing made")
	var p3 := make_roads()
	p3.ctx.doc.frozen = true
	p3.sent.clear()
	click(p3, 1100, 1060, 2100)
	check(p3.draw.line().is_empty() and p3.sent.any(func(s: String) -> bool: return s.begins_with("place notice Busy")), "a frozen document refuses and says so")
	for q: TestPlace in [p, p2, p3]:
		q.release()


func test_road_on_rock() -> void:
	print("a road drawn on sculpted rock keeps the level that was clicked")
	var p := make_roads()
	var d := p.ctx.doc
	var st := Sculpt3dStore.of(d, "L", "")
	st.append({"n": 1, "v": 1, "vs": 0.5, "tool": "extrude", "shape": "capsule", "falloff": "smooth", "r": 14.0, "s": 1.0, "hard": 0.8, "param": 0.0,
		"bbox": [1086.0, 2086.0, 1314.0, 2114.0], "dabs": [[1100.0, 1080.0, 2100.0, 0.0, 1.0, 0.0], [1300.0, 1080.0, 2100.0, 0.0, 1.0, 0.0]]}, true)
	click(p, 1110, 1094, 2100)
	click(p, 1200, 1093, 2100)
	click(p, 1280, 1092, 2100)
	click(p, 1700, 1050, 2100)
	var id: String = d.ids_of_kind("road")[0]
	var at := func(i: int) -> Array: return (d.get_entity(id).props["pins"][i] as Array) if d.get_entity(id).props["pins"][i] is Array else [d.get_entity(id).props["pins"][i].x, d.get_entity(id).props["pins"][i].y, d.get_entity(id).props["pins"][i].z]
	check((d.get_entity(id).props.get("pins", []) as Array).size() == 3, "the three points on the rock are pinned, the one on the land is not: %s" % str(d.get_entity(id).props.get("pins")))
	check(absf(float(at.call(1)[1]) - 1093.0) < 0.01 and absf(float(at.call(1)[0]) - 200.0) < 0.01, "in the road's own frame: %s" % str(at.call(1)))
	d.undo(d.scope_of(id))
	d.undo(d.scope_of(id))
	check((d.get_entity(id).props["pins"] as Array).size() == 2, "an undo takes the pin with its point")
	# a drag of the point in the game: the new level; a move on the map: no level any more
	var lr := LiveRoads.new()
	lr.ctx = p.ctx
	lr.game_edit({"ev": "rl_edit", "phase": "end", "op": "move", "road": id, "index": 1, "pos": [1210.0, 1093.0, 2105.0], "ground": 1066.0, "vertical": false, "drag": 1})
	check((d.get_entity(id).props["pins"] as Array).size() == 2 and absf(float(at.call(1)[1]) - 1066.0) < 0.01, "a point dragged in the game is pinned where the cursor met the ground: %s" % str(d.get_entity(id).props["pins"]))
	PointEdits.move(d, id, 1, Vector2(1230, 2100))
	check((d.get_entity(id).props["pins"] as Array).size() == 1, "moved on the map: its pin goes, the other stays")
	PointEdits.move(d, id, 0, Vector2(1120, 2100))
	check(not d.get_entity(id).props.has("pins"), "the last one goes with the key")
	d.set_property(id, "terrain", "graded")
	PointEdits.pin(d, id, 0, 1094.0)
	check(not d.get_entity(id).props.has("pins"), "a graded road has its own heights: no pin")
	# a stroke near a road sends it again
	lr.enabled = true
	lr._scan()
	lr.dirty.clear()
	st.append({"n": 2, "v": 1, "vs": 0.5, "tool": "dig", "shape": "capsule", "falloff": "smooth", "r": 5.0, "s": 1.0, "hard": 0.0, "param": 0.0,
		"bbox": [1150.0, 2080.0, 1160.0, 2090.0], "dabs": [[1155.0, 1080.0, 2085.0, 0.0, 1.0, 0.0]]}, true)
	check(lr.dirty.get("L", {}).has(id), "a 3D stroke beside the road: the road goes out again")
	lr.dirty.clear()
	st.append({"n": 3, "v": 1, "vs": 0.5, "tool": "dig", "shape": "capsule", "falloff": "smooth", "r": 5.0, "s": 1.0, "hard": 0.0, "param": 0.0,
		"bbox": [1150.0, 2580.0, 1160.0, 2590.0], "dabs": [[1155.0, 1080.0, 2585.0, 0.0, 1.0, 0.0]]}, true)
	check(lr.dirty.is_empty(), "one 480 m away does not")
	lr.free()
	p.release()


func test_prefabs() -> void:
	print("user prefabs behind the generic kind + id")
	var p := make()
	var dir := ProjectSettings.globalize_path("user://").path_join("s3dp_prefab_test")
	DirAccess.make_dir_recursive_absolute(dir.path_join("prefabs"))
	var f := FileAccess.open(dir.path_join("prefabs/index.json"), FileAccess.WRITE)
	f.store_string(JSON.stringify([{"id": "rural_house_with_dish", "name": "Rural house with dish", "category": "houses", "size_m": [8, 5, 6]}]))
	f.close()
	p.ctx.project = {"dir": dir}
	var pf := p.prefab_entries()
	check(pf.size() == 1 and str(pf[0]["v"]) == "prefab:rural_house_with_dish" and pf[0]["kind"] == "prefab", "the prefab index is read")
	if ModelCatalog.available():
		var cats := p.matches("", "", false, "")
		check(str(cats[0]["label"]) == "Prefabs", "prefabs come first in the category view")
		check(p.matches("", "prefabs", false, "").size() == 1 and p.matches("dish", "", false, "").size() >= 1, "listed in their category and found by search")
	var tk := p.token(pf[0])
	var fields := tk.split("|")
	check(fields[7] == "prefab" and fields[4] == "-4.000,0.000,-3.000,4.000,5.000,3.000", "token: kind prefab, box from size_m: %s" % tk.left(90))
	var calls: Array = []
	p.prefab_place = func(id: String, pos: Vector3, yaw: float) -> String:
		calls.append([id, pos, yaw])
		return "ent_%d" % calls.size()
	var ids := p.add_items("prefab:rural_house_with_dish", [{"pos": [1100.0, 50.0, 2100.0], "yaw": 90.0}, {"pos": [1110.0, 50.0, 2100.0], "yaw": 0.0}], "prefab")
	check(ids.size() == 2 and calls.size() == 2 and calls[0][0] == "rural_house_with_dish" and calls[0][1] == Vector3(1100, 50, 2100) and calls[0][2] == 90.0, "a prefab add calls PrefabOps.place(id, pos, yaw) per item")
	var p2 := make()
	p2.sent.clear()
	check(p2.add_items("prefab:x", [{"pos": [1, 2, 3], "yaw": 0.0}], "prefab").is_empty() and p2.sent.any(func(l: String) -> bool: return l.begins_with("place notice ")), "without PrefabOps: refused with a message to the game")
	DirAccess.remove_absolute(dir.path_join("prefabs/index.json"))


func test_add() -> void:
	print("add: one click = one undo step")
	var p := make()
	var d := p.ctx.doc
	var n0 := d.entities.size()
	var ids := p.add_items(MODEL, [{"pos": [1100.0, 50.5, 2100.0], "yaw": 90.0, "tilt": 0.0, "roll": 0.0, "hit": [1100.0, 50.0, 2100.0], "kind": "terrain"}])
	check(ids.size() == 1 and d.entities.size() == n0 + 1, "one prop entity added")
	var e: Entity = d.get_entity(ids[0])
	check(e.kind == "prop" and str(e.props["asset"]) == MODEL and e.parent == "L", "a prop of the model under the island layer")
	check(not e.props.has("ground") or e.props["ground"] != false, "on the ground: ground stays on")
	var pos: Array = e.props["pos"]
	check(absf(float(pos[0]) - 100.0) < 0.01 and absf(float(pos[1]) - 0.5) < 0.01 and absf(float(pos[2]) - 100.0) < 0.01, "layer-local pos, y = height above the ground: %s" % str(pos))
	check(absf(float(e.props["yaw"]) - 90.0) < 0.01 and not e.props.has("tilt"), "yaw 90, no tilt / roll when flat")
	check(d.can_undo(d.scope_of(ids[0])), "undoable")
	d.undo(d.scope_of(ids[0]))
	check(d.entities.size() == n0, "Ctrl+Z removes it")
	# a scatter: 4 at once, unique names, one step
	var items: Array = []
	for i in 4:
		items.append({"pos": [1100.0 + i, 50.0, 2100.0], "yaw": 10.0 * i, "tilt": 0.0, "roll": 0.0, "hit": [1100.0 + i, 50.0, 2100.0], "kind": "terrain"})
	ids = p.add_items(MODEL, items)
	check(ids.size() == 4 and d.entities.size() == n0 + 4, "four entities from one add event")
	var names := {}
	for id: String in ids:
		names[str(d.get_entity(id).props["name"])] = true
	check(names.size() == 4, "four distinct names: %s" % str(names.keys()))
	var sc := d.scope_of(ids[0])
	d.undo(sc)
	check(d.entities.size() == n0, "ONE undo removes all four")
	d.redo(sc)
	check(d.entities.size() == n0 + 4, "redo brings them back")
	d.undo(sc)
	# on a roof: the world height, ground off; tilt and roll kept
	ids = p.add_items(MODEL, [{"pos": [1200.0, 58.0, 2200.0], "yaw": 200.0, "tilt": 12.3, "roll": -4.0, "hit": [1200.0, 57.5, 2200.0], "kind": "static"}])
	e = d.get_entity(ids[0])
	check(e.props.get("ground", true) == false and absf(float(e.props["pos"][1]) - 58.0) < 0.01, "5 m above the ground: ground false, y = world height (%s)" % str(e.props["pos"]))
	check(absf(float(e.props["tilt"]) - 12.3) < 0.01 and absf(float(e.props["roll"]) + 4.0) < 0.01 and absf(float(e.props["yaw"]) - 200.0) < 0.01, "tilt / roll / yaw as sent")
	var xf: Array = d.world_xf3(ids[0])
	check(absf((xf[0] as Vector3).y - 58.0) < 0.01 and absf((xf[0] as Vector3).x - 1200.0) < 0.01, "the entity's world position is where the game put it")
	# the placed pose matches the game's rows (place_tool_math.h Rot3Rows): the model's up axis after tilt 12.3 / roll -4 at yaw 200
	var rows: Array = xf[1]
	var y := deg_to_rad(200.0)
	var t := deg_to_rad(12.3)
	var r := deg_to_rad(-4.0)
	var up := Vector3(-cos(r) * sin(t) * cos(y) + sin(r) * sin(y), cos(r) * cos(t), cos(r) * sin(t) * sin(y) + sin(r) * cos(y))
	check((rows[1] as Vector3).distance_to(up) < 1e-4, "the editor's up axis equals the closed form the game's align-to-normal inverts")
	# refused
	var p2 := make()
	p2.ctx.doc.frozen = true
	p2.sent.clear()
	check(p2.add_items(MODEL, items).is_empty() and p2.sent.any(func(l: String) -> bool: return l.begins_with("place notice ")), "a frozen document refuses and tells the game")
	var p3 := make()
	for id: String in p3.ctx.doc.ids_of_kind("layer"):
		p3.ctx.doc.entities.erase(id)
	check(p3.add_items(MODEL, items).is_empty(), "no island layer: nothing placed")
	check(p3.add_items("", items).is_empty() and p3.add_items(MODEL, []).is_empty(), "no key / no items: nothing")
	p.release()
	p2.release()
	p3.release()
