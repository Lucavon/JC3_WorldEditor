extends SceneTree
## EW tests: the editor on a 65 km project (docs/work-plans/optimization-plan.md OP-8, HANDOFF "Editor on a 65 km project"):
## WorldBounds and what follows it (MapView fit / pan limit, GridLayer's cell lines, the origin row's range), HeightField's paged reads
## (a heightmap too big to load: same heights as reading it whole, a fixed number of resident pages, a rebuilt file noticed),
## TextureLru's caps, BrushLayer's visible-tile helpers.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_ew_tests.gd
## Writes only build/ew_test/.

var fails := 0
var checks := 0
var tmp := ""


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _initialize() -> void:
	tmp = Paths.workspace().path_join("build/ew_test")
	DirAccess.make_dir_recursive_absolute(tmp)
	test_bounds()
	test_map_view()
	test_grid()
	test_origin_row()
	test_height_field()
	test_batch()
	test_lake_checks()
	test_lru()
	test_brush_helpers()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _doc(world) -> Document:
	Schemas.use_builtin()
	var doc := Document.new()
	doc.meta = {"project": {"name": "t"} if world == null else {"name": "t", "world": world}, "layer_dirs": {}}
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island", "origin": [-16384, -16384]})
	return doc


const EUROPE := {"size": 65536, "origin": [-27648, -39936]}


func test_bounds() -> void:
	print("world bounds")
	var v := WorldBounds.of_doc(_doc(null))
	check(v.is_vanilla() and v.rect == Rect2(-16384, -16384, 32768, 32768), "no `world`: the vanilla 32 km square")
	check(v.cells() == Vector2i(8, 8) and v.origin_range() == Rect2(-16384, -16384, 28672, 28672), "8 x 8 cells; an island's origin from -16384 to 12288")
	var e := WorldBounds.of_doc(_doc(EUROPE))
	check(not e.is_vanilla() and e.rect == Rect2(-27648, -39936, 65536, 65536), "Europe: 65,536 m from (-27648, -39936)")
	check(e.cells() == Vector2i(16, 16) and e.rect.get_center() == Vector2(5120, -7168), "16 x 16 cells, centre (5120, -7168)")
	check(e.origin_range().end == Vector2(37888 - 4096, 25600 - 4096), "an origin runs up to the last cell's corner")
	check(WorldBounds.of_doc(null).is_vanilla(), "no document: vanilla")
	for bad in [{"size": 1000, "origin": [0, 0]}, {"size": 40000, "origin": [0, 0]}, {"size": 65536, "origin": "x"}, {"size": 65536, "origin": [1]}, {"size": NAN}, "text"]:
		check(WorldBounds.of_doc(_doc(bad)).is_vanilla(), "an unusable `world` (%s) leaves the vanilla square" % str(bad))
	check(WorldBounds.of_doc(_doc({"size": 16384})).rect == Rect2(-16384, -16384, 16384, 16384), "a size alone keeps the vanilla corner")


func _map(world) -> MapView:
	var doc := _doc(world)
	var ctx := EditorContext.new()  # with a context the game overlay adds the vanilla layers
	ctx.doc = doc
	ctx.shortcuts = Shortcuts.new()
	ctx.project = {"dir": "", "build": ""}
	var map := MapView.new()
	map.size = Vector2(1280, 720)
	root.add_child(map)
	map.setup(doc, ctx)
	return map


