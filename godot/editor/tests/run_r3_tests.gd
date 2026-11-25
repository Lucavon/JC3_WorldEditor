extends SceneTree
## Round 3 of the UI redesign (docs/work-plans/ui-redesign.md §R3), one section per work package. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_r3_tests.gd
## Exit code 0 = all passed. Never saves a project.

const FIXTURES := "res://tests/fixtures/validation"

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
	test_r3a_validator()
	await test_r3a_live()
	test_r3a_parity()
	test_r3a_messages()
	await test_r3a_main()
	await test_r3b_main()
	await test_r3b_roleplay()
	await test_r3c()
	await test_r3d()
	await test_r3e()
	test_steep_places()
	test_stale_rows()
	await test_r3f()
	await test_r3f_chaos_capable()
	await test_dict_forms()
	test_whole_chaos_size()
	await test_r3g()
	await test_r3h()
	await test_r3i()
	await test_r3j()
	await test_r3k()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


# --- R3-a: the validation core -----------------------------------------------------------------------------------------------------

## A document of a fixture's layers (the loader's own entity mapping).
func fixture_doc(fx: Dictionary) -> Document:
	var doc := Document.new()
	var loader := JC3ProjLoader.new()
	for l: Dictionary in fx["layers"]:
		var lp: Dictionary = (l["layer"] as Dictionary).duplicate(true)
		var lid: String = lp["id"]
		lp.erase("id")
		doc.load_entity("layer", lid, "", lp)
		for s: Dictionary in l["entities"]:
			loader._load_entity(doc, s)
	return doc


func test_r3a_validator() -> void:
	print("R3-a: the validator")
	Schemas.use_builtin()
	var doc := Document.new()
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island"})
	doc.load_entity("prop", "p1", "lay", {"name": "a"})
	doc.load_entity("prop", "p2", "lay", {"name": "b", "flag": true})
	var v := Validator.new()
	v.bind(doc)
	v.register({"id": "prop.flagged", "severity": "warning", "text": "flagged", "field": "flag", "kinds": ["prop"], "fixes": ["x.fix"],
		"check": func(d: Document, id: String): return d.get_entity(id).props.get("flag", false)})
	v.register({"id": "any.named_b", "severity": "info", "text": "b", "check": func(d: Document, id: String): return "it is b" if d.get_entity(id).props.get("name") == "b" else ""})
	var ps := v.problems()
	check(ps.size() == 2 and v.problems_of("p2").size() == 2 and v.problems_of("p1").is_empty(), "rules see their kinds; layers only when named: " + str(ps.map(func(p: Dictionary) -> String: return p["rule"])))
	var f: Dictionary = v.problems_at("p2", "flag")[0]
	check(f["severity"] == "warning" and f["text"] == "flagged" and f["fixes"] == ["x.fix"] and f["source"] == "checks" and f["point"] == -1,
		"a hit carries the rule's severity, text, field, fixes")
	check(v.problems_at("p2", "")[0]["text"] == "it is b", "a String hit is the problem's own text")
	check(Validator.worst(v.problems_of("p2")) == "warning" and v.worst_of("lay", true) == "warning" and v.worst_of("lay") == "", "worst of an entity and of its subtree")
	# published rows, de-duplication (the higher severity wins), stale
	v.register({"id": "prop.slope", "severity": "warning", "text": "steep", "field": "pos", "kinds": ["prop"],
		"check": func(_d: Document, id: String): return id == "p1"})
	v.publish("bg", [{"rule": "prop.slope", "entity": "p1", "severity": "error", "text": "the builder refuses the slope"},
		{"rule": "prop.gone", "entity": "nope", "text": "removed entity"}])
	var rows: Array = v.problems_at("p1", "pos")
	check(rows.size() == 1 and rows[0]["severity"] == "error" and rows[0]["check"] == "bg", "the same (rule, entity, field) twice: one row, the higher severity")
	check(v.problems().all(func(p: Dictionary) -> bool: return p["entity"] != "nope"), "a background row of a removed entity is dropped")
	v.set_stale("bg", true)
	check(not v.problems_at("p1", "pos")[0]["stale"] and v.problems_at("p1", "pos")[0]["severity"] == "warning",
		"set_stale: the stale error gives way to the editor's fresh row of the same problem")
	v.clear_published("bg")
	check(v.problems_at("p1", "pos")[0]["severity"] == "warning", "clearing the source leaves the editor's own row")
	check(v.counts() == {"errors": 0, "warnings": 2, "infos": 1} and v.errors().is_empty(), "counts and errors(): " + str(v.counts()))


func test_r3a_live() -> void:
	print("R3-a: live evaluation")
	Schemas.use_builtin()
	var doc := Document.new()
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island"})
	doc.load_entity("prop", "p1", "lay", {"name": "a"})
	var v := Validator.new()
	v.bind(doc)
	v.register({"id": "prop.flagged", "severity": "error", "text": "f", "kinds": ["prop"], "check": func(d: Document, id: String): return d.get_entity(id).props.get("flag", false)})
	v.problems()
	var n := [0]
	v.changed.connect(func() -> void: n[0] += 1)
	doc.set_property("p1", "flag", true, false)
	doc.set_property("p1", "name", "b", false)
	await process_frame
	check(n[0] == 1 and v.errors().size() == 1, "two edits, one re-evaluation on the next frame, the problem is there (%d)" % n[0])
	doc.undo(doc.scope_of("p1"))
	doc.undo(doc.scope_of("p1"))
	await process_frame
	check(n[0] == 2 and v.problems().is_empty(), "undo clears it again")
	await process_frame
	check(n[0] == 2, "no change, no signal")


func test_r3a_parity() -> void:
	print("R3-a: schema rules = the builder's (parity fixtures, tools/editor/test_r3a.py runs the same files)")
	check(Schemas.use_dir(JC3ProjLoader.new().schema_path()), "the project schemas load")
	var files := Array(DirAccess.get_files_at(FIXTURES)).filter(func(f: String) -> bool: return f.ends_with(".json"))
	check(files.size() >= 5, "the fixtures: " + str(files))
	for f: String in files:
		var fx: Dictionary = JSON.parse_string(FileAccess.get_file_as_string(FIXTURES.path_join(f)))
		var doc := fixture_doc(fx)
		var v := Validator.new()
		v.bind(doc)
		SchemaRules.register_all(v)
		var got: Array = []
		for p: Dictionary in v.problems():
			if v.rule(p["rule"]).get("origin", "") == "schema":
				got.append("%s|%s|%s|%s|%d" % [p["rule"], p["entity"], p["field"], p["severity"], p["point"]])
		var want: Array = []
		for x: Dictionary in fx["expect"]:
			want.append("%s|%s|%s|%s|%d" % [x["rule"], x["entity"], x["field"], x["severity"], int(x.get("point", -1))])
		got.sort()
		want.sort()
		check(got == want, "%s: %s" % [f, "same as the builder" if got == want else "want %s got %s" % [want, got]])
	# the three placement refusals of today and the region / border rules are registered rules now
	var v2 := Validator.new()
	SchemaRules.register_all(v2)
	for id: String in ["province.needs_region", "landmark.needs_building", "audio_zone.needs_terrain_audio", "settlement.needs_border",
			"province.points.max_spacing", "settlement.points.min_items"]:
		check(v2.has_rule(id) and v2.rule(id)["severity"] == "error", "rule %s is an error (builder-enforced)" % id)
	# a big project: 3000 props (every 10th a chaos object), 30 settlements, every rule of the editor
	var big := Document.new()
	big.load_entity("layer", "lay", "", {"name": "L", "kind": "island"})
	for i in 3000:
		var pr := {"name": "p%d" % i, "pos": [float(i % 60) * 30.0, 0, float(i / 60) * 30.0], "asset": "a.rbm"}
		if i % 10 == 0:
			pr["chaos"] = {"type": "FUEL_TANK", "required": true}
		big.load_entity("prop", "p%d" % i, "lay", pr)
	for i in 30:
		var x := float(i % 6) * 300.0
		var z := float(i / 6) * 300.0
		big.load_entity("settlement", "s%d" % i, "lay", {"name": "s%d" % i, "pos": [x, 0, z], "type": 13, "points": [[0, 0, 0], [200, 0, 0], [200, 0, 200], [0, 0, 200]]})
	var vb := Validator.new()
	vb.bind(big)
	SchemaRules.register_all(vb)
	SectionRules.register_all(vb)
	var tc := Time.get_ticks_usec()
	ModelCatalog.chaos_capable("")  # R3-f: the model catalogue (3.6 MB) is read once per session, on the first chaos prop
	check((Time.get_ticks_usec() - tc) / 1000.0 < 250.0, "the catalogue for chaos.not_destructible loads once: %.0f ms" % ((Time.get_ticks_usec() - tc) / 1000.0))
	var t0 := Time.get_ticks_usec()
	var n := vb.evaluate().size()
	var ms := (Time.get_ticks_usec() - t0) / 1000.0
	check(ms < 100.0, "every rule over 3030 entities: %.0f ms (%d problems)" % [ms, n])
	check(v2.rule("province.needs_region")["fixes"] == ["province.create_region", "province.choose_region"] and v2.rule("province.needs_region")["field"] == "parent",
		"province.needs_region: field Parent, the two fixes")


