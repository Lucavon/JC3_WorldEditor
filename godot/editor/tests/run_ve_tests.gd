extends SceneTree
## VE slice 2 tests: the vanilla objects map layer (ui/map/layers/vanilla_layer.gd) on a real MapView: drawn only zoomed in, a
## click on a vanilla dot only describes it (no document change; Edit / Delete box), a drag from a dot makes its edit and moves
## it (one undo step), a box drag off a dot stays a box, the edit move rule (MoveRules: offset / position follow the marker
## from a drag, the Inspector, ...), edited objects found where vanilla has them, the View > Map layers toggle. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_ve_tests.gd
## Exit code 0 = all passed. Reads the vanilla index (build/cache/vanilla_index; the index checks are skipped without it).

const LAMP_LOC := "locations/world_locations/51x49/51x49_house"
const LAMP_OID := 0x22c44c0a93ed
const LAMP := Vector3(9890.3604, 1127.1055, 9140.376)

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
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	await test_layer()
	test_sync()
	test_move_rule()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func make() -> Dictionary:
	var ctx := EditorContext.new()
	ctx.doc = Document.new()
	ctx.doc.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [0.0, 0.0]})
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.shortcuts = Shortcuts.new()
	var map := MapView.new()
	map.size = Vector2(1000, 700)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	return {"ctx": ctx, "map": map}