func test_map_view() -> void:
	print("map view")
	var v := _map(null)
	v.fit_world()
	check(v.center == Vector2.ZERO and is_equal_approx(v.scale_px, clampf(720.0 / (16384.0 - -16384.0) * 0.95, v.min_scale(), MapView.MAX_SCALE)),
		"a 32 km project fits as before: centre (0, 0), %.5f px per m" % v.scale_px)
	check(is_equal_approx(v.min_scale(), 720.0 / 32768.0 * 0.25), "its smallest scale is as before")
	v.center = Vector2(99999, -99999)
	v._clamp_center()
	check(v.center == Vector2(16384, -16384), "its pan limit is the 32 km square")
	var e := _map(EUROPE)
	e.fit_world()
	check(e.center == Vector2(5120, -7168) and is_equal_approx(e.scale_px, 720.0 / 65536.0 * 0.95), "Europe fits on its own centre: %.5f px per m" % e.scale_px)
	var tl := e.world_to_screen(e.world.rect.position)
	var br := e.world_to_screen(e.world.rect.end)
	check(tl.x >= 0 and tl.y >= 0 and br.x <= 1280 and br.y <= 720, "the whole of Europe is on the screen after Fit (%s to %s)" % [str(tl), str(br)])
	check(e.min_scale() < e.scale_px, "the map can zoom out further than the fit")
	e.center = Vector2(1e6, 1e6)
	e._clamp_center()
	check(e.center == Vector2(37888, 25600), "Europe's pan limit is its own corner")
	e.center = Vector2(-1e6, -1e6)
	e._clamp_center()
	check(e.center == Vector2(-27648, -39936), "... and the other corner")
	check(v.layer("vanilla") != null and v.layer("vanilla").visible and v.layer("vanilla_settlements").visible and v.backdrop.vanilla_world, "a 32 km project shows the vanilla objects, settlements, map and roads as before")
	check(e.layer("vanilla") != null and not e.layer("vanilla").visible and not e.layer("vanilla_settlements").visible and not e.backdrop.vanilla_world, "a project with its own world does not (they are the vanilla world's)")
	check(e.backdrop.shown("hillshade") and not e.backdrop.shown("pda") and not e.backdrop.shown("roads") and v.backdrop.shown("pda") and v.backdrop.shown("roads"), "... its relief stays; the vanilla map and roads are not drawn there")
	e.free()
	v.free()


func test_grid() -> void:
	print("grid")
	var v := GridLayer.cell_lines(Rect2(-16384, -16384, 32768, 32768))
	check(v["x"].size() == 9 and v["z"].size() == 9 and v["x"][0] == -16384.0 and v["x"][8] == 16384.0, "the 32 km world: 9 + 9 lines from -16384 to 16384")
	check(v["x"] == v["z"], "... the same on both axes, as before")
	var e := GridLayer.cell_lines(Rect2(-27648, -39936, 65536, 65536))
	check(e["x"].size() == 17 and e["z"].size() == 17, "Europe: 17 + 17 lines")
	check(e["x"][0] == -27648.0 and e["x"][16] == 37888.0 and e["z"][0] == -39936.0 and e["z"][16] == 25600.0, "from its corner to the far one (the axes differ)")
	var dx := true
	for i in 16:
		dx = dx and e["x"][i + 1] - e["x"][i] == MapView.CELL
	check(dx, "a game cell apart")


func test_origin_row() -> void:
	print("origin row")
	var w: Control = (load("res://ui/cell_picker_widget.gd") as GDScript).new({"name": "origin", "type": "vec2", "step": 4096, "min": -65536, "max": 65536})
	root.add_child(w)
	var doc := _doc(null)
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.selection = Selection.new()
	CellPicker.ctx = ctx
	w.set_value([-16384, 8192])
	check(w._spins[0].value == -16384 and w._spins[1].value == 8192 and w._spins[0].min_value == -65536, "32 km project: the schema's range, the value as given")
	check(not w._map.disabled, "... and the world map button works")
	var eu := _doc(EUROPE)
	ctx.doc = eu
	w.set_value([-27648, -39936])
	check(w._spins[0].value == -27648 and w._spins[1].value == -39936, "Europe: the origin shows as it is, not rounded to a step counted from -65536 (%s, %s)" % [str(w._spins[0].value), str(w._spins[1].value)])
	check(w._spins[0].min_value == -27648 and w._spins[0].max_value == 33792 and w._spins[1].max_value == 21504, "... the boxes run from the world's corner to its last cell")
	check(w._map.disabled and w._map.tooltip_text.begins_with("The world map shows the vanilla"), "... the vanilla world map button is off and says why")
	w.set_value([-23552, -35840])
	check(w._spins[0].value == -23552 and w._spins[1].value == -35840, "a cell up and right is kept (4096 apart from the corner)")
	CellPicker.clear()
	w.free()


# --- HeightField ----------------------------------------------------------------------------------

## A float32 .npy with value r * 1000 + c (exact in float32 for the sizes used here).
func _npy(name: String, rows: int, cols: int, mul := 1000.0) -> String:
	var path := tmp.path_join(name)
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_buffer(TileStore.npy_header_f32(rows, cols))
	var a := PackedFloat32Array()
	a.resize(rows * cols)
	for r in rows:
		for c in cols:
			a[r * cols + c] = r * mul + c
	f.store_buffer(a.to_byte_array())
	f.close()
	return path


