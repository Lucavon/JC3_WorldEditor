extends SceneTree
## F1a brush core tests (core/brush.gd, tile_store.gd, tile_stroke.gd, height_source.gd, channels/height_channel.gd).
## Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_f1_tests.gd
## Exit code 0 = all passed. Writes only build/f1_test/ (a copy of hm_island's project files and a heightsrc export).

const ISLAND := "lyr_e5baced1cc46"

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
	tmp = ws.path_join("build/f1_test")
	test_falloff()
	test_dab_spacing()
	test_tiles_in()
	test_npy_header()
	var proj := copy_project()
	var doc := JC3ProjLoader.new().load_project(proj)
	check(doc != null, "island copy loads")
	if doc == null:
		EditorTeardown.run()
		quit(1)
		return
	var bdir := tmp.path_join("build")
	var hs := export_heights(proj, bdir)
	test_height_source(hs)
	test_stroke_undo(doc, proj, bdir)
	test_save_load(doc, proj, bdir)
	test_modes(doc, proj, bdir)
	test_cancel(doc, proj, bdir)
	test_locked(doc, proj)
	test_benchmark(doc, proj, bdir)
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


# --- pure maths ------------------------------------------------------------------------------

func test_falloff() -> void:
	print("falloff")
	var b := Brush.new()
	b.radius = 100.0
	b.falloff = 0.5
	check(b.weight(0) == 1.0 and b.weight(50) == 1.0, "inner half has full weight")
	check(b.weight(100) == 0.0 and b.weight(120) == 0.0, "zero at and past the radius")
	check(is_equal_approx(b.weight(75), 0.5), "smooth curve: 0.5 half way through the ring (%s)" % b.weight(75))
	for c in [Brush.Shape.SMOOTH, Brush.Shape.LINEAR, Brush.Shape.SPHERE, Brush.Shape.TIP]:
		var last := 2.0
		var mono := true
		for i in 101:
			var w := Brush.shape(i / 100.0, c)
			mono = mono and w <= last + 1e-9
			last = w
		check(mono and Brush.shape(0, c) == 1.0 and is_zero_approx(Brush.shape(1, c)), "curve %s: 1 → 0, monotonic" % Brush.CURVE_NAMES[c])
	check(is_equal_approx(Brush.shape(0.5, Brush.Shape.LINEAR), 0.5) and is_equal_approx(Brush.shape(0.5, Brush.Shape.TIP), 0.25)
		and is_equal_approx(Brush.shape(0.5, Brush.Shape.SPHERE), sqrt(0.75)), "linear / tip / sphere values")
	b.falloff = 0.0
	check(b.weight(99.9) == 1.0, "falloff 0 = hard edge")
	var d := b.to_dict()
	var b2 := Brush.new()
	b2.from_dict(d)
	check(b2.to_dict() == d, "settings round trip")
	b2.from_dict({"radius": 9999, "strength": -1})
	check(b2.radius == 9999.0 and b2.strength == 0.0, "UF-1: a typed size stays; strength in 0..1 from a file")


func test_dab_spacing() -> void:
	print("dab spacing")
	var b := Brush.new()
	b.radius = 40.0  # step 10 m
	var dabs: Array = b.begin(Vector2.ZERO)
	var last := 0.0
	for x: float in [3.0, 7.0, 18.0, 18.0, 41.0]:  # the mouse in uneven moves
		dabs.append_array(b.dabs_along(Vector2(last, 0), Vector2(x, 0)))
		last = x
	var xs: Array = dabs.map(func(v: Vector2) -> float: return snappedf(v.x, 0.001))
	check(xs == [0.0, 10.0, 20.0, 30.0, 40.0], "dabs every 10 m along the whole path, not per event (%s)" % [xs])
	var r := Brush.dabs_on_segment(Vector2.ZERO, Vector2(0, 5), 10.0, 7.0)
	check((r[0] as Array).size() == 1 and (r[0][0] as Vector2).is_equal_approx(Vector2(0, 3)) and is_equal_approx(r[1], 2.0),
		"carry: the next dab 3 m in, 2 m carried")


func test_tiles_in() -> void:
	print("tiles_in")
	var o := Vector2(-12288, 4096)
	check(Brush.tiles_in(Rect2(o + Vector2(10, 10), Vector2(20, 20)), o) == [Vector2i(0, 0)], "one tile")
	check(Brush.tiles_in(Rect2(o + Vector2(500, 600), Vector2(30, 30)), o) == [Vector2i(0, 1), Vector2i(1, 1)], "across a border")
	check(Brush.tiles_in(Rect2(o + Vector2(-5, -5), Vector2(10, 10)), o).size() == 4, "corner: four tiles (negative ones too)")


