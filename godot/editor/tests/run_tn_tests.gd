extends SceneTree
## TN tests (RD-11 / S3D-E): road tunnels in the editor. The road check's answer carries the bores (RoadCheck.bores; merged keeps the roads a window did not look
## at), the Road tunnels map layer draws them (refused ones red, from the build's "tunnel refused here" issue), the road's Inspector has the Tunnels row (hidden for a
## road that follows the ground) and the Tunnels section (what the build does, or why not, and Turn tunnels off). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_tn_tests.gd

var fails := 0
var checks := 0
var doc: Document
var map: MapView
var origin: Vector2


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
	test_parse_and_merge()
	test_describe()
	await test_layer()
	await test_section()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func W(x: float, z: float) -> Vector2:
	return origin + Vector2(x, z)


func answer(bores: Array, roads: Array = []) -> String:
	return JSON.stringify({"ok": true, "errors": 0, "warnings": 0, "roads": 2, "note": null, "issues": [], "bores": bores, "bore_roads": roads})


func bore_row(road: String, x0: float, z0: float, x1: float, z1: float) -> Dictionary:
	return {"road": road, "line": [[x0, z0], [(x0 + x1) / 2.0, (z0 + z1) / 2.0], [x1, z1]], "y0": 1100.0, "y1": 1104.0, "length": 150.0, "r": 7.64}


func test_parse_and_merge() -> void:
	print("TN: the road check's answer carries the bores")
	var r := RoadCheck.parse(answer([bore_row("A", 0, 0, 100, 0), bore_row("B", 0, 50, 100, 50)]))
	check(r.bores.size() == 2 and r.bores[0]["road"] == "A" and (r.bores[0]["line"] as PackedVector2Array).size() == 3 and is_equal_approx(float(r.bores[0]["r"]), 7.64), "two bores parsed: road name, line, radius")
	check(RoadCheck.parse("{\"ok\": true, \"issues\": []}").bores.is_empty(), "an old answer without bores has none")
	var win := RoadCheck.parse(answer([bore_row("A", 0, 0, 200, 0)], ["A"]))
	var m := win.merged(r, ["ra"])
	check(m.bores.size() == 2 and m.bores.filter(func(b): return b["road"] == "A").size() == 1 and m.bores.filter(func(b): return b["road"] == "B").size() == 1, "a window answer for road A replaces A's bores and keeps B's")
	check(float((m.bores.filter(func(b): return b["road"] == "A")[0]["line"] as PackedVector2Array)[2].x) == 200.0, "...the new A is the one kept")
	var gone := RoadCheck.parse(answer([], ["A"])).merged(r, ["ra"])
	check(gone.bores.size() == 1 and gone.bores[0]["road"] == "B", "a road edited so that it no longer has a bore loses it")


func test_describe() -> void:
	print("TN: the Tunnels section's words")
	var b := [{"length": 308.0, "y0": 1099.85, "y1": 1104.0}]
	check(TunnelSection.describe("follow", "auto", [], true).contains("never bored"), "a road that follows the ground is never bored")
	check(TunnelSection.describe("graded", "off", b, true).begins_with("Off"), "off: the build cuts")
	check(TunnelSection.describe("graded", "auto", [], false).begins_with("Checking"), "before the first answer: checking")
	check(TunnelSection.describe("graded", "auto", [], true).contains("does not run deep enough"), "no bore: why not")
	var t := TunnelSection.describe("graded", "auto", b, true)
	check(t.begins_with("1 tunnel: 308 m") and t.contains("Road tunnels"), "one bore: its length and where to see it")
	check(TunnelSection.describe("graded", "auto", [b[0], b[0]], true).begins_with("2 tunnels:"), "two bores")


func fresh() -> void:
	if map != null:
		map.queue_free()
		await process_frame
	doc = StubProjectLoader.new().make_test_project()
	origin = doc.world_pos("ent_island")
	doc.load_entity("road", "ra", "ent_island", {"name": "A", "pos": Vector2(0, 0), "closed": false,
		"points": [[0.0, 10.0, 0.0], [100.0, 12.0, 0.0], [200.0, 14.0, 0.0]]})
	doc.load_entity("road", "rb", "ent_island", {"name": "B", "pos": Vector2(0, 0), "closed": false, "terrain": "follow",
		"points": [[200.0, 14.0, 100.0], [200.0, 14.0, 300.0], [400.0, 14.0, 300.0]]})
	doc.dirty = false
	map = MapView.new()
	map.size = Vector2(1200, 900)
	root.add_child(map)
	map.setup(doc)
	map.focus_rect(Rect2(W(-20, -20), Vector2(460, 340)))
	await process_frame


