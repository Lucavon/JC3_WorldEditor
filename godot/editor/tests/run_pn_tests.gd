extends SceneTree
## PN tests: what is painted grows, and where it cannot the brush says so (SurfaceChannel.blocked_at / blocked_under, BrushTool.blocked_tag, the
## callout after a stroke, the overlay's lines, the values the "Grows by itself" setting puts in force). Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_pn_tests.gd
## Exit code 0 = all passed. Writes only build/pn_test/. The ground is made here: flat at 20 m, a 60° slope from x 1500 m, sea from x 3000 m.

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
	tmp = ws.path_join("build/pn_test")
	var s := scene()
	await process_frame
	test_no_layer(s)
	test_grows(s)
	await test_steep(s)
	test_unset_values(s)
	test_erase(s)
	test_water(s)
	await test_sculpt(s)
	test_overlay(s)
	test_speed(s)
	test_values(s)
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func scene() -> Dictionary:
	var src := ws.path_join("projects/hm_island.jc3proj")
	var proj := tmp.path_join("proj.jc3proj")
	for rel in ["project.json", "layers/island/layer.json", "layers/island/entities.json", "layers/island/heightmap.png"]:
		DirAccess.make_dir_recursive_absolute(proj.path_join(rel).get_base_dir())
		DirAccess.copy_absolute(src.path_join(rel), proj.path_join(rel))
	var ctx := EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(proj)
	ctx.shortcuts = Shortcuts.new()
	ctx.messages = Messages.new()
	ctx.actions = Actions.new()
	ctx.selection = Selection.new()
	ctx.project = {"dir": proj, "build": tmp.path_join("no_build")}
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	MapCallout.install(ctx, map)
	var panel := BrushPanel.new()
	panel.cfg_path = tmp.path_join("ui.cfg")
	panel.install(ctx)
	root.add_child(panel)
	var lid: String = panel.island_layer()
	var o := Document.xz(ctx.doc.get_entity(lid).props["origin"])
	panel.prepare()
	var hs := HeightSource.new()
	hs.origin = o
	hs.cols = 2049
	hs.rows = 2049
	hs.fade = 0.0
	hs.source.resize(hs.cols * hs.rows)
	hs.floor_h.resize(hs.cols * hs.rows)
	hs.floor_h.fill(-100.0)
	var line := PackedFloat32Array()
	line.resize(hs.cols)
	for c in hs.cols:
		var x := c * TileStore.STEP
		line[c] = -20.0 if x >= 3000.0 else (20.0 if x < 1500.0 else 20.0 + minf(x - 1500.0, 400.0) * tan(deg_to_rad(60.0)))
	for r in hs.rows:
		for c in hs.cols:
			hs.source[r * hs.cols + c] = line[c]
	(panel.channel("height") as HeightChannel).src = hs
	map.focus_rect(Rect2(o + Vector2(1000, 1000), Vector2(1000, 800)))
	panel.set_active("ground")
	map.tools.set_tool_by_id("paint")
	panel.brush.radius = 60.0
	return {"ctx": ctx, "map": map, "panel": panel, "o": o, "lid": lid, "tool": map.tools.active}


func mouse(map: MapView, w: Vector2, pressed = null) -> void:
	var e: InputEvent
	if pressed == null:
		e = InputEventMouseMotion.new()
	else:
		e = InputEventMouseButton.new()
		e.button_index = MOUSE_BUTTON_LEFT
		e.pressed = pressed
	e.position = map.world_to_screen(w)
	map._gui_input(e)


func stroke(s: Dictionary, a: Vector2, b: Vector2) -> void:
	var map: MapView = s["map"]
	map.focus_rect(Rect2(s["o"] + (a + b) / 2.0 - Vector2(500, 400), Vector2(1000, 800)))
	mouse(map, s["o"] + a)
	mouse(map, s["o"] + a, true)
	mouse(map, s["o"] + b)
	mouse(map, s["o"] + b, false)


func sc(s: Dictionary) -> SurfaceChannel:
	return (s["panel"] as BrushPanel).channel("ground") as SurfaceChannel


