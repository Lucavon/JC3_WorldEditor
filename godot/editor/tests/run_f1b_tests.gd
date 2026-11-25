extends SceneTree
## F1b brush tool tests (ui/panels/brush_panel.gd, ui/map/tools/brush_tool.gd, ui/map/layers/brush_layer.gd,
## core/channels/height_relief.gd). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_f1b_tests.gd
## Exit code 0 = all passed. Writes only build/f1b_test/ (a copy of hm_island's project files, a heightsrc export, a fixture
## locked.png). The map is driven through MapView._gui_input with real mouse / key events.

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
	tmp = ws.path_join("build/f1b_test")
	var proj := copy_project()
	var bdir := tmp.path_join("build")
	if not make_build_fixture(proj, bdir):
		EditorTeardown.run()
		quit(1)
		return
	var s := scene(proj, bdir)
	await process_frame
	test_tool_switch(s)
	test_stroke(s)
	test_escape(s)
	test_keys(s)
	test_alt_pick(s)
	test_relief(s)
	await test_visible_only(s)
	test_hatch(s)
	test_save_load(s, proj, bdir)
	test_benchmark(s)
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


# --- fixtures --------------------------------------------------------------------------------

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
	for sub in DirAccess.get_directories_at(d):
		_rmtree(d.path_join(sub))
	DirAccess.remove_absolute(d)


## The height export (heightsrc.py) and a locked.png with one pad square at layer-local (2000..2040, 1000..1040) m.
func make_build_fixture(proj: String, bdir: String) -> bool:
	var out: Array = []
	var code := OS.execute("python", [ws.path_join("tools/editor/heightsrc.py"), "export", proj, "--out", bdir, "--json"], out, true)
	check(code == 0, "heightsrc.py export for the fixture build")
	var lb := bdir.path_join("work/heightmap")
	DirAccess.make_dir_recursive_absolute(lb)
	var img := Image.create(2049, 2049, false, Image.FORMAT_L8)
	img.fill(Color8(0, 0, 0))
	img.fill_rect(Rect2i(1000, 500, 20, 20), Color8(1, 1, 1))
	img.save_png(lb.path_join("locked.png"))
	var f := FileAccess.open(lb.path_join("locked.json"), FileAccess.WRITE)
	f.store_string(JSON.stringify({"m_per_px": 2.0}))
	f.close()
	return code == 0


## Map + panel as the shell wires them (no shell window: the panel's tab parts are skipped).
func scene(proj: String, bdir: String) -> Dictionary:
	var ctx := EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(proj)
	ctx.shortcuts = Shortcuts.new()
	ctx.project = {"dir": proj, "build": bdir}
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	var panel := BrushPanel.new()
	panel.cfg_path = tmp.path_join("ui.cfg")
	if FileAccess.file_exists(panel.cfg_path):
		DirAccess.remove_absolute(panel.cfg_path)
		DirAccess.remove_absolute(panel.cfg_path.get_base_dir().path_join("tool_settings.cfg"))  # UI-3: the declared tool settings live next to it
	panel.install(ctx)
	root.add_child(panel)
	var o := Document.xz(ctx.doc.get_entity(ISLAND).props["origin"])
	map.focus_rect(Rect2(o + Vector2(1000, 1000), Vector2(1000, 800)))
	return {"ctx": ctx, "map": map, "panel": panel, "o": o}


func mouse(map: MapView, w: Vector2, pressed = null, mods: Dictionary = {}) -> void:
	var e: InputEvent
	if pressed == null:
		e = InputEventMouseMotion.new()
		e.relative = Vector2(1, 0)
	else:
		e = InputEventMouseButton.new()
		e.button_index = MOUSE_BUTTON_LEFT
		e.pressed = pressed
	e.position = map.world_to_screen(w)
	e.shift_pressed = mods.get("shift", false)
	e.ctrl_pressed = mods.get("ctrl", false)
	e.alt_pressed = mods.get("alt", false)
	map._gui_input(e)


func key(map: MapView, code: Key, mods: Dictionary = {}) -> void:
	var e := InputEventKey.new()
	e.keycode = code
	e.pressed = true
	e.shift_pressed = mods.get("shift", false)
	e.ctrl_pressed = mods.get("ctrl", false)
	map._gui_input(e)


func drag(map: MapView, path: Array, mods: Dictionary = {}) -> void:
	mouse(map, path[0], null, mods)
	mouse(map, path[0], true, mods)
	for i in range(1, path.size()):
		mouse(map, path[i], null, mods)
	mouse(map, path[path.size() - 1], false, mods)


# --- tests -----------------------------------------------------------------------------------

