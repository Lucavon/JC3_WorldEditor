extends SceneTree
## B1c tests: the bridge model (Bridges: span table, which bridges cover a gap, frame, pillar foot windows vs the ground), the two-click Bridge tool
## (span list, preview, ONE undo step), the bridge layer (deck pick, red pins on a slope), the Inspector section (pillar table, Swap bridge, Create
## road over the deck = one undo step, DLC badge) and the palette entry. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_b1c_tests.gd

var fails := 0
var checks := 0

const FIXTURE := "res://tests/fixtures/bridge_spans.json"


class FakeProbe extends GroundProbe:
	var fn: Callable

	func height(w: Vector2) -> float:
		return fn.call(w)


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
	test_table()
	test_offer()
	test_frame()
	test_pillars()
	await test_editor()
	test_sizes()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_table() -> void:
	print("B1c: the span table (fixture = B1 section 5)")
	var spans := Bridges.load_spans(FIXTURE)
	check(spans.size() == 25, "22 base-game bridges of bridge_place.py + 3 DLC records: %d" % spans.size())
	var town6 := Bridges.find(spans, "bridge_town_06")
	check(absf(float(town6["span"]) - 288.0) < 0.1 and town6["n"] == 6 and town6["kind"] == "small" and Bridges.find(spans, "50x28_bridge")["kind"] == "rail" and Bridges.find(spans, "50x47_bridge")["kind"] == "wide" and (town6["pillars"] as Array).size() == 4, "bridge_town_06: 288 m, 6 spans, 4 pillars (N - 2); kinds small / rail / wide")
	var ok := true
	for s: Dictionary in spans:
		if int(s["n"]) > 0 and (s["pillars"] as Array).size() != int(s["n"]) - 2:
			ok = false
		for p: Dictionary in s["pillars"]:
			if not (float(p["window"][0]) < float(p["window"][1])) or (p["footprint"] as Array).size() != 4:
				ok = false
	check(ok, "every destructible bridge has N - 2 pillars, each with a foot window and a 4-corner footprint")
	check(absf(float(town6["pillars"][0]["window"][0]) + 132.35) < 0.1 and absf(float(town6["pillars"][0]["window"][1]) + 66.25) < 0.1 and int(town6["pillars"][0]["levels"]) == 3, "3 leg levels: window = -7.4 - 20 x 2 - 85 .. - 19 = about -132.4 .. -66.4 below the deck")
	check(Bridges.find(spans, "nope").is_empty() and Bridges.label_of(town6) == "Small concrete, 288 m (bridge_town_06)", "label")
	check(Bridges.label_of(Bridges.find(spans, "dlc2_bridge_01")).ends_with("[needs DLC]") and not Bridges.label_of(town6).contains("DLC"), "a DLC bridge is badged")
	check(Bridges.dlc_present(null) and not Bridges.dlc_present("no_such_dlc_x"), "no DLC = base game; a missing archive is not present")


func test_offer() -> void:
	print("B1c: which bridges cover a gap")
	var spans := Bridges.load_spans(FIXTURE)
	var no_dlc := func(_d) -> bool: return false
	var yes_dlc := func(_d) -> bool: return true
	var o: Array = Bridges.offer(spans, 250.0, no_dlc)
	check(not o.is_empty() and float(o[0]["span"]["span"]) >= 269.9, "250 m gap: the shortest offered covers 270+ m (span - 2 x 10): " + str(o[0]["span"]["span"]))
	var sorted := true
	for i in range(1, o.size()):
		if float(o[i]["span"]["span"]) < float(o[i - 1]["span"]["span"]):
			sorted = false
	check(sorted and float(o[0]["slack"]) >= 0.0, "shortest first, the slack is never negative")
	check(o.all(func(x: Dictionary) -> bool: return x["span"]["dlc"] == null), "no DLC archive: no DLC bridge offered")
	var od: Array = Bridges.offer(spans, 250.0, yes_dlc)
	check(od.any(func(x: Dictionary) -> bool: return x["needs_dlc"]) and od.size() == o.size() + 3, "with the archive the three 300 m DLC bridges are offered, badged")
	check(Bridges.offer(spans, 500.0, yes_dlc).is_empty(), "500 m: nothing covers it")
	check(absf(float(Bridges.offer(spans, 100.0, no_dlc)[0]["span"]["span"]) - 144.0) < 0.1, "a 100 m gap starts with the shortest vanilla bridge, 144 m")


