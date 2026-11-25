extends SceneTree
## VX vanilla object index tests (core/vanilla_index.gd). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_vx_tests.gd
## Exit code 0 = all passed. Makes the index with tools/editor/vanilla_index.py into build/vx_test/index (a no-op when up to
## date; needs the R5 census in build/r5_census/), never the editor's cache.

const VI := preload("res://core/vanilla_index.gd")
const LAMP := "locations/world_locations/51x49/51x49_house:22c44c0a93ed"  # farm street lamp, CRigidObject
const LAMP_POS := Vector3(9890.3604, 1127.1055, 9140.376)  # vanilla `world` row 3 (modmerge.py object)
const WALL := "locations/world_locations/51x49/51x49_house:mdicfl:0"  # rural_wall_c_8m, far-shell static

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
	var dir := VI.workspace().path_join("build/vx_test/index")
	var out: Array = []
	var code := OS.execute("python", [VI.workspace().path_join("tools/editor/vanilla_index.py"), "tiles", "--out", dir, "--json"], out,
		true)
	var res = JSON.parse_string("".join(PackedStringArray(out)).strip_edges().get_slice("\n", 0))
	check(code == 0 and res is Dictionary and res.get("ok", false), "vanilla_index.py tiles made the index (%s)" % [res])
	if fails > 0:
		EditorTeardown.run()
		quit(1)
		return
	test_manifest(dir)
	await test_async_load(dir)
	test_queries(dir)
	test_eviction(dir)
	test_bad_inputs()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_manifest(dir: String) -> void:
	print("manifest")
	var vi = VI.new(dir)
	check(vi.load_manifest(), "manifest loads")
	var s := 0
	for n: String in vi.counts:
		s += int(vi.counts[n])
	check(s == vi.total and vi.total > 2000000, "tile counts sum to the total (%d)" % vi.total)
	check(vi.categories.size() == 7 and str(vi.categories[0]["id"]) == "static", "7 categories, statics first")
	check(vi.default_categories().has("prop") and not vi.default_categories().has("effect"), "default categories")
	check(vi.tile_of(Vector2(-16384, -16384)) == Vector2i(0, 0) and vi.tile_of(Vector2(-16384.5, 0)) == Vector2i(-1, 32),
		"tile_of, not clamped")
	check(vi.tile_rect(Vector2i(1, 2)) == Rect2(-15872, -15360, 512, 512), "tile_rect")
	var lamp_tile := VI.tile_name(vi.tile_of(Vector2(LAMP_POS.x, LAMP_POS.z)))
	check(lamp_tile in vi.tiles_in(Rect2(LAMP_POS.x - 10, LAMP_POS.z - 10, 20, 20)), "tiles_in holds the lamp's tile " + lamp_tile)
	var big: Array = vi.tiles_in(Rect2(-16384, -16384, 32768, 32768))
	check(big.size() == vi.counts.size(), "tiles_in over the whole map = every tile file (%d, empty tiles skipped)" % big.size())
	check(VI.command().size() >= 3 and VI.command()[1] == "tiles", "command() = the builder job")


func test_async_load(dir: String) -> void:
	print("async load")
	var vi = VI.new(dir)
	vi.load_manifest()
	var got: Array = []
	vi.tiles_loaded.connect(func(names: Array): got.append_array(names))
	var r := Rect2(LAMP_POS.x - 600, LAMP_POS.z - 600, 1200, 1200)
	var want: Array = vi.tiles_in(r)
	check(not vi.request(r) and vi.pending() == want.size(), "request starts %d worker loads" % want.size())
	check(vi.objects_in(r).is_empty() or vi.loaded_count() > 0, "a query before poll answers from loaded tiles only")
	var t0 := Time.get_ticks_msec()
	while vi.pending() > 0 and Time.get_ticks_msec() - t0 < 20000:
		vi.poll()
		await process_frame
	check(vi.pending() == 0 and vi.loaded_count() == want.size(), "all tiles loaded in %d ms" % (Time.get_ticks_msec() - t0))
	check(got.size() == want.size(), "tiles_loaded emitted for each")
	check(vi.request(r), "request is satisfied afterwards")
	var cols: Dictionary = vi.tile_columns(want[0])
	check(int(cols.get("n", 0)) == int(vi.counts[want[0]]) and (cols["xz"] as PackedVector2Array).size() == int(cols["n"]),
		"tile_columns has every row")
	# shutdown (before quit): waits for running loads, then starts none
	var v2 = VI.new(dir)
	v2.load_manifest()
	v2.request(r)
	v2.shutdown()
	check(v2.pending() == 0 and v2.is_shut_down(), "shutdown with %d loads in flight: all waited for, none pending" % want.size())
	v2.shutdown()
	check(not v2.request(r) and v2.pending() == 0, "after shutdown (twice is fine): request starts no new load")
	check(v2.load_now(want[0]) and v2.loaded_count() == 1, "... a direct load_now still works")