func test_tool_switch(s: Dictionary) -> void:
	print("tool")
	var map: MapView = s["map"]
	check(s["ctx"].tools.registered_ids().has("raise"), "UI-4: the Raise tool is registered with the map's tool manager")
	map.tools.set_tool_by_id("raise")  # (keys go by mode: Shift+2, then R; this rig has no modes and Select uses R itself)
	check(map.tools.active_id() == "raise", "Raise is the active tool")
	check(s["panel"].tool.layer.show_hatch, "the hatch shows while brushing")
	check(map.mouse_default_cursor_shape == Control.CURSOR_CROSS, "cross cursor")


func test_stroke(s: Dictionary) -> void:
	print("stroke")
	var map: MapView = s["map"]
	var o: Vector2 = s["o"]
	var p: BrushPanel = s["panel"]
	var hc := p.channel("height") as HeightChannel
	p.brush.radius = 40.0
	p.brush.strength = 1.0
	var scope: String = s["ctx"].doc.scope_of(ISLAND)
	var before_undo: bool = s["ctx"].doc.can_undo(scope)
	drag(map, [o + Vector2(1300, 1300), o + Vector2(1400, 1300), o + Vector2(1450, 1350)])
	check(not p.tool.stroking, "release ends the stroke")
	check(hc.store.tiles.keys().size() == 1 and hc.store.tiles.has(Vector2i(2, 2)), "exactly tile (2, 2) changed (%s)" % [hc.store.tiles.keys()])
	check(hc.delta_at(o + Vector2(1350, 1300)) > 0.4 and hc.delta_at(o + Vector2(1300, 1500)) == 0.0, "raised along the path only")
	check(s["ctx"].doc.can_undo(scope) and not before_undo, "one undo step for the stroke")
	var lr: Rect2 = p.last_stroke
	check(lr.has_point(o + Vector2(1300, 1300)) and lr.has_point(o + Vector2(1450, 1350)) and lr.size.x < 300.0,
		"the stroke's world rect is reported (H2: the camera looks there after Sync): %s" % lr)
	s["ctx"].doc.undo(scope)
	check(hc.delta_at(o + Vector2(1350, 1300)) == 0.0, "undo removes the stroke")
	s["ctx"].doc.redo(scope)
	check(hc.delta_at(o + Vector2(1350, 1300)) > 0.4, "redo brings it back")
	# HS: a long stroke (dozens of dabs, many motion events) is still ONE History row / undo step
	var steps0: int = s["ctx"].doc.history(scope).undo_steps.size()
	var rows0: int = s["ctx"].doc.history_rows().size()
	var long_path: Array = []
	for k in 40:
		long_path.append(o + Vector2(1280.0 + k * 5.0, 1380.0 + sin(k * 0.4) * 20.0))
	drag(map, long_path)
	check(s["ctx"].doc.history(scope).undo_steps.size() == steps0 + 1 and s["ctx"].doc.history_rows().size() == rows0 + 1,
		"HS: a 40-motion stroke = one undo step and one History row (not one per dab)")
	check(s["ctx"].doc.history(scope).top().label == "Sculpt stroke", "HS: ...named for what it was")
	s["ctx"].doc.undo(scope)
	check(s["ctx"].doc.history(scope).undo_steps.size() == steps0, "HS: one Ctrl+Z takes the whole stroke back")
	s["ctx"].doc.redo(scope)
	drag(map, [o + Vector2(1350, 1300)], {"shift": true})
	check(hc.delta_at(o + Vector2(1350, 1300)) < hc.delta_at(o + Vector2(1400, 1300)), "Shift lowers")
	var ro: String = p.tool_of("raise").readout(o + Vector2(1350, 1300))
	check(ro.begins_with("height ") and "delta" in ro, "UI-4: the tool's readout (shown in the status bar): %s" % ro)


func test_escape(s: Dictionary) -> void:
	print("Esc mid-stroke")
	var map: MapView = s["map"]
	var o: Vector2 = s["o"]
	var hc := (s["panel"] as BrushPanel).channel("height") as HeightChannel
	var before := {}
	for t in hc.store.tiles:
		before[t] = (hc.store.tiles[t] as PackedFloat32Array).duplicate()
	mouse(map, o + Vector2(1700, 1700), true)
	mouse(map, o + Vector2(1900, 1700))
	key(map, KEY_ESCAPE)
	check(not s["panel"].tool.stroking and map.tools.active_id() == "raise", "Esc cancels the stroke, the tool stays active")
	var same := hc.store.tiles.keys().size() == before.size()
	for t in before:
		same = same and hc.store.tiles.has(t) and hc.store.tiles[t] == before[t]
	check(same, "every touched tile restored")
	mouse(map, o + Vector2(1900, 1700), false)
	key(map, KEY_ESCAPE)
	check(map.tools.active_id() == "raise", "UI-4: Esc again never changes the tool (plan rule 12)")