func test_r3a_messages() -> void:
	print("R3-a: Messages shows the validator as source Checks; the two APIs never report the same issue")
	Schemas.use_builtin()
	var doc := Document.new()
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island"})
	doc.load_entity("prop", "p1", "lay", {"name": "a", "flag": true})
	var v := Validator.new()
	v.bind(doc)
	v.register({"id": "prop.flagged", "severity": "error", "text": "flagged", "kinds": ["prop"], "check": func(d: Document, id: String): return d.get_entity(id).props.get("flag", false)})
	var m := Messages.new()
	m.attach_validator(v)
	m.set_problems("build", [{"severity": "warning", "text": "build-time only", "entity": "p1"}])
	check(m.sources() == ["checks", "build"] and m.counts()["errors"] == 1 and m.counts()["warnings"] == 1, "checks first, counted with the rest: " + str(m.sources()))
	check(m.problems_of("p1").size() == 2 and m.problems("checks")[0]["rule"] == "prop.flagged" and Messages.source_title("checks") == "Checks", "problems_of / problems(source)")
	check(m.duplicates().is_empty(), "no issue from both APIs")
	m.set_problems("build", [{"severity": "error", "text": "flagged", "entity": "p1"}])
	check(m.duplicates().size() == 1, "the duplicate test catches one reported twice")
	var changed: Array = []
	m.problems_changed.connect(func(s: String) -> void: changed.append(s))
	doc.set_property("p1", "flag", false, false)
	v.flush()
	check(changed == ["checks"] and m.problems("checks").is_empty(), "a validator change notifies as source checks")


func test_r3a_main() -> void:
	print("R3-a: the editor's validator (hm_island)")
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 800)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var ctx: EditorContext = main.ctx
	var doc: Document = main.doc
	var v := ctx.validator
	check(v != null and ctx.messages.validator == v, "ctx.validator, shown by ctx.messages")
	var ids := v.rule_ids()
	for id: String in ["province.needs_region", "landmark.needs_building", "audio_zone.needs_terrain_audio", "settlement.no_chaos", "chaos.outside_settlement",
			"people_spot.activity_mismatch", "water_box.rim_low", "water_box.buried", "water_box.bed_below_bottom"]:
		check(ids.has(id), "every editor refusal / warning has a rule: " + id)
	for id: String in ids:
		var r := v.rule(id)
		if r["text"] == "" or not Validator.SEVERITIES.has(r["severity"]) or not id.contains("."):
			check(false, "rule %s: a kind.what id, a severity and a text" % id)
	var t0 := Time.get_ticks_usec()
	v.mark_dirty()
	v.flush()
	var ms := (Time.get_ticks_usec() - t0) / 1000.0
	check(ms < 250.0, "a full evaluation of hm_island (%d entities) takes %.1f ms" % [doc.entities.size(), ms])
	check(ctx.messages.duplicates().is_empty(), "no issue from both APIs on hm_island")
	# an outpost without chaos objects: a warning on its Type, at once in Messages and the Inspector banner
	var layer := ""
	for id: String in doc.entities:
		if doc.get_entity(id).kind == "layer":
			layer = id
			break
	var pts := [[0, 0, 0], [100, 0, 0], [100, 0, 100], [0, 0, 100]]
	doc.execute(Commands.AddEntity.new("settlement", layer, {"name": "outpost_r3", "pos": [9000, 0, 9000], "label": "R3", "type": 13, "points": pts}, "ent_r3_out"))
	await process_frame
	var w := v.problems_at("ent_r3_out", "type")
	check(w.size() == 1 and w[0]["rule"] == "settlement.no_chaos" and w[0]["severity"] == "warning" and w[0]["fixes"] == ["settlement.add_chaos"],
		"the outpost's no-chaos warning is a problem on Type with its fix: " + str(w))
	ctx.selection.set_single("ent_r3_out")
	await process_frame
	var insp: Inspector = main.inspector
	check(insp.panel.mark_visible("type") and insp.problem_line.visible, "the Inspector marks it at Type and under its title")
	check(ctx.messages.problems("checks").any(func(p: Dictionary) -> bool: return p["entity"] == "ent_r3_out"), "and the Problems drawer (source Checks)")
	# a province without a region (the user's F4 case) is representable: the rule marks it
	doc.execute(Commands.AddEntity.new("province", layer, {"name": "prov_r3", "pos": [9000, 0, 9000], "label": "P", "points": pts}, "ent_r3_prov"))
	await process_frame
	check(v.problems_at("ent_r3_prov", "parent").any(func(p: Dictionary) -> bool: return p["rule"] == "province.needs_region" and p["severity"] == "error"),
		"a province under the layer: error province.needs_region on Parent")
	doc.undo(doc.scope_of("ent_r3_prov"))
	doc.undo(doc.scope_of("ent_r3_out"))
	await process_frame
	check(v.problems_of("ent_r3_out").is_empty() and v.problems_of("ent_r3_prov").is_empty(), "undo takes the problems with the entities")
	main.queue_free()
	h.queue_free()
	await process_frame


# --- R3-b: the problem surfaces -----------------------------------------------------------------------------------------------------

func _layer_of(doc: Document) -> String:
	for id: String in doc.entities:
		if doc.get_entity(id).kind == "layer":
			return id
	return ""


func test_r3b_main() -> void:
	print("R3-b: problems at the field, header, tab, Outliner, map, Play; the callout; the fixes")
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 800)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var ctx: EditorContext = main.ctx
	var doc: Document = main.doc
	var v := ctx.validator
	var layer := _layer_of(doc)
	var pts := [[0, 0, 0], [100, 0, 0], [100, 0, 100], [0, 0, 100]]
	# --- an outpost without chaos objects (mockup r02)
	doc.execute(Commands.AddEntity.new("settlement", layer, {"name": "outpost_b", "pos": [2100, 0, 400], "label": "B", "type": 13, "points": pts}, "ent_b_out"))  # (on the island: inside the region's province)
	ctx.selection.set_single("ent_b_out")
	await process_frame
	await process_frame
	var insp: Inspector = main.inspector
	var blk := insp.panel.problem_block_of("type")
	check(insp.panel.mark_visible("type") and blk != null, "Type carries the warning icon and its block")
	var fix: Button = blk.find_child("fix_settlement_add_chaos", true, false) if blk != null else null
	check(fix != null and not fix.disabled and fix.text == "Add chaos objects…", "... with its fix inline")
	check(insp.problem_line.visible and insp.problem_link.text == "1 problem" and insp.problem_where.text.contains("Type"), "the line under the title: 1 problem · Type")
	check(not insp.problem_box.visible, "a problem with a field is not repeated in the top banner")
	check(main.shell.tab_badge("inspector") == "warning", "the Inspector tab carries the worst severity")
	var tree: EntityTree = main.tree
	check(tree.mark_of("ent_b_out") == "warning", "the Outliner row has the warning icon")
	tree.item_of(layer).collapsed = true
	check(tree.mark_of(layer) == "warning", "a collapsed parent shows the worst under it")
	tree.item_of(layer).collapsed = false
	main.outliner.set_problems_only(true)
	var shown := doc.entities.keys().filter(func(i: String) -> bool: return tree.item_of(i) != null and tree.item_of(i).visible)
	check(shown.has("ent_b_out") and shown.has(layer) and shown.size() < doc.entities.size(), "only rows with problems (and their parents): %d rows" % shown.size())
	main.outliner.set_problems_only(false)
	var pl := main.map.layer("problems") as ProblemLayer
	check(pl != null and pl.marked(doc).has("ent_b_out") and pl.marked(doc)["ent_b_out"]["severity"] == "warning", "the map badge (a warning: not dashed)")
	var bp: BuildPlay = main.build_play
	PlayToolbar.refresh_play(bp)
	check(str(bp.play_badge.get_meta("token", "")) != "error", "a warning does not turn the Play badge red")
	check(bp.preflight.passes("Play") and bp.preflight.notes().size() >= 1 and not bp.preflight.visible, "warnings only: Play may start, the warning is a note")
	# --- a province without its region (mockup r01 / r03): placed, marked, fixed in one undo step
	doc.execute(Commands.AddEntity.new("province", layer, {"name": "prov_b", "pos": [9000, 0, 9000], "label": "P", "points": pts}, "ent_b_prov"))
	ctx.selection.set_single("ent_b_prov")
	await process_frame
	await process_frame
	check(insp.panel.problem_block_of("parent") != null and not insp.problem_box.visible, "R3-f: the error shows at the province's Region row (not in the top banner)")
	PlayToolbar.refresh_play(bp)
	check(bp.play_badge.visible and bp.play_badge.text == str(v.counts()["errors"]) and str(bp.play_badge.get_meta("token", "")) == "error", "an error turns the Play badge red with the error count")
	check(not bp.preflight.passes("Play") and bp.preflight.visible and bp.preflight.shown.any(func(p: Dictionary) -> bool: return p["rule"] == "province.needs_region"),
		"Play with an error: the pre-flight popover lists it, nothing starts")
	check(not bp.runner.running, "... and no job runs")
	bp.preflight.hide()
	var map: MapView = main.map
	MapCallout.after_place(map, Vector2(9050, 9050), "ent_b_prov")
	var co := MapCallout.of(map)
	await process_frame
	check(co.is_open() and co.title.text.begins_with("Province placed"), "the callout at the point: " + co.title.text)
	var cr: Button = co.find_child("fix_province_create_region", true, false)
	var ch: Button = co.find_child("fix_province_choose_region", true, false)
	check(cr != null and not cr.disabled and ch != null, "its fixes: Create region around it, Choose a region…")
	var ev := InputEventKey.new()
	ev.keycode = KEY_ESCAPE
	ev.pressed = true
	co._input(ev)
	check(not co.is_open(), "Esc closes the callout first")
	var regions_before := doc.ids_of_kind("region").size()
	check(ProblemMarks.run_fix("province.create_region", {"entity": "ent_b_prov"}, ctx.actions, ctx.selection), "run Create region around it")
	await process_frame
	var reg := doc.get_entity("ent_b_prov").parent
	check(doc.ids_of_kind("region").size() == regions_before + 1 and doc.get_entity(reg).kind == "region", "a new region, the province's parent")
	var grown := PackedVector2Array(Curves.world_points(doc, reg))
	var inner := Curves.world_points(doc, "ent_b_prov")
	check(inner.size() >= 3 and Array(inner).all(func(p: Vector2) -> bool: return Geometry2D.is_point_in_polygon(p, grown)), "its border surrounds the province")
	var left := v.problems_of("ent_b_prov") + v.problems_of(reg)
	check(left.is_empty(), "the province and the region have zero problems: " + str(left.map(func(p: Dictionary) -> String: return p["rule"])))
	doc.undo(doc.scope_of("ent_b_prov"))
	await process_frame
	check(doc.get_entity("ent_b_prov").parent == layer and doc.ids_of_kind("region").size() == regions_before, "one undo step takes the region away again")
	check(ctx.actions.available("province.choose_region")["ok"] == (FixActions.regions_of_layer(doc, layer).size() > 0), "Choose a region… is greyed exactly when the layer has none")
	doc.undo(doc.scope_of("ent_b_prov"))
	doc.undo(doc.scope_of("ent_b_out"))
	main.queue_free()
	h.queue_free()
	await process_frame


