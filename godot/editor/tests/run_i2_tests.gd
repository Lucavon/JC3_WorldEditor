extends SceneTree
## I2 tests: editing several entities at once (MultiSource: the rows they have in common, a dash where they differ, one command for all, one
## undo step per section), the points table (a list of x / y / z points as a small table) and the rows ordered by `group`. Run (from
## workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_i2_tests.gd

var fails := 0
var checks := 0
var rule_calls: Array = []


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
	test_multi_source()
	test_height_row()
	test_prop_editor_mixed()
	test_points_table()
	test_panel_multi()
	test_group_order()
	test_common_override()
	await test_inspector_multi()
	MoveRules.reset()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func names_of(defs: Array) -> Array:
	return defs.map(func(d: Dictionary) -> String: return d["name"])


func test_multi_source() -> void:
	print("I2: MultiSource: common rows, shared / mixed values, one command for all")
	var doc: Document = StubProjectLoader.new().make_test_project()
	var src := MultiSource.new(doc, ["ent_church", "ent_house1"])
	var rows := names_of(src.schema())
	check("height" in rows and "floors" in rows and "has_lights" in rows and "style" in rows and "yaw" in rows, "scalar rows both have: " + str(rows))
	check(not ("name" in rows or "pos" in rows or "tint" in rows or "light" in rows or "tags" in rows or "id" in rows), "identity, position, colour, entity ref and list rows are not common rows")
	check(src.common_kind() == "building" and src.title() == "2 objects", "common kind and title")
	check(src.get_value("floors") is Mixed and src.get_value("height") is Mixed and src.get_value("has_lights") is Mixed, "different values read as Mixed")
	check(src.set_value("floors", 3) == null, "set_value has no single command")
	var s := "layer:ent_island"
	var n := src.apply_all("floors", 3)
	check(n == 2 and doc.get_prop("ent_church", "floors") == 3 and doc.get_prop("ent_house1", "floors") == 3, "apply sets every entity")
	check(src.get_value("floors") == 3, "...and the row now shows the shared value")
	check(doc.history(s).undo_steps.size() == 1, "one undo step for two entities")
	check(doc.history(s).top().label == "Set Floors of 2 objects", "...labelled by the row and the count: " + doc.history(s).top().label)
	check(src.apply_all("floors", 3) == 0 and doc.history(s).undo_steps.size() == 1, "a value everything has already: no command, no step")
	src.apply_all("floors", 4)
	check(doc.history(s).undo_steps.size() == 1 and doc.get_prop("ent_house1", "floors") == 4, "scrubbing the same row merges into the one step")
	doc.undo(s)
	check(doc.get_prop("ent_church", "floors") == 2 and doc.get_prop("ent_house1", "floors") == 1, "one undo puts each entity back to ITS OWN old value")
	doc.redo(s)
	check(doc.get_prop("ent_church", "floors") == 4 and doc.get_prop("ent_house1", "floors") == 4, "redo")
	# an enum and a bool
	src.apply_all("style", "tower")
	check(doc.get_prop("ent_church", "style") == "tower" and doc.get_prop("ent_house1", "style") == "tower", "an enum row")
	src.apply_all("has_lights", true)
	check(src.get_value("has_lights") == true, "a bool row")
	# across layers: one step in each section
	var wide := MultiSource.new(doc, ["ent_church", "ent_tower"])
	check(wide.scope() == "layer:ent_island", "the scope is the first entity's")
	var before: int = doc.history("layer:ent_island").undo_steps.size()
	wide.apply_all("height", 12.0)
	check(doc.history("layer:ent_island").undo_steps.size() == before + 1 and doc.history("layer:ent_main").undo_steps.size() == 1 and
		doc.get_prop("ent_tower", "height") == 12.0 and doc.get_prop("ent_church", "height") == 12.0, "two layers: one step in each, both edited")
	var grp: int = doc.history("layer:ent_main").top().group
	check(grp > 0 and doc.history("layer:ent_island").top().group == grp, "...sharing a group (the undo message names the other section)")
	# kinds
	var mixed_kinds := MultiSource.new(doc, ["ent_church", "ent_lamp"])
	check(mixed_kinds.common_kind() == "" and mixed_kinds.schema().is_empty(), "a building and a light share no row")
	# a missing id is ignored
	doc.remove_entity("ent_house1")
	check(src.live_ids() == ["ent_church"] and src.schema().is_empty(), "an entity that is gone drops out; fewer than two: nothing to edit")