func test_keys(s: Dictionary) -> void:
	print("keys")
	var map: MapView = s["map"]
	var b: Brush = s["panel"].brush
	var bp: ToolProps = s["panel"].brush_props()  # UI-3: the declared Brush set is the source; `brush` follows it
	bp.apply("size", 80.0)
	bp.apply("strength", 0.5)
	bp.apply("falloff", 0.5)
	key(map, KEY_BRACKETRIGHT)
	check(is_equal_approx(b.radius, 50.0), "] = 25 %% larger (%.1f)" % b.radius)
	key(map, KEY_BRACKETLEFT)
	check(is_equal_approx(b.radius, 40.0), "[ = smaller")
	key(map, KEY_BRACKETRIGHT, {"shift": true})
	check(is_equal_approx(b.strength, 0.6), "Shift+] = stronger")
	key(map, KEY_BRACKETLEFT, {"ctrl": true})
	check(is_equal_approx(b.falloff, 0.4), "Ctrl+[ = harder edge")
	var cf := ConfigFile.new()
	check(cf.load(s["panel"].tool_settings.path) == OK and is_equal_approx(float(cf.get_value("brush.terrain", "falloff", 0)), 0.4),
		"settings remembered per mode (tool_settings.cfg, set brush.terrain)")


func test_alt_pick(s: Dictionary) -> void:
	print("Alt+click")
	var p: BrushPanel = s["panel"]
	var hc := p.channel("height") as HeightChannel
	var w: Vector2 = s["o"] + Vector2(1500, 1600)
	var before := {}
	for t in hc.store.tiles:
		before[t] = (hc.store.tiles[t] as PackedFloat32Array).duplicate()
	mouse(s["map"], w, true, {"alt": true})
	mouse(s["map"], w, false, {"alt": true})
	check(is_equal_approx(hc.flatten_target, hc.height_at(w)) and "Picked height" in p.info(), "Alt+click picks the flatten height (%.1f m): %s" % [hc.flatten_target, p.info()])
	var same := hc.store.tiles.size() == before.size()
	for t in before:
		same = same and hc.store.tiles.has(t) and hc.store.tiles[t] == before[t]
	check(same and not p.tool.stroking, "Alt+click paints nothing")


func test_relief(s: Dictionary) -> void:
	print("relief")
	var p: BrushPanel = s["panel"]
	var rel := HeightRelief.new(p.channel("height") as HeightChannel)
	rel.mark_all()
	var done := rel.update(1 << 30)
	check(done.has(Vector2i(2, 2)) and rel.pending() == 0, "relief tiles for the sculpted tile")
	var img: Image = rel.images[Vector2i(2, 2)]
	check(img.get_width() == HeightRelief.RES and img.get_pixel(64, 64).a > 0.9, "4 m RGBA, opaque on land")
	check(HeightRelief.shade(-200.0, 0, 0, 25).a < 0.1 and HeightRelief.shade(100.0, 0, 0, 0).a == 1.0, "deep sea fades out, land is opaque")
	check(HeightRelief.shade(0.0, 0.01, 0, 25).g > 0.9, "the coastline is drawn bright")


## OP-8: only the tiles in view are shaded and given textures, and a cache over its cap drops the least recently shown.
func test_visible_only(s: Dictionary) -> void:
	print("relief textures: tiles in view only (OP-8)")
	var p: BrushPanel = s["panel"]
	var map: MapView = s["map"]
	var hc := p.channel("height") as HeightChannel
	var layer: BrushLayer = p.layer
	var o: Vector2 = s["o"]
	var far := Vector2i(6, 6)
	hc.store.tiles[far] = hc.store.tiles[Vector2i(2, 2)]  # a second sculpted tile 2 km away (the array is shared)
	layer.relief = null  # a fresh relief: every tile of the store is marked
	layer._tex.clear()
	var show := func(centre: Vector2, scale: float) -> void:
		map.scale_px = scale
		map.center = centre
		for i in 40:  # shading is budgeted per frame: wait for the tiles in view
			map.queue_redraw()
			await process_frame
	await show.call(o + Vector2(2.5 * 512, 2.5 * 512), 0.5)  # tile (2, 2) fills the view (500 x 400 m)
	var rel: HeightRelief = layer.relief
	check(rel != null and layer._tex.has(Vector2i(2, 2)) and rel.images.has(Vector2i(2, 2)), "the sculpted tile in view is shaded and has its texture")
	check(not layer._tex.has(far) and not rel.images.has(far) and rel.pending() >= 1, "a sculpted tile out of view is neither shaded nor given a texture (it waits dirty)")
	await show.call(o + Vector2(6.5 * 512, 6.5 * 512), 0.5)
	check(layer._tex.has(far) and rel.images.has(far), "panned to it: it is shaded and drawn")
	layer._tex.cap_bytes = BrushLayer.TILE_BYTES  # a cap of one tile
	await show.call(o + Vector2(4.5 * 512, 4.5 * 512), 0.1)  # both tiles in view
	check(layer._tex.size() <= 1 and layer.texture_bytes()["relief"] <= BrushLayer.TILE_BYTES, "over its cap the cache shows no more tiles than it holds (%d)" % layer._tex.size())
	check(rel.images.size() <= 1 or rel.pending() >= 1, "a dropped texture takes its image with it and the tile waits to be shaded (images %d, dirty %d)" % [rel.images.size(), rel.pending()])
	layer._tex.cap_bytes = BrushLayer.CAP_BYTES
	hc.store.tiles.erase(far)
	layer.relief = null


