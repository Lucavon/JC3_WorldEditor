extends SceneTree
## A3 tests: per-section undo made readable: History stacks, interactions (a drag = one step per section), labels with the section name,
## the cross-section hint, the History view, the memory cap, text-field focus. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_a3_tests.gd
## Exit code 0 = all passed. Never saves a project.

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
	test_steps_and_labels()
	test_interaction()
	test_cross_section()
	test_history_rows_and_undo_to()
	test_coalescing()
	test_cap()
	test_text_field_rule()
	await test_select_tool_drag()
	await test_history_panel()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


class BigCmd extends Command:
	var id := ""
	var bytes := 0

	func _init(p_id: String, p_bytes: int) -> void:
		id = p_id
		bytes = p_bytes
		label = "Big stroke"

	func _compute_scope(doc: Document) -> String:
		return doc.scope_of(id)

	func cost_bytes() -> int:
		return bytes


func make_doc() -> Document:
	var doc: Document = StubProjectLoader.new().make_test_project()
	doc.dirty = false
	return doc


func pos_of(doc: Document, id: String) -> Vector3:
	return doc.get_entity(id).props["pos"]


# ---------------------------------------------------------------------------------------------

func test_steps_and_labels() -> void:
	print("A3: steps and labels")
	var doc := make_doc()
	var s := "layer:ent_island"
	check(not doc.can_undo(s) and doc.undo_label(s) == "Nothing to undo in Island" and doc.redo_label(s) == "Nothing to redo in Island", "empty: the label names the section by its layer name, never layer:ent_...")
	doc.set_property("ent_church", "height", 20.0, false)
	check(doc.undo_label(s) == "Undo Set height of Church in Island", "a property edit is named by property and entity: " + doc.undo_label(s))
	check(doc.scope_label("project") == "Project" and doc.scope_label(s) == "Island" and doc.scope_label("layer:gone") == "gone", "scope names")
	var performed := []
	doc.bus.undo_performed.connect(func(t: String) -> void: performed.append(t))
	check(doc.undo(s) and is_equal_approx(float(doc.get_entity("ent_church").props["height"]), 18.0), "undo restores the value")
	check(performed == ["Undid Set height of Church in Island"], "the status text says what was undone and where: " + str(performed))
	check(doc.redo_label(s) == "Redo Set height of Church in Island" and doc.redo(s) and is_equal_approx(float(doc.get_entity("ent_church").props["height"]), 20.0), "redo")
	doc.remove_entity("ent_lamp")
	check(doc.undo_label(s) == "Undo Delete Church lamp in Island", "delete names the entity (read before it was removed): " + doc.undo_label(s))
	var id := doc.add_entity("prop", "ent_island", {"name": "rock", "pos": Vector3(1, 0, 1)})
	check(doc.undo_label(s) == "Undo Add prop rock in Island" and doc.history(s).undo_steps.size() == 3, "add names kind and entity")
	doc.undo(s)
	check(not doc.has_entity(id) and doc.can_redo(s), "undo of an add removes it; the redo stays")
	doc.set_property("ent_church", "height", 21.0, false)
	check(not doc.can_redo(s), "a new action ends the redo future")
	doc.load_entity("layer", "ent_x", "", {"name": "Extra"})
	doc.add_entity("layer", "", {"name": "L2"}, "ent_l2")
	check(doc.undo_label("project") == "Undo Add layer L2 in Project", "a layer is a project-section action: " + doc.undo_label("project"))