func click_map(map: MapView, w: Vector2) -> void:
	var press := InputEventMouseButton.new()
	press.button_index = MOUSE_BUTTON_LEFT
	press.pressed = true
	press.position = map.world_to_screen(w)
	map._gui_input(press)
	var rel := press.duplicate()
	rel.pressed = false
	map._gui_input(rel)


## Goal-driven role-play (plan R3-b done-when): someone who knows only the handbook makes an outpost and a province on an island without
## a region and gets them past Play's check: nothing refuses them, every problem says what to do and offers the fix, where it happened.
func test_r3b_roleplay() -> void:
	print("R3-b role-play: make an outpost and a province and get them past Play's check (a layer without a region)")
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 720)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var ctx: EditorContext = main.ctx
	var doc: Document = main.doc
	var map: MapView = main.map
	var shell: Shell = main.shell
	var bp: BuildPlay = main.build_play
	for r: String in doc.ids_of_kind("region"):  # (in memory only: this suite never saves)
		if doc.has_entity(r):
			doc.execute(Commands.RemoveEntity.new(r))
	await process_frame
	var props: Array = doc.ids_of_kind("prop").filter(func(p: String) -> bool: return not (doc.get_entity(p).props.get("chaos", {}) is Dictionary and not (doc.get_entity(p).props.get("chaos", {}) as Dictionary).is_empty()))
	check(not props.is_empty(), "the island has props to make chaos objects of")
	if props.is_empty():
		main.queue_free()
		return
	var at: Vector2 = doc.world_pos(props[0])
	map.center = at
	map.scale_px = 1.0
	# 1 the outpost: Add › Settlement, draw a square round the props, close it on its first point
	check(shell.run_action("add.settlement") and map.tool is DrawCurveTool, "Add › Settlement starts the outline tool")
	var sq := [at + Vector2(-60, -60), at + Vector2(60, -60), at + Vector2(60, 60), at + Vector2(-60, 60)]
	for w: Vector2 in sq:
		click_map(map, w)
	click_map(map, sq[0])
	await process_frame
	var out := ctx.selection.primary
	check(doc.has_entity(out) and doc.get_entity(out).kind == "settlement", "the outline closes into a settlement (selected)")
	var co := MapCallout.of(map)
	var w := ctx.validator.problems_at(out, "type")
	check(w.size() == 1 and w[0]["rule"] == "settlement.no_chaos", "it is marked at once: no chaos objects (a warning on Type)")
	check(co.is_open() and co.find_child("fix_settlement_add_chaos", true, false) != null, "the callout at the closing point says so and offers Add chaos objects…")
	(co.find_child("fix_settlement_add_chaos", true, false) as Button).pressed.emit()
	await process_frame
	check(ctx.validator.problems_at(out, "type").is_empty() and not co.is_open(), "Add chaos objects… made the props inside chaos objects: the warning is gone, the callout too")
	# 2 the province: Add › Province, draw it, close it: placed, marked, the fix creates its region
	map.tools.reset()
	check(shell.run_action("add.province") and map.tool is DrawCurveTool, "Add › Province starts the outline tool")
	var pv := [at + Vector2(-200, -200), at + Vector2(200, -200), at + Vector2(200, 200), at + Vector2(-200, 200)]
	for q: Vector2 in pv:
		click_map(map, q)
	click_map(map, pv[0])
	await process_frame
	var prov := ctx.selection.primary
	check(doc.has_entity(prov) and doc.get_entity(prov).kind == "province", "the province is placed although the layer has no region (nothing refused)")
	check(ctx.validator.problems_at(prov, "parent").any(func(p: Dictionary) -> bool: return p["rule"] == "province.needs_region"), "it is marked: it needs a region")
	var cr: Button = co.find_child("fix_province_create_region", true, false)
	var ch: Button = co.find_child("fix_province_choose_region", true, false)
	check(co.is_open() and cr != null and not cr.disabled and ch != null and ch.disabled and ch.tooltip_text.contains("No region"),
		"the callout: Create region around it, and Choose a region… greyed with the reason")
	PlayToolbar.refresh_play(bp)
	check(str(bp.play_badge.get_meta("token", "")) == "error", "▶ Play turns red")
	check(not bp.preflight.passes("Play") and bp.preflight.visible, "Play now: the pre-flight lists the error, nothing starts")
	var pf_fix: Button = bp.preflight.find_child("fix_province_create_region", true, false)
	check(pf_fix != null, "... with the same fix")
	bp.preflight.hide()
	cr.pressed.emit()
	await process_frame
	bp.preflight.builder.run_now()  # (the editor reruns the builder's check 1.5 s after an edit; the suite asks at once)
	var reg := doc.get_entity(prov).parent
	check(doc.has_entity(reg) and doc.get_entity(reg).kind == "region", "the fix made the region round the province")
	check(ctx.validator.errors().is_empty(), "no error left: " + str(ctx.validator.errors().map(func(p: Dictionary) -> String: return p["rule"])))
	PlayToolbar.refresh_play(bp)
	check(str(bp.play_badge.get_meta("token", "")) != "error", "▶ Play is green again")
	check(bp.preflight.passes("Play") and not bp.preflight.visible, "Play's check passes: the outpost and the province go to the build (the build itself: R3-f's in-game check)")
	main.queue_free()
	h.queue_free()
	await process_frame


# --- R3-c: transform per kind ----------------------------------------------------------------------------------------------------------

func _names(kind: String) -> Array:
	return Schemas.props_of(kind).map(func(d: Dictionary) -> String: return d["name"])