func test_hatch(s: Dictionary) -> void:
	print("locked hatch")
	var p: BrushPanel = s["panel"]
	var rel := HeightRelief.new(p.channel("height") as HeightChannel)
	var h := rel.hatch(Vector2i(3, 1))  # the pad square at 2000..2040, 1000..1040 m: tile (3, 1)
	check(h != null, "a hatch for the tile with the pad")
	var found := false
	if h != null:
		for py in range(120, 128):  # z 1000..1024 m of the tile's 512..1024
			for px in range(114, 128):  # x 2000..2040 m of 1536..2048
				var c := h.get_pixel(px, py)
				var want: Color = HeightRelief.HATCH[1]
				found = found or (absf(c.r - want.r) < 0.01 and absf(c.g - want.g) < 0.01 and absf(c.a - want.a) < 0.01)  # RGBA8
	check(found, "orange pad stripes where locked.png has bit 1")
	check(rel.hatch(Vector2i(4, 4)) == null, "nothing where nothing is locked")
	check(p.channel("height").locked_at(s["o"] + Vector2(2010, 1010)) == 1, "the readout's flag")


func test_save_load(s: Dictionary, proj: String, bdir: String) -> void:
	print("save / load")
	var doc: Document = s["ctx"].doc
	var hc := (s["panel"] as BrushPanel).channel("height") as HeightChannel
	var w: Vector2 = s["o"] + Vector2(1400, 1300)
	var d := hc.delta_at(w)
	check(JC3ProjLoader.new().save_project(doc, proj) == OK, "saved")
	check(DirAccess.get_files_at(proj.path_join("layers/island/sculpt")) == PackedStringArray(["2_2.npy"]), "only the touched tile written")
	var ctx2 := EditorContext.new()
	ctx2.doc = JC3ProjLoader.new().load_project(proj)
	ctx2.project = {"dir": proj, "build": bdir}
	var p2 := BrushPanel.new()
	p2.cfg_path = tmp.path_join("ui2.cfg")
	p2.setup(ctx2)
	p2.prepare()
	check(is_equal_approx((p2.channel("height") as HeightChannel).delta_at(w), d) and d > 0.0, "reopened: the hill is still there (%.2f m)" % d)
	p2.free()


func test_benchmark(s: Dictionary) -> void:
	print("benchmark: 60 dabs/s at 128 m + relief, per frame")
	var p: BrushPanel = s["panel"]
	var hc := p.channel("height") as HeightChannel
	var rel: HeightRelief = (s["panel"] as BrushPanel).layer._relief()
	var b := Brush.new()
	b.radius = 128.0
	b.strength = 0.3
	var o: Vector2 = s["o"]
	var best := INF
	for batch in 5:  # best of five: a busy machine (parallel test runs) only ever makes a batch slower
		hc.begin_stroke({}, o + Vector2(2000, 2000))
		var worst := 0.0
		for i in 30:
			var t0 := Time.get_ticks_usec()
			hc.dab(o + Vector2(2000 + i * 8, 2000 + batch * 50), b)
			rel.update(BrushLayer.BUDGET)
			worst = maxf(worst, (Time.get_ticks_usec() - t0) / 1000.0)
		hc.cancel_stroke()
		rel.update(1 << 30)
		best = minf(best, worst)
	if best >= 16.0 and best < 48.0:
		print("  WARN worst frame (dab + relief) %.2f ms over the 16 ms budget (machine busy?)" % best)
	check(best < 48.0, "worst frame (dab + relief) %.2f ms (budget 16 ms, fails above 48; best of 5 batches)" % best)