func buttons(c: Control) -> Array:
	return c.body.find_children("*", "Button", true, false).filter(func(b: Button) -> bool: return not b.is_queued_for_deletion())


func test_no_layer(s: Dictionary) -> void:
	print("painting without a layer")
	var co := MapCallout.of(s["map"])
	stroke(s, Vector2(1000, 1000), Vector2(1050, 1000))
	check(co.is_open() and buttons(co).map(func(b: Button) -> String: return b.text) == ["Forest", "Meadow", "Rock", "More looks..."], "the click offers the usual grounds where it was made")
	if buttons(co).size() == 4:
		buttons(co)[0].pressed.emit()
	check(sc(s).paint_layers().size() == 1 and sc(s).active != "" and not co.is_open(), "one click makes the layer; the brush paints with it")


func test_grows(s: Dictionary) -> void:
	print("ground where it grows")
	var co := MapCallout.of(s["map"])
	co.close()
	stroke(s, Vector2(1000, 1000), Vector2(1100, 1000))
	check(sc(s).painted_area(sc(s).active) > 1000.0, "the stroke painted")
	check(s["tool"].blocked_tag() == "" and not co.is_open(), "no tag, no callout on flat land")


func test_steep(s: Dictionary) -> void:
	print("ground that is too steep")
	var co := MapCallout.of(s["map"])
	var doc: Document = s["ctx"].doc
	var pid := sc(s).active
	s["map"].focus_rect(Rect2(s["o"] + Vector2(1200, 650), Vector2(1000, 800)))
	mouse(s["map"], s["o"] + Vector2(1700, 1050))
	var tag: String = s["tool"].blocked_tag()
	check(tag == "No effect here: too steep (60°, this layer stops at 40°)", "the tag at the brush: " + tag)
	await process_frame
	await process_frame
	var ct: CursorTag = s["map"].get_meta("cursor_tag", null)
	check(ct != null and ct.visible and ct.label.text == tag and ct.mouse_filter == Control.MOUSE_FILTER_IGNORE, "it shows under the circle and never takes the mouse")
	check(ct != null and Rect2(Vector2.ZERO, s["map"].size).encloses(Rect2(ct.position, ct.get_combined_minimum_size())), "and stays inside the map")
	stroke(s, Vector2(1700, 1000), Vector2(1700, 1100))
	await process_frame
	await process_frame
	check(ct != null and not ct.visible, "the tag makes room for the callout")
	check(co.is_open() and "no effect here" in co.title.text, "the stroke says so where it was made: " + co.title.text)
	check("too steep" in sc(s).readout(s["o"] + Vector2(1700, 1050)), "the readout too: " + sc(s).readout(s["o"] + Vector2(1700, 1050)))
	var bs := buttons(co)
	check(bs.size() == 1 and bs[0].text == "Allow steep ground", "with the way out")
	if bs.size() == 1:
		bs[0].pressed.emit()
	check(SurfaceChannel.limit_of(doc, pid, "slope", SurfaceChannel.looks()) == Vector2(0, 90) and s["tool"].blocked_tag() == "" and not co.is_open(), "one click: it grows there now")
	doc.undo(doc.scope_of(pid))
	check(s["tool"].blocked_tag() != "", "Undo takes the change back")
	# the brush half on the slope: it paints, so nobody is stopped
	mouse(s["map"], s["o"] + Vector2(1470, 1000))
	check(s["tool"].blocked_tag() == "", "a circle that mostly grows has no tag")
	doc.set_property(pid, "height", [30.0, 50.0])
	var b := sc(s).blocked_at(s["o"] + Vector2(1000, 1000), pid, SurfaceChannel.looks())
	check(b.get("kind") == "low", "below the layer's Heights: " + str(b.get("text")))
	doc.undo(doc.scope_of(pid))


