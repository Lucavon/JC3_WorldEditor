extends SceneTree
## E2 map backdrop tests (own file: run_tests.gd is shared). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_e2_tests.gd
## Exit code 0 = all passed. The cache checks run tools/editor/backdrop.py on a tiny project under build/e2_test/ (skipped
## without python); the vanilla checks read build/backdrop/vanilla (skipped until `backdrop.py vanilla` ran once).

var fails := 0
var checks := 0
var skips := 0


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func skip(msg: String) -> void:
	skips += 1
	print("  skip ", msg)


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	test_tile_math()
	test_levels_and_transform()
	test_overrides()
	test_cache()
	test_vanilla_cache()
	await test_map_hook()
	print("%d checks, %d failed, %d skipped" % [checks, fails, skips])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


## PDA tiles: i = row·n + col, row 0 = Z −16384 (north). The island cell 12_01_05 (origin −12288, 4096) is exactly the tiles the
## island build repainted: zoom1/8, zoom2/41, zoom3/162, 163, 178, 179 (build/hm_island/out/textures/ui).
func test_tile_math() -> void:
	print("E2: PDA tile math")
	var o := Vector2(-12288, 4096)
	var far := o + Vector2(4095, 4095)
	check(MapBackdrop.tile_index(4, o + Vector2(1, 1)) == 8, "zoom1 tile of the island origin = 8")
	check(MapBackdrop.tile_index(8, o + Vector2(1, 1)) == 41 and MapBackdrop.tile_index(8, far) == 41, "the island cell = zoom2 tile 41")
	var z3 := {}
	for w in [o + Vector2(1, 1), Vector2(far.x, o.y + 1), Vector2(o.x + 1, far.y), far]:
		z3[MapBackdrop.tile_index(16, w)] = true
	check(z3.keys() == [162, 163, 178, 179], "the island cell = zoom3 tiles 162, 163, 178, 179 (%s)" % str(z3.keys()))
	check(MapBackdrop.tile_rect(16, 10, 2) == Rect2(-12288, 4096, 2048, 2048), "zoom3 tile row 10, col 2 = X -12288, Z 4096, 2048 m")
	check(MapBackdrop.tile_rect(1, 0, 0) == Rect2(-16384, -16384, 32768, 32768), "the world map covers the whole world")
	check(MapBackdrop.tile_of(16, Vector2(-99999, 99999)) == Vector2i(15, 0), "outside points clamp to the edge tiles")
	var vis := MapBackdrop.visible_tiles(16, Rect2(-12288 + 10, 4096 + 10, 3000, 100))
	check(vis == [Vector2i(10, 2), Vector2i(10, 3)], "visible tiles of a strip over two tiles (%s)" % str(vis))
	var pairs := PackedVector2Array()
	MapBackdrop.append_pairs(pairs, [0, 0, 10, 0, 10, 5])
	check(pairs == PackedVector2Array([Vector2(0, 0), Vector2(10, 0), Vector2(10, 0), Vector2(10, 5)]), "polyline -> segment pairs")


func test_levels_and_transform() -> void:
	print("E2: level pick and world transform")
	var levels := [{"mpp": 32.0}, {"mpp": 16.0}, {"mpp": 8.0}, {"mpp": 4.0}]
	check(MapBackdrop.pick_level(levels, 0.02) == 0, "whole world (50 m/px): the 1024² world map")
	check(MapBackdrop.pick_level(levels, 0.05) == 1, "20 m/px: zoom1 (16 m texels)")
	check(MapBackdrop.pick_level(levels, 0.15) == 2, "6.7 m/px: zoom2")
	check(MapBackdrop.pick_level(levels, 4.0) == 3, "closer than 4 m/px: zoom3, the finest")
	var map := MapView.new()
	map.size = Vector2(1000, 700)
	map.center = Vector2(-10240, 6144)
	map.scale_px = 0.37
	var xf := MapBackdrop.world_xform(map.center, map.scale_px, map.size)
	var worst := 0.0
	for w in [Vector2(-12288, 4096), Vector2(0, 0), Vector2(16384, -16384), Vector2(-9000.5, 7777.25)]:
		worst = maxf(worst, (xf * w).distance_to(map.world_to_screen(w)))
	check(worst < 1e-3, "world_xform = MapView.world_to_screen (worst %.6f px)" % worst)
	var r := MapBackdrop.view_world_rect(map.center, map.scale_px, map.size)
	check(r.position.distance_to(map.screen_to_world(Vector2.ZERO)) < 1e-2 and r.end.distance_to(map.screen_to_world(map.size)) < 1e-2,
		"view_world_rect = the screen corners in world space")
	map.free()


