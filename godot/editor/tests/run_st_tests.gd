extends SceneTree
## ST tests: shape stamps (docs/research/ST_shape_stamps.md). Field core (distance transform, SVG silhouettes, profiles, scale-
## independent feather, rotation), the library (built-ins, import of an SVG / image / 16-bit PNG, drawn shape), and the placement
## session through the real map events (ghost follows, click drops, drag moves, handle scales, Enter commits as one undo step, Esc takes
## the ghost back, frozen refuses, the sculpt store fires `changed` for the live terrain path). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_st_tests.gd
## Exit code 0 = all passed. Writes only build/st_test/.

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
	tmp = ws.path_join("build/st_test")
	DirAccess.make_dir_recursive_absolute(tmp)
	test_edt()
	test_profiles()
	test_silhouettes()
	test_scale_invariance()
	test_radial_legacy()
	test_library()
	await test_session()
	print("\n%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)


# --- field core ----------------------------------------------------------------------------------

func test_edt() -> void:
	print("signed distance transform vs brute force")
	var w := 23
	var h := 17
	var cov := PackedFloat32Array()
	cov.resize(w * h)
	var rng := RandomNumberGenerator.new()
	rng.seed = 7
	for i in cov.size():
		cov[i] = 1.0 if rng.randf() < 0.22 else 0.0
	var px := Vector2(1.5, 0.75)
	var sdf := StampAsset.sdf_of(cov, w, h, px)
	var worst := 0.0
	for y in h:
		for x in w:
			var best_in := 1e9
			var best_out := 1e9
			for yy in h:
				for xx in w:
					var d := Vector2((x - xx) * px.x, (y - yy) * px.y).length()
					if cov[yy * w + xx] > 0.5:
						best_out = minf(best_out, d)
					else:
						best_in = minf(best_in, d)
			var half := 0.5 * minf(px.x, px.y)
			var want := (best_out - half) if cov[y * w + x] <= 0.5 else -(best_in - half)
			worst = maxf(worst, absf(want - sdf[y * w + x]))
	check(worst < 0.01, "exact anisotropic distances (worst error %.4f m)" % worst)


func test_profiles() -> void:
	print("profiles")
	for n: String in StampField.PROFILES:
		check(is_equal_approx(StampField.profile(0.0, n), 1.0) and StampField.profile(1.0, n) < 0.001, "%s: 1 at the full edge, 0 at the far end" % n)
		if n != "terrace":
			var mono := true
			var prev := 2.0
			for i in 101:
				var v := StampField.profile(i / 100.0, n)
				mono = mono and v <= prev + 1e-6
				prev = v
			check(mono, "%s falls monotonically" % n)
	check(is_equal_approx(StampField.profile(0.3, "smooth", 0.3), 1.0), "a core keeps the first share at full weight")


func spec_of(a: StampAsset, c := Vector2(200, 200), size := Vector2.ZERO) -> StampField.Spec:
	var s := StampField.Spec.new()
	s.asset = a
	s.centre = c
	s.size = size if size != Vector2.ZERO else a.size_m
	a.prepare(s.size)
	return s


func test_silhouettes() -> void:
	print("silhouettes: parametric and SVG")
	var rect := StampAsset.from_dict({"source": {"type": "param", "shape": "rect"}, "size_m": [40, 20]})
	check(is_equal_approx(rect.sdf_at(Vector2(0, 0), rect.size_m), -10.0) and is_equal_approx(rect.sdf_at(Vector2(25, 0), rect.size_m), 5.0), "rect: -10 m at the centre, +5 m beside it")
	var el := StampAsset.from_dict({"source": {"type": "param", "shape": "ellipse"}, "size_m": [40, 40]})
	check(absf(el.sdf_at(Vector2(25, 0), el.size_m) - 5.0) < 0.5 and el.sdf_at(Vector2.ZERO, el.size_m) < -15.0, "ellipse: distance near the edge")
	var hexa := StampAsset.from_dict({"source": {"type": "param", "shape": "ngon", "n": 6}, "size_m": [40, 40]})
	check(hexa.sdf_at(Vector2.ZERO, hexa.size_m) < -15.0 and hexa.sdf_at(Vector2(30, 0), hexa.size_m) > 5.0, "ngon: inside / outside")
	var svg := '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100"><rect x="20" y="20" width="60" height="60" fill="#fff"/></svg>'
	var a := StampAsset.from_dict({"source": {"type": "svg", "svg": svg}, "size_m": [100, 100]})
	a.prepare(Vector2(100, 100))
	check(a.error == "", "the SVG renders")
	var worst := 0.0
	for p in [Vector2(0, 0), Vector2(20, 5), Vector2(-25, 0), Vector2(35, 0), Vector2(-40, 10), Vector2(0, 38), Vector2(10, -29)]:
		var want := StampAsset.box_sdf(p, Vector2(60, 60))
		worst = maxf(worst, absf(a.sdf_at(p, Vector2(100, 100)) - want))
	check(worst < 0.8, "SVG square: distances within %.2f m of the exact ones" % worst)
	# the same artwork stretched to 200 x 100 m: its edge distances follow the stretch
	a.prepare(Vector2(200, 100))
	check(absf(a.sdf_at(Vector2(-60, 0), Vector2(200, 100)) - 0.0) < 1.0 and absf(a.sdf_at(Vector2(-80, 0), Vector2(200, 100)) - 20.0) < 1.2, "non-uniform scale: edge at -60 m, +20 m outside it at -80 m")
	var bad := StampAsset.from_dict({"source": {"type": "svg", "file": "nothing.svg"}})
	bad.prepare(Vector2(10, 10))
	check(bad.error != "", "a missing SVG reports an error instead of crashing")


func test_scale_invariance() -> void:
	print("the feather is in metres at any scale")
	var a := StampAsset.from_dict({"source": {"type": "param", "shape": "rect"}, "size_m": [40, 40]})
	var res: Array = []
	for size in [Vector2(40, 40), Vector2(160, 160)]:
		var s := spec_of(a, Vector2(1000, 1000), size)
		s.feather = 10.0
		var win := StampField.window(s, Vector2.ZERO, Vector2i(2048, 2048))
		var n0: Vector2i = win["n0"]
		var sz: Vector2i = win["size"]
		var w: PackedFloat32Array = win["w"]
		# weight along +x from the right edge (edge at centre.x + size.x/2): 5 m outside the edge
		var gx := int((1000.0 + size.x * 0.5 + 5.0) / 2.0) - n0.x
		var gy := 500 - n0.y
		res.append(w[gy * sz.x + gx])
	check(absf(res[0] - res[1]) < 0.01 and res[0] > 0.05 and res[0] < 0.95, "5 m outside a 40 m and a 160 m pad: weight %.3f vs %.3f" % [res[0], res[1]])
	var s2 := spec_of(a, Vector2(1001, 1001))
	s2.feather = 0.0
	var win2 := StampField.window(s2, Vector2.ZERO, Vector2i(2048, 2048))
	var soft := 0
	for i in (win2["w"] as PackedFloat32Array).size():
		var v: float = win2["w"][i]
		if v > 0.02 and v < 0.98:
			soft += 1
	check(soft > 0 and soft < 400, "feather 0 is raised to the 2 m node grid (no zero-width edge): %d soft nodes" % soft)
	var rot := spec_of(a, Vector2(1000, 1000))
	rot.yaw = deg_to_rad(30)
	var w3 := StampField.window(rot, Vector2.ZERO, Vector2i(2048, 2048))
	var full := 0
	for v: float in w3["w"]:
		if v >= 0.999:
			full += 1
	check(absf(full * 4.0 - 1600.0) < 140.0, "a 30 degree turned 40 x 40 m pad covers ~1600 m² at full weight (%d m²)" % (full * 4))


func test_radial_legacy() -> void:
	print("the four old stamps as library stamps")
	var lib := StampLibrary.new("")
	for id in ["hill", "plateau_hill", "crater", "cove"]:
		check(lib.find(id) != null, "built-in %s" % id)
	var hill := lib.find("hill")
	var s := spec_of(hill, Vector2(1000, 1000), Vector2(200, 200))
	var win := StampField.window(s, Vector2.ZERO, Vector2i(2048, 2048))
	var n0: Vector2i = win["n0"]
	var sz: Vector2i = win["size"]
	var w: PackedFloat32Array = win["w"]
	var cx := 500 - n0.x
	var cy := 500 - n0.y
	check(is_equal_approx(w[cy * sz.x + cx], 1.0), "hill: full weight at the centre")
	var t := 0.5
	check(absf(w[cy * sz.x + cx + 25] - (1.0 - smoothstep(0.0, 1.0, t))) < 0.01, "hill: smoothstep bell at half the radius")
	var crater := spec_of(lib.find("crater"), Vector2(1000, 1000), Vector2(200, 200))
	var wc := StampField.window(crater, Vector2.ZERO, Vector2i(2048, 2048))
	check(float(wc["w"][(500 - (wc["n0"] as Vector2i).y) * (wc["size"] as Vector2i).x + 500 - (wc["n0"] as Vector2i).x]) < -0.95, "crater: floor at the centre")


# --- library --------------------------------------------------------------------------------------

func test_library() -> void:
	print("library: built-ins, import, drawn shapes")
	var lib := StampLibrary.new("")
	check(lib.assets.size() >= 25 and lib.categories().has("Pads") and lib.categories().has("Hills"), "built-in set: %d stamps in %s" % [lib.assets.size(), str(lib.categories())])
	var bad := 0
	for a: StampAsset in lib.assets:
		a.prepare(a.size_m)
		var img := StampField.thumbnail(a, 32)
		if a.error != "" or img.get_width() != 32:
			bad += 1
	check(bad == 0, "every built-in prepares and has a thumbnail")
	var proj := tmp.path_join("lib.jc3proj")
	DirAccess.make_dir_recursive_absolute(proj)
	var plib := StampLibrary.new(proj)
	var err: Array = []
	var svg := tmp.path_join("lagoon_in.svg")
	var f := FileAccess.open(svg, FileAccess.WRITE)
	f.store_string('<svg xmlns="http://www.w3.org/2000/svg" width="80" height="50"><ellipse cx="40" cy="25" rx="38" ry="22" fill="#000"/></svg>')
	f.close()
	var a := plib.import_file(svg, "My Lagoon", "My stamps", false, "", err)
	check(a != null and FileAccess.file_exists(proj.path_join("stamps/my_lagoon.stamp.json")) and FileAccess.file_exists(proj.path_join("stamps/my_lagoon.svg")), "an SVG is copied into the project's stamps folder")
	check(a != null and a.kind() == StampAsset.Kind.SILHOUETTE and a.size_m == Vector2(100, 63), "auto: a filled shape is a silhouette, 100 m on the long side (%s)" % str(a.size_m if a != null else null))
	var s := spec_of(a, Vector2(300, 300))
	check(a.sdf_at(Vector2.ZERO, a.size_m) < -20.0 and a.sdf_at(Vector2(60, 0), a.size_m) > 5.0, "black fill on transparent works (alpha is the shape)")
	# a 16-bit greyscale PNG goes through the Python converter and becomes a relief
	var png16 := tmp.path_join("ramp16.png")
	var py := tmp.path_join("mk16.py")
	var pf := FileAccess.open(py, FileAccess.WRITE)
	pf.store_string("import numpy as np\nfrom PIL import Image\na=(np.tile(np.linspace(0,65535,64),(16,1))).astype('uint16')\nImage.fromarray(a).save(r'%s')\n" % png16)
	pf.close()
	OS.execute("python", [py], [], true)
	var r := plib.import_file(png16, "Ramp 16", "My stamps", false, "", err)
	check(r != null and r.source_type() == "npy" and r.kind() == StampAsset.Kind.RELIEF, "a 16-bit PNG becomes a float field and a relief stamp")
	if r != null:
		r.prepare(Vector2(64, 16))
		var lo := r.value_at(Vector2(-31, 0), Vector2(64, 16))
		var hi := r.value_at(Vector2(31, 0), Vector2(64, 16))
		check(lo < 0.03 and hi > 0.97, "full 16-bit range is kept (%.3f .. %.3f)" % [lo, hi])
	var e8 := tmp.path_join("grey8.png")
	var img := Image.create(32, 32, false, Image.FORMAT_L8)
	for y in 32:
		for x in 32:
			img.set_pixel(x, y, Color.from_hsv(0, 0, x / 31.0))
	img.save_png(e8)
	var g := plib.import_file(e8, "Grey 8", "My stamps", false, "", err)
	check(g != null and g.kind() == StampAsset.Kind.RELIEF, "an 8-bit gradient image is read as greyscale")
	var poly := plib.save_polygon([Vector2(100, 100), Vector2(160, 100), Vector2(160, 130), Vector2(130, 160), Vector2(100, 160)], "Drawn L")
	if poly != null:
		poly.prepare(poly.size_m)
	check(poly != null and poly.sdf_at(Vector2.ZERO, poly.size_m) < -5.0, "a polygon drawn on the map is saved as an SVG stamp")
	check(plib.delete(poly) and plib.find("drawn_l") == null, "a user stamp can be deleted, built-ins cannot (%s)" % str(plib.delete(plib.find("hill"))))
	check(plib.find("flat_pad") != null and plib.find("my_lagoon") != null, "project stamps and built-ins are listed together")


# --- placement session on the real map -------------------------------------------------------------

func copy_project() -> String:
	var src := ws.path_join("projects/hm_island.jc3proj")
	var dst := tmp.path_join("proj.jc3proj")
	for rel in ["project.json", "layers/island/layer.json", "layers/island/entities.json", "layers/island/heightmap.png"]:
		DirAccess.make_dir_recursive_absolute(dst.path_join(rel).get_base_dir())
		DirAccess.copy_absolute(src.path_join(rel), dst.path_join(rel))
	var sd := dst.path_join("layers/island/sculpt")
	if DirAccess.dir_exists_absolute(sd):
		for fn in DirAccess.get_files_at(sd):
			DirAccess.remove_absolute(sd.path_join(fn))
	return dst


func mouse(map: MapView, w: Vector2, pressed = null, mods: Dictionary = {}) -> void:
	var e: InputEvent
	if pressed == null:
		e = InputEventMouseMotion.new()
	else:
		e = InputEventMouseButton.new()
		e.button_index = MOUSE_BUTTON_LEFT
		e.pressed = pressed
	e.position = map.world_to_screen(w)
	e.shift_pressed = mods.get("shift", false)
	e.alt_pressed = mods.get("alt", false)
	map._gui_input(e)


func key(tool: BrushTool, map: MapView, code: Key, shift := false) -> void:
	var e := InputEventKey.new()
	e.keycode = code
	e.pressed = true
	e.shift_pressed = shift
	tool.input(map, e)


func test_session() -> void:
	print("placement session: ghost, drop, drag, handles, commit, undo, cancel")
	var proj := copy_project()
	var bdir := tmp.path_join("build")
	var out: Array = []
	var code := OS.execute("python", [ws.path_join("tools/editor/heightsrc.py"), "export", proj, "--out", bdir, "--json"], out, true)
	check(code == 0, "heightsrc.py export for the fixture")
	var ctx := EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(proj)
	ctx.doc.frozen = false
	ctx.shortcuts = Shortcuts.new()
	ctx.project = {"dir": proj, "build": bdir}
	ctx.selection = Selection.new()
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	ctx.tools = map.tools
	var panel := BrushPanel.new()
	panel.cfg_path = tmp.path_join("ui.cfg")
	DirAccess.remove_absolute(panel.cfg_path)
	DirAccess.remove_absolute(panel.cfg_path.get_base_dir().path_join("tool_settings.cfg"))  # UI-3: the declared tool settings live next to it
	panel.install(ctx)
	root.add_child(panel)
	var lid: String = ctx.doc.ids_of_kind("layer")[0]
	var o := Document.xz(ctx.doc.get_entity(lid).props["origin"])
	map.focus_rect(Rect2(o + Vector2(1000, 1000), Vector2(1200, 1000)))
	panel.set_active("height")
	panel.prepare()
	await process_frame
	var hc := panel.channel("height") as HeightChannel
	hc.mode = HeightChannel.Mode.STAMP
	map.tools.set_tool_by_id("stamp")  # UI-4: the Terrain mode's Stamp tool
	var st: StampSession = panel.stamp
	var doc: Document = ctx.doc
	var scope := doc.scope_of(lid)
	var tool: BrushTool = panel.tool
	var c: Vector2 = o + Vector2(1400, 1500)
	var changes := [0]
	hc.store.changed.connect(func(_r: Rect2) -> void: changes[0] += 1)
	# nothing picked: a click does nothing
	mouse(map, c, true)
	mouse(map, c, false)
	check(not doc.can_undo(scope) and not st.placed, "no stamp picked: a click changes nothing")
	st.set_asset(panel.stamps.find("flat_pad"), hc)
	st.spec.size = Vector2(40, 40)
	st.spec.feather = 8.0
	mouse(map, c + Vector2(30, 30), null)
	check(not st.placed and st.spec.centre.distance_to(c + Vector2(30, 30)) < 1.0, "the ghost follows the cursor before it is dropped")
	var h_before := hc.height_at(c)
	mouse(map, c, true)
	check(st.placed and hc.height_at(c) == h_before and not doc.can_undo(scope), "a click drops the ghost and writes nothing")
	mouse(map, c + Vector2(20, 0), null)
	check(st.spec.centre.distance_to(c + Vector2(20, 0)) < 1.0, "dragging with the button held moves it (the open finding: the stamp was not draggable)")
	mouse(map, c + Vector2(20, 0), false)
	check(st.placed and not doc.can_undo(scope), "release leaves the ghost to adjust")
	var cen := st.spec.centre
	# scale with the east edge handle
	var e1 := map.screen_to_world((st._handles(map)["e1"] as Vector2))
	mouse(map, e1, true)
	mouse(map, e1 + Vector2(10, 0), null)
	mouse(map, e1 + Vector2(10, 0), false)
	check(absf(st.spec.size.x - 60.0) < 1.5 and absf(st.spec.size.y - 40.0) < 0.1, "the edge handle scales one axis only: %s" % str(st.spec.size))
	check(st.spec.centre.distance_to(cen) < 0.01, "scaling keeps the centre")
	# rotate by key
	key(tool, map, KEY_E)
	check(absf(rad_to_deg(st.spec.yaw) - 15.0) < 0.01, "E turns the ghost 15 degrees")
	# Esc takes the ghost back
	key(tool, map, KEY_ESCAPE)
	check(not st.placed and not doc.can_undo(scope), "Esc takes the ghost back, nothing written")
	# commit a level pad: Enter writes one undo step, the ground under the centre becomes the median
	mouse(map, c, true)
	mouse(map, c, false)
	st.spec.size = Vector2(40, 40)
	st.spec.yaw = 0.0
	st.touch()
	var nodes_before: int = changes[0]
	key(tool, map, KEY_ENTER)
	check(doc.can_undo(scope) and changes[0] > nodes_before, "Enter commits: one undo step, and the sculpt store announced the change (live terrain listens to it)")
	var target := hc.height_at(c)
	var flat := true
	for p in [Vector2(-12, -12), Vector2(12, -12), Vector2(-12, 12), Vector2(12, 12), Vector2(0, 0)]:
		flat = flat and absf(hc.height_at(c + p) - target) < 0.05
	check(flat, "the pad is flat at %.2f m over the 40 m square" % target)
	var far := hc.height_at(c + Vector2(80, 0))
	doc.undo(scope)
	check(absf(hc.height_at(c) - h_before) < 0.001 and hc.height_at(c + Vector2(80, 0)) == far, "undo takes the ground back, byte for byte at the sample")
	check(not st.placed, "after the commit the ghost is gone (the stamp stays picked)")
	doc.redo(scope)
	doc.undo(scope)
	# add mode with an SVG: a hill-shaped lagoon cut, scaled, one step
	var lag := panel.stamps.find("lagoon")
	st.set_asset(lag, hc)
	st.spec.mode = "add"
	st.spec.amount = -8.0
	st.spec.size = lag.size_m * 1.5
	lag.prepare(st.spec.size)
	mouse(map, c, true)
	mouse(map, c, false)
	var h0 := hc.height_at(c)
	key(tool, map, KEY_ENTER, true)
	check(hc.height_at(c) < h0 - 6.0 and st.placed, "Shift+Enter commits and keeps the ghost: %.1f m at the centre" % (hc.height_at(c) - h0))
	doc.undo(scope)
	check(absf(hc.height_at(c) - h0) < 0.001, "undo of the SVG stamp")
	# frozen refuses
	doc.frozen = true
	st.cancel()
	var refused := [0]
	doc.bus.edit_refused.connect(func(_w: String) -> void: refused[0] += 1)
	mouse(map, c, true)
	mouse(map, c, false)
	check(refused[0] == 1 and not st.placed, "a frozen project refuses the stamp")
	doc.frozen = false
	# the draw-a-shape tool
	var n_before := panel.stamps.assets.size()
	tool.begin_shape_draw()
	for p in [Vector2(0, 0), Vector2(60, 0), Vector2(60, 40), Vector2(0, 40)]:
		mouse(map, c + p, true)
		mouse(map, c + p, false)
	key(tool, map, KEY_ENTER)
	check(panel.stamps.assets.size() == n_before + 1, "New from map: four clicks and Enter save a shape stamp")
	# sweep: Reset sculpt clears every tile in one undo step
	st.set_asset(panel.stamps.find("flat_pad"), hc)
	st.spec.centre = c
	st.placed = true
	st.targets = {"height": true, "ground": false, "scatter": false}
	tool.stamp_commit(false)
	var stamped := hc.height_at(c)
	var rcmd := hc.reset_sculpt()
	if rcmd != null:
		doc.execute(rcmd)
	check(rcmd != null and absf(hc.height_at(c) - h_before) < 0.001, "Reset sculpt puts the whole island back (%.2f -> %.2f)" % [stamped, hc.height_at(c)])
	doc.undo(scope)
	check(absf(hc.height_at(c) - stamped) < 0.001, "...and one undo brings the sculpt back")
	doc.undo(scope)
	# ST-7: Fit to selection on a pad entity
	var pad_id := doc.add_entity("pad", lid, {"name": "yard", "pos": [c.x - o.x + 500.0, 0.0, c.y - o.y], "size": [30, 20], "yaw": 0.0})
	ctx.selection.set_primary(pad_id)
	st.set_asset(panel.stamps.find("flat_pad"), hc)
	check(panel.tool_of("stamp").panel_actions().has("stamp.fit_selection") and panel.tool_of("stamp").panel_actions().has("stamp.make_pad"),
		"UI-4: Fit to selection and Make this a Pad are the Stamp tool's panel actions")
	if true:  # (StampActions: the actions' code)
		StampActions.fit_selection(panel)
		check(st.placed and absf(st.spec.size.x - 36.0) < 0.5 and absf(st.spec.size.y - 26.0) < 0.5 and st.spec.mode == "level", "Fit to selection: a level stamp 3 m bigger than the pad's footprint (%s)" % str(st.spec.size))
		check(st.spec.centre.distance_to(doc.world_pos(pad_id)) < 0.5, "...centred on it")
		st.cancel()
	# ST-6: "Make this a Pad" turns a round ghost into a pad entity with the same outline
	st.set_asset(panel.stamps.find("round_pad"), hc)
	st.spec.centre = c + Vector2(100, 100)
	st.spec.size = Vector2(50, 30)
	st.spec.yaw = deg_to_rad(40)
	st.placed = true
	var pads_before: int = doc.ids_of_kind("pad").size()
	StampActions.make_pad(panel)
	var pads := doc.ids_of_kind("pad")
	check(pads.size() == pads_before + 1, "Make this a Pad adds a pad entity")
	var pid: String = pads[pads.size() - 1]
	check(str(doc.get_prop(pid, "shape")) == "ellipse" and doc.get_prop(pid, "size") == [50.0, 30.0], "...with the ellipse shape and the stamp's size")
	var poly := PadLayer.corners(doc, pid)
	var ok := poly.size() == 48
	var long_axis := Vector2(cos(deg_to_rad(40)), sin(deg_to_rad(40)))
	var reach := 0.0
	for pt: Vector2 in poly:
		reach = maxf(reach, absf((pt - doc.world_pos(pid)).dot(long_axis)))
	check(ok and absf(reach - 25.0) < 0.6, "...whose outline is turned like the ghost (long half axis %.1f m along its heading)" % reach)
	doc.undo(scope)
	# ST-4: the same shape paints the ground (and with Height ticked too: ONE undo step) and scatters
	var sc := panel.channel("ground") as SurfaceChannel
	sc.add_layer("meadow")
	var gstore := sc.store_of(sc.active)
	st.set_asset(panel.stamps.find("flat_pad"), hc)
	st.spec.size = Vector2(40, 40)
	st.spec.feather = 6.0
	st.spec.centre = c + Vector2(300, 0)
	st.placed = true
	st.targets = {"height": false, "ground": true, "scatter": false}
	tool.stamp_commit(false)
	check(gstore.sample(gstore.node_of(c + Vector2(300, 0))) == 255.0 and gstore.sample(gstore.node_of(c + Vector2(300, 60))) == 0.0, "ground stamp: full share inside the pad, none far away")
	var edge_v := gstore.sample(gstore.node_of(c + Vector2(300 + 22, 0)))
	check(edge_v > 0.0 and edge_v < 255.0, "ground stamp: the feather is a soft edge (%d / 255 two metres out)" % int(edge_v))
	doc.undo(scope)
	check(gstore.sample(gstore.node_of(c + Vector2(300, 0))) == 0.0, "ground stamp: undo clears it")
	st.spec.centre = c + Vector2(300, 100)
	st.placed = true
	st.targets = {"height": true, "ground": true, "scatter": false}
	var hh := hc.height_at(c + Vector2(300, 100))
	tool.stamp_commit(false)
	check(gstore.sample(gstore.node_of(c + Vector2(300, 100))) == 255.0, "height + ground in one commit")
	doc.undo(scope)
	check(gstore.sample(gstore.node_of(c + Vector2(300, 100))) == 0.0 and absf(hc.height_at(c + Vector2(300, 100)) - hh) < 0.001, "...and ONE undo takes both back")
	var sch := ScatterChannel.new()  # the Scatter tab is installed by the shell (ScatterOptions.install): register one by hand
	panel.register_channel("scatter", "Scatter", sch, func(_b: VBoxContainer, _p) -> void: pass)
	panel.set_active("height")
	if sch != null:
		sch.doc = doc
		sch.layer = lid
		sch.set_id = ScatterChannel.new_set(doc, lid, c, [{"asset": "models/test/rock_a.rbm", "weight": 1.0}])
		var gs := doc.get_entity(sch.set_id).props["scatter"] as Dictionary
		gs["density"] = 4.0
		var before_n := sch.members().size()
		st.spec.centre = c + Vector2(300, -200)
		st.spec.size = Vector2(60, 60)
		st.placed = true
		st.targets = {"height": false, "ground": false, "scatter": true}
		tool.stamp_commit(false)
		var added := sch.members().size() - before_n
		check(added > 100 and added < 200, "scatter stamp: ~4 per 100 m² over a 60 x 60 m shape plus its feather (%d members)" % added)
		var inside := true
		for id: String in sch.members():
			inside = inside and doc.world_pos(id).distance_to(c + Vector2(300, -200)) < 60.0
		check(inside, "all members lie on the stamp")
	map.queue_free()
	panel.queue_free()