func test_layer() -> void:
	print("the layer on a map")
	var ui := make()
	var ctx: EditorContext = ui["ctx"]
	var map: MapView = ui["map"]
	var vl := map.layer("vanilla") as VanillaLayer
	check(vl != null and vl.visible and vl.toggle_label() == "Vanilla objects", "registered with the map, on, View > Map layers item")
	check(vl.z < map.layer("entities").z, "drawn under our own markers")
	map.scale_px = 0.05
	map.queue_redraw()
	await process_frame
	check(vl.status.begins_with("zoom in"), "zoomed out: nothing drawn (%s)" % vl.status)
	if not ctx.vanilla_index.load_manifest():
		print("  skip  no vanilla index")
		map.queue_free()
		return
	vl.cats = ctx.vanilla_index.default_categories()
	map.center = Vector2(LAMP.x, LAMP.z)
	map.scale_px = 4.0
	for t: String in ctx.vanilla_index.tiles_in(Rect2(map.center - Vector2(200, 200), Vector2(400, 400))):
		ctx.vanilla_index.load_now(t)
	map.queue_redraw()
	await process_frame
	await process_frame
	check(vl.status == "" and ctx.vanilla_index.loaded_count() > 0, "zoomed in: drawn from the shared index")
	# a click on the lamp: its edit, one undo step
	var at := map.world_to_screen(Vector2(LAMP.x, LAMP.z))
	var rec := vl.object_at(map, at + Vector2(2, 1))
	check(rec.get("category") == "prop" and Vector2(rec["pos"].x, rec["pos"].z).distance_to(Vector2(LAMP.x, LAMP.z)) < 0.1 and
		str(rec.get("model", "")).ends_with("/streetlight_rural_a.lod"), "object_at: the lamp prefab's main model (%s)" % rec.get("model", ""))
	var id1 := vl.activate(map, at + Vector2(2, 1))
	var e: Entity = ctx.doc.get_entity(id1) if id1 != "" else null
	check(e != null and e.kind == "edit" and str(e.props["target"]).begins_with(LAMP_LOC + ":") and e.props.get("offset") == [0.0, 0.0, 0.0],
		"activate: an edit of that object (%s)" % (e.props.get("target") if e != null else ""))
	check(vl.activate(map, at + Vector2(2, 1)) == id1 and ctx.doc.ids_of_kind("edit").size() == 1, "again: the same edit")
	check(vl.activate(map, map.world_to_screen(Vector2(-16000.0, -16000.0))) == "", "open sea: no object, no edit")
	check(vl._origin_of(id1) is Vector3 and (vl._origin_of(id1) as Vector3).distance_to(rec["pos"]) < 0.01,
		"the edited object is found where vanilla has it (highlight)")
	# through the Select tool. A click on a dot: described, the document untouched
	check(MapLayer.new().activate(map, at) == "" and MapLayer.new().hit(map, at) == "" and MapLayer.new().describe(map, at) == "",
		"a layer without hit / describe / activate answers \"\" (the defaults)")
	ctx.doc.remove_entity(id1)
	var edits0 := ctx.doc.ids_of_kind("edit").size()
	ctx.doc.dirty = false
	click(map, at + Vector2(1, 1), at + Vector2(1, 1))
	check(not ctx.doc.dirty and ctx.doc.ids_of_kind("edit").size() == edits0 and ctx.selection.primary == "",
		"a click on the lamp's dot: no edit, the project stays unchanged, nothing selected")
	check(not vl.described.is_empty() and vl.box != null and vl.box.visible and vl._box_text.text.begins_with("Streetlight rural A (51x49 house)"),
		"... it is described: the Edit / Delete box says %s" % (vl._box_text.text if vl._box_text != null else "?"))
	# a drag from a dot: the edit is made, selected and moved, ONE undo step for both
	var scope_n := ctx.doc.ids_of_kind("layer").size()
	press_drag(map, at + Vector2(1, 1), Vector2(40, 0))
	var made: Array = ctx.doc.ids_of_kind("edit")
	var eid := ctx.selection.primary
	check(made.size() == edits0 + 1 and eid != "" and ctx.doc.get_entity(eid).kind == "edit", "a drag from the dot: exactly one edit, selected")
	var p1 := VanillaEdits._v3(ctx.doc.get_entity(eid).props["pos"])
	var off := VanillaEdits._v3(ctx.doc.get_entity(eid).props.get("offset"))
	check(p1.x - LAMP.x > 9.0 and absf((p1.x - LAMP.x) - off.x) < 0.05, "the same drag moved it: %.1f m east, offset x %.1f" % [p1.x - LAMP.x, off.x])
	var sc := ctx.doc.scope_of(eid)
	check(ctx.doc.undo_label(sc).begins_with("Undo Move Streetlight rural A"), "the undo step is named after the object: " + ctx.doc.undo_label(sc))
	ctx.doc.undo(sc)
	check(ctx.doc.ids_of_kind("edit").size() == edits0 and ctx.doc.ids_of_kind("layer").size() == scope_n, "one undo: the edit is gone again (made + moved = one step)")
	ctx.doc.redo(sc)
	check(ctx.doc.ids_of_kind("edit").size() == edits0 + 1, "redo: back")
	ctx.doc.undo(sc)
	# a box drag that starts off a dot stays a box
	var far := map.world_to_screen(Vector2(-16000.0, -16000.0))
	var tool: MapTool = map.tools.active
	var press := InputEventMouseButton.new()
	press.button_index = MOUSE_BUTTON_LEFT
	press.pressed = true
	press.position = far
	map._gui_input(press)
	var mv := InputEventMouseMotion.new()
	mv.position = far + Vector2(30, 30)
	map._gui_input(mv)
	check(tool is SelectTool and (tool as SelectTool)._intent == SelectTool.Intent.BOX, "a drag from off any dot: a box selection")
	var rel := InputEventMouseButton.new()
	rel.button_index = MOUSE_BUTTON_LEFT
	rel.position = mv.position
	map._gui_input(rel)
	check(ctx.doc.ids_of_kind("edit").size() == edits0, "... and no edit")
	# the box's Edit / Delete: one undo step each, the edit selected
	click(map, at + Vector2(1, 1), at + Vector2(1, 1))
	(vl.box.find_child("BoxEdit", true, false) as Button).pressed.emit()
	var ed := ctx.selection.primary
	check(ed != "" and ctx.doc.get_entity(ed).kind == "edit" and ctx.doc.get_entity(ed).props["op"] == "move" and not vl.box.visible,
		"Edit: the edit made and selected, the box closes")
	ctx.doc.undo(ctx.doc.scope_of(ed))
	check(ctx.doc.ids_of_kind("edit").size() == edits0, "one undo: gone")
	click(map, at + Vector2(1, 1), at + Vector2(1, 1))
	(vl.box.find_child("BoxDelete", true, false) as Button).pressed.emit()
	var de := ctx.selection.primary
	check(de != "" and ctx.doc.get_entity(de).props["op"] == "delete" and not ctx.doc.get_entity(de).props.has("offset"),
		"Delete: an edit with op delete (no offset)")
	ctx.doc.undo(ctx.doc.scope_of(de))
	check(ctx.doc.ids_of_kind("edit").size() == edits0, "one undo: the object is back")
	# VE3: hover, several objects under the cursor (which one? / Alt+click), kinds on / off, readable names
	ctx.doc.dirty = false
	map.world_cursor.emit(map.screen_to_world(at + Vector2(40, 40)))
	map.world_cursor.emit(map.screen_to_world(at + Vector2(1, 1)))  # the mouse stops on the lamp inside a burst
	var th := Time.get_ticks_msec()
	while Time.get_ticks_msec() - th < 300:
		await process_frame
	check(str(vl.hovered.get("model", "")).ends_with("streetlight_rural_a.lod"), "hover: the lamp is the hovered dot (ring + name)")
	map.queue_redraw()
	await process_frame
	var c3 := vl.candidates(map, at + Vector2(1, 1))
	check(c3.size() >= 1 and str(c3[0]["model"]).ends_with("streetlight_rural_a.lod"), "candidates: nearest first, the prefab once (%d here)" % c3.size())
	var crowd := Vector2.ZERO
	var crowd_n := 0
	for dx in range(-60, 61, 6):  # a spot near the lamp with several objects under the cursor
		for dz in range(-60, 61, 6):
			var s := map.world_to_screen(Vector2(LAMP.x + dx, LAMP.z + dz))
			var n := vl.candidates(map, s).size()
			if n > crowd_n:
				crowd_n = n
				crowd = s
	check(crowd_n >= 2, "a spot with several objects under the cursor (%d)" % crowd_n)
	if crowd_n >= 2:
		vl.describe(map, crowd)
		var first := str(vl.described["target"])
		check(vl._box_which.visible and vl._box_which.item_count == crowd_n and vl.pick_index == 0, "the box lists them: which one?")
		vl.force_cycle = true
		vl.describe(map, crowd)
		check(vl.pick_index == 1 and str(vl.described["target"]) != first, "Alt+click again: the next one")
		vl.force_cycle = false
		vl.describe(map, crowd)
		check(vl.pick_index == 0, "a plain click again: back to the nearest")
		vl._box_which.item_selected.emit(crowd_n - 1)
		check(vl.pick_index == crowd_n - 1 and str(vl.described["target"]) == str(vl.candidates_shown[crowd_n - 1]["target"]), "picked from the list")
		check(not ctx.doc.dirty, "... none of that changed the project")
	var cat := str(rec["category"])
	vl.set_category(cat, false)
	check(vl.candidates(map, at + Vector2(1, 1)).filter(func(r: Dictionary) -> bool: return str(r["target"]) == str(rec["target"])).is_empty(),
		"kind %s switched off: its dots are not clickable" % cat)
	vl.set_category(cat, true)
	check(VanillaEdits.pretty_target("locations/x/49x43_town:mdicfl:953") == "building piece 953 (49x43 town)" and
		VanillaEdits.pretty_record({"model": "models/a/streetlight_rural_a.lod", "location": "locations/w/51x49_house"}) == "Streetlight rural A (51x49 house)",
		"readable names, never the raw target")
	# the layer is off: no click turns into an edit
	vl.visible = false
	check(vl.activate(map, at + Vector2(2, 1)) == "", "off in View > Map layers: not clickable")
	vl.visible = true
	map.queue_free()


