extends SceneTree
## W65 tests: the 32 km assumptions of the editor that a 65 km Earth project does not meet (docs/work-plans/europe-next.md, build/reports/editor-65km.md section 7,
## build/reports/earth-dialog.md item 3), each fixed one with its default unchanged for the vanilla world: DetailMap's origin, LiveTerrain.patch_of's grid,
## Bridges.inside_world's world, Play's view-centre and offline ground, ProjectMenu.cells_of (the builder's cell names), the Find search's vanilla objects.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_w65_tests.gd
## Writes nothing.

var fails := 0
var checks := 0
var europe := Rect2(-27648, -39936, 65536, 65536)
var vanilla := Rect2(-16384, -16384, 32768, 32768)


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _initialize() -> void:
	Schemas.use_builtin()
	test_detail_map()
	test_patch_of()
	test_bridges()
	test_play()
	test_cells()
	test_finder()
	test_self_cross()
	test_bulk()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _doc(world_spec, origin: Array, cells := [1, 1]) -> Document:
	var doc := Document.new()
	doc.meta = {"project": {"name": "t"} if world_spec == null else {"name": "t", "world": world_spec}, "layer_dirs": {}}
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island", "origin": origin, "terrain": {"cells": cells}})
	return doc


func _europe() -> Document:
	return _doc({"size": 65536, "origin": [-27648, -39936]}, [-7168, 1024], [2, 1])


func test_detail_map() -> void:
	print("DetailMap: unit keys count from the world's corner")
	var d := DetailMap.new()
	d.use({"units": {"terrain.grid_lod9": {"00_00": 1, "127_127": 2}}, "sizes": {"terrain.grid_lod9": 512}})
	var v := d.cells("terrain.grid_lod9")
	var by := {}
	for c: Dictionary in v:
		by[c["key"]] = c["rect"]
	check(by["00_00"] == Rect2(-16384, -16384, 512, 512), "the default is the vanilla corner (as before)")
	d.origin = europe.position
	by.clear()
	for c: Dictionary in d.cells("terrain.grid_lod9"):
		by[c["key"]] = c["rect"]
	check(by["00_00"] == Rect2(-27648, -39936, 512, 512), "Europe: unit 00_00 is its north-west corner, not (-16384, -16384)")
	check((by["127_127"] as Rect2).end == europe.end, "unit 127_127 ends at its south-east corner (37888, 25600)")


func test_patch_of() -> void:
	print("LiveTerrain.patch_of: patches count from the world's corner")
	check(LiveTerrain.patch_of(Vector2(-16384, -16384), Vector2i(0, 0)) == Vector2i(0, 0) and LiveTerrain.patch_of(Vector2(-12288, 4096), Vector2i(3, 5)) == Vector2i(11, 45), "vanilla: unchanged")
	check(LiveTerrain.patch_of(Vector2(-27648, -39936), Vector2i(0, 0), europe) == Vector2i(0, 0), "Europe: its corner is patch (0, 0)")
	var cell_x5z10 := Vector2(-27648 + 5 * 4096, -39936 + 10 * 4096)
	check(LiveTerrain.patch_of(cell_x5z10, Vector2i(3, 5), europe) == Vector2i(43, 85), "cell x5 z10 (Paris), tile (3, 5) = patch (43, 85)")
	check(LiveTerrain.patch_of(Vector2(37888 - 512, 25600 - 512), Vector2i(0, 0), europe) == Vector2i(127, 127), "the last patch is (127, 127), not (63, 63)")
	check(LiveTerrain.patch_of(Vector2(37888 - 512, 0), Vector2i(1, 0), europe) == Vector2i(-1, -1), "off the grid: none")
	check(LiveTerrain.patch_of(Vector2(-27648 + 100, -39936), Vector2i(0, 0), europe) == Vector2i(-1, -1), "an origin off the 512 m grid: none")
	check(LiveTerrain.patch_of(Vector2(-27648, -39936), Vector2i(0, 0)) == Vector2i(-1, -1), "Europe's corner is off the vanilla grid (the old answer for a Europe project)")


