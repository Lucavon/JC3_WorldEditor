extends SceneTree
## I1 tests: the docked Inspector and the PropertyPanel it shares with the pop-out window: follows the selection, header, pop-out pinned,
## optional rows (default greyed + reset), `show_if` / `hidden`, section providers, the red JSON message. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_i1_tests.gd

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
	await test_inspector_follows()
	await test_panel_schema_keys()
	await test_sections()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


## A PropertySource with a hand-made schema (no entity): the panel renders any source.
class FakeSource extends PropertySource:
	var defs: Array = []
	var values: Dictionary = {}
	var sets: Array = []

	func schema() -> Array:
		return defs

	func get_value(name: String):
		return values.get(name, null)

	func set_value(name: String, value) -> Command:
		sets.append([name, value])
		values[name] = value
		return null


func make_main() -> Array:
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	return [host, main]


func test_inspector_follows() -> void:
	print("I1: the Inspector follows the selection")
	var hm := make_main()
	var main: Control = hm[1]
	for i in 6:
		await process_frame
	var insp: Inspector = main.inspector
	var doc: Document = main.doc
	check(main.shell.tab_control("inspector") == insp and main.shell.is_slot_visible("right_top"), "the Inspector is the right dock's tab")
	check(insp.shown_id() == "" and not insp.panel.visible and insp.note.text.begins_with("Nothing selected"), "nothing selected: a hint, no rows")
	var bs: Array = doc.ids_of_kind("building")
	main.map.selection.set_single(bs[0])
	check(insp.shown_id() == bs[0] and insp.panel.visible and insp.panel.editors.has("height") or insp.panel.editors.has("name"), "clicking a building shows its rows at once")
	check(insp.header.text == "%s · %s" % [AssetsPanel.short_label("building"), doc.display_name(bs[0])], "header = kind · name: " + insp.header.text)
	check(insp.header.tooltip_text.contains(bs[0]), "the id is in the header's tooltip")
	check(insp.panel.advanced_box != null and insp.panel.advanced_box.is_ancestor_of(insp.panel.editors["id"]) and insp.panel.advanced_box.is_ancestor_of(insp.panel.editors["kind"]) and insp.panel.advanced_box.is_ancestor_of(insp.panel.editors["parent"]),
		"id / kind / parent are not rows of their own: they sit in Advanced")
	var keys0: Array = insp.panel.editors.keys()
	var roads: Array = doc.ids_of_kind("road")
	if not roads.is_empty():
		main.map.selection.set_single(roads[0])
		check(insp.shown_id() == roads[0] and insp.panel.editors.keys() != keys0 and insp.header.text.begins_with(AssetsPanel.short_label("road")), "another kind: the rows are those of its schema")
	# an edit in the Inspector is a normal command in the entity's section
	main.map.selection.set_single(bs[0])
	var before = doc.get_entity(bs[0]).props.get("yaw", 0.0)
	insp.panel.editors["yaw"].edited.emit(33.0)
	check(is_equal_approx(float(doc.get_entity(bs[0]).props["yaw"]), 33.0) and doc.can_undo(doc.scope_of(bs[0])), "editing a row = one command in the entity's layer")
	doc.undo(doc.scope_of(bs[0]))
	check(is_equal_approx(float(doc.get_entity(bs[0]).props.get("yaw", 0.0)), float(before)) and is_equal_approx(float(insp.panel.editors["yaw"]._spins[0].value), float(before)), "undo: the Inspector shows the old value (no stale cache)")
	# a rename shows in the header
	doc.set_property(bs[0], "name", "renamed_for_i1", false)
	check(insp.header.text.ends_with("renamed_for_i1"), "a rename updates the header")
	doc.undo(doc.scope_of(bs[0]))
	# several selected: their common rows (I2); a layer plus one entity is still "the first one, said so"
	main.map.selection.set_many([bs[0], bs[1]])
	check(insp.shown_id() == bs[0] and insp.note.visible and insp.note.text.contains("in common") and insp.is_multi(), "two selected: the common rows, with a note")
	main.map.selection.set_many([bs[0], doc.layer_of(bs[0])])
	check(insp.shown_id() == bs[0] and insp.note.visible and insp.note.text.begins_with("2 selected") and not insp.is_multi(), "an entity and a layer: the entity, with a note")
	main.map.selection.set_single(bs[0])
	# pop-out: a pinned window; the Inspector keeps following
	insp.popout_btn.pressed.emit()
	var key := WindowManager.key_of(WindowManager.PROPERTY_KIND, bs[0])
	check(main.wm.has_window(key), "the pop-out button opens the pinned property window")
	var pw: PropertyWindow = main.wm.window_of(key)
	check(pw.panel.target == bs[0] and pw.editors.keys() == insp.panel.editors.keys(), "the window holds the same panel rows")
	main.map.selection.set_single(bs[1])
	check(pw.panel.target == bs[0] and insp.shown_id() == bs[1], "selecting something else moves the Inspector, not the pinned window")
	pw.editors["yaw"].edited.emit(12.0)
	check(is_equal_approx(float(doc.get_entity(bs[0]).props["yaw"]), 12.0), "the pinned window still edits its entity")
	main.map.selection.set_single(bs[0])
	check(is_equal_approx(float(insp.panel.editors["yaw"]._spins[0].value), 12.0), "an edit in the window shows in the Inspector too")
	# removing the shown entity
	doc.remove_entity(bs[0])
	check(insp.shown_id() != bs[0], "a deleted entity leaves the Inspector")
	# the tree row's tooltip carries the id
	check(main.tree.summary_of(bs[1]).contains(bs[1]), "tree tooltip: id first")
	main.queue_free()
	hm[0].queue_free()
	await process_frame