func test_npy_header() -> void:
	print("npy header")
	var h := TileStore.npy_header_f32(256, 256)
	check(h.size() % 64 == 0 and h[0] == 0x93 and h[h.size() - 1] == 10, "64-byte aligned, ends with a newline (%d)" % h.size())


# --- fixtures --------------------------------------------------------------------------------

## A copy of hm_island's project files (no sculpt) under build/f1_test/proj.jc3proj.
func copy_project() -> String:
	var src := ws.path_join("projects/hm_island.jc3proj")
	var dst := tmp.path_join("proj.jc3proj")
	_rmtree(dst)
	for rel in ["project.json", "layers/island/layer.json", "layers/island/entities.json", "layers/island/heightmap.png"]:
		DirAccess.make_dir_recursive_absolute(dst.path_join(rel).get_base_dir())
		DirAccess.copy_absolute(src.path_join(rel), dst.path_join(rel))
	return dst


func _rmtree(d: String) -> void:
	if not DirAccess.dir_exists_absolute(d):
		return
	for f in DirAccess.get_files_at(d):
		DirAccess.remove_absolute(d.path_join(f))
	for s in DirAccess.get_directories_at(d):
		_rmtree(d.path_join(s))
	DirAccess.remove_absolute(d)


func export_heights(proj: String, bdir: String) -> HeightSource:
	print("heightsrc.py export")
	var out: Array = []
	var code := OS.execute("python", [ws.path_join("tools/editor/heightsrc.py"), "export", proj, "--out", bdir, "--json"], out, true)
	var res = JSON.parse_string("".join(PackedStringArray(out)).strip_edges().get_slice("\n", 0))
	check(code == 0 and res is Dictionary and res.get("ok", false) and (res["layers"] as Dictionary).has(ISLAND),
		"export ran (%s)" % [res])
	var hs := HeightSource.load_layer(bdir, ISLAND)
	check(hs != null and hs.cols == 2049 and hs.rows == 2049, "export read back: 2049 x 2049 nodes")
	return hs


func channel(doc: Document, proj: String, bdir: String) -> HeightChannel:
	doc.tiles.clear()
	var ch := HeightChannel.new()
	ch.setup(doc, ISLAND, proj, bdir)
	return ch


func stroke(doc: Document, ch: HeightChannel, path: Array, b: Brush, mods: Dictionary = {}) -> Command:
	ch.begin_stroke(mods, path[0])
	var dabs: Array = b.begin(path[0])
	for i in range(1, path.size()):
		dabs.append_array(b.dabs_along(path[i - 1], path[i]))
	for d: Vector2 in dabs:
		ch.dab(d, b)
	var cmd := ch.end_stroke()
	if cmd != null:
		doc.execute(cmd)
	return cmd


func tile_bytes(st: TileStore) -> Dictionary:
	var out := {}
	for t in st.tiles:
		out[t] = (st.tiles[t] as PackedFloat32Array).to_byte_array()
	return out


# --- store, channel, command -----------------------------------------------------------------

func test_height_source(hs: HeightSource) -> void:
	print("height source")
	if hs == null:
		return
	# hm_island: the summit lies well inside; the border is the old seabed (fade weight 0)
	var top := -1e9
	for i in range(0, hs.source.size(), 97):
		top = maxf(top, hs.source[i])
	check(top > 600.0 and top < 800.0, "source peak %.0f m (the 755 m mountain)" % top)
	check(hs.fade_weight(Vector2i(0, 1000)) == 0.0 and hs.fade_weight(Vector2i(1024, 1024)) == 1.0, "fade weight 0 at the border, 1 inside")
	var n := Vector2i(0, 1024)  # on the west border, deep water
	check(is_equal_approx(hs.composite(n, 0.0), hs.floor_at(n)), "the border fades to the old ground")


func test_stroke_undo(doc: Document, proj: String, bdir: String) -> void:
	print("stroke + undo / redo")
	var ch := channel(doc, proj, bdir)
	var o := ch.store.origin
	var b := Brush.new()
	b.radius = 60.0
	b.strength = 1.0
	var cmd := stroke(doc, ch, [o + Vector2(1500, 1290), o + Vector2(1560, 1330)], b)
	check(cmd is TileStroke, "a stroke = one TileStroke")
	if not (cmd is TileStroke):
		return
	var ts: TileStroke = cmd
	check(ts.tiles() == [Vector2i(2, 2), Vector2i(3, 2)] or ts.tiles() == [Vector2i(3, 2), Vector2i(2, 2)],
		"exactly the two tiles under the stroke (%s)" % [ts.tiles()])
	check(ch.delta_at(o + Vector2(1500, 1290)) > 0.4, "raised under the press (%.2f m)" % ch.delta_at(o + Vector2(1500, 1290)))
	check(ch.delta_at(o + Vector2(1500, 1700)) == 0.0, "nothing outside the circle")
	check(ts.cost_bytes() > 0 and ts.cost_bytes() < 2 * 2 * TileStore.N * 4, "compressed cost %d bytes" % ts.cost_bytes())
	var after := tile_bytes(ch.store)
	var scope := doc.scope_of(ISLAND)
	check(doc.undo(scope), "undo")
	check(ch.store.tiles.is_empty() and ch.store.sample(ch.store.node_of(o + Vector2(1500, 1290))) == 0.0, "undo removes the new tiles")
	check(doc.redo(scope), "redo")
	check(tile_bytes(ch.store) == after, "redo restores the same bytes")
	stroke(doc, ch, [o + Vector2(1500, 1290)], b, {"shift": true})
	check(is_equal_approx(ch.delta_at(o + Vector2(1500, 1290)), (after_sample(after, ch, o + Vector2(1500, 1290)) - 0.5)),
		"Shift lowers by strength x 0.5 m per dab")
	var two := tile_bytes(ch.store)
	doc.undo(scope)
	check(tile_bytes(ch.store) == after, "undo of the second stroke = the first stroke's bytes")
	doc.redo(scope)
	check(tile_bytes(ch.store) == two, "redo again byte-exact")