func test_bridges() -> void:
	print("Bridges.inside_world: the project's world")
	var s := {"span": 100.0, "deck_width": 12.0, "end_len": 6.0, "pillars": []}
	var c := Vector2(-20000, -30000)
	check(not Bridges.inside_world(s, c, 0.0), "(-20000, -30000) is outside the vanilla square")
	check(Bridges.inside_world(s, c, 0.0, europe), "but inside Europe")
	check(not Bridges.inside_world(s, Vector2(40000, 0), 0.0, europe), "(40000, 0) is outside Europe")
	check(Bridges.inside_world(s, Vector2.ZERO, 0.0) and not Bridges.inside_world(s, Vector2(16380, 0), 0.0), "the vanilla default is as before")


func test_play() -> void:
	print("Play: the view centre and the offline ground")
	var e := _europe()
	var v := _doc(null, [-16384, -16384])
	check(PlayController.view_centre_in_world(e, Vector2(-20000, -30000)) and not PlayController.view_centre_in_world(e, Vector2(40000, 0)), "Europe: inside its 65 km window")
	check(PlayController.view_centre_in_world(v, Vector2(100, 100)) and not PlayController.view_centre_in_world(v, Vector2(-20000, -30000)), "vanilla: inside the old square only")
	check(is_nan(PlayController.offline_ground(e, Vector2(-5472, 1128))), "Europe: no ground from the vanilla heightfield (it would answer for the wrong place)")
	var g := PlayController.offline_ground(v, Vector2(0, 0))
	var vh := VanillaLand.height(Vector2(0, 0))
	check((is_nan(g) and is_nan(vh)) or is_equal_approx(g, vh), "vanilla: the vanilla heightfield, as before")


func test_cells() -> void:
	print("ProjectMenu.cells_of: the builder's cell names")
	var e := _europe()
	check(ProjectMenu.cells_of(e) == ["12_05_10", "12_06_10"], "Europe, layer at (-7168, 1024), 2 x 1 cells: %s" % str(ProjectMenu.cells_of(e)))
	check(ProjectMenu.cells_of(_doc(null, [-12288, 4096])) == ["12_01_05"], "vanilla: 12_01_05 as before")
	check(ProjectMenu.cells_of(_doc({"size": 65536, "origin": [-27648, -39936]}, [-27648, -39936], [16, 16])).size() == 256, "the whole of Europe is 256 cells")
	var out: Array = []
	var code := OS.execute(Paths.python(), ["-X", "utf8", "-E", "-P", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import build; print(build.layer_cells({'origin': [-7168, 1024], 'terrain': {'cells': [2, 1]}}, (-27648, -39936)))",
		Paths.workspace().path_join("tools/editor")], out, true)
	var text := "".join(PackedStringArray(out.map(func(x) -> String: return str(x)))).strip_edges()
	check(code != 0 or text == "['12_05_10', '12_06_10']", "the builder (build.py layer_cells) names the same cells: " + text.right(60))


func test_finder() -> void:
	print("Find: vanilla objects")
	check(FinderPanel.shows_vanilla(_doc(null, [-16384, -16384])) and not FinderPanel.shows_vanilla(_europe()), "listed for the vanilla world only")