func test_r3c() -> void:
	print("R3-c: kinds declare their transform; stored headings are baked, not shown")
	check(Schemas.use_dir(JC3ProjLoader.new().schema_path()), "the project schemas load")
	var missing: Array = Schemas.kinds().keys().filter(func(k: String) -> bool: return not k.begins_with("layer") and not Schemas.kinds()[k].has("transform"))
	check(missing.is_empty(), "every kind declares its transform: " + str(missing))
	var bad: Array = []
	for k: String in Schemas.kinds():
		if k.begins_with("layer"):
			continue
		for part: String in Schemas.TRANSFORM_PARTS:
			if _names(k).has(part) != Schemas.transform_of(k).has(part):
				bad.append("%s.%s" % [k, part])
	check(bad.is_empty(), "no transform row a kind does not declare: " + str(bad))
	var sp := _names("settlement")
	check(not sp.has("yaw") and not sp.has("tilt") and not sp.has("roll") and Schemas.prop_def("settlement", "pos").get("show_axes") == "xz"
		and Schemas.label_of(Schemas.prop_def("settlement", "pos")) == "Origin", "a settlement: Origin X / Z only (no heading / tilt / roll)")
	check(["pos", "yaw", "tilt", "roll"].all(func(n: String) -> bool: return _names("prop").has(n)), "a prop keeps position, heading, tilt, roll")
	# a province turned by a stored heading, with a settlement inside it: bake keeps every world point and pose
	var doc := Document.new()
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island", "origin": [0, 0]})
	doc.load_entity("region", "reg", "lay", {"name": "r", "pos": [0, 0, 0], "yaw": 0, "label": "R", "province": "p", "province_label": "P"})
	doc.load_entity("province", "prov", "reg", {"name": "p", "pos": [500, 0, 300], "yaw": 30, "points": [[0, 0, 0], [200, 0, 0], [200, 0, 150], [0, 0, 150]]})
	doc.load_entity("settlement", "set", "prov", {"name": "s", "pos": [50, 0, 40], "yaw": 10, "points": [[0, 0, 0], [40, 0, 0], [40, 0, 40], [0, 0, 40]]})
	var before := Curves.world_points(doc, "prov")
	var child_w := doc.world_pos("set")
	var child_pts := Curves.world_points(doc, "set")
	var v := Validator.new()
	v.bind(doc)
	SchemaRules.register_all(v)
	check(v.problems_of("prov").any(func(p: Dictionary) -> bool: return p["rule"] == "transform.heading_applied" and p["severity"] == "info"),
		"a stored heading on a province: info transform.heading_applied (bake fix)")
	doc.execute_batch(BorderOps.bake_cmds(doc, "prov"), "bake")
	var after := Curves.world_points(doc, "prov")
	var same := before.size() == after.size()
	for i in mini(before.size(), after.size()):
		same = same and before[i].distance_to(after[i]) < 0.01
	check(same and float(doc.get_entity("prov").props["yaw"]) == 0.0, "baked: heading 0, every border point stays where it was")
	var cp := Curves.world_points(doc, "set")
	var kids_same := doc.world_pos("set").distance_to(child_w) < 0.01 and cp.size() == child_pts.size()
	for i in mini(cp.size(), child_pts.size()):
		kids_same = kids_same and cp[i].distance_to(child_pts[i]) < 0.01
	check(kids_same, "the child settlement keeps its position and its own border")
	check(not v.problems_of("prov").any(func(p: Dictionary) -> bool: return str(p["rule"]).begins_with("transform.")), "no transform problem left on the province")
	doc.undo(doc.scope_of("prov"))
	check(absf(float(doc.get_entity("prov").props["yaw"]) - 30.0) < 1e-6, "one undo step brings the heading back")
	check(BorderOps.with_stored_heading(doc).size() == 2, "the migration finds both stored headings (province 30, settlement 10)")
	# turning a border turns its points; R on the map does the same
	var p0: Vector2 = Curves.world_points(doc, "set")[1]
	doc.execute_batch(BorderOps.rotate_cmds(doc, "set", 90.0), "turn")
	var o := doc.world_pos("set")
	var p1: Vector2 = Curves.world_points(doc, "set")[1]
	check(absf((p1 - o).length() - (p0 - o).length()) < 0.01 and p1.distance_to(p0) > 1.0 and absf(float(doc.get_entity("set").props["yaw"]) - 10.0) < 1e-6,
		"Rotate border turns the points about the origin; the stored heading is untouched")
	var sel := Selection.new()
	sel.bind(doc)
	sel.set_single("set")
	var pts_before: Array = (doc.get_entity("set").props["points"] as Array).duplicate(true)
	SelectionOps.turn(doc, sel, 90.0)
	check(absf(float(doc.get_entity("set").props["yaw"]) - 10.0) < 1e-6 and str(doc.get_entity("set").props["points"]) != str(pts_before),
		"R turns a border's points, not a heading")
	# hidden parts the build ignores / refuses
	doc.load_entity("poi", "poi", "lay", {"name": "m", "pos": [0, 0, 0], "yaw": 45})
	doc.load_entity("building", "b", "lay", {"name": "h", "pos": [0, 0, 0], "yaw": 0, "tilt": 3, "unit": "x"})
	v.mark_dirty()
	check(v.problems_of("poi").any(func(p: Dictionary) -> bool: return p["rule"] == "transform.heading_ignored") and
		v.problems_of("b").any(func(p: Dictionary) -> bool: return p["rule"] == "transform.tilt_refused" and p["severity"] == "error"),
		"a POI's heading is ignored (info); a building's tilt is refused (error)")
	doc.execute_batch(BorderOps.reset_hidden_cmds(doc, "poi") + BorderOps.reset_hidden_cmds(doc, "b"), "reset")
	check(v.problems_of("poi").is_empty() and v.problems_of("b").is_empty(), "Reset clears both")
	# the Inspector: a region's own province fields hide once it has provinces; a border offers Rotate / Move
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 720)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var mdoc: Document = main.doc
	var regs: Array = mdoc.ids_of_kind("region")
	check(not regs.is_empty(), "hm_island has a region")
	if not regs.is_empty():
		main.ctx.selection.set_single(regs[0])
		await process_frame
		var pnl: PropertyPanel = main.inspector.panel
		var has_kids: bool = mdoc.children_of(regs[0]).any(func(c: String) -> bool: return mdoc.get_entity(c).kind == "province")
		check(pnl.rows.has("province_label") and (pnl.rows["province_label"] as Control).visible == not has_kids,
			"a region's own Province label row shows only while it has no province children (%s)" % has_kids)
		check(not pnl.rows.has("yaw") and pnl.rows.has("pos") and (pnl.rows["pos"] as Control).find_child("links", true, false) != null,
			"a region: Origin with Rotate border… · Move border to…, no Heading")
	check(main.ctx.actions.has_handler("transform.bake_all_headings") and main.shell.menus.item_action("Edit", "Bake border headings into their points") == "transform.bake_all_headings",
		"Edit › Bake border headings into their points")
	main.queue_free()
	h.queue_free()
	await process_frame


# --- R3-d: big lists get a picker --------------------------------------------------------------------------------------------------

func test_r3d() -> void:
	print("R3-d: option picker for big lists; no combo taller than 12 rows")
	check(Schemas.use_dir(JC3ProjLoader.new().schema_path()), "the project schemas load")
	var tall: Array = []
	var pickers := 0
	var chooser: Array = []
	for kind: String in Schemas.kinds():
		for d: Dictionary in Schemas.props_of(kind):
			if d.get("type") != "enum" or d.has("widget"):
				continue
			var ed := PropEditor.new(d)
			root.add_child(ed)
			var combos := ed.find_children("*", "OptionButton", true, false)
			if PropEditor.wants_picker(d):
				pickers += 1
				if not combos.is_empty() or ed.find_child("value_button", true, false) == null:
					tall.append("%s.%s (no value button)" % [kind, d["name"]])
			for o: OptionButton in combos:
				if o.get_popup().max_size.y > PropEditor.COMBO_ROWS * (EditorTheme.ROW + 2):
					tall.append("%s.%s" % [kind, d["name"]])
			for b: Button in ed.find_children("*", "Button", true, false):
				if b.text.begins_with("Choose"):
					chooser.append("%s.%s" % [kind, d["name"]])
			ed.free()
	check(tall.is_empty() and pickers >= 20, "every enum over 15 options is a value button (%d); every other combo shows at most 12 rows: %s" % [pickers, str(tall.slice(0, 4))])
	check(chooser.is_empty(), "no Choose… button beside a value: " + str(chooser))
	var md := Schemas.prop_def("settlement", "music_track")
	check((md["options"] as Array).size() == 65 and str(md["options"][0]["label"]) == "None", "the music list comes from options/music_tracks.json (65, None first)")
	var ed := PropEditor.new(md)
	root.add_child(ed)
	var got: Array = []
	ed.edited.connect(func(v) -> void: got.append(v))
	ed.set_value("MusicTrack_threat_c1r3")
	check(ed._value_name.text == "Threat c1r3 · combat (province)" and ed._value_detail.text.begins_with("MusicTrack_threat_c1r3"), "the value button: readable name, raw id as the second line")
	var pk := ed.open_picker()
	await process_frame
	var groups: Array = []
	for it: TreeItem in pk.tree.get_root().get_children():
		groups.append(it.get_text(0))
	check(groups[0] == "None" and groups.any(func(g: String) -> bool: return g.begins_with("Combat (")) and groups.any(func(g: String) -> bool: return g.begins_with("Cutscenes (")),
		"the picker: None on top, then the groups with counts: " + str(groups))
	check(pk.preview_name.text == "Threat c1r3 · combat (province)", "the current value is selected and previewed")
	pk.search.text = "region 2 heat"
	pk.search.text_changed.emit(pk.search.text)
	var sel := pk.tree.get_selected()
	check(sel != null and sel.get_text(0) == "Region 2 · heat", "search by words: 'region 2 heat' finds Region 2 · heat")
	pk.apply()
	await process_frame
	check(got == ["Region_2_Music_Heat"] and ed.picker == null, "Choose applies the value (one edit) and closes")
	var pk2 := ed.open_picker()
	pk2.search.text = "mm155"
	pk2.search.text_changed.emit(pk2.search.text)
	pk2.cancel_pick()
	await process_frame
	check(got.size() == 1, "Cancel changes nothing")
	var pk3 := ed.open_picker()
	var first: String = pk3.tree.get_root().get_children()[1].get_text(0)
	check(first.begins_with("Recent ("), "a field's recent choices come first next time: " + first)
	pk3.cancel_pick()
	ed.queue_free()
	var td := Schemas.prop_def("settlement", "type")
	check(PropEditor.wants_picker(td) and (td["options"] as Array).all(func(o: Dictionary) -> bool: return str(o.get("group", "")) != "" and not str(o["label"]).begins_with(str(o["value"]) + " ")),
		"settlement type: 27 readable names in Civilian / Military / Story and later game")
	await process_frame


# --- R3-e: the builder's pre-check in the editor ---------------------------------------------------------------------------------------