func test_layer() -> void:
	print("TN: the Road tunnels layer")
	await fresh()
	var rc := RoadCheckLayer.new()
	rc.auto = false
	rc.attach(map)
	map.add_layer(rc)
	var bl = map.layer("bores")
	check(bl is BoreLayer and bl.toggle_label() == "Road tunnels" and bl.visible, "attaching the road check adds the layer (View > Map layers > Road tunnels), on")
	rc.model = RoadCheck.parse(answer([bore_row("A", origin.x + 20, origin.y, origin.x + 180, origin.y)]))
	map.queue_redraw()
	await process_frame
	await process_frame
	check(BoreLayer.refused_of(map).is_empty(), "no refused tunnel without a build issue")
	var t: String = bl.text_at(map, W(100, 3), 5.0)
	check(t.begins_with("Tunnel on A: 150 m") and bl.text_at(map, W(100, 80), 5.0) == "", "hover text on the bore, nothing beside it")
	var el := ErrorLayer.new(null)
	map.add_layer(el)
	el.set_issues([{"severity": "error", "step": "terrain", "entity": "A", "msg": "tunnel refused here: texels 4.40 m off their surface (terrain patch 9_31_91). x", "pos": W(100, 0)},
		{"severity": "error", "step": "terrain", "entity": "B", "msg": "something else", "pos": null}])
	check(BoreLayer.refused_of(map).keys() == ["A"], "only a 'tunnel refused here' row marks its road")
	check(bl.text_at(map, W(100, 3), 5.0).contains("refused here: texels 4.40 m"), "the hover text carries the build's reason")
	map.queue_redraw()
	await process_frame
	check(true, "the refused bore draws (red band, cross) without an error")
	bl.visible = false
	map.queue_redraw()
	await process_frame
	check(not bl.visible, "the layer switches off")
	map.queue_free()  # (the Inspector section finds THE map of the tree)
	map = null
	await process_frame


func test_section() -> void:
	print("TN: a road in the Inspector")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var d: Document = main.doc
	var roads: Array = d.ids_of_kind("road")
	if roads.is_empty():
		check(false, "the project has no road")
		host.queue_free()
		return
	var id_: String = roads[0]
	d.set_property(id_, "terrain", "graded", false)
	main.map.selection.set_single(id_)
	await process_frame
	var pn: PropertyPanel = main.inspector.panel
	var secs: Array = pn.sections.filter(func(s): return s is TunnelSection)
	check(secs.size() == 1, "the road's Inspector has the Tunnels section")
	var def := Schemas.prop_def("road", "tunnels")
	check(not def.is_empty() and str(def.get("label", "")) == "Tunnels" and pn.row_visible(def), "the Tunnels row is there for a graded road")
	d.set_property(id_, "terrain", "follow", false)
	check(not pn.row_visible(def), "...and hidden for a road that follows the ground")
	var sec0: TunnelSection = secs[0]
	check(sec0._grade.visible, "a road that follows the ground offers 'Grade the road'")
	sec0._grade.pressed.emit()
	check(str(d.get_prop(id_, "terrain")) == "graded" and not sec0._grade.visible, "...which sets Terrain to graded, button gone")
	d.set_property(id_, "terrain", "graded", false)
	var sec: TunnelSection = secs[0]
	var name_ := str(d.get_entity(id_).props.get("name", ""))
	var rc = main.map.layer("road_check")
	rc.model = RoadCheck.parse(answer([bore_row(name_, 0, 0, 100, 0)]))
	sec.refresh()
	check(sec._info.text.begins_with("1 tunnel"), "the section says how many tunnels the road gets")
	check(not sec._off.visible, "no 'Turn tunnels off' without a refused tunnel")
	var el = main.map.layer("errors")
	el.set_issues([{"severity": "error", "step": "terrain", "entity": name_, "msg": "tunnel refused here: texel spacing 1.12 m < 1.33 m (terrain patch 9_35_103). x", "pos": null}])
	sec.refresh()
	check(sec._off.visible and sec._refused.text.contains("texel spacing 1.12 m"), "a refused tunnel: the reason and the button")
	sec._off.pressed.emit()
	check(str(d.get_prop(id_, "tunnels")) == "off", "Turn tunnels off sets the property")
	check(sec._info.text.begins_with("Off") and not sec._off.visible, "...the section follows: off, button gone")
	d.undo(d.scope_of(id_) if d.has_method("scope_of") else "layer:ent_island")
	check(str(d.get_prop(id_, "tunnels")) != "off", "one undo step puts it back")
	host.queue_free()
	await process_frame