func test_self_cross() -> void:
	print("the border self-crossing rule is not quadratic")
	var rng := RandomNumberGenerator.new()
	rng.seed = 7
	var same := 0
	var crossing := 0
	for t in 300:
		var n := rng.randi_range(70, 160)
		var pts: Array = []
		for i in n:
			var a := TAU * float(i) / n
			var r := 1000.0 + (rng.randf_range(-40.0, 40.0) if t % 3 != 0 else rng.randf_range(-900.0, 900.0))
			pts.append(Vector2(cos(a) * r, sin(a) * r))
		if t % 2 == 1:  # two corners swapped: the outline crosses itself
			var i := rng.randi_range(0, n / 2 - 1)
			var j := rng.randi_range(n / 2, n - 1)
			var tmp: Vector2 = pts[i]
			pts[i] = pts[j]
			pts[j] = tmp
		var brute := SchemaRules._edges_cross_brute(pts)
		if brute == SchemaRules._edges_cross_grid(pts):
			same += 1
		if brute:
			crossing += 1
	check(same == 300 and crossing > 50 and crossing < 250, "300 random outlines: the grid answers as the pair-by-pair test (%d of them cross)" % crossing)
	var square: Array = [[0, 0, 0], [100, 0, 0], [100, 0, 100], [0, 0, 100]]
	check(not SchemaRules.crosses_itself(square) and SchemaRules.crosses_itself([[0, 0, 0], [100, 0, 100], [100, 0, 0], [0, 0, 100]]), "a square is fine, a bow-tie crosses (short outlines: the old test)")
	var f := Paths.workspace().path_join("build/earth/europe65/regions.json")
	if not FileAccess.file_exists(f):
		print("  skip (no build/earth/europe65/regions.json)")
		return
	var doc = JSON.parse_string(FileAccess.get_file_as_string(f))
	var biggest: Array = []
	for e: Dictionary in doc["entities"]:
		if e["kind"] in ["region", "province"] and (e["props"]["points"] as Array).size() > biggest.size():
			biggest = e["props"]["points"]
	var t0 := Time.get_ticks_msec()
	var r := SchemaRules.crosses_itself(biggest)
	var ms := Time.get_ticks_msec() - t0
	print("  largest border: %d points, %d ms" % [biggest.size(), ms])
	check(biggest.size() > 3000 and not r and ms < 3000, "Europe's largest border (%d points) is tested in %d ms (13,000 ms before) and does not cross" % [biggest.size(), ms])


func test_bulk() -> void:
	print("a bulk command: the validator and the Outliner wait for its end")
	var doc := _doc(null, [-16384, -16384])
	var v := Validator.new()
	var passes := [0]
	v.register({"id": "t.count", "severity": "warning", "text": "x", "kinds": ["building"], "check": func(_d: Document, _i: String) -> bool:
		passes[0] += 1
		return false})
	v.bind(doc)
	v.flush()
	var seen := [0]
	v.changed.connect(func() -> void: seen[0] += 1)
	doc.begin_bulk()
	for i in 5:
		doc.load_entity("building", "b%d" % i, "lay", {"name": "b%d" % i})
		doc.bus.entity_added.emit("b%d" % i)
		v.problems()  # what the Play badge does per added entity
	check(passes[0] == 0 and doc.bulk == 1, "inside the command no pass runs, however often a reader asks")
	doc.end_bulk()
	v.problems()
	check(passes[0] == 5 and doc.bulk == 0, "at its end: one pass over the 5 buildings (%d checks)" % passes[0])
	doc.begin_bulk()
	doc.begin_bulk()
	doc.end_bulk()
	check(doc.bulk == 1, "nested commands count")
	doc.end_bulk()
	doc.end_bulk()
	check(doc.bulk == 0, "and the count never goes below zero")
	var tree := EntityTree.new()
	root.add_child(tree)
	var sel := Selection.new()
	sel.bind(doc)
	tree.setup(doc, sel)
	var n := [0]
	tree.rebuilt.connect(func() -> void: n[0] += 1)
	doc.begin_bulk()
	for i in 4:
		doc.load_entity("building", "c%d" % i, "lay", {"name": "c%d" % i})
		doc.bus.entity_added.emit("c%d" % i)
	check(n[0] == 0, "the Outliner does not rebuild per entity inside the command")
	doc.end_bulk()
	check(n[0] == 1 and tree._items.has("c3"), "and rebuilds once at its end, with every new row")
	tree.queue_free()