func test_interaction() -> void:
	print("A3: an interaction is one step")
	var doc := make_doc()
	var s := "layer:ent_island"
	var seen := []
	doc.bus.interaction_started.connect(func(l: String, ids: Array) -> void: seen.append(["start", l, ids.duplicate()]))
	doc.bus.interaction_ended.connect(func(l: String, ids: Array) -> void: seen.append(["end", l, ids.duplicate()]))
	var p0 := pos_of(doc, "ent_house1")
	var t0 = doc.get_entity("ent_church").props.get("tilt", 0.0)
	doc.begin_interaction("Move House 1")
	check(doc.in_interaction(), "open")
	for i in 20:
		doc.set_property("ent_house1", "pos", p0 + Vector3(i + 1, 0, 0))
	doc.set_property("ent_church", "tilt", 5.0)
	check(not doc.can_undo(s), "nothing is a step until the interaction ends")
	check(not doc.undo(s), "undo does nothing while a drag is open")
	doc.end_interaction()
	check(not doc.in_interaction() and doc.history(s).undo_steps.size() == 1 and doc.undo_label(s) == "Undo Move House 1 in Island", "21 commands, one step, the interaction's name: " + doc.undo_label(s))
	check(pos_of(doc, "ent_house1") == p0 + Vector3(20, 0, 0), "the final value is applied")
	doc.undo(s)
	check(pos_of(doc, "ent_house1") == p0 and doc.get_entity("ent_church").props.get("tilt", 0.0) == t0, "undo restores the FIRST old values of everything it touched")
	doc.redo(s)
	check(pos_of(doc, "ent_house1") == p0 + Vector3(20, 0, 0) and doc.get_entity("ent_church").props["tilt"] == 5.0, "redo applies the LAST new values")
	check(seen.size() == 2 and seen[0] == ["start", "Move House 1", []] and seen[1][0] == "end" and seen[1][2].size() == 2 and seen[1][2].has("ent_house1"), "interaction_started / ended tell live consumers which entities moved: " + str(seen))
	# nested calls: only the outermost ends it
	doc.begin_interaction("outer")
	doc.begin_interaction("inner")
	doc.set_property("ent_house1", "yaw", 10.0)
	doc.end_interaction()
	check(doc.in_interaction(), "an inner end does not close it")
	doc.end_interaction()
	check(not doc.in_interaction() and doc.undo_label(s) == "Undo outer in Island", "the outermost label wins")
	# cancel
	var n := doc.history(s).undo_steps.size()
	var p1 := pos_of(doc, "ent_house1")
	doc.begin_interaction("Drag")
	doc.set_property("ent_house1", "pos", p1 + Vector3(50, 0, 0))
	doc.cancel_interaction()
	check(pos_of(doc, "ent_house1") == p1 and doc.history(s).undo_steps.size() == n and not doc.in_interaction(), "cancel_interaction undoes it and records nothing")
	# an empty interaction records nothing
	doc.begin_interaction("nothing")
	doc.end_interaction()
	check(doc.history(s).undo_steps.size() == n, "an interaction with no command is no step")
	# a lone command keeps its own merge semantics inside the interaction
	doc.begin_interaction("Add and move")
	var nid := doc.add_entity("prop", "ent_island", {"name": "p", "pos": Vector3(1, 0, 1)})
	doc.set_property(nid, "pos", Vector3(5, 0, 5))
	doc.end_interaction()
	doc.undo(s)
	check(not doc.has_entity(nid), "undoing a mixed interaction runs the parts backwards (the add is undone last)")


func test_cross_section() -> void:
	print("A3: an action across sections")
	var doc := make_doc()
	var a := "layer:ent_island"
	var b := "layer:ent_main"
	var texts := []
	doc.bus.undo_performed.connect(func(t: String) -> void: texts.append(t))
	var h0 := pos_of(doc, "ent_house1")
	var w0 := pos_of(doc, "ent_tower")
	doc.begin_interaction("Move 2 objects")
	doc.set_property("ent_house1", "pos", h0 + Vector3(5, 0, 0))
	doc.set_property("ent_tower", "pos", w0 + Vector3(5, 0, 0))
	doc.end_interaction()
	check(doc.history(a).undo_steps.size() == 1 and doc.history(b).undo_steps.size() == 1, "one step in each section")
	var ra: History.Step = doc.history(a).top()
	var rb: History.Step = doc.history(b).top()
	check(ra.group > 0 and ra.group == rb.group and ra.group_size == 2, "the two steps share a group")
	doc.undo(a)
	check(pos_of(doc, "ent_house1") == h0 and pos_of(doc, "ent_tower") == w0 + Vector3(5, 0, 0), "Ctrl+Z in one section undoes only that section's part")
	check(texts.back() == "Undid Move 2 objects in Island (1 of 2 sections undone: Ctrl+Z again in Mainland edits)", "the status bar says what is left: " + texts.back())
	doc.undo(b)
	check(texts.back() == "Undid Move 2 objects in Mainland edits", "the last part has no hint: " + texts.back())
	doc.redo(a)
	check(texts.back() == "Redid Move 2 objects in Island (1 of 2 sections redone: Ctrl+Y again in Mainland edits)", "redo says the same: " + texts.back())
	# execute_batch (multi-layer delete) shares a group too
	doc.execute_batch([Commands.RemoveEntity.new("ent_house1"), Commands.RemoveEntity.new("ent_tower")], "Delete 2 objects")
	check(doc.history(a).top().group > 0 and doc.history(a).top().group == doc.history(b).top().group and doc.undo_label(a) == "Undo Delete 2 objects in Island", "a multi-layer delete is a grouped step per section")
	doc.undo(b)
	check(doc.has_entity("ent_tower") and not doc.has_entity("ent_house1"), "undoing one section's part brings back only its entities")
	# one section only: no group, no hint
	doc.execute_batch([Commands.RemoveEntity.new("ent_church")], "Delete Church")
	check(doc.history(a).top().group == 0, "a single-section batch has no group")