func test_panel_schema_keys() -> void:
	print("I1: optional rows, show_if, hidden, the red message")
	var doc: Document = StubProjectLoader.new().make_test_project()
	var src := FakeSource.new()
	src.defs = [
		{"name": "mode", "type": "enum", "label": "Mode", "options": [{"value": "point", "label": "Point"}, {"value": "spot", "label": "Spot"}]},
		{"name": "spot_angle", "type": "float", "label": "Spot angle", "default": 30.0, "show_if": {"mode": "spot"}},
		{"name": "either", "type": "float", "show_if": {"mode": ["spot", "other"]}},
		{"name": "secret", "type": "float", "hidden": true},
		{"name": "glow", "type": "float", "optional": true, "default": 5.0},
		{"name": "boxes", "type": "list", "item_type": "list"},
	]
	src.values = {"mode": "point", "boxes": [[1, 2]], "secret": 1.0}
	src.values["glow"] = Absent.instance
	var panel := PropertyPanel.new()
	root.add_child(panel)
	panel.setup(doc, src)
	await process_frame
	check(not panel.rows["spot_angle"].visible and not panel.rows["either"].visible, "show_if: the spot rows are hidden for a point light")
	check(not panel.rows["secret"].visible and panel.rows["mode"].visible, "hidden: true is never shown")
	src.values["mode"] = "spot"
	panel.refresh()
	check(panel.rows["spot_angle"].visible and panel.rows["either"].visible, "...and appear when the mode is spot (a value or one of a list)")
	src.values["mode"] = "other"
	panel.refresh()
	check(not panel.rows["spot_angle"].visible and panel.rows["either"].visible, "a list of values: any of them")
	# optional: default greyed, editing sets, the reset button removes
	var ed: PropEditor = panel.editors["glow"]
	check(ed.modulate.a < 1.0 and is_equal_approx(float(ed._spins[0].value), 5.0) and not panel.reset_buttons["glow"].visible, "an unset optional shows its default greyed, no reset button")
	check(ed._spins[0].editable, "...and it is still editable")
	ed.edited.emit(7.0)
	check(src.sets.back() == ["glow", 7.0], "editing the greyed default sets the value")
	panel.refresh()
	check(ed.modulate.a == 1.0 and panel.reset_buttons["glow"].visible, "once set: normal colour and a reset button")
	panel.reset_buttons["glow"].pressed.emit()
	check(src.sets.back()[0] == "glow" and src.sets.back()[1] is Absent, "reset sends Absent (the key goes)")
	panel.refresh()
	check(ed.modulate.a < 1.0 and not panel.reset_buttons["glow"].visible, "...and the row greys again")
	# a refused JSON value: the field is red and the message is under the row
	var jed: PropEditor = panel.editors["boxes"]
	jed._line.text = "[[1, 2"
	jed._commit_line()
	check(jed._line.modulate != Color.WHITE and panel.message_of("boxes").begins_with("Invalid JSON") and (panel.rows["boxes"].get_child(1) as Label).visible, "invalid JSON: red field + the message under the row: " + panel.message_of("boxes"))
	check(src.sets.filter(func(s): return s[0] == "boxes").is_empty(), "...and nothing was applied")
	jed._line.text = "[[3, 4]]"
	jed._commit_line()
	check(panel.message_of("boxes") == "" and jed._line.modulate == Color.WHITE and src.sets.back() == ["boxes", [[3, 4]]], "valid JSON clears the message and applies")
	panel.queue_free()
	await process_frame


func test_sections() -> void:
	print("I1: section providers")
	InspectorSections.reset()
	var doc: Document = StubProjectLoader.new().make_test_project()
	var counts := [0, 0]
	InspectorSections.register("building", func(_p: Control, d: Document, id: String) -> Control:
		counts[0] += 1
		var l := Label.new()
		l.text = "custom block of " + d.display_name(id)
		l.set_script(null)
		return l)
	var panel := PropertyPanel.new()
	root.add_child(panel)
	panel.setup(doc, EntitySource.new(doc, "ent_church"))
	check(counts[0] == 1 and panel.sections.size() == 1 and (panel.sections[0] as Label).text == "custom block of Church", "a registered block is built under the rows of its kind")
	panel.bind(EntitySource.new(doc, "ent_house1"))
	check(counts[0] == 2 and panel.sections.size() == 1 and (panel.sections[0] as Label).text == "custom block of House 1", "rebinding builds it again for the new entity")
	panel.bind(EntitySource.new(doc, "ent_lamp"))
	check(panel.sections.is_empty(), "another kind: no block")
	# the edit entity's object table is the built-in section
	doc.load_entity("edit", "ent_edit", "ent_island", {"name": "an edit", "target": "x:1", "op": "set"})
	panel.bind(EntitySource.new(doc, "ent_edit"))
	check(panel.object_section() != null and panel.object_section().status.text == "not loaded", "an edit entity shows the object table section (moved out of the window)")
	panel.show_object({"error": "nope"})
	check(panel.object_section().status.text.begins_with("not found"), "show_object reaches it")
	InspectorSections.reset()
	panel.queue_free()
	await process_frame
