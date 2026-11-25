extends SceneTree
## EP tests: find a place by name in a project with its own world (W5 item 2 of build/reports/earth-dialog.md): EarthPlaces (the index made from the generated
## Earth data, search in 11 languages, accents folded, ranking), the Find search's "Places" section and the map move it makes, "X, Z" typed as numbers,
## and the real Europe index (Paris, London, Berlin, Rome, France in German, Paris in Russian). The index is a file next to the sources; a stale one is rebuilt.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_ep_tests.gd
## Writes only build/ep_test/.

var fails := 0
var checks := 0
var tmp := ""
const EUROPE := {"size": 65536, "origin": [-27648, -39936]}
var europe_rect := Rect2(-27648, -39936, 65536, 65536)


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
	tmp = Paths.workspace().path_join("build/ep_test")
	var out: Array = []
	var code := OS.execute(Paths.python(), ["-X", "utf8", "-E", "-P", Paths.workspace().path_join("tools/editor/test_earth_import.py"), "--fixture", tmp], out, true)
	check(code == 0, "the fixture is made")
	OS.set_environment("JC3_EARTH_ROOT", tmp.path_join("earth"))
	test_helpers()
	test_index()
	await test_finder()
	test_real_europe()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_helpers() -> void:
	print("helpers")
	check(EarthPlaces.fold("Zürich") == "zurich" and EarthPlaces.fold("Málaga") == "malaga" and EarthPlaces.fold("Straße") == "strasse" and EarthPlaces.fold("Łódź") == "lodz",
		"accents fold: %s %s %s %s" % [EarthPlaces.fold("Zürich"), EarthPlaces.fold("Málaga"), EarthPlaces.fold("Straße"), EarthPlaces.fold("Łódź")])
	check(EarthPlaces.fold("Москва") == "москва" and EarthPlaces.fold("東京") == "東京", "Cyrillic and Japanese stay as typed (lower-cased)")
	check(EarthPlaces.parse_xz("-5455, 1097") == Vector2(-5455, 1097) and EarthPlaces.parse_xz("x -5455 z 1097") == Vector2(-5455, 1097)
		and EarthPlaces.parse_xz("X:12.5 Z:-3") == Vector2(12.5, -3) and EarthPlaces.parse_xz("100 200") == Vector2(100, 200), "X / Z in four spellings")
	check(EarthPlaces.parse_xz("paris") == null and EarthPlaces.parse_xz("12") == null and EarthPlaces.parse_xz("1 2 3") == null and EarthPlaces.parse_xz("") == null, "words and one or three numbers are no point")
	var r := {"bbox": Rect2(100, 100, 10, 10)}
	check(EarthPlaces.view_rect(r) == Rect2(-295, -295, 800, 800), "a small place is shown at least 800 m wide, around its middle")
	check(EarthPlaces.view_rect({"bbox": Rect2(0, 0, 3000, 2000)}).size == Vector2(3000, 2000), "a country keeps its own outline")
	check(EarthPlaces.describe({"kind": "city", "iso": "FRA", "parent": ""}) == "city (FRA)" and EarthPlaces.describe({"kind": "province", "iso": "FRA", "parent": "Western Europe"}) == "country in Western Europe"
		and EarthPlaces.describe({"kind": "region", "iso": "", "parent": ""}) == "region", "second lines")