func test_height_row() -> void:
	print("I2: the Height (y) row goes through MoveRules")
	MoveRules.reset()
	var doc: Document = StubProjectLoader.new().make_test_project()
	doc.load_entity("light", "ent_l2", "ent_island", {"name": "l2", "pos": Vector3(920, 20, 1200), "colour": Color("ffffff"), "intensity": 100.0})
	var src := MultiSource.new(doc, ["ent_lamp", "ent_l2"])
	check(MultiSource.HEIGHT in names_of(src.schema()), "two lights have a height row")
	check(src.get_value(MultiSource.HEIGHT) is Mixed, "14 and 20: mixed")
	MoveRules.register("light", func(_d: Document, id: String, p, merge: bool) -> Variant:
		rule_calls.append(id)
		return [Commands.SetProperty.new(id, "pos", p, merge), Commands.SetProperty.new(id, "intensity", 1.0, merge)])
	src.apply_all(MultiSource.HEIGHT, 30.0)
	var a: Vector3 = doc.get_prop("ent_lamp", "pos")
	var b: Vector3 = doc.get_prop("ent_l2", "pos")
	check(a.y == 30.0 and b.y == 30.0 and a.x == 910.0 and a.z == 1190.0 and b.x == 920.0, "y changes, x and z stay")
	check(rule_calls.size() == 2 and doc.get_prop("ent_lamp", "intensity") == 1.0, "each move went through its rule")
	check(doc.history("layer:ent_island").undo_steps.size() == 1, "one step")
	doc.undo("layer:ent_island")
	check((doc.get_prop("ent_lamp", "pos") as Vector3).y == 14.0 and (doc.get_prop("ent_l2", "pos") as Vector3).y == 20.0 and doc.get_prop("ent_lamp", "intensity") == 800.0, "undo restores both heights and the rule's extras")
	MoveRules.reset()
	# buildings / roads have no height row; array positions work
	var bld := MultiSource.new(doc, ["ent_church", "ent_house1"])
	check(not (MultiSource.HEIGHT in names_of(bld.schema())), "buildings ignore y: no height row")
	doc.load_entity("prop", "ent_p1", "ent_island", {"name": "p1", "pos": [1.0, 2.0, 3.0], "yaw": 0.0})
	doc.load_entity("prop", "ent_p2", "ent_island", {"name": "p2", "pos": [4.0, 5.0, 6.0], "yaw": 0.0})
	var pr := MultiSource.new(doc, ["ent_p1", "ent_p2"])
	pr.apply_all(MultiSource.HEIGHT, 9.0)
	check(Schemas.same(doc.get_prop("ent_p1", "pos"), [1.0, 9.0, 3.0]) and Schemas.same(doc.get_prop("ent_p2", "pos"), [4.0, 9.0, 6.0]), "array positions keep their representation")