func test_r3e() -> void:
	print("R3-e: the builder's pre-check (build.py check) feeds the validator; Play runs it fresh")
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 720)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var ctx: EditorContext = main.ctx
	var doc: Document = main.doc
	var bp: BuildPlay = main.build_play
	var bc: BuilderCheckRunner = bp.preflight.builder
	check(bc != null and not bc.auto, "a builder check runner (no background runs in headless suites)")
	var layer := _layer_of(doc)
	var pts := [[0, 0, 0], [100, 0, 0], [100, 0, 100], [0, 0, 100]]
	doc.execute(Commands.AddEntity.new("settlement", layer, {"name": "far_r3e", "pos": [12000, 0, 12000], "label": "Far", "type": 13, "points": pts}, "ent_r3e_far"))
	var t0 := Time.get_ticks_msec()
	check(bc.run_now(), "build.py check answers for the unsaved state: " + (bc.last.failed if bc.last != null else ""))
	var ms := Time.get_ticks_msec() - t0
	check(ms < 6000, "within seconds (%d ms)" % ms)
	var rows := ctx.validator.problems_of("ent_r3e_far")
	check(rows.any(func(p: Dictionary) -> bool: return p["rule"] == "settlement.outside_provinces" and p["severity"] == "error" and p["check"] == "builder"),
		"the builder's error is a problem of the new settlement: " + str(rows.map(func(p: Dictionary) -> String: return p["rule"])))
	var nc := rows.filter(func(p: Dictionary) -> bool: return p["rule"] == "settlement.no_chaos")
	check(nc.size() == 1, "the editor's no-chaos warning and the builder's are one row (rule, entity, field)")
	check(not bp.preflight.passes("Play") and bp.preflight.shown.any(func(p: Dictionary) -> bool: return p["rule"] == "settlement.outside_provinces"),
		"Play refuses on the builder's error (fresh check)")
	bp.preflight.hide()
	doc.undo(doc.scope_of("ent_r3e_far"))
	await process_frame
	bc.run_now()
	check(ctx.validator.errors().is_empty(), "undone: no error left after the next check: " + str(ctx.validator.errors().map(func(p: Dictionary) -> String: return p["rule"])))
	main.queue_free()
	h.queue_free()
	await process_frame


# --- steep-sculpt: a builder problem of a place without an entity (a wall too steep for the terrain mesh) --------------------------------

func test_steep_places() -> void:
	print("steep-sculpt: the builder's problems of places (pos, no entity): one row and one map badge per place, centred on click")
	Schemas.use_builtin()
	var text := '@issue {"x": 1}
{"ok": false, "errors": 2, "warnings": 0, "seconds": 0.2, "issues": [' + 		'{"rule": "terrain.too_steep", "severity": "error", "entity": null, "field": "", "text": "Wall too steep here: A", "step": "terrain", "pos": [1770.7, 9408.0]},' + 		'{"rule": "terrain.too_steep", "severity": "error", "entity": null, "field": "", "text": "Wall too steep here: B", "step": "terrain", "pos": [1728.0, 9493.3]},' + 		'{"rule": "settlement.no_chaos", "severity": "warning", "entity": "s1", "field": "type", "text": "no chaos", "step": "regions", "pos": null}]}'
	var r := BuilderCheck.parse(text)
	check(r.failed == "" and not r.ok and r.rows.size() == 3, "the check's JSON answer is read: " + r.failed)
	check(r.rows[0]["pos"] == Vector2(1770.7, 9408.0) and r.rows[0]["entity"] == "" and r.rows[2]["pos"] == null,
		"a place keeps its world X / Z as a Vector2, an entity's row has none")
	var doc := Document.new()
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island"})
	var v := Validator.new()
	v.bind(doc)
	r.publish(v)
	var steep := v.problems().filter(func(p: Dictionary) -> bool: return p["rule"] == "terrain.too_steep")
	check(steep.size() == 2 and steep.all(func(p: Dictionary) -> bool: return p["severity"] == "error" and p["pos"] is Vector2),
		"two places, two error rows (not merged by rule / entity / field)")
	check(v.errors().size() == 2, "they count as errors (they block Build and Play)")
	v.publish("builder", r.rows + [r.rows[0].duplicate()])
	check(v.problems().filter(func(p: Dictionary) -> bool: return p["rule"] == "terrain.too_steep").size() == 2, "the same place twice: one row")
	var pl := ProblemLayer.new(v)
	var places := pl.places()
	check(places.size() == 2 and places[0]["pos"] == Vector2(1770.7, 9408.0) and places[0]["severity"] == "error",
		"the map's problem layer has a badge for each place: " + str(places))
	doc.load_entity("prop", "p1", "lay", {"name": "a"})
	doc.set_property("p1", "name", "b", false)
	v.flush()
	check(v.errors().is_empty() and pl.places().all(func(p: Dictionary) -> bool: return p["stale"]),
		"any edit marks place rows stale (dimmed, not counted) until the next check")


# --- stale background results (user 2026-10-29: a fixed road kept its errors and Play stayed blocked) ---------------------------------

func test_stale_rows() -> void:
	print("Background results: an edit makes its rows stale at once; Play reruns them; stale rows never count or block")
	Schemas.use_builtin()
	var doc := Document.new()
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island"})
	doc.load_entity("road", "r1", "lay", {"name": "r1"})
	doc.load_entity("road", "r2", "lay", {"name": "r2"})
	var v := Validator.new()
	v.bind(doc)
	v.register({"id": "road.slope", "severity": "error", "text": "too steep"})
	var answers := [[{"rule": "road.slope", "entity": "r1"}, {"rule": "road.slope", "entity": "r2"}]]
	var runs := [0]
	v.refresher("roads", func() -> void:
		runs[0] += 1
		v.publish("roads", answers[0]))
	v.publish("roads", answers[0])
	check(v.errors().size() == 2 and v.counts()["errors"] == 2, "two road errors")
	doc.set_property("r1", "name", "r1b", false)  # the user fixes road r1
	check(v.errors().size() == 1 and v.counts()["errors"] == 1 and v.problems_at("r1", "")[0]["stale"], "at once: r1's row is stale (shown dimmed, not counted, not blocking)")
	answers[0] = [{"rule": "road.slope", "entity": "r2"}]  # the next check finds r1 fixed
	var left := v.refresh_stale()
	check(runs[0] == 1 and left.is_empty() and v.problems_of("r1").is_empty() and v.errors().size() == 1, "refresh_stale reruns the source: r1 is gone, r2 stays")
	check(v.refresh_stale().is_empty() and runs[0] == 1, "nothing stale: no rerun")
	doc.set_property("r2", "name", "r2b", false)
	v.unregister("road.slope")
	v._refreshers.erase("roads")
	check(v.refresh_stale() == ["roads"] and v.errors().is_empty(), "a source that cannot rerun stays stale: its old rows do not block")
	var m := Messages.new()
	m.set_problems("build", [{"severity": "error", "text": "road r2: slope", "entity": "r2"}])
	check(m.counts()["errors"] == 1, "the last build's error counts")
	m.touch("r2")
	check(m.counts()["errors"] == 0 and m.problems("build")[0]["stale"], "edited since the build: dimmed, not counted")


# --- R3-f: placements instead of refusals, the Region row, Pick the building -----------------------------------------------------------

func test_r3f() -> void:
	print("R3-f: refusals became placements; the province's Region row; Pick the building")
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 720)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var ctx: EditorContext = main.ctx
	var doc: Document = main.doc
	var map: MapView = main.map
	var shell: Shell = main.shell
	check(Schemas.short_label("region") == "Region" and Schemas.kind_label("province").contains("belongs to a region") == false and
		str(Schemas.kinds()["province"]["tooltip"]).begins_with("Province: an area that belongs to a region"), "Add › Areas: Region / Province / Settlement with plain tooltips")
	var props: Array = doc.ids_of_kind("prop")
	var at: Vector2 = doc.world_pos(props[0]) if not props.is_empty() else Vector2(2100, 400)
	map.center = at
	map.scale_px = 1.0
	# a bow-tie province: placed, marked
	check(shell.run_action("add.province") and map.tool is DrawCurveTool, "Add › Province")
	check((map.tool as DrawCurveTool).status().contains("Region: "), "its status names the region it will join: " + (map.tool as DrawCurveTool).status())
	for q: Vector2 in [at + Vector2(-100, -100), at + Vector2(100, 100), at + Vector2(100, -100), at + Vector2(-100, 100)]:
		click_map(map, q)
	click_map(map, at + Vector2(-100, -100))
	await process_frame
	var bow := ctx.selection.primary
	check(doc.has_entity(bow) and doc.get_entity(bow).kind == "province" and ctx.validator.problems_at(bow, "points").any(func(p: Dictionary) -> bool: return p["rule"] == "province.points.no_self_cross"),
		"a crossing outline is placed and marked (province.points.no_self_cross), not refused")
	check(doc.get_entity(bow).parent != "" and doc.get_entity(doc.get_entity(bow).parent).kind == "region", "it joined the region that holds it")
	await process_frame
	var pnl: PropertyPanel = main.inspector.panel
	check(pnl.rows.has("parent") and (pnl.rows["parent"] as Control).is_visible_in_tree() and pnl.rows["parent"].find_child("links", true, false) != null,
		"the province's Region row is shown (not under Advanced), with Create region around it")
	var opt: OptionButton = (pnl.editors["parent"] as PropEditor).find_children("*", "OptionButton", true, false)[0]
	var items: Array = []
	for i in opt.item_count:
		items.append(opt.get_item_text(i))
	check(items.has("None (no region yet)") and items.size() >= 2, "its choices: None and the layer's regions: " + str(items))
	doc.undo(doc.scope_of(bow))
	# a landmark without its building: Pick the building
	var bs: Array = doc.ids_of_kind("building")
	check(not bs.is_empty(), "hm_island has buildings")
	if not bs.is_empty():
		var layer := _layer_of(doc)
		doc.execute(Commands.AddEntity.new("landmark", layer, {"name": "lm_r3f", "pos": [0, 0, 0]}, "ent_lm_r3f"))
		ctx.selection.set_single("ent_lm_r3f")
		await process_frame
		check(ctx.validator.problems_at("ent_lm_r3f", "of").any(func(p: Dictionary) -> bool: return p["rule"] == "landmark.needs_building"), "marked: it needs its building")
		check(shell.run_action("landmark.pick_building") and map.tool is PickEntityTool, "Pick the building starts a map pick")
		map.center = doc.world_pos(bs[0])
		map.scale_px = 1.0
		await process_frame
		var press := InputEventMouseButton.new()
		press.button_index = MOUSE_BUTTON_LEFT
		press.pressed = true
		press.position = map.world_to_screen(doc.world_pos(bs[0]))
		map.tools.active.input(map, press)
		await process_frame
		var lm: Entity = doc.get_entity("ent_lm_r3f")
		check(lm.parent == bs[0] and str(lm.props.get("of")) == bs[0] and ctx.validator.problems_of("ent_lm_r3f").is_empty() and map.tools.is_default(),
			"a click on the building: of = it, the landmark its child, no problem left, the pick ends (picked %s)" % lm.parent)
		doc.undo(doc.scope_of("ent_lm_r3f"))
		doc.undo(doc.scope_of("ent_lm_r3f"))
	main.queue_free()
	h.queue_free()
	await process_frame