## An unset field of a paint layer shows what its look does, not zeros (Slopes 0 to 0, no trees).
func test_unset_values(s: Dictionary) -> void:
	print("what the fields of a layer show before anything is set")
	var props: Array = Schemas.props_of("paint_layer")
	var by := {}
	for d: Dictionary in props:
		by[d["name"]] = d
	for row: Array in [["forest", [0.0, 40.0], [1.0, 3200.0], 1.0], ["rock", [0.0, 90.0], [-1152.0, 3200.0], 0.0], ["custom", [0.0, 90.0], [-1152.0, 3200.0], 1.0]]:
		var value_of := func(n: String): return row[0] if n == "look" else Absent.instance
		var got := ["slope", "height", "trees", "plants"].map(func(n: String): return Schemas.value_when_unset(props, value_of, by[n]))
		check(got == [row[1], row[2], row[3], 1.0], "%s: %s" % [row[0], str(got)])


func test_erase(s: Dictionary) -> void:
	print("erasing on the steep ground")
	var map: MapView = s["map"]
	var co := MapCallout.of(map)
	co.close()
	var w: Vector2 = s["o"] + Vector2(1700, 1050)
	var before := sc(s).painted_area(sc(s).active)
	for pressed in [true, false]:
		var e := InputEventMouseButton.new()
		e.button_index = MOUSE_BUTTON_LEFT
		e.pressed = pressed
		e.shift_pressed = true
		e.position = map.world_to_screen(w)
		map._gui_input(e)
	check(sc(s).painted_area(sc(s).active) < before and not co.is_open(), "Shift erases there without a word")


func test_water(s: Dictionary) -> void:
	print("the sea")
	var co := MapCallout.of(s["map"])
	stroke(s, Vector2(3300, 1000), Vector2(3300, 1100))
	check(s["tool"].blocked_tag() == "No effect here: under water", "the tag at the brush: " + s["tool"].blocked_tag())
	check(co.is_open() and buttons(co).is_empty(), "the callout has no fix a click could make")
	co.close()
	s["map"].tools.set_tool_by_id("paint_erase")
	var ct: CursorTag = s["map"].get_meta("cursor_tag", null)
	check(ct != null and not ct.visible, "another tool: the tag is gone")
	s["map"].tools.set_tool_by_id("paint")


## An arch over the sea: the map's heights say "under water" there, the builder paints the rock on top.
func test_sculpt(s: Dictionary) -> void:
	print("sculpted ground over the sea")
	var ctx: EditorContext = s["ctx"]
	var co := MapCallout.of(s["map"])
	var at: Vector2 = s["o"] + Vector2(3300, 1050)
	var pid := sc(s).active
	var layer: BrushLayer = s["tool"].layer if s["tool"].layer != null else s["map"].layer("brush")
	layer._looks = SurfaceChannel.looks()
	layer._check_masks(sc(s), pid, 0)
	layer._masks[Vector3i(0, 6, 2)] = PackedByteArray([1])  # a tile's "no effect" lines, made before the stroke
	var st := Sculpt3dStore.of(ctx.doc, s["lid"], ctx.project.dir if ctx.project != null else "")
	var rec := {"n": 1, "tool": "extrude", "r": 12.0, "bbox": [at.x - 12.0, at.y - 60.0, at.x + 12.0, at.y + 60.0], "dabs": [[at.x, 40.0, at.y - 48.0], [at.x, 40.0, at.y + 48.0]]}
	layer._check_masks(sc(s), pid, 0)
	layer._masks[Vector3i(0, 6, 2)] = PackedByteArray([1])
	st.append(rec, true)
	check(not layer._masks.has(Vector3i(0, 6, 2)), "a sculpt stroke drops the lines of the paint under it")
	mouse(s["map"], at)
	check(s["tool"].blocked_tag() == "" and sc(s).blocked_at(at, pid, SurfaceChannel.looks()).is_empty(), "no warning on an arch over the sea: " + s["tool"].blocked_tag())
	check(s["tool"].sculpt_tag() == "Sculpted ground: grows on top, where it is flatter than 40° (the layer's Slopes)", "but where it grows: " + s["tool"].sculpt_tag())
	stroke(s, Vector2(3300, 1030), Vector2(3300, 1070))
	check(not co.is_open(), "painting it says nothing more")
	await process_frame
	await process_frame
	var ct: CursorTag = s["map"].get_meta("cursor_tag", null)
	check(ct != null and ct.visible and ct.label.text == s["tool"].sculpt_tag() and ct.label.get_theme_color("font_color") == EditorTheme.color("text"), "a plain hint, not an amber one")
	check(sc(s).blocked_at(s["o"] + Vector2(3400, 1050), pid, SurfaceChannel.looks()).get("kind") == "water", "the sea beside it is still the sea")
	st.pop(rec)
	check(s["tool"].blocked_tag() == "No effect here: under water" and s["tool"].sculpt_tag() == "", "the stroke undone: under water again")