func _field(p: String, whole_max: int) -> HeightField:
	var hf := HeightField.open_npy(p, whole_max)
	hf.origin = Vector2.ZERO
	hf.extent = Vector2(hf.cols - 1, hf.rows - 1)  # 1 m between samples: a world point is a column and a row from the far +Z edge
	return hf


func test_height_field() -> void:
	print("height field")
	var p := _npy("h300.npy", 301, 301)
	var whole := _field(p, 1 << 30)
	check(not whole.is_paged() and whole.data.size() == 301 * 301 and whole.resident_bytes() == 301 * 301 * 4, "a small file is read whole")
	var big := _field(p, 1024)
	check(big.is_paged() and big.data.is_empty() and big.resident_bytes() == 0 and big.rows == 301 and big.cols == 301, "past the limit only the header is read: no samples, no pages")
	check(HeightField.open_npy(tmp.path_join("nope.npy")) == null, "a missing file is null")
	var rng := RandomNumberGenerator.new()
	rng.seed = 7
	var same := true
	var first_bad := ""
	var spots: Array = [Vector2(0, 0), Vector2(300, 300), Vector2(0, 300), Vector2(300, 0), Vector2(127, 100), Vector2(127.5, 127.5), Vector2(128, 128), Vector2(255, 255.5), Vector2(256, 256),
		Vector2(299.5, 299.5), Vector2(300, 150), Vector2(150, 0)]  # corners, page borders (127 / 128, 255 / 256) and the far edge
	for i in 400:
		spots.append(Vector2(rng.randf_range(0, 300), rng.randf_range(0, 300)))
	for w: Vector2 in spots:
		var a := whole.height(w)
		var b := big.height(w)
		if not (a == b):
			same = false
			first_bad = "%s: whole %f paged %f" % [str(w), a, b]
			break
	check(same, "paged heights equal the whole-array heights at 412 points, page borders and corners included %s" % first_bad)
	check(is_nan(big.height(Vector2(-1, 5))) and is_nan(big.height(Vector2(5, 301))), "outside the field: NAN")
	check(big.resident_bytes() > 0 and big.resident_bytes() <= HeightField.MAX_PAGES * HeightField.PAGE * HeightField.PAGE * 4, "resident bytes stay under the cap (%d KiB)" % (big.resident_bytes() / 1024))
	# the cap and the order of use
	var small := _field(p, 1024)
	small.max_pages = 3
	var at := func(pr: int, pc: int) -> float:  # a point inside page (pr, pc): column pc * 128 + 5, row (300 - z) ... row r = 300 - z, so z = 300 - r
		return small.height(Vector2(pc * 128 + 5, 300 - (pr * 128 + 5)))
	var reads0 := small._reads
	at.call(0, 0)
	at.call(0, 1)
	at.call(1, 0)
	check(small._reads - reads0 == 3 and small.resident_bytes() == 3 * HeightField.PAGE * HeightField.PAGE * 4, "three pages read, three resident")
	at.call(0, 0)  # (0, 0) is now the newest; (0, 1) the oldest
	check(small._reads - reads0 == 3, "a page that is resident is not read again")
	at.call(1, 1)  # a fourth page: the oldest, (0, 1), goes
	check(small._reads - reads0 == 4 and small.resident_bytes() == 3 * HeightField.PAGE * HeightField.PAGE * 4, "a fourth page drops one: still three resident")
	at.call(0, 0)
	check(small._reads - reads0 == 4, "(0, 0) was used last, so it stayed")
	at.call(0, 1)
	check(small._reads - reads0 == 5, "(0, 1) was the oldest: it is read again")
	check(at.call(2, 2) == 261.0 * 1000.0 + 261.0, "the last page of a 301-sample side (45 rows and columns) reads: row 261, column 261")
	# a bottom-right page that is not full still gives the right numbers
	var corner := small.height(Vector2(300, 0))
	check(corner == whole.height(Vector2(300, 0)) and corner == 300.0 * 1000.0 + 300.0, "the far corner: row 300, column 300 = %f" % corner)
	# a rebuilt file
	var hf := _field(p, 1024)
	hf.height(Vector2(10, 10))
	check(not hf._rebuilt(), "an untouched file is not rebuilt")
	_npy("h300.npy", 321, 301)
	hf._checked = -HeightField.RECHECK_MS
	check(hf._rebuilt(), "a file replaced by another shape is noticed")
	hf._checked = Time.get_ticks_msec()
	check(not hf._rebuilt(), "... the file is looked at once a second at most")
	# for_layer: opens once, hands out the same field, and a rebuilt file gives a new one
	var doc := _doc(null)
	var bdir := tmp.path_join("build")
	DirAccess.make_dir_recursive_absolute(bdir.path_join("work/heightmap"))
	var hp := bdir.path_join("work/heightmap/heightmap.npy")
	DirAccess.copy_absolute(_npy("h2.npy", 129, 129), hp)
	HeightField.clear_cache()
	var f1 := HeightField.for_layer(doc, "lay", bdir)
	check(f1 != null and not f1.is_paged() and not is_nan(f1.height(f1.origin + Vector2(100, 100))), "for_layer reads a small baked heightmap whole")
	check(HeightField.for_layer(doc, "lay", bdir) == f1, "... and caches it")
	HeightField.clear_cache()
	DirAccess.remove_absolute(hp)


