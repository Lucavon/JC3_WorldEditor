extends SceneTree
## BR2 tests: brush usability (the Brush tab starts the brush, numbers on the sliders, a 64 m default and a 2 km maximum, the
## Stamp and Ramp sculpt modes, Alt+click picks without painting) and the New-project dialog on a small screen (fits, scrolls,
## Enter = Create). Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_br2_tests.gd
## Exit code 0 = all passed. Writes only build/br2_test/ (a copy of hm_island's project files + a heightsrc export). The map is
## driven through MapView._gui_input with real mouse events.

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
	tmp = ws.path_join("build/br2_test")
	var proj := copy_project()
	var bdir := tmp.path_join("build")
	var out: Array = []
	var code := OS.execute("python", [ws.path_join("tools/editor/heightsrc.py"), "export", proj, "--out", bdir, "--json"], out, true)
	check(code == 0, "heightsrc.py export for the fixture")
	var s := scene(proj, bdir)
	await process_frame
	test_defaults(s)
	test_tab_activates(s)
	test_alt_click(s)
	test_stamps(s)
	test_undo_and_frozen(s)
	test_ramp(s)
	test_big_brush(s)
	test_dialog()
	print("\n%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)


func copy_project() -> String:
	var src := ws.path_join("projects/hm_island.jc3proj")
	var dst := tmp.path_join("proj.jc3proj")
	for rel in ["project.json", "layers/island/layer.json", "layers/island/entities.json", "layers/island/heightmap.png"]:
		DirAccess.make_dir_recursive_absolute(dst.path_join(rel).get_base_dir())
		DirAccess.copy_absolute(src.path_join(rel), dst.path_join(rel))
	var sd := dst.path_join("layers/island/sculpt")
	if DirAccess.dir_exists_absolute(sd):
		for f in DirAccess.get_files_at(sd):
			DirAccess.remove_absolute(sd.path_join(f))
	return dst


func scene(proj: String, bdir: String) -> Dictionary:
	var ctx := EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(proj)
	ctx.doc.frozen = false  # hm_island is frozen now (FROZEN): the copy is a scratch project
	ctx.shortcuts = Shortcuts.new()
	ctx.project = {"dir": proj, "build": bdir}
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
	return {"ctx": ctx, "map": map, "panel": panel, "o": o, "lid": lid}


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


func hc(s: Dictionary) -> HeightChannel:
	return (s["panel"] as BrushPanel).channel("height") as HeightChannel


func scope(s: Dictionary) -> String:
	return s["ctx"].doc.scope_of(s["lid"])


func test_defaults(s: Dictionary) -> void:
	print("defaults, slider numbers")
	var p: BrushPanel = s["panel"]
	check(is_equal_approx(Brush.new().radius * 2.0, 64.0) and is_equal_approx(Brush.MAX_RADIUS * 2.0, 2048.0), "64 m to start, 2 km at most")
	var bp := p.brush_props()
	check(is_equal_approx(float(bp.def_of("size")["max"]), 2048.0) and bp.def_of("size").get("exp", false), "UI-3: the declared Size reaches 2 km (logarithmic)")
	bp.apply("size", 64.0)
	bp.apply("strength", 0.5)
	var ed: PropEditor = p.tool_panel.panels[0].editors["size"]
	check(ed._bar != null and ed._bar.text() == "64 m" and is_equal_approx(p.brush.radius, 32.0), "the size is written in the bar: %s (radius %.1f)" % [ed._bar.text(), p.brush.radius])
	check((p.tool_panel.panels[0].editors["strength"] as PropEditor)._bar.text() == "50 %", "the strength too")


func test_tab_activates(s: Dictionary) -> void:
	print("UI-4: showing the Tool panel never changes the tool (the BR2 rule is gone, plan rule 12)")
	var p: BrushPanel = s["panel"]
	var map: MapView = s["map"]
	map.tools.reset()
	p.hide()
	p.show()
	check(map.tools.active == map.tools.select, "shown: the tool stays Select")
	map.tools.set_tool_by_id("flatten")
	p.hide()
	check(map.tools.active_id() == "flatten" and p.tool == map.tools.active, "hidden: Flatten stays; the panel follows the active brush tool")
	p.show()
	map.tools.reset()


func test_alt_click(s: Dictionary) -> void:
	print("Alt+click picks, never paints")
	var p: BrushPanel = s["panel"]
	var map: MapView = s["map"]
	var h := hc(s)
	map.tools.set_tool_by_id("flatten")  # UI-4: one tool per sculpt mode
	var w: Vector2 = s["o"] + Vector2(1500, 1500)
	var before := h.store.sample(h.store.node_of(w))
	var undo_before: bool = s["ctx"].doc.can_undo(scope(s))
	mouse(map, w, null, {"alt": true})
	mouse(map, w, true, {"alt": true})
	mouse(map, w + Vector2(10, 0), null, {"alt": true})
	mouse(map, w + Vector2(10, 0), false, {"alt": true})
	check(h.store.sample(h.store.node_of(w)) == before and s["ctx"].doc.can_undo(scope(s)) == undo_before, "no dab, no undo step")
	check(absf(h.flatten_target - h.height_at(w)) < 0.01, "the flatten height was picked: %.1f m" % h.flatten_target)
	map.tools.set_tool_by_id("raise")  # UI-4: one tool per sculpt mode


func test_undo_and_frozen(s: Dictionary) -> void:
	print("Undo of a stroke through the map's scope; frozen project refuses the stroke")
	var map: MapView = s["map"]
	var h := hc(s)
	var doc: Document = s["ctx"].doc
	var p: BrushPanel = s["panel"]
	map.tools.set_tool_by_id("raise")  # UI-4: one tool per sculpt mode
	p.brush.radius = 40.0
	var c: Vector2 = s["o"] + Vector2(1100, 1600)
	var before := h.height_at(c)
	mouse(map, c, null)
	mouse(map, c, true)
	mouse(map, c + Vector2(20, 0), null)
	mouse(map, c + Vector2(20, 0), false)
	check(h.height_at(c) > before + 0.1, "a raise stroke lifts the ground")
	check(doc.can_undo(map.undo_scope()), "the map's undo scope (what Ctrl+Z acts on) holds the stroke")
	var undone := doc.undo(map.undo_scope())
	check(undone and absf(h.height_at(c) - before) < 0.001, "undo through the map's scope puts the ground back")
	check(doc.redo(map.undo_scope()) and h.height_at(c) > before + 0.1, "redo lifts it again")
	doc.undo(map.undo_scope())
	doc.frozen = true
	var refused: Array = []
	doc.bus.edit_refused.connect(func(w: String) -> void: refused.append(w))
	mouse(map, c, null)
	mouse(map, c, true)
	mouse(map, c + Vector2(20, 0), null)
	mouse(map, c + Vector2(20, 0), false)
	check(absf(h.height_at(c) - before) < 0.001 and refused.size() == 1, "frozen: the stroke changes nothing and says so (no ground without an undo step)")
	doc.frozen = false


func test_stamps(s: Dictionary) -> void:
	print("Stamp (ST-2): the four old shapes are library stamps; click drops a ghost, Enter = one undo step")
	var p: BrushPanel = s["panel"]
	var map: MapView = s["map"]
	var h := hc(s)
	var doc: Document = s["ctx"].doc
	map.tools.set_tool_by_id("stamp")  # UI-4: one tool per sculpt mode
	var o: Vector2 = s["o"]
	var spots := {"hill": o + Vector2(1300, 1300), "plateau_hill": o + Vector2(1700, 1300), "crater": o + Vector2(1300, 1700), "cove": o + Vector2(1700, 1700)}
	for shape: String in spots:
		var c: Vector2 = spots[shape]
		p.stamp.cancel()
		p.stamp.set_asset(p.stamps.find(shape), h)
		p.stamp.spec.size = Vector2(200, 200)
		if shape != "cove":
			p.stamp.spec.amount = 30.0
		var h0 := h.height_at(c)
		var e0 := h.height_at(c + Vector2(80, 0))
		var far0 := h.height_at(c + Vector2(130, 0))
		mouse(map, c, null)
		mouse(map, c, true)
		mouse(map, c + Vector2(40, 0), null)  # held: the ghost moves, nothing is written
		mouse(map, c + Vector2(40, 0), false)
		check(h.height_at(c) == h0, "%s: a click and a drag only place the ghost" % shape)
		p.stamp.spec.centre = c
		p.stamp.touch()
		p.tool.stamp_commit(false)
		var dc := h.height_at(c) - h0
		var de := h.height_at(c + Vector2(80, 0)) - e0
		var dfar := h.height_at(c + Vector2(130, 0)) - far0
		match shape:
			"hill":
				check(absf(dc - 30.0) < 0.5 and de > 0.0 and de < 10.0 and dfar == 0.0, "hill: +%.1f m at the centre, +%.1f m at 0.8 r, 0 outside" % [dc, de])
			"plateau_hill":
				check(absf(dc - 30.0) < 0.5 and dfar == 0.0, "plateau: +%.1f m on top" % dc)
			"crater":
				check(dc < -29.0 and de > 0.0, "crater: %.1f m at the floor, +%.1f m on the rim" % [dc, de])
			"cove":
				check(h.height_at(c) <= -2.9 and dfar == 0.0, "cove: the centre at %.1f m (below sea level)" % h.height_at(c))
		doc.undo(scope(s))
		check(absf(h.height_at(c) - h0) < 0.01, "%s: one undo step takes it back" % shape)
		doc.redo(scope(s))
	p.stamp.cancel()
	p.stamp.set_asset(p.stamps.find("hill"), h)
	p.stamp.spec.size = Vector2(200, 200)
	p.stamp.spec.amount = 30.0
	p.stamp.spec.polarity = -1.0
	var c2: Vector2 = o + Vector2(2100, 1300)
	var b0 := h.height_at(c2)
	p.stamp.spec.centre = c2
	p.stamp.placed = true
	p.tool.stamp_commit(false)
	check(h.height_at(c2) - b0 < -29.0, "Opposite: a hollow instead of a hill (%.1f m)" % (h.height_at(c2) - b0))
	map.tools.set_tool_by_id("raise")  # UI-4: one tool per sculpt mode


func test_ramp(s: Dictionary) -> void:
	print("Ramp: an even slope A → B")
	var p: BrushPanel = s["panel"]
	var map: MapView = s["map"]
	var h := hc(s)
	map.tools.set_tool_by_id("ramp")  # UI-4: one tool per sculpt mode
	p.brush.radius = 30.0
	p.brush.falloff = 0.3
	var o: Vector2 = s["o"]
	var a: Vector2 = o + Vector2(1100, 2100)
	var b: Vector2 = o + Vector2(1400, 2100)
	var ha := h.height_at(a)
	var hb := h.height_at(b)
	var mid0 := h.height_at((a + b) / 2.0)
	mouse(map, a, null)
	mouse(map, a, true)
	mouse(map, (a + b) / 2.0, null)
	check(h.height_at((a + b) / 2.0) == mid0, "nothing changes while dragging")
	mouse(map, b, null)
	mouse(map, b, false)
	for t in [0.25, 0.5, 0.75]:
		var q := a.lerp(b, t)
		# height_at = the nearest 2 m node on a ~0.2 m/m slope: within 0.6 m of the line
		check(absf(h.height_at(q) - lerpf(ha, hb, t)) < 0.6, "at %d %%: %.1f m (the line %.1f m)" % [roundi(t * 100), h.height_at(q), lerpf(ha, hb, t)])
	check(s["ctx"].doc.can_undo(scope(s)), "the ramp is one undo step")
	map.tools.set_tool_by_id("raise")  # UI-4: one tool per sculpt mode


func test_big_brush(s: Dictionary) -> void:
	print("a 2 km brush")
	var p: BrushPanel = s["panel"]
	var h := hc(s)
	p.brush.radius = Brush.MAX_RADIUS
	p.brush.strength = 0.2
	var c: Vector2 = s["o"] + Vector2(2048, 2048)
	h.begin_stroke({}, c)
	var t0 := Time.get_ticks_usec()
	h.dab(c, p.brush)
	var ms := (Time.get_ticks_usec() - t0) / 1000.0
	h.cancel_stroke()
	print("    raise dab at 1 km radius: %.0f ms" % ms)
	check(ms < 2000.0, "a 2 km dab finishes (%.0f ms; dabs come every 256 m of mouse path)" % ms)
	p.brush.radius = 32.0


func test_dialog() -> void:
	print("New project dialog on a small screen")
	check(NewProjectDialog.fit_size(Vector2i(1280, 720)) == Vector2i(1200, 680), "UI-12: 1280 x 720 window: a 1200 x 680 dialog (%s)" % NewProjectDialog.fit_size(Vector2i(1280, 720)))
	check(NewProjectDialog.fit_size(Vector2i(2560, 1440)) == Vector2i(1200, 760), "a big window: the full size")
	var was := EditorIcons.scale
	EditorIcons.scale = 1.5
	check(EditorTheme.dialog_px(Vector2i(1200, 760), null) == Vector2i(1800, 1140), "Interface scale 150 %: the window grows with its content")
	EditorIcons.scale = was
	var d := NewProjectDialog.new()
	root.add_child(d)
	check(d.get_node_or_null("Columns") is HBoxContainer and d.get_node_or_null("Scroll") == null, "UI-12: two columns, nothing scrolls")
	d.projects_dir = tmp.path_join("projects")
	d.name_edit.text = "br2_island"
	d._update()
	var made := []
	d.create_requested.connect(func(path: String, _n, _c, _cs, _v) -> void: made.append(path))
	d.name_edit.text_submitted.emit("br2_island")
	check(made.size() == 1 and made[0].ends_with("br2_island.jc3proj"), "Enter in the name box = Create (%s)" % [made])
	d.queue_free()