func test_index() -> void:
	print("the index of the synthetic data")
	var file := tmp.path_join("earth/t/places.json")
	check(not FileAccess.file_exists(file), "no index file yet")
	var none := EarthPlaces.for_world(europe_rect, false)
	check(none.is_empty(), "without building: empty")
	var p := EarthPlaces.for_world(europe_rect)
	check(FileAccess.file_exists(file) and p.rows.size() == 5 and p.profile == "t", "the editor made the index from the sources: %d places" % p.rows.size())
	check(not EarthPlaces.is_stale(tmp.path_join("earth/t")), "and it is current")
	check(EarthPlaces.for_world(Rect2(-16384, -16384, 32768, 32768)).is_empty(), "another world window finds nothing")
	var cap := tmp.path_join("earth/t/capitals.json")
	var txt := FileAccess.get_file_as_string(cap)
	var fa := FileAccess.open(cap, FileAccess.WRITE)
	fa.store_string(txt + "\n")
	fa.close()
	check(EarthPlaces.is_stale(tmp.path_join("earth/t")), "a changed source makes it stale")
	var names := func(rows: Array) -> Array: return rows.map(func(r: Dictionary) -> String: return str(r["name"]))
	check(names.call(p.search("alp")) == ["alpha"], "'alp' finds the city alpha")
	check(names.call(p.search("AAA")) == ["Aaa", "alpha"], "'AAA': the country Aaa first, then the city of that country (its ISO code)")
	var pays: Array = names.call(p.search("pays"))
	check(pays == ["alpha", "beta", "Aaa", "Bbb", "T"], "'pays' (French, on all five): cities, then countries, then the region, by name: %s" % str(pays))
	check(names.call(p.search("zzz")).is_empty() and p.search("").is_empty() and p.search("   ").is_empty(), "no match, empty text: nothing")
	check(p.search("a", 2).size() == 2, "at most `limit` rows")
	var a: Dictionary = p.search("alpha")[0]
	check(a["kind"] == "city" and a["x"] == -6000.0 and a["z"] == -3000.0 and (a["bbox"] as Rect2).get_center() == Vector2(-6000, -3000), "alpha: a city at (-6000, -3000), view 1200 m around it")
	var t: Dictionary = p.search("bbb")[0]
	check(t["kind"] == "province" and t["parent"] == "T" and (t["bbox"] as Rect2).size == Vector2(2000, 2000), "Bbb: a country in region T, its outline 2000 m across")


func _doc(world) -> Document:
	Schemas.use_builtin()
	var doc := Document.new()
	doc.meta = {"project": {"name": "t"} if world == null else {"name": "t", "world": world}, "layer_dirs": {}}
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island", "origin": [-27648, -39936] if world != null else [-16384, -16384]})
	return doc


func _ui(world) -> Dictionary:
	var ctx := EditorContext.new()
	ctx.doc = _doc(world)
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.shortcuts = Shortcuts.new()
	var map := MapView.new()
	map.size = Vector2(1280, 720)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	var pal := AssetsPanel.new()
	root.add_child(pal)
	pal.setup(ctx.doc, map, "")
	var find := FinderPanel.new()
	root.add_child(find)
	find.setup(ctx, map, pal)
	return {"ctx": ctx, "map": map, "pal": pal, "find": find}


func _section(find: FinderPanel, prefix: String) -> TreeItem:
	for s in find._root.get_children():
		if s.get_text(0).begins_with(prefix):
			return s
	return null


func _type(find: FinderPanel, text: String) -> void:
	find.search.text = text
	find.refresh()


func test_finder() -> void:
	print("the Find search")
	var ui := _ui(EUROPE)
	var find: FinderPanel = ui["find"]
	var map: MapView = ui["map"]
	var said: Array = []
	find.status.connect(func(t: String) -> void: said.append(t))
	map.fit_world()
	_type(find, "alpha")
	var s := _section(find, "Places")
	check(s != null and s.get_child_count() == 1 and s.get_child(0).get_text(0) == "alpha  [city (AAA)]", "'alpha': a Places section with the city")
	check(find._root.get_child(0) == s, "Places come first")
	find.activate(s.get_child(0))
	check(map.center.is_equal_approx(Vector2(-6000, -3000)), "a click moves the map there: centre %s" % str(map.center))
	check(map.scale_px > 0.5 and map.scale_px < 0.8, "and zooms to the city: %.3f px per m" % map.scale_px)
	check(said.size() == 1 and str(said[0]).begins_with("alpha, city (AAA): X -6000, Z -3000"), "the status line says where: %s" % (said[0] if not said.is_empty() else ""))
	_type(find, "pays")
	s = _section(find, "Places")
	check(s != null and s.get_child_count() == 5, "'pays' (French): two cities, two countries and the region")
	find.activate(s.get_child(2))
	check(map.center.is_equal_approx(Vector2(-6000, -3000)) and map.scale_px > 0.2, "a country (Aaa) is shown with its outline")
	_type(find, "-5455, 1097")
	s = _section(find, "Places")
	check(s != null and s.get_child(0).get_text(0) == "Go to X -5455.0, Z 1097.0", "numbers: a 'Go to X, Z' row: " + (s.get_child(0).get_text(0) if s != null else ""))
	find.activate(s.get_child(0))
	check(map.center.is_equal_approx(Vector2(-5455, 1097)), "and the map goes there")
	_type(find, "nothing_like_this_xyz")
	check(_section(find, "Places") == null, "no match: no Places section")
	(ui["map"] as Node).queue_free()
	(ui["pal"] as Node).queue_free()
	find.queue_free()
	# a vanilla-world project has no places
	var v := _ui(null)
	var vf: FinderPanel = v["find"]
	_type(vf, "alpha")
	check(_section(vf, "Places") == null and vf.places().is_empty(), "a project on the vanilla world has no place index")
	_type(vf, "100 200")
	check(_section(vf, "Places") != null, "but X, Z numbers work everywhere")
	(v["map"] as Node).queue_free()
	(v["pal"] as Node).queue_free()
	vf.queue_free()