func test_frame() -> void:
	print("B1c: the deck frame")
	var f := Bridges.frame(Vector2(0, 0), Vector2(288, 0))
	check(f["centre"] == Vector2(144, 0) and absf(float(f["yaw"])) < 1e-6 and float(f["length"]) == 288.0, "along +X: yaw 0")
	f = Bridges.frame(Vector2(0, 0), Vector2(0, -288))
	check(absf(float(f["yaw"]) - 90.0) < 1e-6, "towards -Z (north): yaw 90, as Document.rot")
	var spans := Bridges.load_spans(FIXTURE)
	var s := Bridges.find(spans, "bridge_town_06")
	var a := Vector2(100, 200)
	var b := a + Vector2.from_angle(deg_to_rad(37.0)) * 288.0
	f = Bridges.frame(a, b)
	var e := Bridges.ends(s, f["centre"], f["yaw"])
	check((e[0] as Vector2).distance_to(a) < 0.05 and (e[1] as Vector2).distance_to(b) < 0.05, "at an odd angle the end origins sit on the two clicks (span = gap)")
	var poly := Bridges.deck_polygon(s, f["centre"], f["yaw"])
	check(poly.size() == 4 and absf(poly[0].distance_to(poly[1]) - float(s["span"])) < 1e-3 and absf(poly[1].distance_to(poly[2]) - float(s["deck_width"])) < 1e-3, "deck polygon: span x deck width")
	check(Bridges.inside_world(s, Vector2.ZERO, 0.0) and not Bridges.inside_world(s, Vector2(16300, 0), 0.0), "a bridge that leaves the world is refused")


func test_pillars() -> void:
	print("B1c: pillar foot windows against the ground")
	var spans := Bridges.load_spans(FIXTURE)
	var props := {"from": "bridge_town_06", "deck_y": 1100.0}
	var flat := func(y: float) -> Callable: return func(_w: Vector2) -> float: return y
	var r := Bridges.resolve(props, Vector2.ZERO, 0.0, spans, flat.call(1000.0))
	check(r["red"] == 0 and (r["pillars"] as Array).size() == 4 and (r["pillars"] as Array).all(func(c: Dictionary) -> bool: return c["state"] == Bridges.OK), "ground 100 m under the deck: every foot window met")
	check(is_equal_approx(float(r["pillars"][0]["clearance"]), 100.0), "clearance = deck - ground")
	r = Bridges.resolve(props, Vector2.ZERO, 0.0, spans, flat.call(1050.0))
	check(r["pillars"][0]["state"] == Bridges.CUT and absf(float(r["pillars"][0]["amount"]) - 16.25) < 0.2 and r["red"] == 0, "ground 16 m above the window: cut, but banks auto can do it (no red pin)")
	r = Bridges.resolve(props, Vector2.ZERO, 0.0, spans, flat.call(1100.0))
	check(r["red"] == 4, "ground at deck level: 66.4 m to cut = beyond the %.0f m the build shapes: 4 red pins" % Bridges.MAX_SHAPE_M)
	r = Bridges.resolve({"from": "bridge_town_06", "deck_y": 1100.0, "banks": "off"}, Vector2.ZERO, 0.0, spans, flat.call(1050.0))
	check(r["red"] == 4 and not r["banks_auto"], "banks off: the same ground cannot be met")
	r = Bridges.resolve(props, Vector2.ZERO, 0.0, spans, flat.call(900.0))
	check(r["pillars"][1]["state"] == Bridges.FILL and r["red"] == 4, "ground 67 m under the window: fill, too much")
	# a slope: ground rises with x (0.3 m per m): the pillars at x = -72, -24, 24, 72
	var slope := func(w: Vector2) -> float: return 1000.0 + 0.3 * w.x
	r = Bridges.resolve(props, Vector2.ZERO, 0.0, spans, slope)
	var states: Array = (r["pillars"] as Array).map(func(c: Dictionary) -> String: return c["state"])
	check(states == [Bridges.OK, Bridges.OK, Bridges.OK, Bridges.OK] and r["red"] == 0, "a gentle slope stays inside the 66 m windows: " + str(states))
	var steep := func(w: Vector2) -> float: return 1000.0 + 1.5 * w.x
	r = Bridges.resolve(props, Vector2.ZERO, 0.0, spans, steep)
	check(r["red"] == 2 and r["pillars"][1]["state"] != Bridges.UNKNOWN and r["pillars"][1]["reach"], "a steep bank: the outer feet red, the inner ones fine (red = %d)" % r["red"])
	r = Bridges.resolve(props, Vector2.ZERO, 0.0, spans, func(_w: Vector2) -> float: return NAN)
	check(r["red"] == 0 and r["pillars"][0]["state"] == Bridges.UNKNOWN and Bridges.pillar_text(r["pillars"][0]).contains("unknown"), "ground unknown: grey, never red")
	var d := Bridges.deck_y(Bridges.find(spans, "bridge_town_06"), {}, Vector2.ZERO, 0.0, func(w: Vector2) -> float: return 1000.0 + 0.1 * w.x)
	check(absf(d - 1014.4) < 0.05, "deck_y absent = the higher bank ground at the end origins: %.2f" % d)
	check(Bridges.pillar_text(Bridges.resolve(props, Vector2.ZERO, 0.0, spans, flat.call(1050.0))["pillars"][0]).contains("cut"), "text says cut")