## R3-f in-game check (2026-10-30): Add chaos objects… made rocks / walls chaos objects and the build failed mid-way. A model that can
## never be destroyed (catalogue dmg 0, not a whole vanilla chaos object's model) is left out by the fix and marked at its Chaos row.
func test_r3f_chaos_capable() -> void:
	print("R3-f: only props that can be destroyed become chaos objects")
	var cat := ProjectSettings.globalize_path("res://").path_join("../../build/godot_tests/r3f_catalogue.json").simplify_path()
	DirAccess.make_dir_recursive_absolute(cat.get_base_dir())
	var f := FileAccess.open(cat, FileAccess.WRITE)
	f.store_string(JSON.stringify({"format": 1, "kinds": {"models": [{"v": "models/r3f/rock.lod", "dmg": 0, "n": 0}, {"v": "models/r3f/crate.lod", "dmg": 3, "n": 3},
		{"v": "models/r3f/old.lod", "n": 1}]}}))
	f.close()
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 720)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	ModelCatalog.use_file(cat)
	var ctx: EditorContext = main.ctx
	var doc: Document = main.doc
	var shell: Shell = main.shell
	var sphere := ""
	for o: Dictionary in Schemas.prop_def("prop", "chaos").get("options", []):
		if o["value"] == "SPHERE_TANK":
			sphere = str(o.get("model", ""))
	check(ModelCatalog.chaos_capable("models/r3f/rock.lod") == 0 and ModelCatalog.chaos_capable("models/r3f/crate.lod") == 1
		and ModelCatalog.chaos_capable("models/r3f/old.lod") == -1 and ModelCatalog.chaos_capable("models/r3f/none.lod") == -1
		and sphere != "" and ModelCatalog.chaos_capable(sphere) == 1, "chaos_capable: no / yes / unknown (old catalogue, not listed) / a whole vanilla object's model")
	var layer := _layer_of(doc)
	var o0: Vector2 = doc.world_xf(layer)[0]
	var at := Vector2(9000, 9000)
	doc.execute(Commands.AddEntity.new("settlement", layer, {"name": "outpost_cc", "pos": [at.x - o0.x, 0, at.y - o0.y], "label": "CC", "type": 13,
		"points": [[0, 0, 0], [100, 0, 0], [100, 0, 100], [0, 0, 100]]}, "ent_cc_out"))
	for k: Array in [["ent_cc_rock", "models/r3f/rock.lod", 20], ["ent_cc_crate", "models/r3f/crate.lod", 40], ["ent_cc_old", "models/r3f/old.lod", 60]]:
		doc.execute(Commands.AddEntity.new("prop", layer, {"name": k[0], "asset": k[1], "pos": [at.x - o0.x + k[2], 0, at.y - o0.y + 50]}, k[0]))
	ctx.selection.set_single("ent_cc_out")
	await process_frame
	check(shell.run_action("settlement.add_chaos"), "Add chaos objects…")
	var is_chaos := func(id: String) -> bool: return doc.get_entity(id).props.get("chaos") is Dictionary and not (doc.get_entity(id).props["chaos"] as Dictionary).is_empty()
	check(not is_chaos.call("ent_cc_rock") and is_chaos.call("ent_cc_crate") and is_chaos.call("ent_cc_old"),
		"the rock is left as it is; the crate and the not-known model become chaos objects (the build has the last word on those)")
	check(str(ctx.messages.last().get("text", "")).contains("1 cannot be destroyed, left as they are: ent_cc_rock"), "the status says which props were left out: " + str(ctx.messages.last().get("text", "")))
	doc.execute(Commands.SetProperty.new("ent_cc_rock", "chaos", {"type": "FUEL_TANK", "required": true}, false))
	ctx.validator.flush()
	check(ctx.validator.problems_at("ent_cc_rock", "chaos").any(func(p: Dictionary) -> bool: return p["rule"] == "chaos.not_destructible"),
		"a rock made a chaos object by hand is marked at its Chaos row (chaos.not_destructible)")
	check(ctx.validator.problems_at("ent_cc_crate", "chaos").is_empty(), "the crate is fine")
	ModelCatalog.clear()
	main.queue_free()
	h.queue_free()
	await process_frame


## R3 leftovers (handoff 2026-10-30): detail_zone.dials and edit.values were JSON rows; now the dial_list / property_values forms.
func test_dict_forms() -> void:
	print("R3 leftovers: detail_zone.dials and edit.values are forms, not JSON rows")
	check(Schemas.use_dir(JC3ProjLoader.new().schema_path()), "the project schemas load")
	InspectorWidgets.register("dial_list", "res://ui/inspector/dial_list_widget.gd")
	InspectorWidgets.register("property_values", "res://ui/inspector/property_values_widget.gd")
	var dd := Schemas.prop_def("detail_zone", "dials")
	check((dd.get("options", []) as Array).size() == 13 and dd.get("widget") == "dial_list", "the dials come from options/detail_dials.json (13)")
	var dl: Control = InspectorWidgets.make(dd)
	root.add_child(dl)
	var got: Array = []
	dl.edited.connect(func(v) -> void: got.append(v))
	dl.set_lookup(func(f: String) -> Variant: return "draft" if f == "preset" else null)
	dl.set_value({"navmesh.max_slope": 50.0, "navmesh.step": 16})
	await process_frame
	var rws: Node = dl.find_child("rows", true, false)
	var ms: Node = dl.find_child("dial_navmesh_max_slope", true, false).find_child("value", true, false)
	var st: Node = dl.find_child("dial_navmesh_step", true, false).find_child("value", true, false)
	check(rws.get_child_count() == 2 and ms is SpinBox and st is OptionButton and (st as OptionButton).get_item_text((st as OptionButton).selected) == "16",
		"one row per dial: a number for the walkable slope, a combo of the allowed steps (16 chosen)")
	var sb := ms as SpinBox
	check(sb.max_value == 60 and sb.allow_greater and sb.suffix == "°" and sb.value == 50, "the number has the dial's unit; UF-1: its range can be typed past")
	dl.add_dial("terrain.grid_lod9")
	check(got.size() == 1 and int((got[0] as Dictionary)["terrain.grid_lod9"]) == 16, "Add a dial: it starts at the entity's preset's value (draft 16)")
	sb.value = 45
	check(got.size() == 2 and Schemas.same((got[1] as Dictionary)["navmesh.max_slope"], 45.0) and (got[1] as Dictionary).has("navmesh.step"), "changing a value is one edit of the whole dict")
	dl.remove_dial("navmesh.step")
	check(got.size() == 3 and not (got[2] as Dictionary).has("navmesh.step"), "× drops a dial")
	dl.queue_free()
	var pd := Schemas.prop_def("edit", "values")
	var pv: Control = InspectorWidgets.make(pd)
	root.add_child(pv)
	var pg: Array = []
	pv.edited.connect(func(v) -> void: pg.append(v))
	pv.set_value({"name": "tank_b", "0x1234ABCD": {"type": 5, "value": [1, 2, 3]}, "old": null, "raw": {"type": 11, "hex": "00ff"}})
	await process_frame
	check(pv.find_child("rows", true, false).get_child_count() == 4, "one row per property")
	var w := PropertyValuesWidget_decode(pv)
	check(w == [[0, "tank_b"], [5, "1, 2, 3"], [99, ""], [11, "00ff"]], "each row: what to write and the value as text: " + str(w))
	check(Schemas.same(pv.encode(5, "1, 2.5, 3"), {"type": 5, "value": [1, 2.5, 3]}) and Schemas.same(pv.encode(0, "12"), 12) and pv.encode(99, "x") == null
		and Schemas.same(pv.encode(3, " a b "), {"type": 3, "value": "a b"}) and Schemas.same(pv.encode(11, "00 ff"), {"type": 11, "hex": "00ff"}),
		"the stored form is what the builder reads (plain = keep the type, typed, raw hex, null = remove)")
	var row: Node = pv.find_child("prop_name", true, false)
	(row.find_child("value", true, false) as LineEdit).text = "tank_c"
	(row.find_child("value", true, false) as LineEdit).text_submitted.emit("tank_c")
	check(pg.size() == 1 and (pg[0] as Dictionary)["name"] == "tank_c" and (pg[0] as Dictionary).keys()[0] == "name", "editing a value: one edit, the order kept")
	(row.find_child("key", true, false) as LineEdit).text = "filename"
	(row.find_child("key", true, false) as LineEdit).text_submitted.emit("filename")
	check(pg.size() == 2 and (pg[1] as Dictionary).has("filename") and not (pg[1] as Dictionary).has("name") and (pg[1] as Dictionary).keys()[0] == "filename",
		"renaming a property keeps its place")
	pv.add_property()
	check(pg.size() == 3 and (pg[2] as Dictionary).has("property"), "Add a property adds an empty row")
	pv.queue_free()
	await process_frame