func test_history_rows_and_undo_to() -> void:
	print("A3: the History rows and undo-to-row")
	var doc := make_doc()
	var a := "layer:ent_island"
	var b := "layer:ent_main"
	doc.set_property("ent_church", "height", 20.0, false)  # 1 (island)
	doc.set_property("ent_tower", "height", 40.0, false)  # 2 (main)
	doc.set_property("ent_church", "height", 21.0, false)  # 3 (island)
	doc.set_property("ent_church", "height", 22.0, false)  # 4 (island)
	doc.set_property("ent_tower", "height", 41.0, false)  # 5 (main)
	var rows := doc.history_rows()
	check(rows.size() == 5 and rows.map(func(r): return r["seq"]) == [5, 4, 3, 2, 1], "all sections in time order, newest first")
	check(rows[0]["scope_label"] == "Mainland edits" and rows[1]["scope_label"] == "Island" and not rows[0]["undone"], "each row names its section")
	var third: int = rows[2]["seq"]
	doc.undo_to(a, third)
	check(is_equal_approx(float(doc.get_entity("ent_church").props["height"]), 20.0), "clicking row 3 undoes the island back to before it (steps 3 and 4)")
	check(is_equal_approx(float(doc.get_entity("ent_tower").props["height"]), 41.0) and doc.history(b).undo_steps.size() == 2, "the other section is untouched")
	rows = doc.history_rows()
	check(rows.filter(func(r): return r["undone"]).size() == 2, "undone rows are marked")
	doc.undo_to(a, rows.filter(func(r): return r["scope"] == a and r["undone"]).map(func(r): return r["seq"]).min() + 0)
	check(is_equal_approx(float(doc.get_entity("ent_church").props["height"]), 21.0), "clicking an undone row redoes up to it")
	check(not doc.undo_to(a, 999) and not doc.undo_to("layer:nope", 1), "an unknown row does nothing")


func test_coalescing() -> void:
	print("A3: merging outside an interaction (spinner scrubbing)")
	var doc := make_doc()
	var s := "layer:ent_island"
	for v in [1.0, 2.0, 3.0]:
		doc.set_property("ent_church", "yaw", v)
	check(doc.history(s).undo_steps.size() == 1, "same entity and property in a row = one step")
	doc.set_property("ent_church", "height", 5.0)
	check(doc.history(s).undo_steps.size() == 2, "another property = another step")
	doc.undo(s)
	doc.set_property("ent_church", "height", 6.0)
	check(doc.history(s).undo_steps.size() == 2, "after an undo a new edit is its own step")
	doc.set_property("ent_church", "yaw", 7.0)
	doc.break_merge()
	doc.set_property("ent_church", "yaw", 8.0)
	check(doc.history(s).undo_steps.size() == 4, "break_merge ends the run")
	doc.undo(s)
	check(is_equal_approx(float(doc.get_entity("ent_church").props["yaw"]), 7.0), "the merged step undoes to its FIRST old value")