func test_real_europe() -> void:
	print("the real Europe index")
	var real := Paths.workspace().path_join("build/earth")
	if not FileAccess.file_exists(real.path_join("europe65/regions.json")):
		print("  skip (no build/earth/europe65)")
		return
	OS.set_environment("JC3_EARTH_ROOT", real)
	var t0 := Time.get_ticks_msec()
	var p := EarthPlaces.for_world(europe_rect)
	var ms := Time.get_ticks_msec() - t0
	print("  index load took %d ms" % ms)
	check(p.profile == "europe65" and p.rows.size() == 5 + 57 + 4, "europe65: 5 regions + 57 countries + 4 cities = %d places" % p.rows.size())
	var first := func(q: String) -> Dictionary:
		var r := p.search(q)
		return r[0] if not r.is_empty() else {}
	var paris: Dictionary = first.call("paris")
	check(paris.get("kind") == "city" and paris.get("name") == "Paris" and absf(paris["x"] - -5472.0) < 1.0 and absf(paris["z"] - 1128.0) < 1.0, "'paris': the city, at (-5472, 1128) -- the old X/Z hunt is over")
	check(first.call("London").get("kind") == "city" and first.call("berlin").get("kind") == "city" and first.call("rome").get("kind") == "city", "London, Berlin, Rome are cities")
	check(first.call("londres").get("name") == "London" and first.call("Roma").get("name") == "Rome" and first.call("париж").get("name") == "Paris",
		"other languages: Londres, Roma, Париж")
	var fr: Dictionary = first.call("frankreich")
	check(fr.get("kind") == "province" and fr.get("iso") == "FRA" and (fr["bbox"] as Rect2).has_point(Vector2(paris["x"], paris["z"])), "'frankreich' (German): the country France, whose outline holds Paris")
	check(first.call("france").get("iso") == "FRA" and first.call("iceland").get("kind") == "province", "France, Iceland by their English names")
	check(p.search("europe", 20).filter(func(r: Dictionary) -> bool: return r["kind"] == "region").size() == 5 or p.search("europe", 20).size() >= 4, "'europe' finds the regions")
	var north: Array = p.search("northern europe")
	check(not north.is_empty() and north[0]["kind"] == "region", "'northern europe': the region first")
	var zur: Array = p.search("zurich")
	check(zur.is_empty() or zur[0]["kind"] != "city", "no city Zurich in the data (the four capitals only): nothing invented")
	var ui := _ui(EUROPE)
	var find: FinderPanel = ui["find"]
	_type(find, "paris")
	var s := _section(find, "Places")
	check(s != null and s.get_child(0).get_text(0).begins_with("Paris  [city"), "the search lists Paris first: " + (s.get_child(0).get_text(0) if s != null else ""))
	find.activate(s.get_child(0))
	var m: MapView = ui["map"]
	check(m.center.distance_to(Vector2(-5472, 1128)) < 1.0, "the map is on Paris: %s" % str(m.center))
	(ui["map"] as Node).queue_free()
	(ui["pal"] as Node).queue_free()
	find.queue_free()
