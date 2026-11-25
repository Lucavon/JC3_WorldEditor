extends SceneTree
## V1 tests: the Brush tab's Vegetation channel (ui/panels/vegetation_options.gd, SurfaceChannel.vegetation_of / painted_area,
## the shared layer list). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_v1_tests.gd
## Exit code 0 = all passed. Writes only build/v1b_test/ (a copy of hm_island's project files). The map is driven through
## MapView._gui_input with real mouse / key events; the panel's widgets through their signals.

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
	tmp = ws.path_join("build/v1b_test")
	var proj := copy_project()
	var s := scene(proj)
	await process_frame
	await test_tab(s)
	await test_settings(s)
	test_paint_and_estimate(s)
	await test_shared_with_ground(s)
	test_effective(s)
	test_save(s, proj)
	print("\n%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)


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


func scene(proj: String) -> Dictionary:
	var ctx := EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(proj)
	ctx.shortcuts = Shortcuts.new()
	ctx.project = {"dir": proj, "build": tmp.path_join("no_build")}
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	var panel := BrushPanel.new()
	panel.cfg_path = tmp.path_join("ui.cfg")
	panel.install(ctx)
	root.add_child(panel)
	var lid: String = ctx.doc.ids_of_kind("layer")[0]
	var o := Document.xz(ctx.doc.get_entity(lid).props["origin"])
	map.focus_rect(Rect2(o + Vector2(1000, 1000), Vector2(1000, 800)))
	map.tools.set_tool_by_id("paint")  # UI-4 / UI-5: the Paint mode's Paint tool: its declared sections hold the layers and settings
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
	map._gui_input(e)


func drag(map: MapView, path: Array, mods: Dictionary = {}) -> void:
	mouse(map, path[0], null, mods)
	mouse(map, path[0], true, mods)
	for i in range(1, path.size()):
		mouse(map, path[i], null, mods)
	mouse(map, path[path.size() - 1], false, mods)


func key(map: MapView, code: Key) -> void:
	var e := InputEventKey.new()
	e.keycode = code
	e.pressed = true
	map._gui_input(e)


func sc(s: Dictionary) -> SurfaceChannel:
	return (s["panel"] as BrushPanel).channel("ground") as SurfaceChannel


## UI-5: the Tool panel's section of a source (the layer's EntitySource, the "This layer" notes), null = not shown.
func section(s: Dictionary, what: String) -> PropertyPanel:
	for pp: PropertyPanel in (s["panel"] as BrushPanel).tool_panel.panels:
		if (what == "layer" and pp.source is EntitySource) or (what != "layer" and pp.source.title() == what):
			return pp
	return null


func layer_list(s: Dictionary) -> Node:
	return (s["panel"] as BrushPanel).tool_panel.find_child("layer_list", true, false)


func titles(s: Dictionary) -> Array:
	return (s["panel"] as BrushPanel).tool_panel.panels.map(func(pp: PropertyPanel) -> String: return pp.source.title())


func scope(s: Dictionary) -> String:
	return s["ctx"].doc.scope_of(s["lid"])


func test_tab(s: Dictionary) -> void:
	print("UI-5: Paint mode's sections (one Paint: look and vegetation are the layer's)")
	var p: BrushPanel = s["panel"]
	check(p.channel_ids() == ["height", "ground"], "the paint channel (no separate Vegetation tab): %s" % [p.channel_ids()])
	var ll := layer_list(s)
	check(ll != null and ll.empty.visible and titles(s) == ["Brush", "Layers"], "no layer: the list says what to do, no layer section: %s" % [titles(s)])
	for i in ll.look.item_count:
		if str(ll.look.get_item_metadata(i)) == "evergreen_forest":
			ll.look.select(i)
	ll.find_children("*", "Button", true, false).filter(func(b: Button) -> bool: return b.text == "Add")[0].pressed.emit()
	await process_frame
	var pid := sc(s).active
	check(pid != "" and s["ctx"].doc.get_entity(pid).props["look"] == "evergreen_forest", "Add with a look: a paint_layer, selected")
	check(titles(s).size() == 4 and section(s, "layer") != null and section(s, "This layer") != null, "its sections: Brush, Layers, the layer, its notes: %s" % [titles(s)])
	var lp := section(s, "layer")
	check(lp.editors.has("trees") and lp.editors.has("canopy") and lp.editors.has("plants") and lp.editors.has("look"),
		"the layer's look and vegetation in one section (EntitySource rows)")
	check(s["ctx"].doc.get_prop(pid, "trees") is Absent and (lp.editors["trees"] as PropEditor).modulate.a < 0.9, "trees: auto (unset, greyed)")
	check("Not painted yet" in str(p.data_sets.paint_info.get_value("estimate")), "estimate before painting: " + str(p.data_sets.paint_info.get_value("estimate")).left(50))
	s["pid"] = pid


func test_settings(s: Dictionary) -> void:
	print("settings = layer properties, one undo step each")
	var doc: Document = s["ctx"].doc
	var pid: String = s["pid"]
	(section(s, "layer").editors["trees"] as PropEditor).edited.emit(2.5)
	check(is_equal_approx(float(doc.get_entity(pid).props.get("trees", -1)), 2.5), "Trees 2.5 is set on the layer")
	doc.undo(scope(s))
	check(not doc.get_entity(pid).props.has("trees"), "one undo: back to auto")
	doc.redo(scope(s))
	section(s, "layer")._on_edited(Absent.instance, "trees")
	check(not doc.get_entity(pid).props.has("trees"), "reset removes the property (auto)")
	(section(s, "layer").editors["canopy"] as PropEditor).edited.emit("off")
	check(doc.get_entity(pid).props.get("canopy") == "off", "canopy off")
	(section(s, "layer").editors["plants"] as PropEditor).edited.emit(2.0)
	check(is_equal_approx(float(doc.get_entity(pid).props.get("plants", 0)), 2.0), "plants 2")
	doc.set_property(pid, "plants", 0.5, false)  # as the Inspector does
	await process_frame
	check(is_equal_approx(float(section(s, "layer").source.get_value("plants")), 0.5), "an Inspector edit shows in the section")
	section(s, "layer")._on_edited(Absent.instance, "canopy")
	check(not doc.get_entity(pid).props.has("canopy"), "canopy auto removes the property")


func test_paint_and_estimate(s: Dictionary) -> void:
	print("painting the layer")
	var c := sc(s)
	var b: Brush = s["panel"].brush
	b.radius = 50.0
	b.strength = 1.0
	b.falloff = 0.0
	var o: Vector2 = s["o"]
	for i in 6:
		drag(s["map"], [o + Vector2(1300, 1300), o + Vector2(1340, 1300)])
	var st := c.store_of(c.active)
	check(st.sample(st.node_of(o + Vector2(1320, 1300))) > 200.0, "the drag painted the layer")
	var a := c.painted_area(c.active)
	check(a > 7000.0 and a < 13000.0, "painted area %.0f m2 (a 100 x 140 m stadium ~ 11,800)" % a)
	var est := str(s["panel"].data_sets.paint_info.get_value("estimate"))
	check("about" in est and "trees" in est and "ha" in est, "estimate: %s" % est)
	check(s["ctx"].doc.can_undo(scope(s)), "the stroke is an undo step")


func test_shared_with_ground(s: Dictionary) -> void:
	print("several layers; keys")
	var c := sc(s)
	var second := c.add_layer("bare_rock")
	s["panel"].data_sets._changed()
	await process_frame
	check(layer_list(s).layer_ids().size() == 2, "the list shows both layers")
	key(s["map"], KEY_2)
	check(c.active == second, "2 selects the second")
	await process_frame
	check(str(s["panel"].data_sets.paint_info.get_value("estimate")).begins_with("This ground grows no trees"), "bare rock: no trees")
	key(s["map"], KEY_1)
	check(c.active == s["pid"], "1 the first")
	layer_list(s).press(second)
	check(c.active == second, "a row of the list selects it too")
	layer_list(s).press(s["pid"])


func test_effective(_s: Dictionary) -> void:
	print("effective values (as the builder)")
	var looks := SurfaceChannel.looks()
	var d := Document.new()
	var lid := d.add_entity("layer", "", {"kind": "island"})
	var cases := [[{"look": "grassland"}, 0.1, false], [{"look": "oak_forest"}, 1.0, true], [{"look": "sand", "trees": 2.0}, 0.0, false],
		[{"look": "forest", "trees": 0.2}, 0.2, false], [{"look": "forest", "trees": 0.2, "canopy": "on"}, 0.2, true],
		[{"look": "custom"}, 1.0, true]]
	for k: Array in cases:
		var pid := d.add_entity("paint_layer", lid, k[0])
		var v := SurfaceChannel.vegetation_of(d, pid, looks)
		check(is_equal_approx(v["trees"], k[1]) and v["canopy"] == k[2], "%s: trees %.2f canopy %s" % [k[0], v["trees"], v["canopy"]])


func test_save(s: Dictionary, proj: String) -> void:
	print("save")
	check(JC3ProjLoader.new().save_project(s["ctx"].doc, proj) == OK, "saved")
	var lj = JSON.parse_string(FileAccess.get_file_as_string(proj.path_join("layers/island/entities.json")))
	var e: Dictionary = (lj["entities"] as Array).filter(func(x: Dictionary) -> bool: return x["id"] == s["pid"])[0]
	check(not e["props"].has("trees") and is_equal_approx(float(e["props"]["plants"]), 0.5), "the settings are saved as properties")
	var out: Array = []
	var pj := tmp.path_join("props.json")  # a file: Windows' OS.execute drops the quotes of a JSON argument
	var f := FileAccess.open(pj, FileAccess.WRITE)
	f.store_string(JSON.stringify(e["props"]))
	f.close()
	var code := OS.execute("python", ["-c", "import sys, json; sys.path.insert(0, r'%s'); import terrain_paint as t; r = t.resolve(json.load(open(sys.argv[1])), (1, 1)); print('OK', r['trees'], r['plants'])" % ws.path_join("tools/re"), pj], out, true)
	check(code == 0 and str(out[0]).begins_with("OK 1.0 0.5"), "the builder resolves them (%s)" % str(out[0]).strip_edges())