func test_cap() -> void:
	print("A3: the memory cap drops the oldest steps")
	var doc := make_doc()
	doc.history_max_steps = 5
	var s := "layer:ent_island"
	var trimmed := []
	doc.bus.history_trimmed.connect(func(scope: String, n: int) -> void: trimmed.append([scope, n]))
	for i in 8:
		doc.set_property("ent_church", "height", 20.0 + i, false)
	check(doc.history(s).undo_steps.size() == 5 and trimmed.size() == 3 and trimmed[0] == [s, 1], "5 steps stay, 3 oldest dropped, one message each: " + str(trimmed))
	check(doc.undo_label(s) == "Undo Set height of Church in Island", "the newest steps are the ones kept")
	var d2 := make_doc()
	d2.history_max_bytes = 1000
	for i in 6:
		d2.execute(BigCmd.new("ent_church", 400))
	check(d2.history("layer:ent_island").undo_steps.size() == 2 and d2.history("layer:ent_island").total_cost() <= 1000, "the byte cap counts Command.cost_bytes(): 2 x 400 B of 1000 B stay (%d steps)" % d2.history("layer:ent_island").undo_steps.size())
	d2.execute(BigCmd.new("ent_church", 5000))
	check(d2.history("layer:ent_island").undo_steps.size() == 1, "one step bigger than the cap still stays (the newest is never dropped)")
	var d3 := make_doc()
	d3.history_max_steps = 3
	d3.history_max_bytes = 1 << 40
	d3.begin_interaction("stroke")
	for i in 50:
		d3.execute(BigCmd.new("ent_church", 10))
	d3.end_interaction()
	check(d3.history("layer:ent_island").undo_steps.size() == 1 and d3.history("layer:ent_island").top().cost_bytes() > 0, "an interaction counts its commands' bytes once")
	var d4 := make_doc()
	d4.history("layer:ent_island").max_steps = 500
	check(History.MAX_STEPS == 500 and History.MAX_BYTES == 256 * 1024 * 1024, "defaults: 500 steps, 256 MB")


func test_text_field_rule() -> void:
	print("A3: a text field keeps its own undo")
	var le := LineEdit.new()
	var te := TextEdit.new()
	var sb := SpinBox.new()
	var ro := LineEdit.new()
	ro.editable = false
	check(WindowManager.owns_text_undo(le) and WindowManager.owns_text_undo(te) and not WindowManager.owns_text_undo(sb.get_line_edit()) and not WindowManager.owns_text_undo(ro) and not WindowManager.owns_text_undo(null) and not WindowManager.owns_text_undo(Button.new()),
		"free text fields own their undo; a number field's line, a read-only field, buttons do not")
	sb.free()
	le.free()
	te.free()
	ro.free()


# ---------------------------------------------------------------------------------------------

func key_event(text: String) -> InputEventKey:
	var p := Shortcuts.parse(text)
	var e := InputEventKey.new()
	e.keycode = p["keycode"]
	e.ctrl_pressed = p["ctrl"]
	e.shift_pressed = p["shift"]
	e.pressed = true
	return e


func test_select_tool_drag() -> void:
	print("A3: dragging on the map")
	var doc := make_doc()
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(doc)
	map.focus_rect(Rect2(Vector2(-12288, 4096) + Vector2(400, 700), Vector2(1200, 960)))
	var s := "layer:ent_island"
	var p := map.world_to_screen(doc.world_pos("ent_house1"))
	var p0 := pos_of(doc, "ent_house1")
	var down := InputEventMouseButton.new()
	down.button_index = MOUSE_BUTTON_LEFT
	down.pressed = true
	down.position = p
	map._gui_input(down)
	var mv := InputEventMouseMotion.new()
	for i in 12:
		mv.position = p + Vector2(3 * (i + 1), 0)
		map._gui_input(mv)
	check(doc.in_interaction() and not doc.can_undo(s), "while dragging nothing is a step yet")
	var up := InputEventMouseButton.new()
	up.button_index = MOUSE_BUTTON_LEFT
	up.pressed = false
	up.position = mv.position
	map._gui_input(up)
	check(not doc.in_interaction() and doc.history(s).undo_steps.size() == 1 and doc.undo_label(s) == "Undo Move House 1 in Island", "a drag of 12 motion events = one named step: " + doc.undo_label(s))
	doc.undo(s)
	check(pos_of(doc, "ent_house1") == p0, "undo puts it back exactly")
	# Esc mid-drag cancels
	map._gui_input(down)
	for i in 5:
		mv.position = p + Vector2(8 * (i + 1), 0)
		map._gui_input(mv)
	check(pos_of(doc, "ent_house1") != p0, "it moved while dragging")
	map._gui_input(key_event("Escape"))
	check(pos_of(doc, "ent_house1") == p0 and not doc.in_interaction() and doc.history(s).undo_steps.size() == 0, "Esc during a drag puts it back and records nothing")
	map._gui_input(up)
	check(doc.history(s).undo_steps.size() == 0, "the release after the cancel does nothing")
	map.queue_free()