## R3 leftover: the map shows a whole vanilla chaos object's extent (its measured size), not only the preset model's footprint.
func test_whole_chaos_size() -> void:
	print("R3 leftover: the map's whole-object circle")
	var opt := {}
	for o: Dictionary in Schemas.prop_def("prop", "chaos").get("options", []):
		if o["value"] == "SPHERE_TANK":
			opt = o
	var doc := Document.new()
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island", "origin": [0, 0]})
	doc.load_entity("prop", "tank", "lay", {"name": "t", "pos": [0, 0, 0], "asset": opt.get("model", ""), "chaos": {"type": "SPHERE_TANK", "required": true}})
	doc.load_entity("prop", "other", "lay", {"name": "o", "pos": [0, 0, 0], "asset": "models/x.lod", "chaos": {"type": "SPHERE_TANK", "required": true}})
	doc.load_entity("prop", "plain", "lay", {"name": "p", "pos": [0, 0, 0], "asset": opt.get("model", "")})
	check(float(opt.get("size_m", 0)) > 10 and ChaosSection.whole_size(doc, "tank") == float(opt["size_m"]) and ChaosSection.whole_size(doc, "other") == 0.0
		and ChaosSection.whole_size(doc, "plain") == 0.0, "a sphere tank from its preset: the whole object's %d m; another model or a plain prop: none" % int(opt.get("size_m", 0)))


func PropertyValuesWidget_decode(pv: Control) -> Array:
	var out: Array = []
	for r: Node in pv.find_child("rows", true, false).get_children():
		var ob: OptionButton = r.find_child("what", true, false)
		out.append([ob.get_selected_id(), (r.find_child("value", true, false) as LineEdit).text])
	return out


# --- R3-g: pop-up Inspector windows (user R3-Q2: several at once, each pinned) ---------------------------------------------------------

func test_r3g() -> void:
	print("R3-g: pop-up property windows are pinned Inspectors; several stay open; the docked one follows the selection")
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 720)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var ctx: EditorContext = main.ctx
	var doc: Document = main.doc
	var wm: WindowManager = main.wm
	var layer := _layer_of(doc)
	var pts := [[0, 0, 0], [100, 0, 0], [100, 0, 100], [0, 0, 100]]
	doc.execute(Commands.AddEntity.new("settlement", layer, {"name": "outpost_g", "pos": [2100, 0, 400], "label": "G", "type": 13, "points": pts}, "ent_g_out"))
	doc.execute(Commands.AddEntity.new("province", layer, {"name": "prov_g", "pos": [2100, 0, 400], "label": "P", "points": pts}, "ent_g_prov"))
	await process_frame
	main.map.open_properties_requested.emit("ent_g_out")  # a double-click on the map
	var w1: PropertyWindow = wm.window_of(WindowManager.key_of(WindowManager.PROPERTY_KIND, "ent_g_out"))
	var w2: PropertyWindow = wm.open_properties("ent_g_prov") as PropertyWindow
	await process_frame
	await process_frame
	check(w1 != null and w2 != null and w1 != w2, "two pop-ups open at once (double-click, Properties…)")
	check(w1.inspector != null and w1.inspector.pinned == "ent_g_out" and w2.inspector.pinned == "ent_g_prov", "each is an Inspector pinned to its entity (no bare panel)")
	check(w1.inspector.panel.mark_visible("type") and w2.inspector.panel.problem_block_of("parent") != null, "with the same problem marks as the docked one")
	check(w2.title.begins_with("ⓧ") and w2.title.contains("prov_g") and w1.title.begins_with("⚠"), "titles: the worst problem, then Kind · name: %s | %s" % [w2.title, w1.title])
	check(not Rect2i(w1.position, w1.size).intersects(Rect2i(w2.position, w2.size)), "side by side: both stay visible")
	ctx.selection.set_single(layer)
	await process_frame
	check(main.inspector.shown_id() == layer and w1.inspector.shown_id() == "ent_g_out", "the docked Inspector follows the selection; the pop-ups keep theirs")
	var ev := InputEventKey.new()
	ev.keycode = KEY_ESCAPE
	ev.pressed = true
	w1.window_input.emit(ev)
	await process_frame
	check(not wm.has_window(WindowManager.key_of(WindowManager.PROPERTY_KIND, "ent_g_out")), "Esc closes a pop-up")
	doc.undo(doc.scope_of("ent_g_prov"))
	doc.undo(doc.scope_of("ent_g_out"))
	await process_frame
	check(not wm.has_window(WindowManager.key_of(WindowManager.PROPERTY_KIND, "ent_g_prov")), "a pop-up closes with its entity (undo)")
	main.queue_free()
	h.queue_free()
	await process_frame


# --- R3-h: the music preview in the picker -------------------------------------------------------------------------------------------

## Role-play (plan R3-h done-when): "give the region calmer music": open the region's music, look for exploration, listen (middle,
## +10 s), choose it.
func test_r3h() -> void:
	print("R3-h role-play: give the region calmer music (listen first)")
	check(Schemas.use_dir(JC3ProjLoader.new().schema_path()), "the project schemas load")
	var md := Schemas.prop_def("region", "music_track")
	check(str(md.get("preview", "")) == "music", "music fields declare a music preview (options file)")
	var ed := PropEditor.new(md)
	root.add_child(ed)
	var got: Array = []
	ed.edited.connect(func(v) -> void: got.append(v))
	ed.set_value("MusicTrack_threat_c1r3")
	var pk := ed.open_picker()
	await process_frame
	check(pk.audio != null and pk.preview_host.get_child_count() == 1, "the picker has the player in its preview pane")
	pk.search.text = "region 1 exploration"
	pk.search.text_changed.emit(pk.search.text)
	await process_frame
	var au: AudioPreview = pk.audio
	check(au.track == "Region_1_Music_Exp", "selecting a track hands it to the player: " + au.track)
	var t0 := Time.get_ticks_msec()
	while au.state == "making" and Time.get_ticks_msec() - t0 < 90000:
		await create_timer(0.25).timeout
	check(au.state == "ready" and au.length() > 30.0, "its preview is made from the game's bank and loads (%s, %.0f s): %s" % [au.state, au.length(), au.sample_label.text])
	check(au.sample_label.text.begins_with("preview: "), "it says which sample it plays")
	au.toggle()
	check(au.player.playing, "Play plays")
	au.jump_middle()
	check(absf(au.scrub.value - au.length() * 0.5) < 1.0, "Middle jumps to the middle (%.0f of %.0f s)" % [au.scrub.value, au.length()])
	var before := au.scrub.value
	au.seek_by(10.0)
	check(absf(au.scrub.value - before - 10.0) < 1.0, "+10 s")
	var sp := InputEventKey.new()
	sp.keycode = KEY_SPACE
	sp.pressed = true
	pk.tree.gui_input.emit(sp)
	check(not au.player.playing, "Space in the list pauses")
	pk.search.gui_input.emit(sp)
	check(not au.player.playing, "Space in the search box does not play (it types)")
	au.toggle()
	pk.apply()
	await process_frame
	check(got == ["Region_1_Music_Exp"] and (not is_instance_valid(au) or not au.player.playing), "Choose applies the calmer track and the preview stops with the picker")
	ed.queue_free()
	await process_frame


# --- R3-i: explaining fields; the event picker -----------------------------------------------------------------------------------------