func after_sample(bytes: Dictionary, ch: HeightChannel, w: Vector2) -> float:
	var n := ch.store.node_of(w)
	var t := TileStore.tile_of_node(n)
	var a: PackedFloat32Array = (bytes[t] as PackedByteArray).to_float32_array()
	return a[(n.y - t.y * 256) * 256 + n.x - t.x * 256]


func test_save_load(doc: Document, proj: String, bdir: String) -> void:
	print("save / load")
	var ch := channel(doc, proj, bdir)
	var o := ch.store.origin
	var b := Brush.new()
	b.radius = 30.0
	b.strength = 1.0
	stroke(doc, ch, [o + Vector2(2600, 1800)], b)  # tile (5, 3)
	var sd := proj.path_join("layers/island/sculpt")
	check(JC3ProjLoader.new().save_project(doc, proj) == OK, "project saved")
	check(DirAccess.get_files_at(sd) == PackedStringArray(["5_3.npy"]), "only the touched tile written (%s)" % [DirAccess.get_files_at(sd)])
	var mem := tile_bytes(ch.store)
	var doc2 := JC3ProjLoader.new().load_project(proj)
	var ch2 := channel(doc2, proj, bdir)
	check(ch2.store.tiles.is_empty(), "tiles load lazily")
	check(is_equal_approx(ch2.delta_at(o + Vector2(2600, 1800)), ch.delta_at(o + Vector2(2600, 1800))), "read back on first use")
	check(tile_bytes(ch2.store) == mem, "byte-exact round trip")
	var out: Array = []
	var code := OS.execute("python", [ws.path_join("tools/re/terrain_sculpt.py"), "check", sd], out, true)
	check(code == 0 and "SCULPT OK (1 tiles)" in "".join(PackedStringArray(out)), "the builder accepts the tile (%s)" % "".join(PackedStringArray(out)).strip_edges())
	# undo back to nothing and save: the file goes away
	doc.undo(doc.scope_of(ISLAND))
	JC3ProjLoader.new().save_project(doc, proj)
	check(DirAccess.get_files_at(sd).is_empty(), "an all-zero tile is deleted on save")


func test_modes(doc: Document, proj: String, bdir: String) -> void:
	print("modes")
	var ch := channel(doc, proj, bdir)
	var o := ch.store.origin
	var b := Brush.new()
	b.radius = 40.0
	b.strength = 1.0
	b.falloff = 0.0
	var p := o + Vector2(2000, 2000)
	# flatten to a picked height
	var target := ch.pick_target(p + Vector2(300, 0))
	ch.mode = HeightChannel.Mode.FLATTEN
	for i in 12:
		stroke(doc, ch, [p], b)
	check(absf(ch.height_at(p) - target) < 0.05 and absf(ch.height_at(p + Vector2(20, 0)) - target) < 0.05,
		"flatten reaches the picked height %.1f m (%.2f)" % [target, ch.height_at(p)])
	# smooth (Ctrl in any mode) lowers a spike
	ch.mode = HeightChannel.Mode.RAISE
	var b2 := Brush.new()
	b2.radius = 1.5  # one node: a spike the 3x3 blur sees
	b2.strength = 1.0
	b2.falloff = 0.0
	var q := o + Vector2(1000, 2600)
	for i in 20:
		stroke(doc, ch, [q], b2)
	var spike := ch.delta_at(q)
	var b3 := Brush.new()
	b3.radius = 30.0
	b3.strength = 1.0
	stroke(doc, ch, [q], b3, {"ctrl": true})
	check(spike > 5.0 and ch.delta_at(q) < spike * 0.8, "Ctrl smooths a spike (%.1f → %.1f m)" % [spike, ch.delta_at(q)])
	# noise: deterministic per position, deepens with repeated dabs
	ch.mode = HeightChannel.Mode.NOISE
	var r := o + Vector2(3000, 1000)
	stroke(doc, ch, [r], b)
	var n1 := ch.delta_at(r + Vector2(10, 10))
	stroke(doc, ch, [r], b)
	check(n1 != 0.0 and is_equal_approx(ch.delta_at(r + Vector2(10, 10)), 2 * n1), "noise: the same pattern twice = twice as deep")
	# world limits
	ch.mode = HeightChannel.Mode.FLATTEN
	ch.flatten_target = 5000.0
	stroke(doc, ch, [o + Vector2(1200, 1200)], b)
	check(ch.height_at(o + Vector2(1200, 1200)) <= 3200.0 + 1e-3, "heights stay under the world's 3,200 m")
	ch.flatten_target = NAN
	check(ch.readout(o + Vector2(1200, 1200)).begins_with("height ") and "slope" in ch.readout(o + Vector2(1200, 1200)), "readout")