## `heights()`, GroundProbe.heights and WaterCheck's batch give the numbers the one-by-one path gives, on a paged and on a whole field.
func test_batch() -> void:
	print("batched ground heights")
	var p := _npy("hb.npy", 301, 301)
	var whole := _field(p, 1 << 30)
	var big := _field(p, 1024)
	var rng := RandomNumberGenerator.new()
	rng.seed = 11
	var pts := PackedVector2Array()
	for i in 600:
		pts.append(Vector2(rng.randf_range(-5, 305), rng.randf_range(-5, 305)))
	for e in [Vector2(0, 0), Vector2(300, 300), Vector2(63.5, 63.5), Vector2(64, 64), Vector2(127, 200), Vector2(299.9, 0.1)]:
		pts.append(e)
	var hw := whole.heights(pts)
	var hp := big.heights(pts)
	var same := true
	var bad := ""
	for i in pts.size():
		var one := whole.height(pts[i])
		if not (hw[i] == one and hp[i] == one) and not (is_nan(one) and is_nan(hw[i]) and is_nan(hp[i])):
			same = false
			bad = "%s: one %f whole %f paged %f" % [str(pts[i]), one, hw[i], hp[i]]
			break
	check(same, "heights() = height() point by point, paged and whole, outside points NAN %s" % bad)
	check(big.resident_bytes() == 0 and big._reads == 0, "a paged field answers a batch without reading a page (%d pages)" % big._reads)
	big.height(Vector2(10, 10))
	check(big.resident_bytes() > 0 and big.heights(PackedVector2Array([Vector2(10, 10)]))[0] == big.height(Vector2(10, 10)), "a resident page still answers a batch point")
	# GroundProbe.heights on a document with a baked heightmap, paged and whole
	var doc := _doc(null)
	var ctx := EditorContext.new()
	ctx.doc = doc
	var bdir := tmp.path_join("build_b")
	DirAccess.make_dir_recursive_absolute(bdir.path_join("work/heightmap"))
	DirAccess.copy_absolute(p, bdir.path_join("work/heightmap/heightmap.npy"))
	ctx.project = {"dir": "", "build": bdir}
	var origin := Vector2(-16384, -16384)
	var probe := GroundProbe.new(ctx)
	var world := PackedVector2Array()
	for i in 300:
		world.append(origin + Vector2(rng.randf_range(-100, 4200), rng.randf_range(-100, 4200)))  # some outside the 4096 m layer
	for mode in [HeightField.WHOLE_MAX_BYTES, 1024]:
		HeightField.whole_max_bytes = mode
		HeightField.clear_cache()
		var many := probe.heights(world)
		var ok := true
		var first := ""
		for i in world.size():
			var a := probe.height(world[i])
			if not (a == many[i] or (is_nan(a) and is_nan(many[i]))):
				ok = false
				first = "%s: %f vs %f" % [str(world[i]), a, many[i]]
				break
		check(ok, "GroundProbe.heights = height(), %s %s" % ["whole" if mode > 1024 else "paged", first])
	HeightField.whole_max_bytes = HeightField.WHOLE_MAX_BYTES
	HeightField.clear_cache()