func test_history_panel() -> void:
	print("A3: the History panel")
	var doc := make_doc()
	var a := "layer:ent_island"
	var b := "layer:ent_main"
	var scope := [a]
	var panel := HistoryPanel.new()
	root.add_child(panel)
	panel.setup(doc, func() -> String: return scope[0])
	check(panel.list.item_count == 0 and panel.header.text == "Nothing to undo yet." or panel.list.item_count == 0, "empty at first")
	doc.set_property("ent_church", "height", 20.0, false)
	doc.set_property("ent_tower", "height", 40.0, false)
	doc.set_property("ent_church", "height", 22.0, false)
	panel.refresh()
	check(panel.list.item_count == 3 and panel.list.get_item_text(0).begins_with("▶ Set height of Church") and panel.list.get_item_text(0).ends_with("[Island]"), "rows newest first, the next undo of the focused section marked: " + panel.list.get_item_text(0))
	check(panel.list.get_item_text(1).contains("[Mainland edits]") and not panel.list.get_item_text(1).begins_with("▶"), "the other section's row names its section")
	check(panel.list.get_item_custom_bg_color(0) == HistoryPanel.TINT and panel.list.get_item_custom_bg_color(1) != HistoryPanel.TINT, "the focused section's rows are tinted")
	check(panel.header.text.contains("Island"), "the header says which section Ctrl+Z acts on: " + panel.header.text)
	panel._on_row(0)
	check(is_equal_approx(float(doc.get_entity("ent_church").props["height"]), 20.0), "clicking a row undoes its section back to it")
	panel.refresh()
	check(panel.list.get_item_custom_fg_color(0) == EditorTheme.color("faint"), "the undone row is grey")
	scope[0] = b
	panel.refresh()
	check(panel.list.get_item_text(1).begins_with("▶") and panel.list.get_item_custom_bg_color(1) == HistoryPanel.TINT, "switching the section moves the marker and the tint")
	# HS: a run of identical rows collapses to one ("Sculpt stroke x4"); the rows of another section or label break the run
	var d2 := make_doc()
	var h0 := float(d2.get_entity("ent_church").props["height"])
	for k in 4:
		d2.execute(Commands.Batch.new([Commands.SetProperty.new("ent_church", "height", 10.0 + k, false)], "Sculpt stroke", a))
	d2.set_property("ent_tower", "height", 40.0, false)
	for k in 3:
		d2.execute(Commands.Batch.new([Commands.SetProperty.new("ent_church", "height", 30.0 + k, false)], "Sculpt stroke", a))
	var rows := d2.history_rows()
	var shown := HistoryPanel.collapse(rows, true)
	check(rows.size() == 8 and shown.size() == 3 and shown[0]["count"] == 3 and shown[1]["count"] == 1 and shown[2]["count"] == 4, "HS: 3 + 1 + 4 rows become 3 rows (counts %s)" % [shown.map(func(r): return r["count"])])
	check(HistoryPanel.collapse(rows, false).size() == 8, "HS: grouping off keeps every row")
	check(shown[2]["go_seq"] == rows[7]["seq"] and shown[0]["seq"] == rows[0]["seq"], "HS: a run's click goes back before its first step, the arrow marks its newest")
	var p2 := HistoryPanel.new()
	root.add_child(p2)
	p2.setup(d2, func() -> String: return a)
	check(p2.list.item_count == 3 and p2.list.get_item_text(0).begins_with("▶ Sculpt stroke x3") and p2.list.get_item_text(2).begins_with("Sculpt stroke x4"), "HS: the panel shows 'Sculpt stroke x3' / 'x4': " + p2.list.get_item_text(0))
	p2._on_row(2)
	check(is_equal_approx(float(d2.get_entity("ent_church").props["height"]), h0) and d2.history(a).undo_steps.size() == 0, "HS: clicking the older run's row undoes the whole run (and the newer ones)")
	p2.refresh()
	check(p2.list.item_count == 3 and p2.list.get_item_custom_fg_color(2) == EditorTheme.color("faint"), "HS: the undone run stays one grey row")
	p2.group_box.button_pressed = false
	check(p2.list.item_count == 8, "HS: the box off lists every step again")
	p2.queue_free()
	panel.queue_free()
	await process_frame