func test_r3i() -> void:
	print("R3-i: help lines, Learn more, group help, fog-of-war texts, event chips + picker + the vanilla-event warning")
	check(Schemas.use_dir(JC3ProjLoader.new().schema_path()), "the project schemas load")
	var missing: Array = []
	for kind: String in ["region", "province", "settlement"]:
		for d: Dictionary in Schemas.props_of(kind):
			var adv: bool = bool(d.get("advanced", PropertyPanel.ADVANCED_NAMES.has(d["name"])))
			if not adv and str(d.get("help", "")) == "":
				missing.append("%s.%s" % [kind, d["name"]])
	check(missing.is_empty(), "every shown region / province / settlement field has a label and a help line: " + str(missing))
	check(str(Schemas.kinds()["region"].get("group_help", {}).get("Events (script hooks)", "")).contains("Leave empty"), "the Events group explains itself")
	var fd := Schemas.prop_def("province", "fow_warning_text")
	var fe := PropEditor.new(fd)
	root.add_child(fe)
	fe.set_value("hud_warning_fow")
	check(fe._value_name.text.begins_with("Cima Leon: Defenses active!") and fe._value_detail.text.begins_with("hud_warning_fow"), "fog of war: the game's text, the key as the second line")
	fe.queue_free()
	InspectorWidgets.register("event_list", "res://ui/inspector/event_list_widget.gd")
	check(EventTargets.available() and EventTargets.options().size() >= 300, "the vanilla event index is there (%d targets)" % EventTargets.options().size())
	var ed := PropEditor.new(Schemas.prop_def("region", "on_enter_event"))
	root.add_child(ed)
	var w: Control = ed.find_child("event_list", true, false)
	check(w != null, "an event list is chips (widget event_list), not a text field")
	var got: Array = []
	ed.edited.connect(func(v) -> void: got.append(v))
	var vid: String = EventTargets.options()[0]["value"]
	ed.set_value([vid])
	var chip: Control = w.find_child("chip_0", true, false)
	check(chip != null and chip.find_child("problem_mark", true, false) != null, "a vanilla target's chip: its readable name and a risk badge")
	var pk: OptionPicker = w.open_picker()
	await process_frame
	check(pk.options.size() >= 300 and pk.tree.get_root().get_child_count() >= 2, "+ Add event opens the picker over the index (grouped)")
	pk.search.text = "porto vena"
	pk.search.text_changed.emit(pk.search.text)
	await process_frame
	var sel := pk.tree.get_selected()
	check(sel != null and sel.get_text(0).to_lower().contains("porto vena"), "search by who fires it: " + (sel.get_text(0) if sel != null else "none"))
	pk.apply()
	await process_frame
	check(got.size() == 1 and (got[0] as Array).size() == 2 and (got[0] as Array)[0] == vid, "Choose adds it to the list (one edit)")
	ed.queue_free()
	var doc := Document.new()
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island"})
	doc.load_entity("region", "reg", "lay", {"name": "r", "label": "R", "province": "p", "province_label": "P", "on_enter_event": [vid]})
	var v := Validator.new()
	v.bind(doc)
	EventTargets.register(v)
	check(v.problems_at("reg", "on_enter_event").any(func(p: Dictionary) -> bool: return p["rule"] == EventTargets.RULE and p["severity"] == "warning"),
		"a vanilla target in an event list: warning events.vanilla_mission_trigger at that field")
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 720)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var regs: Array = main.doc.ids_of_kind("region")
	if not regs.is_empty():
		main.ctx.selection.set_single(regs[0])
		await process_frame
		var pnl: PropertyPanel = main.inspector.panel
		check((pnl.rows["label"] as Control).find_child("help", true, false) != null and (pnl.rows["label"] as Control).find_child("learn_more", true, false) != null,
			"the Inspector shows the help line and Learn more under a field")
		check(pnl.find_child("group_help", true, false) != null, "and the group help under the Events / Music headers")
	main.queue_free()
	h.queue_free()
	await process_frame


# --- R3-j: the Chaos object field (no JSON) --------------------------------------------------------------------------------------------

func test_r3j() -> void:
	print("R3-j role-play: make a prop a chaos object of the outpost without typing JSON")
	check(Schemas.use_dir(JC3ProjLoader.new().schema_path()), "the project schemas load")
	var raw: Array = []
	for kind: String in Schemas.kinds():
		if kind.begins_with("layer"):
			continue  # (layer settings: File › Project settings and the layer's own sections)
		for d: Dictionary in Schemas.props_of(kind):
			if d.get("type") == "dict" and not d.get("advanced", false) and not d.has("widget") and not InspectorSections.is_demoted(kind, d["name"]):
				raw.append("%s.%s" % [kind, d["name"]])
	check(raw.is_empty(), "no dict field is a JSON row any more (chaos, detail_zone.dials, edit.values have forms): " + str(raw))
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 720)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var ctx: EditorContext = main.ctx
	var doc: Document = main.doc
	var props: Array = doc.ids_of_kind("prop").filter(func(p: String) -> bool: return not (doc.get_entity(p).props.get("chaos") is Dictionary and not (doc.get_entity(p).props.get("chaos") as Dictionary).is_empty()))
	var pid: String = props[0]
	var at: Vector2 = doc.world_pos(pid)
	var layer := _layer_of(doc)
	var lp: Vector2 = at - Vector2(50, 50) - (doc.world_xf(layer)[0] as Vector2)
	doc.execute(Commands.AddEntity.new("settlement", layer, {"name": "outpost_j", "pos": [lp.x, 0, lp.y], "label": "J", "type": 13,
		"points": [[0, 0, 0], [100, 0, 0], [100, 0, 100], [0, 0, 100]]}, "ent_j_out"))
	await process_frame
	check(ctx.validator.problems_at("ent_j_out", "type").any(func(p: Dictionary) -> bool: return p["rule"] == "settlement.no_chaos"), "the outpost has no chaos object yet")
	ctx.selection.set_single(pid)
	await process_frame
	var pnl: PropertyPanel = main.inspector.panel
	var w: Control = (pnl.editors["chaos"] as PropEditor).find_child("chaos_object", true, false)
	check(w != null and (pnl.editors["chaos"] as PropEditor)._line == null, "the prop's Chaos object field is a form, no JSON text field")
	var sw: CheckButton = w.get("on_switch")
	sw.button_pressed = true
	await process_frame
	var c = doc.get_entity(pid).props.get("chaos")
	check(c is Dictionary and str(c.get("type")) == "FUEL_TANK" and bool(c.get("required")), "the switch makes it a chaos object (fuel tank, required): " + str(c))
	check(not ctx.validator.problems_at("ent_j_out", "type").any(func(p: Dictionary) -> bool: return p["rule"] == "settlement.no_chaos"), "the outpost's warning is gone")
	w = (main.inspector.panel.editors["chaos"] as PropEditor).find_child("chaos_object", true, false)
	var pp: OptionPicker = w.call("open_presets")
	pp.search.text = "sphere tank"
	pp.search.text_changed.emit(pp.search.text)
	pp.apply()
	await process_frame
	c = doc.get_entity(pid).props.get("chaos")
	check(c is Dictionary and str(c.get("type")) == "SPHERE_TANK" and int(c.get("amount", 0)) == 2500, "Presets › Sphere tank: its type and its vanilla 2,500 points in one step: " + str(c))
	w = (main.inspector.panel.editors["chaos"] as PropEditor).find_child("chaos_object", true, false)
	var pk: OptionPicker = w.call("open_picker")
	pk.search.text = "water tower"
	pk.search.text_changed.emit(pk.search.text)
	pk.apply()
	await process_frame
	c = doc.get_entity(pid).props.get("chaos")
	check(c is Dictionary and str(c.get("type")) == "WATER_TOWER" and not (c as Dictionary).has("amount"), "the type picker (readable names, search): water tower, its own vanilla points")
	doc.undo(doc.scope_of(pid))
	check(str(doc.get_entity(pid).props.get("chaos", {}).get("type", "")) != "WATER_TOWER", "Ctrl+Z undoes it (quick edits of one field merge into one step)")
	main.queue_free()
	h.queue_free()
	await process_frame


# --- R3-k: a chaos preset places the whole vanilla object ----------------------------------------------------------------------------

func test_r3k() -> void:
	print("R3-k role-play: put a whole vanilla sphere tank (platform, base, debris) into the outpost from the Presets menu")
	check(Schemas.use_dir(JC3ProjLoader.new().schema_path()), "the project schemas load")
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 720)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var ctx: EditorContext = main.ctx
	var doc: Document = main.doc
	var pid: String = doc.ids_of_kind("prop")[0]
	var old_asset := str(doc.get_entity(pid).props.get("asset", ""))
	ctx.selection.set_single(pid)
	await process_frame
	var w: Control = (main.inspector.panel.editors["chaos"] as PropEditor).find_child("chaos_object", true, false)
	var po: Array = w.call("preset_options")
	var sphere := -1
	var whole_first := true
	var seen_plain := false
	for o: Dictionary in po:
		var has_model: bool = (w.call("_options") as Array)[int(o["value"])].has("model")
		seen_plain = seen_plain or not has_model
		whole_first = whole_first and (not seen_plain or not has_model)
		if str(o["label"]) == "Sphere tank":
			sphere = int(o["value"])
			check(str(o["detail"]).contains("parts") and str(o["group"]).begins_with("Whole"), "Presets lists the sphere tank as a whole vanilla object: " + str(o["detail"]))
	check(po.size() > 16 and whole_first, "Presets is a searchable picker (%d presets), the whole vanilla objects first" % po.size())
	var model: String = str((w.call("_options") as Array)[sphere]["model"])
	check(model.ends_with("spheretank_spheretank.lod"), "the sphere tank's preset model is the vanilla tank: " + model)
	var pp: OptionPicker = w.call("open_presets")
	pp.search.text = "sphere tank"
	pp.search.text_changed.emit(pp.search.text)
	pp.apply()
	await process_frame
	var e := doc.get_entity(pid)
	check(str(e.props.get("asset")) == model and str((e.props.get("chaos", {}) as Dictionary).get("type", "")) == "SPHERE_TANK",
		"the preset sets the model and the chaos type together")
	w = (main.inspector.panel.editors["chaos"] as PropEditor).find_child("chaos_object", true, false)
	var wl: Label = w.get("whole")
	check(wl.text.contains("whole vanilla sphere tank") and wl.text.contains("base"), "the form says the build places the whole object: " + wl.text)
	doc.undo(doc.scope_of(pid))
	await process_frame
	e = doc.get_entity(pid)
	check(str(e.props.get("asset", "")) == old_asset and str((e.props.get("chaos", {}) as Dictionary).get("type", "")) != "SPHERE_TANK", "one Ctrl+Z undoes model and type together")
	doc.execute(Commands.SetProperty.new(pid, "chaos", {"type": "SPHERE_TANK", "required": true}), doc.scope_of(pid))
	await process_frame
	w = (main.inspector.panel.editors["chaos"] as PropEditor).find_child("chaos_object", true, false)
	var ub: Button = w.get("use_model")
	check(ub.visible and (w.get("whole") as Label).text.begins_with("Another model"), "another model: the form says so and offers the vanilla model")
	ub.pressed.emit()
	await process_frame
	check(str(doc.get_entity(pid).props.get("asset")) == model, "Use the vanilla sphere tank model sets it")
	main.queue_free()
	h.queue_free()
	await process_frame