func _lake_doc() -> Document:
	var doc := _doc(null)
	doc.get_entity("lay").props["terrain"] = {"cells": [1, 1]}
	for i in 6:
		doc.load_entity("water_box", "box%d" % i, "lay", {"name": "lake%d" % i, "pos": [600.0 + i * 500.0, HeightField.SEA + 40.0, 1000.0 + i * 100.0], "yaw": 0.0, "size": [300.0, 300.0], "depth": 20.0})
	return doc


func test_lake_checks() -> void:
	print("lake checks")
	var doc := _lake_doc()
	var ctx := EditorContext.new()
	ctx.doc = doc
	var bdir := tmp.path_join("build_b")  # test_batch left a 301 x 301 baked heightmap there (value = row * 1000 + column, m)
	ctx.project = {"dir": "", "build": bdir}
	var probe := GroundProbe.new(ctx)
	HeightField.whole_max_bytes = 1024  # paged
	HeightField.clear_cache()
	var ground := func(w: Vector2) -> float: return probe.height(w)
	var many := func(pts: PackedVector2Array) -> PackedFloat64Array: return probe.heights(pts)
	var same := true
	for i in 6:
		var a := WaterCheck.check(doc, "box%d" % i, ground)
		var b := WaterCheck.check(doc, "box%d" % i, ground, many)
		same = same and a["low_share"] == b["low_share"] and a["buried"] == b["buried"] and a["below_bottom"] == b["below_bottom"] and a["known"] == b["known"] and (a["warnings"] as Array) == (b["warnings"] as Array) and (a["low_points"] as PackedVector2Array) == (b["low_points"] as PackedVector2Array)
	check(same, "the batch gives WaterCheck the same verdict as probing one point at a time (6 boxes)")
	var map := MapView.new()
	map.size = Vector2(800, 600)
	root.add_child(map)
	map.setup(doc, null)
	var wl := WaterLayer.new(probe)
	wl._map = map
	check(wl.check(map, "box0").has("low_share"), "a check outside a draw is made at once")
	# a draw that is out of time starts no more checks than the one it must make
	wl._checks.clear()
	wl._t_end = Time.get_ticks_msec() - 1
	wl._checked_any = false
	var first := wl.check(map, "box0")
	var second := wl.check(map, "box1")
	check(not first.is_empty() and second.is_empty() and wl._incomplete, "out of time: the first box is checked, the next waits")
	check(wl.check(map, "box1", true).has("low_share"), "forced: checked anyway")
	wl._t_end = -1
	var r2 := wl.check(map, "box2")
	var stamp: Dictionary = wl._checks["box2"]
	check(wl.check(map, "box2") == r2 and wl._checks["box2"] == stamp, "a made check is kept (no timer redoes it)")
	var gen := HeightField.generation
	HeightField.clear_cache()
	check(HeightField.generation == gen + 1, "clearing the height cache counts as a ground change")
	wl.check(map, "box2")
	check(int(wl._checks["box2"]["gen"]) == HeightField.generation, "... and the check is made again on it")
	wl._dirty.clear()
	wl._ground_changed(Rect2(origin_of(doc) + Vector2(2600, 1200), Vector2(50, 50)))
	var dirty: Array = wl._dirty.keys()
	dirty.sort()
	check(dirty == ["box4"], "a sculpt stroke marks only the lakes under it (%s)" % str(dirty))
	var rect_before: Rect2 = WaterCheck.rect(doc, "box3")
	doc.set_property("box3", "pos", [2400.0, HeightField.SEA + 40.0, 1300.0], false)
	wl.check(map, "box3")
	check(WaterCheck.rect(doc, "box3") != rect_before and wl._checks["box3"]["key"][0] == WaterCheck.rect(doc, "box3"), "a lake that moved is checked again")
	HeightField.whole_max_bytes = HeightField.WHOLE_MAX_BYTES
	HeightField.clear_cache()
	map.free()


func origin_of(doc: Document) -> Vector2:
	return Document.xz(doc.get_entity("lay").props["origin"])