func test_queries(dir: String) -> void:
	print("queries")
	var vi = VI.new(dir)
	vi.load_manifest()
	var w := Vector2(LAMP_POS.x, LAMP_POS.z)
	var near: Dictionary = vi.nearest(w, 1.0, {"prop": true}, true)
	var np: Vector3 = near.get("pos", Vector3.ZERO)
	check(Vector2(np.x, np.z).distance_to(w) < 0.01, "nearest prop at the lamp: one of its stacked parts (%s)" %
		near.get("model", ""))
	var lamp: Dictionary = {}
	for e: Dictionary in vi.objects_in(Rect2(w - Vector2(0.05, 0.05), Vector2(0.1, 0.1)), {"prop": true}):
		if e["target"] == LAMP:
			lamp = e
	check(not lamp.is_empty(), "the lamp is in a 10 cm box at its position")
	check(lamp.get("pos", Vector3.ZERO).distance_to(LAMP_POS) < 0.01, "lamp position = vanilla's world row 3")
	check(lamp.get("class", "") == "CRigidObject" and str(lamp.get("model", "")).ends_with("streetlight_rural_a.lod"),
		"lamp class and model name")
	check(lamp.get("location", "") == "locations/world_locations/51x49/51x49_house" and lamp.get("src", -1) == VI.SRC_BLO,
		"lamp location and source")
	check(vi.nearest(w, 1.0, {"light": true}, true).get("target", "") != LAMP, "category filter excludes it")
	var box: Array = vi.objects_in(Rect2(w - Vector2(5, 5), Vector2(10, 10)))
	var targets := box.map(func(e): return e["target"])
	check(LAMP in targets, "objects_in a 10 m box holds the lamp (%d objects)" % box.size())
	var lim: Array = vi.objects_in(Rect2(w - Vector2(200, 200), Vector2(400, 400)), {}, 50)
	check(lim.size() == 50, "objects_in respects the limit")
	var wall: Dictionary = vi.find_loaded(WALL)
	var lamp_id: Dictionary = vi.find_id("Locations/World_Locations/51x49/51x49_house", VI.SRC_BLO, 0x22c44c0a93ed)
	check(lamp_id.get("target", "") == LAMP, "find_id (location case-insensitive, oid as an int)")
	check(vi.find_loaded(LAMP).get("target", "") == LAMP, "find_loaded via find_id")
	check(vi.find_id("locations/world_locations/51x49/51x49_house", VI.SRC_MDICFL, 0x22c44c0a93ed).is_empty() and
		vi.find_id("no/such/loc", VI.SRC_BLO, 1).is_empty(), "find_id: wrong source / unknown location")
	check(VI.parse_target("a/b:22c44c0a93ed") == {"loc": "a/b", "src": VI.SRC_BLO, "oid": 0x22c44c0a93ed} and
		VI.parse_target("a/b:mdicnl:7") == {"loc": "a/b", "src": VI.SRC_MDICNL, "oid": 7} and VI.parse_target("nocolon").is_empty()
		and VI.parse_target("a:zz").is_empty(), "parse_target")
	var t0 := Time.get_ticks_msec()
	for k in 20:
		vi.find_loaded(LAMP)
	check(true, "find_loaded x20 over %d loaded tiles: %d ms" % [vi.loaded_count(), Time.get_ticks_msec() - t0])
	check(wall.get("class", "") == "static" and wall.get("src", -1) == VI.SRC_MDICFL and str(wall.get("model", "")).ends_with(
		"rural_wall_c_8m.lod"), "static found by its mdicfl target")
	check(VI.target_string("a/b", VI.SRC_MDICNL, 3) == "a/b:mdicnl:3" and VI.target_string("a/b", 0, 0xABC) == "a/b:000000000abc",
		"target strings")
	var twins := 0
	var cols: Dictionary = vi.tile_columns(lamp["tile"])
	for b: int in cols["bits"]:
		twins += 1 if ((b >> 8) & VI.FLAG_TWIN) != 0 else 0
	check(twins > 0, "near-detail twins flagged in the lamp's tile (%d)" % twins)
	check(vi.nearest(Vector2(-16000, -16000), 5.0, {}, true).is_empty(), "nothing in the empty sea corner")
	# DLC locations (sky fortress, mech land assault, bavarium sea heist) are indexed like the base game
	var dlc_locs := {}
	for i in vi.locations.size():
		if str(vi.locations[i]["source"]) != "base":
			dlc_locs[i] = true
	var dlc := {}
	for n: String in vi.counts:
		vi.load_now(n)
		var c: Dictionary = vi.tile_columns(n)
		for i in int(c["n"]):
			if dlc_locs.has((c["loc"] as PackedInt32Array)[i]):
				dlc = vi._record(n, c, i)
				break
		if not dlc.is_empty():
			break
	check(not dlc.is_empty(), "a DLC object is indexed (%s)" % dlc.get("target", ""))