func test_cancel(doc: Document, proj: String, bdir: String) -> void:
	print("Esc mid-stroke")
	var ch := channel(doc, proj, bdir)
	var o := ch.store.origin
	var b := Brush.new()
	b.radius = 50.0
	stroke(doc, ch, [o + Vector2(800, 800)], b)
	var before := tile_bytes(ch.store)
	ch.begin_stroke({}, o + Vector2(820, 800))
	ch.dab(o + Vector2(820, 800), b)
	ch.dab(o + Vector2(1300, 800), b)  # into a new tile
	ch.cancel_stroke()
	check(tile_bytes(ch.store) == before, "cancel restores every touched tile, new tiles removed")
	check(ch.end_stroke() == null, "no command after a cancel")


func test_locked(doc: Document, proj: String) -> void:
	print("locked areas")
	var lb := tmp.path_join("lockbuild/work/heightmap")
	DirAccess.make_dir_recursive_absolute(lb)
	var img := Image.create(2049, 2049, false, Image.FORMAT_L8)
	img.fill(Color8(0, 0, 0))
	img.set_pixel(1000, 500, Color8(1, 1, 1))
	img.set_pixel(1001, 500, Color8(6, 6, 6))
	img.save_png(lb.path_join("locked.png"))
	var f := FileAccess.open(lb.path_join("locked.json"), FileAccess.WRITE)
	f.store_string(JSON.stringify({"m_per_px": 2.0}))
	f.close()
	doc.tiles.clear()
	var ch := HeightChannel.new()
	ch.setup(doc, ISLAND, proj, tmp.path_join("lockbuild"))
	var o := ch.store.origin
	check(ch.locked_at(o + Vector2(2000, 1000)) == 1 and ch.locked_at(o + Vector2(2002, 1000)) == 6 and ch.locked_at(o + Vector2(1990, 1000)) == 0,
		"flags read from locked.png at 2 m (row 0 = Z min)")
	check("pad" in ch.readout(o + Vector2(2000, 1000)) or "no height export" in ch.readout(o + Vector2(2000, 1000)), "readout names the pad")


func test_benchmark(doc: Document, proj: String, bdir: String) -> void:
	print("benchmark (brush-design §2.3)")
	var ch := channel(doc, proj, bdir)
	var o := ch.store.origin
	var b := Brush.new()
	b.radius = 256.0
	b.strength = 0.3
	ch.begin_stroke({}, o + Vector2(2048, 2048))
	ch.dab(o + Vector2(2048, 2048), b)  # warm up: tiles created, LUT
	var n := 10
	var ms := INF
	var t0 := 0
	for batch in 5:  # best of five batches: other processes on the machine only ever make a batch slower
		t0 = Time.get_ticks_usec()
		for i in n:
			ch.dab(o + Vector2(2048 + i * 8, 2048), b)
		ms = minf(ms, (Time.get_ticks_usec() - t0) / 1000.0 / n)
	ch.cancel_stroke()
	# load-tolerant (parallel test runs share the CPU): over the 5 ms budget only warns; a real regression (3x) fails
	if ms > 5.0 and ms <= 15.0:
		print("  WARN raise dab at 256 m radius: %.2f ms (budget 5 ms; machine busy?)" % ms)
	check(ms <= 15.0, "raise dab at 256 m radius: %.2f ms (budget 5 ms, fails above 15)" % ms)
	b.radius = 128.0
	ch.begin_stroke({"ctrl": true}, o + Vector2(2048, 2048))
	t0 = Time.get_ticks_usec()
	for i in n:
		ch.dab(o + Vector2(2048 + i * 8, 2048), b)
	print("    smooth dab at 128 m: %.2f ms (capped radius; brush-design §2.3)" % ((Time.get_ticks_usec() - t0) / 1000.0 / n))
	ch.cancel_stroke()