func click(map: MapView, at: Vector2, up: Vector2) -> void:
	var press := InputEventMouseButton.new()
	press.button_index = MOUSE_BUTTON_LEFT
	press.pressed = true
	press.position = at
	map._gui_input(press)
	var rel := InputEventMouseButton.new()
	rel.button_index = MOUSE_BUTTON_LEFT
	rel.position = up
	map._gui_input(rel)


func press_drag(map: MapView, at: Vector2, by: Vector2) -> void:
	var press := InputEventMouseButton.new()
	press.button_index = MOUSE_BUTTON_LEFT
	press.pressed = true
	press.position = at
	map._gui_input(press)
	for k in 5:
		var mv := InputEventMouseMotion.new()
		mv.position = at + by * (k + 1) / 5.0
		map._gui_input(mv)
	var rel := InputEventMouseButton.new()
	rel.button_index = MOUSE_BUTTON_LEFT
	rel.position = at + by
	map._gui_input(rel)


func test_sync() -> void:
	print("edit marker moves -> offset / position (the MoveRules rule, registered by EditorContext)")
	var ui := make()
	var ctx: EditorContext = ui["ctx"]
	var map: MapView = ui["map"]
	var d := ctx.doc
	check(MoveRules.has_rule("edit"), "EditorContext registered the edit move rule")
	var res := {"action": "edit", "target": LAMP_LOC + ":%012x" % LAMP_OID, "target_kind": "object", "loc": LAMP_LOC,
		"oid": "%012x" % LAMP_OID, "cls": "CRigidObject", "pos": LAMP}
	var id_: String = VanillaEdits.create_edit(d, res, LAMP)["edit"]
	d.begin_interaction("Move edit")
	for i in 5:
		MoveRules.move(d, id_, [LAMP.x + (i + 1) * 2.0, LAMP.y, LAMP.z])
	d.end_interaction()
	check(d.get_entity(id_).props["offset"] == [10.0, 0.0, 0.0], "a 10 m drag: offset 10 0 0 (%s)" % str(d.get_entity(id_).props["offset"]))
	var scope := d.scope_of(id_)
	d.undo(scope)
	check(d.get_entity(id_).props["offset"] == [0.0, 0.0, 0.0] and VanillaEdits._v3(d.get_entity(id_).props["pos"]).distance_to(LAMP) < 0.01,
		"one undo restores marker and offset")
	check(d.can_redo(scope), "... and redo is still there (undo wrote nothing new)")
	d.redo(scope)
	check(d.get_entity(id_).props["offset"] == [10.0, 0.0, 0.0], "redo: offset 10 again")
	# the Inspector's pos row goes through the same rule: one batch, offset follows
	var c := EntitySource.new(d, id_).set_value("pos", [LAMP.x + 10.0, LAMP.y, LAMP.z + 3.0])
	d.execute(c)
	check(d.get_entity(id_).props["offset"] == [10.0, 0.0, 3.0], "a pos typed in the Inspector moves the offset too (%s)" % str(d.get_entity(id_).props["offset"]))
	d.undo(scope)
	check(d.get_entity(id_).props["offset"] == [10.0, 0.0, 0.0], "... one undo")
	# position form: follows the marker
	d.set_property(id_, "position", [1.0, 2.0, 3.0])
	d.set_property(id_, "offset", Absent.instance)  # removes the key
	d.begin_interaction("Move edit")
	MoveRules.move(d, id_, [LAMP.x + 5.0, LAMP.y, LAMP.z + 3.0])
	d.end_interaction()
	check(VanillaEdits._v3(d.get_entity(id_).props["position"]).distance_to(Vector3(LAMP.x + 5.0, LAMP.y, LAMP.z + 3.0)) < 0.002,
		"an edit with position: position follows the marker")
	check(map.layer("vanilla").has_method("_on_changed") and not ("_edit_pos" in map.layer("vanilla")), "the map layer keeps no sync of its own")
	map.queue_free()