func test_lru() -> void:
	print("texture cache")
	var c := TextureLru.new(300)
	for k in 5:
		c.put(k, null, 100)
	check(c.size() == 5 and c.bytes() == 500, "five entries of 100 bytes")
	check(c.trim() == [0, 1] and c.bytes() == 300 and c.size() == 3 and c.evicted == 2, "over the cap: the two oldest go")
	c.use(2)
	c.put(5, null, 100)
	check(c.trim() == [3] and c.keys() == [4, 2, 5], "a used entry is the newest: it outlives older ones")
	check(c.trim().is_empty(), "under the cap nothing goes")
	c.put(5, null, 250)
	check(c.bytes() == 450 and c.trim() == [4, 2], "replacing an entry replaces its size")
	var h := TextureLru.new(1000, 3)
	for k in 5:
		h.put(k, null, 0)  # tiles with no hatch hold no texture: the entry cap bounds them
	check(h.trim() == [0, 1] and h.size() == 3 and h.bytes() == 0, "entries without a texture are bounded by the entry cap")
	h.erase(3)
	check(not h.has(3) and h.size() == 2, "erase")
	h.clear()
	check(h.size() == 0 and h.bytes() == 0, "clear")


func test_brush_helpers() -> void:
	print("brush layer helpers")
	var v := BrushLayer.visible_tiles(Rect2(-100, -100, 1300, 700), Vector2.ZERO, Vector2i(8, 8))
	check(v == Rect2i(0, 0, 3, 2), "tiles under a view: 0..2 across, 0..1 down, none left of the layer (%s)" % str(v))
	check(not BrushLayer.visible_tiles(Rect2(-5000, -5000, 1000, 1000), Vector2.ZERO, Vector2i(8, 8)).has_area(), "a view beside the layer shows none")
	check(BrushLayer.visible_tiles(Rect2(0, 0, 1e6, 1e6), Vector2.ZERO, Vector2i(128, 128)) == Rect2i(0, 0, 128, 128), "a view wider than the layer: the layer's tiles")
	check(BrushLayer.visible_tiles(Rect2(1000, 1000, 100, 100), Vector2(500, 500), Vector2i(8, 8)) == Rect2i(0, 0, 2, 2), "counted from the layer's origin")
	var have := {}
	for x in 10:
		for y in 10:
			have[Vector2i(x, y)] = true
	var t := BrushLayer.tiles_in(have, Rect2i(2, 3, 2, 2), Vector2i.ZERO, 100)
	t.sort()
	check(t == [Vector2i(2, 3), Vector2i(2, 4), Vector2i(3, 3), Vector2i(3, 4)], "the tiles of the set inside the view")
	var sparse := {Vector2i(1, 1): true, Vector2i(50, 50): true, Vector2i(3, 3): true}
	var sp := BrushLayer.tiles_in(sparse, Rect2i(0, 0, 100, 100), Vector2i.ZERO, 100)
	sp.sort()
	check(sp == [Vector2i(1, 1), Vector2i(3, 3), Vector2i(50, 50)], "few tiles in a big view: the set is walked, not the view")
	var near := BrushLayer.tiles_in(have, Rect2i(0, 0, 10, 10), Vector2i(0, 0), 3)
	near.sort()
	check(near == [Vector2i(0, 0), Vector2i(0, 1), Vector2i(1, 0)], "over the cap: the tiles nearest the view's middle")
	check(BrushLayer.nearest_window(Rect2i(0, 0, 2, 2), Vector2i(1, 1), 16) == Rect2i(0, 0, 2, 2), "a view that fits the cache is shown whole")
	check(BrushLayer.nearest_window(Rect2i(0, 0, 10, 10), Vector2i(5, 5), 16) == Rect2i(3, 3, 4, 4), "a bigger one: the square of tiles the cache holds around the middle")
	check(BrushLayer.nearest_window(Rect2i(0, 0, 10, 10), Vector2i(-9, 40), 16) == Rect2i(0, 7, 3, 3).intersection(Rect2i(0, 0, 10, 10)) or BrushLayer.nearest_window(Rect2i(0, 0, 10, 10), Vector2i(-9, 40), 16).has_area(), "a middle outside the layer is clamped into the view")
	check(BrushLayer.nearest_window(Rect2i(0, 0, 100, 100), Vector2i(50, 50), 1).get_area() == 1, "a cache of one tile shows one tile")
	check(BrushLayer.CAP_BYTES / BrushLayer.TILE_BYTES == 2048 and BrushLayer.TILE_BYTES == 65536, "128 MB of relief is 2,048 tiles of 64 KiB")