func test_editor() -> void:
	print("B1c: tool, layer, section, palette in the editor")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var doc: Document = main.doc
	var map: MapView = main.map
	var ctx: EditorContext = main.ctx
	var layer_id: String = doc.ids_of_kind("layer")[0]
	var rect := Placement.layer_rect(doc, layer_id)
	var layer := map.layer("bridges") as BridgeLayer
	layer.spans = Bridges.load_spans(FIXTURE)  # (a real table may exist in build/cache; the suite wants the fixture)
	check(layer != null and layer.spans.size() >= 20, "the palette installed the bridge layer on the map")
	check(InspectorSections.for_kind("bridge").size() > 0, "and the Inspector section for kind bridge")
	check(Placement.SECTIONS[0][1].has("bridge"), "Add > Objects lists bridge")
	if Placement.kind_available("bridge"):
		check(main.palette.buttons.has("bridge"), "with schema/kinds/bridge.json the Add palette has a Bridge button")
	else:
		print("  note bridge.json (w3-bridge) is not there yet: the Add button appears with it")
	# the ground the bridge is checked against: a slope across the island
	var probe := FakeProbe.new(ctx)
	probe.fn = func(w: Vector2) -> float: return 1030.0 + 0.05 * (w.x - rect.get_center().x)
	layer.probe = probe

	# the tool: two clicks, the list, one undo step
	var t := BridgeTool.create(doc, ctx)
	t.dlc_check = func(_d) -> bool: return true
	var msgs: Array = []
	t.message.connect(func(s: String) -> void: msgs.append(s))
	var ended := [false]
	t.finished.connect(func() -> void: ended[0] = true)
	map.set_tool(t)
	check(t.stage == 0 and t.hint().begins_with("Bridge: click the first bank"), "the tool starts waiting for bank A: " + t.hint())
	var c := rect.get_center()
	var a := c + Vector2(-150, 0)
	t.click(map, a)
	check(t.stage == 1 and t.hint().contains("other bank"), "after A: waiting for B")
	t.click(map, a + Vector2(10, 0))
	check(t.stage == 1 and msgs.back().begins_with("Too short"), "a gap under %d m is refused: %s" % [int(BridgeTool.MIN_GAP_M), msgs.back()])
	t.click(map, a + Vector2(900, 0))
	check(t.stage == 1 and msgs.back().begins_with("No vanilla bridge covers 900 m"), "a gap no bridge covers says how long the longest one is: " + msgs.back())
	var b := a + Vector2(240, 0)
	var scope_before: int = doc.entities.size()
	t.click(map, b)
	check(t.stage == 2 and not t.offers.is_empty(), "A and B set: the list opens (%d bridges)" % t.offers.size())
	check(float(t.offers[0]["span"]["span"]) - 20.0 >= 240.0, "the first covers 240 m: " + Bridges.label_of(t.offers[0]["span"]))
	var refs: Array = t.property_sets()
	check(not refs.is_empty() and (refs.back()["set"] as PropertySource).schema()[0]["widget"] == "bridge_candidates" and map.find_child("bridge_choices", true, false) == null,
		"UI-6: the list is the tool's section (widget bridge_candidates), nothing floats over the map")
	check(t.offers.any(func(o: Dictionary) -> bool: return o["needs_dlc"]), "the DLC bridges are in it, badged (the test says the archive exists)")
	var pv := t.preview(0)
	check(not pv["span"].is_empty() and (pv["pillars"] as Array).size() >= 1 and pv["banks_auto"], "the first bridge is previewed with its pillars")
	map.queue_redraw()
	await process_frame
	check(doc.entities.size() == scope_before, "nothing is changed before a row is chosen")
	t.click(map, a + Vector2(250, 0))  # moves bank B, list refreshed
	check(t.stage == 2 and t.b.is_equal_approx(a + Vector2(250, 0)), "a click while the list is open moves bank B")
	var first := str(t.offers[0]["span"]["from"])
	var bid := t.choose(map, first)
	check(bid != "" and doc.get_entity(bid).kind == "bridge" and doc.get_entity(bid).props["from"] == first and ended[0], "choosing places the bridge and ends the tool")
	var e: Entity = doc.get_entity(bid)
	var xf: Array = doc.world_xf(bid)
	check((xf[0] as Vector2).distance_to(a + Vector2(125, 0)) < 0.1 and absf(wrapf(float(xf[1]), -180, 180)) < 0.1, "centred between the clicks, deck along them (yaw 0)")
	check(map.selection.has(bid), "the new bridge is selected")
	var scope := doc.scope_of(bid)
	check(doc.undo(scope) and not doc.has_entity(bid) and doc.entities.size() == scope_before, "ONE undo step removes the bridge again")
	check(doc.redo(scope) and doc.has_entity(bid), "and redo brings it back")
	# Backspace / Esc
	var t2 := BridgeTool.create(doc, ctx)
	map.set_tool(t2)
	t2.click(map, a)
	var bs := InputEventKey.new()
	bs.keycode = KEY_BACKSPACE
	bs.pressed = true
	t2.input(map, bs)
	check(t2.stage == 0, "Backspace takes bank A back")
	var esc := InputEventKey.new()
	esc.keycode = KEY_ESCAPE
	esc.pressed = true
	var got := [false]
	t2.finished.connect(func() -> void: got[0] = true)
	t2.input(map, esc)
	check(got[0], "Esc ends the tool")
	map.set_tool(null)

	# the layer
	layer._dirty[bid] = true
	var res := layer.info_of(doc, bid)
	check(not (res["span"] as Dictionary).is_empty() and not is_nan(float(res["deck_y"])), "the layer resolves the bridge against the ground: deck %.1f m" % (float(res["deck_y"]) - HeightField.SEA))
	var mid := map.world_to_screen(xf[0])
	check(layer.pick(map, mid) == bid, "a click on the deck picks the bridge")
	check(layer.pick(map, mid + Vector2(0, 3000)) == "", "and nothing off the deck")
	probe.fn = func(w: Vector2) -> float: return 1100.0 + 0.9 * (w.x - rect.get_center().x)  # a steep bank: red pins
	layer._dirty[bid] = true
	res = layer.info_of(doc, bid)
	check(res["red"] >= 1, "on a steep bank the layer shows red pins: %d" % res["red"])
	map.selection.set_single(bid)
	map.queue_redraw()
	await process_frame
	probe.fn = func(w: Vector2) -> float: return 1030.0 + 0.05 * (w.x - rect.get_center().x)
	layer._dirty[bid] = true

	# the Inspector section
	var sec := BridgeSection.build(null, doc, bid) as BridgeSection
	root.add_child(sec)
	await process_frame
	var ns: int = (Bridges.find(layer.spans, first)["pillars"] as Array).size()
	check(sec._pillars.get_child_count() == ns, "the pillar table has one row per pillar (%d)" % ns)
	check(sec._info.text.contains("m between the end origins"), "the info line names the span: " + sec._info.text)
	sec._fill_swap()
	check(sec._swap.get_popup().item_count >= 3 and sec._swap_ids.has(first), "Swap bridge... lists the bridges that cover the same gap")
	var other := ""
	for id_: String in sec._swap_ids:
		if id_ != first:
			other = id_
			break
	sec.swap_to(other)
	check(doc.get_entity(bid).props["from"] == other, "swapping changes `from`")
	check(doc.undo(doc.scope_of(bid)) and doc.get_entity(bid).props["from"] == first, "one undo step brings the old bridge back")
	# DLC badge
	doc.set_property(bid, "from", "dlc2_bridge_01", false)
	sec.refresh()
	check(sec._info.text.contains("Needs the mech_land_assault DLC"), "a DLC bridge says it needs the DLC: " + sec._info.text)
	doc.set_property(bid, "from", first, false)
	sec.refresh()
	# a road end near the bank, then Create road over the deck
	var spans := layer.spans
	var s := Bridges.find(spans, first)
	var xf2: Array = doc.world_xf(bid)
	var pts := BridgeSection.road_points(s, xf2[0], xf2[1])
	check(pts.size() == 4 and ((pts[0] as Vector2).distance_to(pts[1]) - BridgeSection.ROAD_OVERRUN_M) < 1e-3 and (pts[1] as Vector2).distance_to(pts[2]) > 100.0, "road points: 40 m before end A, both end origins, 40 m after end B")
	var bank_road := Placement.curve_props(doc, "road", layer_id, [Vector2(pts[0].x - 20.0, pts[0].y), Vector2(pts[0].x - 120.0, pts[0].y)], [NAN, NAN], false)
	bank_road["name"] = "bank_road_b1c"
	doc.add_entity("road", layer_id, bank_road)
	var n_roads: int = doc.ids_of_kind("road").size()
	var rid := sec.create_road()
	check(rid != "" and doc.has_entity(rid) and doc.ids_of_kind("road").size() == n_roads + 1, "Create road over the deck adds a road")
	var rp: Dictionary = doc.get_entity(rid).props
	check((rp["points"] as Array).size() == 4 and doc.get_entity(bid).props["road"] == rp["name"] and str(rp["name"]).ends_with("_road"), "with 4 points, named after the bridge, set as the bridge's road: " + str(rp["name"]))
	check(rp.has("junctions") and (rp["junctions"] as Array).size() == 1 and rp["junctions"][0]["at"] == "start" and rp["junctions"][0]["to"]["road"] == "bank_road_b1c", "its outer end joins the road end 20 m away: " + str(rp.get("junctions")))
	check(sec._road.disabled and sec._road_msg.text.contains("Road over the deck"), "the button is done once the bridge has its road")
	check(doc.undo(doc.scope_of(bid)) and not doc.has_entity(rid) and not doc.get_entity(bid).props.has("road"), "ONE undo step removes the road and the bridge's `road`")
	sec.queue_free()

	# the palette
	var pal: AssetsPanel = main.palette
	pal.start("bridge")
	check(map.tool is BridgeTool and (map.tool as BridgeTool).build_dir == pal.build_dir, "the palette starts the Bridge tool for kind bridge")
	pal.stop()
	check(not (map.tool is BridgeTool), "Stop leaves it")
	host.queue_free()
	await process_frame


func test_sizes() -> void:
	print("B1c: file sizes (editor-architecture.md 12.9)")
	for f: String in ["core/bridges.gd", "ui/map/tools/bridge_tool.gd", "ui/map/layers/bridge_layer.gd", "ui/inspector/sections/bridge_section.gd", "tests/run_b1c_tests.gd"]:
		var n := FileAccess.get_file_as_string("res://" + f).count("\n")
		check(n <= 500, "%s has %d lines (limit 500)" % [f, n])