func test_overlay(s: Dictionary) -> void:
	print("the paint on the map")
	var ch := sc(s)
	var layer: BrushLayer = s["tool"].layer if s["tool"].layer != null else s["map"].layer("brush")
	layer._looks = SurfaceChannel.looks()
	var st := ch.store_of(ch.active)
	var flat := layer._mask(ch, ch.active, st, Vector2i(1, 1))
	var steep := layer._mask(ch, ch.active, st, Vector2i(3, 1))
	check(flat.is_empty(), "ground that grows has no lines")
	check(steep.size() == BrushLayer.MASK_RES * BrushLayer.MASK_RES and steep.count(1) > 0, "steep ground has: %d of %d cells" % [steep.count(1), steep.size()])
	var im := BrushLayer._paint_texture(st, Vector2i(3, 1), null, steep).get_image()  # the lines
	var plain := BrushLayer._paint_texture(st, Vector2i(3, 1), null).get_image()
	var n := 0
	var m := 0
	for y in im.get_height():
		for x in im.get_width():
			n += 1 if im.get_pixel(x, y).a > 0.1 else 0
			m += 1 if plain.get_pixel(x, y).a > 0.1 else 0
	check(m > 0 and n > 0 and n < m / 2, "painted steep ground gets lines (%d of %d pixels)" % [n, m])
	var key := Vector3i(2, 3, 1)
	check(BrushLayer._mark_key(key) == Vector3i(-3, 3, 1) and BrushLayer._mark_key(BrushLayer._mark_key(key)) == key, "the lines have their own place in the paint's cache")


## The hover asks on every move, a stroke on every dab: it must not be felt.
func test_speed(s: Dictionary) -> void:
	var t0 := Time.get_ticks_usec()
	for i in 200:
		s["tool"].blocked(s["o"] + Vector2(1700 + i, 1000))
	var ms := (Time.get_ticks_usec() - t0) / 200000.0
	check(ms < 1.0, "one question to the ground takes %.3f ms" % ms)
	var layer: BrushLayer = s["map"].layer("brush")
	t0 = Time.get_ticks_usec()
	layer._mask(sc(s), sc(s).active, sc(s).store_of(sc(s).active), Vector2i(3, 1))
	print("  one overlay mask: %.1f ms" % ((Time.get_ticks_usec() - t0) / 1000.0))


func test_values(s: Dictionary) -> void:
	print("the values in force")
	Schemas.use_dir(ws.path_join("tools/editor/schema"))
	var doc: Document = s["ctx"].doc
	var lid: String = s["lid"]
	var pp := PropertyPanel.new()
	root.add_child(pp)
	pp.setup(doc, EntitySource.new(doc, lid))
	var val := func(f: String): return pp.editors[f]._check.button_pressed if pp.editors[f]._check != null else pp.editors[f]._current
	doc.set_property(lid, "vegetation.preset", "none")
	check(val.call("vegetation.tree_density") == 0.0 and val.call("vegetation.far_forest") == false, "nothing grows by itself: trees 0, far forest off")
	check(val.call("vegetation.near_density") == 1.0, "the plants up close keep the game's density (it holds for painted ground too)")
	doc.set_property(lid, "vegetation.preset", "dense")
	check(val.call("vegetation.tree_density") == 1.5 and val.call("vegetation.far_forest") == true, "a lot: trees 1.5")
	doc.set_property(lid, "vegetation.preset", "normal")
	check(val.call("vegetation.tree_density") == 1.0, "normal: the defaults")