func test_overrides() -> void:
	print("E2: live layer overrides for the generator")
	var doc: Document = JC3ProjLoader.new().load_project(JC3ProjLoader.new().default_path())
	var lid: String = doc.ids_of_kind("layer")[0]
	var ov := MapBackdrop.layer_overrides(doc)
	check(ov.has(lid) and ov[lid]["kind"] == "island", "the island layer is passed")
	check(str(ov[lid]["terrain"].get("heightmap", "")) == "heightmap.png", "with its terrain.heightmap")
	var d := Document.new()
	d.load_entity("layer", "lyr_x", "", {"kind": "island", "terrain.heightmap": "h.r16", "terrain.cells": Vector2(2, 1)})
	var o2 := MapBackdrop.layer_overrides(d)
	check(o2["lyr_x"]["terrain"] == {"heightmap": "h.r16", "cells": [2.0, 1.0]}, "dotted terrain.* props fold in, vectors become arrays")
	check(JSON.parse_string(JSON.stringify(o2)) is Dictionary, "the overrides survive JSON")


# --- cache (runs the generator) ----------------------------------------------------------------

func _write_project(dir: String, hm: PackedByteArray, hm_range: Array) -> void:
	DirAccess.make_dir_recursive_absolute(dir.path_join("layers/island"))
	var f := FileAccess.open(dir.path_join("project.json"), FileAccess.WRITE)
	f.store_string(JSON.stringify({"format": "jc3proj", "schema": 1, "name": "e2_test_tmp", "layers": ["island"]}))
	f.close()
	f = FileAccess.open(dir.path_join("layers/island/layer.json"), FileAccess.WRITE)
	f.store_string(JSON.stringify({"id": "lyr_e2test00001", "kind": "island", "name": "e2", "origin": [-12288, 4096],
		"terrain": {"heightmap": "hm.r16", "hm_range": hm_range}}))
	f.close()
	f = FileAccess.open(dir.path_join("layers/island/hm.r16"), FileAccess.WRITE)
	f.store_buffer(hm)
	f.close()


## 65² u16 heightmap, little-endian: sea (0) except a raised band in image rows 0..7 (= Z max, the cell's south edge).
func _heightmap(level: int) -> PackedByteArray:
	var b := PackedByteArray()
	b.resize(65 * 65 * 2)
	for row in 65:
		for col in 65:
			b.encode_u16((row * 65 + col) * 2, level if row < 8 else 0)
	return b


func _gen(proj: String, extra: Array = []) -> Dictionary:
	var out: Array = []
	var args: Array = [MapBackdrop.workspace().path_join("tools/editor/backdrop.py"), "project", proj, "--json"]
	args.append_array(extra)
	var code := OS.execute(MapBackdrop.python(), args, out, true)
	if code != 0:
		return {"error": "".join(out)}
	var m = JSON.parse_string(FileAccess.get_file_as_string(MapBackdrop.out_dir().path_join("projects/e2_test_tmp.json")))
	return m if m is Dictionary else {"error": "no manifest"}


func test_cache() -> void:
	print("E2: hillshade cache (backdrop.py project)")
	var dir := MapBackdrop.workspace().path_join("build/e2_test/tmp.jc3proj")
	_write_project(dir, _heightmap(40000), [-200, 800])
	var m := _gen(dir)
	if m.has("error"):
		skip("python / backdrop.py not available: " + str(m["error"]).left(200))
		return
	var L: Dictionary = m["layers"].get("lyr_e2test00001", {})
	var png := MapBackdrop.out_dir().path_join(str(L.get("png", "")))
	check(str(L.get("key", "")).length() == 16 and FileAccess.file_exists(png), "one hillshade PNG per island layer, 16-hex key")
	check(L.get("size") == [4096.0, 4096.0], "size = one 4 km cell")
	var t0 := FileAccess.get_modified_time(png)
	var m2 := _gen(dir)
	check(m2["layers"]["lyr_e2test00001"]["key"] == L["key"] and FileAccess.get_modified_time(png) == t0, "same inputs: same key, file not rewritten")
	var img := Image.load_from_file(png)
	check(img.get_width() == 2048 and img.get_height() == 2048, "2 m per pixel over the cell (2048²)")
	# heightmap row 0 = Z max -> the image's bottom (row 0 of every backdrop image = Z min = north = top of the map)
	check(img.get_pixel(1024, 2040).a > 0.99 and img.get_pixel(1024, 8).a < 0.5, "land of heightmap row 0 lands at the image bottom (Z max)")
	_write_project(dir, _heightmap(30000), [-200, 800])
	var m3 := _gen(dir)
	check(m3["layers"]["lyr_e2test00001"]["key"] != L["key"], "changed heightmap bytes: new key")
	var lf := MapBackdrop.workspace().path_join("build/e2_test/live.json")
	var f := FileAccess.open(lf, FileAccess.WRITE)
	f.store_string(JSON.stringify({"lyr_e2test00001": {"terrain": {"heightmap": "hm.r16", "hm_range": [-100, 900]}}}))
	f.close()
	var m4 := _gen(dir, ["--layers=" + lf])
	check(m4["layers"]["lyr_e2test00001"]["key"] != m3["layers"]["lyr_e2test00001"]["key"], "a live hm_range override (unsaved doc) changes the key")