func test_prop_editor_mixed() -> void:
	print("I2: editors show a dash for mixed values")
	var spin := PropEditor.new({"name": "f", "type": "float", "label": "F"})
	root.add_child(spin)
	var got: Array = []
	spin.edited.connect(func(v) -> void: got.append(v))
	spin.set_value(0.0)
	spin.set_mixed(true)
	check(spin.is_mixed() and spin._spins[0].get_line_edit().text == "—", "a spin box shows a dash")
	spin._spins[0].value = 5.0
	check(got == [5.0], "typing a value still edits")
	spin.set_value(5.0)
	check(not spin.is_mixed(), "set_value ends the mixed state")
	var en := PropEditor.new({"name": "e", "type": "enum", "label": "E", "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]})
	root.add_child(en)
	en.set_value("a")
	en.set_mixed(true)
	check(en._option.selected == -1, "an enum selects nothing")
	var eg: Array = []
	en.edited.connect(func(v) -> void: eg.append(v))
	en._option.item_selected.emit(1)
	check(eg == ["b"], "...and a pick edits all")
	spin.queue_free()
	en.queue_free()


func test_points_table() -> void:
	print("I2: the points table")
	var def := {"name": "points", "type": "list", "item_type": "vec3", "label": "Points", "unit": "m"}
	var ed := PropEditor.new(def)
	root.add_child(ed)
	var got: Array = []
	ed.edited.connect(func(v) -> void: got.append(v))
	ed.set_value([[0.0, 5.0, 0.0], [10.0, 5.0, 0.0], [20.0, 6.0, 4.0]])
	check(ed.table().head.text == "▸ 3 points" and not ed.table()._scroll.visible, "collapsed: the count in the header")
	ed.table().head.button_pressed = true
	check(ed.table()._scroll.visible and ed.table().spins.size() == 3 and ed.table_spin(2, 2).value == 4.0 and ed.table().head.text == "▾ 3 points", "opened: a row per point with x / y / z")
	ed.table_spin(1, 1).value = 7.5
	check(got.size() == 1 and Schemas.same(got[0], [[0.0, 5.0, 0.0], [10.0, 7.5, 0.0], [20.0, 6.0, 4.0]]), "a number edit emits all the points in the same representation (arrays)")
	ed.set_value(got[0])
	check(ed.table().spins.size() == 3 and is_instance_valid(ed.table_spin(1, 1)), "the model's echo keeps the rows (and the focus)")
	ed.table().add_point()
	check(ed.table_points().size() == 4 and Schemas.same(ed.table_points()[3], [30.0, 6.0, 4.0]) and got.size() == 2 and ed.table().head.text == "▾ 4 points", "+ point: 10 m after the last one")
	ed.table().remove_point(0)
	check(ed.table_points().size() == 3 and Schemas.same(ed.table_points()[0], [10.0, 7.5, 0.0]) and got.size() == 3, "✕ removes that point")
	ed.table().remove_point(0)
	ed.table().remove_point(0)
	check(ed.table_points().size() == 2 and got.size() == 4, "down to the minimum ...")
	ed.table().remove_point(0)
	check(ed.table_points().size() == 2 and got.size() == 4, "... and no further (nothing emitted)")
	# Vector3 points keep their type
	var ev := PropEditor.new(def)
	root.add_child(ev)
	var gv: Array = []
	ev.edited.connect(func(v) -> void: gv.append(v))
	ev.set_value([Vector3(1, 2, 3), Vector3(4, 5, 6)])
	ev.table().head.button_pressed = true
	ev.table_spin(0, 0).value = 9.0
	check(gv.size() == 1 and gv[0][0] is Vector3 and gv[0][0] == Vector3(9, 2, 3), "Vector3 points stay Vector3")
	# unset optional / readonly
	var eo := PropEditor.new(def)
	root.add_child(eo)
	eo.set_value(null)
	check(eo.table_points().is_empty() and eo.table().head.text == "▸ 0 points", "an unset value: an empty table")
	var er := PropEditor.new({"name": "p", "type": "list", "item_type": "vec3", "readonly": true})
	root.add_child(er)
	er.set_value([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [2.0, 0.0, 0.0]])
	er.table().head.button_pressed = true
	check(not er.table_spin(0, 0).editable and (er.table().grid.get_child(4) as Button).disabled, "readonly: nothing to edit")
	ed.queue_free()
	ev.queue_free()
	eo.queue_free()
	er.queue_free()
	# the panel hands a list of points to the table
	var doc: Document = StubProjectLoader.new().make_test_project()
	var fs := PointsSource.new()
	var panel := PropertyPanel.new()
	root.add_child(panel)
	panel.setup(doc, fs)
	check(panel.editors["points"].table() != null and panel.editors["points"].table_points().size() == 3, "PropertyPanel: a vec3 list is a table")
	panel.queue_free()


class PointsSource extends PropertySource:
	var points: Array = [[0.0, 1.0, 2.0], [3.0, 4.0, 5.0], [6.0, 7.0, 8.0]]

	func schema() -> Array:
		return [{"name": "points", "type": "list", "item_type": "vec3", "label": "Points"}]

	func get_value(_n: String):
		return points


func test_panel_multi() -> void:
	print("I2: PropertyPanel bound to a MultiSource")
	var doc: Document = StubProjectLoader.new().make_test_project()
	var src := MultiSource.new(doc, ["ent_church", "ent_house1"])
	var panel := PropertyPanel.new()
	root.add_child(panel)
	panel.setup(doc, src)
	check(panel.editors["floors"].is_mixed() and panel.editors["height"].is_mixed(), "different values: dashes")
	doc.execute(Commands.SetProperty.new("ent_house1", "floors", 2, false))
	check(not panel.editors["floors"].is_mixed() and panel.editors["floors"]._spins[0].value == 2.0, "once equal the row shows the shared value (refresh on change)")
	panel.editors["floors"]._spins[0].value = 5.0
	check(doc.get_prop("ent_church", "floors") == 5 and doc.get_prop("ent_house1", "floors") == 5, "editing a row edits all")
	check(doc.history("layer:ent_island").undo_steps.size() >= 1 and doc.history("layer:ent_island").top().label.begins_with("Set Floors of 2"), "as one undo step of the section: " + doc.history("layer:ent_island").top().label)
	panel.editors["has_lights"]._check.button_pressed = true  # a mixed checkbox shows unchecked: the first click checks all
	check(doc.get_prop("ent_church", "has_lights") == true and doc.get_prop("ent_house1", "has_lights") == true, "a checkbox on a mixed row sets all")
	check(panel.editors["has_lights"].is_mixed() == false, "...and the dash is gone")
	panel.queue_free()


func test_group_order() -> void:
	print("I2: rows are ordered by group")
	var defs := [
		{"name": "a", "type": "float", "group": "Streaming"},
		{"name": "b", "type": "float"},
		{"name": "c", "type": "float", "group": "Transform"},
		{"name": "d", "type": "float", "group": "Streaming"},
		{"name": "e", "type": "float"},
	]
	check(names_of(PropertyPanel.by_group(defs)) == ["b", "e", "a", "d", "c"], "ungrouped first, then each group in order of first appearance: " + str(names_of(PropertyPanel.by_group(defs))))
	var fs := FakeRows.new()
	fs.defs = defs
	var doc: Document = StubProjectLoader.new().make_test_project()
	var panel := PropertyPanel.new()
	root.add_child(panel)
	panel.setup(doc, fs)
	var labels: Array = []  # R3-b: a group header is a row "group_<name>" (its label, then its problem icon and count)
	var head := func(c: Node) -> String: return (c.get_child(0) as Label).text if str(c.name).begins_with("group_") else ""
	for c in panel.get_children():
		if head.call(c) != "":
			labels.append(head.call(c))
	check(labels == ["Streaming", "Transform"], "one label per group, no group split in two: " + str(labels))
	var seq: Array = []
	for c in panel.get_children():
		seq.append(head.call(c) if head.call(c) != "" else "row")
	check(seq == ["row", "row", "Streaming", "row", "row", "Transform", "row"], "labels sit above their own rows: " + str(seq))
	panel.queue_free()


class FakeRows extends PropertySource:
	var defs: Array = []

	func schema() -> Array:
		return defs

	func get_value(_n: String):
		return 0.0


func test_inspector_multi() -> void:
	print("I2: the Inspector with several entities selected")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var insp: Inspector = main.inspector
	var doc: Document = main.doc
	var bs: Array = doc.ids_of_kind("building")
	if bs.size() < 2:
		check(false, "the project has no two buildings")
		host.queue_free()
		return
	var a: String = bs[0]
	var b: String = bs[1]
	main.map.selection.set_single(a)
	check(not insp.is_multi() and insp.panel.source is EntitySource, "one selected: the entity's own rows")
	SelectionOps.select_ids(doc, main.map.selection, [a, b])
	check(insp.is_multi() and insp.panel.source is MultiSource, "two selected: a MultiSource")
	check(insp.header.text == "2 × %s" % Schemas.short_label("building"), "header: " + insp.header.text)
	check(insp.note.visible and insp.note.text.contains("in common") and insp.note.text.contains("dash"), "the note says what the rows are")
	check(insp.popout_btn.disabled, "no pop-out for a multi-edit")
	# a numeric common row
	var row := ""
	for d: Dictionary in insp.panel.source.schema():
		if d["type"] in ["float", "int"] and d["name"] != MultiSource.HEIGHT:
			row = d["name"]
			break
	check(row != "", "the buildings have a numeric common row (" + row + ")")
	if row != "":
		var ed: PropEditor = insp.panel.editors[row]
		var target := 7.0
		if ed._spins[0].value == target:
			target = 8.0
		ed._spins[0].value = target
		check(is_equal_approx(float(doc.get_prop(a, row)), target) and is_equal_approx(float(doc.get_prop(b, row)), target), "editing the row in the Inspector sets both buildings")
		var s := doc.scope_of(a)
		var steps: int = doc.history(s).undo_steps.size()
		doc.undo(s)
		check(doc.history(s).undo_steps.size() == steps - 1 and not is_equal_approx(float(doc.get_prop(a, row)), target) and not is_equal_approx(float(doc.get_prop(b, row)), target), "Ctrl+Z in the section undoes it for both")
	# selecting a layer along with them leaves the layer out
	var layer := doc.layer_of(a)
	SelectionOps.select_ids(doc, main.map.selection, [layer, a, b])
	check(insp.is_multi() and insp.note.text.contains("layer"), "a layer in the selection is left out: " + insp.note.text)
	# one building and a layer: the single path with the old note
	SelectionOps.select_ids(doc, main.map.selection, [a, layer])
	check(not insp.is_multi() and insp.panel.source is EntitySource and insp.note.text.contains("selected"), "one entity plus a layer: the first one's rows, with the old note")
	main.map.selection.clear()
	check(not insp.panel.visible and insp.note.text.begins_with("Nothing selected"), "nothing selected again")
	host.queue_free()
	await process_frame


func test_common_override() -> void:
	print("I2: a kind adjusts the common rows (show_axes)")
	var doc: Document = StubProjectLoader.new().make_test_project()
	var before := Schemas.prop_def("building", "pos")
	check(not before.has("show_axes"), "no override: the pos row as it is")
	Schemas.kinds()["building"]["common"] = {"pos": {"show_axes": "xz", "label": "Position (x, z)"}, "nope": {"label": "x"}}
	var d := Schemas.prop_def("building", "pos")
	check(d.get("show_axes") == "xz" and d["label"] == "Position (x, z)" and d["type"] == "vec3", "the override is merged over the common def: " + str(d.get("label")))
	check(Schemas.prop_def("light", "pos").get("show_axes", "") == "", "other kinds keep theirs")
	var ed := PropEditor.new(d)
	root.add_child(ed)
	var got: Array = []
	ed.edited.connect(func(v) -> void: got.append(v))
	ed.set_value(Vector3(1, 7, 3))
	check(ed._spins[0].visible and not ed._spins[1].visible and ed._spins[2].visible, "only x and z boxes are shown")
	ed._spins[0].value = 5.0
	check(got.size() == 1 and got[0] == Vector3(5, 7, 3), "the hidden y keeps its value")
	var panel := PropertyPanel.new()
	root.add_child(panel)
	panel.setup(doc, EntitySource.new(doc, "ent_church"))
	check(not panel.editors["pos"]._spins[1].visible, "the Inspector row follows the override")
	panel.queue_free()
	ed.queue_free()
	Schemas.use_builtin()