func test_eviction(dir: String) -> void:
	print("eviction")
	var vi = VI.new(dir)
	vi.load_manifest()
	var names: Array = vi.counts.keys()
	var t0 := Time.get_ticks_msec()
	for i in mini(names.size(), VI.MAX_TILES + 20):
		vi.load_now(names[i])
	check(vi.loaded_count() <= VI.MAX_TILES, "LRU keeps at most %d tiles (%d, %d ms)" % [VI.MAX_TILES, vi.loaded_count(),
		Time.get_ticks_msec() - t0])
	check(vi.is_loaded(names[mini(names.size(), VI.MAX_TILES + 20) - 1]), "the newest tile stays")
	check(not vi.is_loaded(names[0]), "the oldest tile went")


func test_bad_inputs() -> void:
	print("bad inputs")
	var tmp := VI.workspace().path_join("build/vx_test/bad")
	DirAccess.make_dir_recursive_absolute(tmp)
	var vi = VI.new(tmp.path_join("nothing_here"))
	check(not vi.load_manifest() and vi.error != "" and not vi.is_ready(), "missing index: load_manifest false + error")
	var f := FileAccess.open(tmp.path_join("0_0.bin"), FileAccess.WRITE)
	f.store_buffer("VXT1".to_ascii_buffer())
	f.store_32(5)
	f.close()
	check(VI.read_tile(tmp.path_join("0_0.bin")).is_empty(), "truncated tile rejected")
	check(VI.read_tile(tmp.path_join("missing.bin")).is_empty(), "missing tile rejected")
	# a corrupt tile is tried once, not re-requested on every draw
	var bad := VI.new(tmp)
	var mf := FileAccess.open(tmp.path_join("manifest.json"), FileAccess.WRITE)
	mf.store_string(JSON.stringify({"format": "jc3-vanilla-index", "version": 1, "tile_m": 512, "world_min": -16384,
		"categories": [{"id": "prop", "label": "Props", "default": true}], "classes": [{"id": 0, "name": "CRigidObject",
		"category": "prop"}], "locations": [], "models": {}, "tiles": {"0_0": 5}, "total": 5}))
	mf.close()
	check(bad.load_manifest(), "fixture manifest with a corrupt tile")
	var r := Rect2(-16384, -16384, 100, 100)
	var attempts := 0
	for round in 2:
		if not bad.request(r) and bad.pending() > 0:
			attempts += 1
		var t0 := Time.get_ticks_msec()
		while bad.pending() > 0 and Time.get_ticks_msec() - t0 < 5000:
			bad.poll()
			OS.delay_msec(5)
	check(attempts == 1 and bad.failed_count() == 1 and bad.loaded_count() == 0, "corrupt tile: one load attempt over two rounds (%d)" % attempts)
	check(not bad.load_now("0_0"), "load_now skips the failed tile")
	bad.load_manifest()
	check(bad.failed_count() == 0, "load_manifest clears the failed set")