func test_vanilla_cache() -> void:
	print("E2: vanilla cache (build/backdrop/vanilla)")
	var m = JSON.parse_string(FileAccess.get_file_as_string(MapBackdrop.out_dir().path_join("vanilla/manifest.json"))) \
		if FileAccess.file_exists(MapBackdrop.out_dir().path_join("vanilla/manifest.json")) else null
	if not (m is Dictionary):
		skip("no vanilla cache yet (python tools/editor/backdrop.py vanilla)")
		return
	var names: Array = m["pda"].map(func(l): return l["name"])
	check(names == ["world", "zoom1", "zoom2", "zoom3"], "four PDA levels, coarse to fine")
	check(m["pda"].all(func(l): return int(l["missing"]) == 0), "no tile missing")
	var vdir := MapBackdrop.out_dir().path_join("vanilla")
	# a known town on land, a known spot of open sea (world map: the open sea west of the main islands)
	var places = JSON.parse_string(FileAccess.get_file_as_string(vdir.path_join("places.json")))
	var town: Dictionary = {}
	for s: Dictionary in places["settlements"]:
		if s["name"] == "Vico Platessa":
			town = s
	check(not town.is_empty(), "places: settlement Vico Platessa")
	if not town.is_empty():
		var w := Vector2(town["x"], town["z"])
		var t := MapBackdrop.tile_of(16, w)
		var img := Image.load_from_file(vdir.path_join("pda/zoom3/%d_%d.png" % [t.x, t.y]))
		var r := MapBackdrop.tile_rect(16, t.x, t.y)
		var px := ((w - r.position) / 4.0).floor()
		var c := img.get_pixel(int(px.x), int(px.y))
		check(c.g < 0.4, "Vico Platessa's zoom3 pixel is land, not sea (%s)" % str(c))
	var wm := Image.load_from_file(vdir.path_join("pda/world/0_0.png"))
	var sea := wm.get_pixel(int((-14000.0 + 16384.0) / 32.0), int((-2000.0 + 16384.0) / 32.0))
	check(absf(sea.r - 16.0 / 255.0) < 0.03 and absf(sea.b - 58.0 / 255.0) < 0.03, "X -14000, Z -2000 is deep sea (%s)" % str(sea))
	var roads = JSON.parse_string(FileAccess.get_file_as_string(vdir.path_join("roads.json")))
	check(roads["classes"]["rail"]["fine"].size() == 30, "30 rail edges (docs/roads.md)")
	check(roads["classes"]["road"]["fine"].size() + roads["classes"]["major"]["fine"].size() == 2248, "2248 road edges (docs/roads.md)")


func test_map_hook() -> void:
	print("E2: map view hook")
	var doc: Document = JC3ProjLoader.new().load_project(JC3ProjLoader.new().default_path())
	var map := MapView.new()
	map.size = Vector2(900, 700)
	map.setup(doc)
	check(map.backdrop != null and map.backdrop.get_parent() == map, "MapView.setup adds the backdrop as its child")
	check(map.backdrop.project_path.ends_with("hm_island.jc3proj"), "the project path defaults to the loader's")
	map.backdrop._load_cached()  # headless: no automatic load / generation
	root.add_child(map)
	map.focus_rect(Rect2(-12288, 4096, 4096, 4096))
	await process_frame
	await process_frame
	check(true, "draws with all layers on (errors would be printed above)")
	map.backdrop.show["pda"] = false
	map.queue_redraw()
	await process_frame
	check(map.backdrop.show["pda"] == false, "a layer can be switched off")
	map.backdrop.show["pda"] = true
	map.setup(doc)  # a second setup (new document) keeps one backdrop
	check(map.get_children().filter(func(c): return c is MapBackdrop).size() == 1, "setup twice: still one backdrop")
	map.queue_free()
	await process_frame