func test_move_rule() -> void:
	print("the edit move rule (model, no map): VanillaEdits.move_commands")
	var d := Document.new()
	d.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [0.0, 0.0]})
	var res := {"action": "edit", "target": LAMP_LOC + ":%012x" % LAMP_OID, "target_kind": "object", "loc": LAMP_LOC,
		"oid": "%012x" % LAMP_OID, "cls": "CRigidObject", "pos": LAMP}
	var id_: String = VanillaEdits.create_edit(d, res, LAMP)["edit"]
	var scope := d.scope_of(id_)
	d.begin_interaction("Move edit")
	for i in 5:
		for c: Command in VanillaEdits.move_commands(d, id_, [LAMP.x + (i + 1) * 2.0, LAMP.y, LAMP.z + (i + 1)]):
			d.execute(c)
	d.end_interaction()
	check(d.get_entity(id_).props["offset"] == [10.0, 0.0, 5.0], "5 drag steps: offset follows the marker (%s)" % str(d.get_entity(id_).props["offset"]))
	d.undo(scope)
	check(d.get_entity(id_).props["offset"] == [0.0, 0.0, 0.0] and VanillaEdits._v3(d.get_entity(id_).props["pos"]).distance_to(LAMP) < 0.01,
		"one undo: marker and offset back together")
	var one: Array = VanillaEdits.move_commands(d, id_, [LAMP.x + 3.0, LAMP.y, LAMP.z])
	d.execute(Commands.Batch.new(one, "Move edit", scope))
	check(one.size() == 2 and d.get_entity(id_).props["offset"] == [3.0, 0.0, 0.0], "a single move (Inspector / paste): one batch, offset 3 0 0")
	check(VanillaEdits.move_commands(d, id_, d.get_entity(id_).props["pos"]).size() == 1, "no move: pos only, offset untouched")
	d.set_property(id_, "position", [1.0, 2.0, 3.0])
	for c: Command in VanillaEdits.move_commands(d, id_, [LAMP.x, LAMP.y + 4.0, LAMP.z]):
		d.execute(c)
	check(VanillaEdits._v3(d.get_entity(id_).props["position"]).distance_to(Vector3(LAMP.x, LAMP.y + 4.0, LAMP.z)) < 0.002,
		"an edit with position: position follows the marker")
	var other := d.new_id()
	d.execute(Commands.AddEntity.new("prop", "L", {"name": "crate", "pos": [0.0, 0.0, 0.0]}, other))
	var oc: Array = VanillaEdits.move_commands(d, other, [5.0, 0.0, 0.0])
	check(oc.size() == 1 and (oc[0] as Commands.SetProperty).prop == "pos", "any other kind: just its pos")

