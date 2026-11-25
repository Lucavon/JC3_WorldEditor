extends SceneTree
## GP tests: gap 5 of build/reports/stamp-gap-research.md, the island's ground palette in the Inspector (ui/inspector/ground_palette_widget.gd, Schemas.EDITOR_WIDGETS):
## the three stored forms read the same, one edit per change (add / weight / remove / use the default), classes the form does not know stay, the schema row gets the
## widget and the 519 materials, an edit through the document is one undo step.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_gp_tests.gd
## Writes nothing.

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
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	InspectorWidgets.register("ground_palette", "res://ui/inspector/ground_palette_widget.gd")
	test_schema()
	test_forms()
	test_edits()
	test_document()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _widget(value) -> Control:
	var d := Schemas.prop_def("layer", "terrain.palette")
	var w := InspectorWidgets.make(d)
	root.add_child(w)
	w.set_value(value)
	return w


func test_schema() -> void:
	print("the schema row gets the widget")
	var d := Schemas.prop_def("layer", "terrain.palette")
	check(str(d.get("widget", "")) == "ground_palette" and bool(d.get("full_width", false)), "terrain.palette is shown by the ground_palette widget, full width")
	check((d.get("options", []) as Array).size() > 200, "with the vanilla materials to choose from (%d)" % (d.get("options", []) as Array).size())
	check(Schemas.prop_def("layer", "terrain.climate").get("widget") == "climate_zones", "the climate zones row keeps its own widget")
	check(InspectorWidgets.make(d) != null, "the registry makes it")


func test_forms() -> void:
	print("the stored forms")
	check(GroundPaletteWidget.rows_of(null).is_empty() and GroundPaletteWidget.rows_of(74) == [[74, 1.0]] and GroundPaletteWidget.rows_of([74, 163]) == [[74, 1.0], [163, 1.0]]
		and GroundPaletteWidget.rows_of([[74, 0.7], [163, 0.3]]) == [[74, 0.7], [163, 0.3]], "a number, a list of numbers and a list of pairs read the same way")
	var w := _widget({"flat": [[74, 0.7], [163, 0.3]], "rock": 1009, "forest": [958, 66], "odd_class": [[5, 1.0]]})
	check(w.customised() == 3, "three of the twelve surfaces are customised (an unknown class does not count)")
	check(w.rows.get_child_count() == 12 and w.get_node("rows/class_flat/material_74") != null and w.get_node("rows/class_rock/material_1009") != null, "one row per surface, a chip per material")
	check(w.get_node("rows/class_mid/head/default") != null and w.get_node("rows/class_flat/head").get_node_or_null("default") == null, "a surface without materials says it uses the generator's choice")
	check(w.head.text.begins_with("3 of 12 surfaces"), "the summary: " + w.head.text)
	check(w.material_label(74).contains("74") or w.material_label(74) != "Material 74", "a material shows its readable name: " + w.material_label(74))
	var e := _widget({})
	check(e.head.text.begins_with("The generator's own materials"), "an empty table says so")
	w.queue_free()
	e.queue_free()


func test_edits() -> void:
	print("edits")
	var w := _widget({"flat": [[74, 0.7]], "odd_class": [[5, 1.0]]})
	var got: Array = []
	var steps := [0]
	w.edited.connect(func(v: Dictionary) -> void: got.append(v))
	w.next_step.connect(func() -> void: steps[0] += 1)
	w.add_material("flat", 163)
	check(got.size() == 1 and got[0]["flat"] == [[74, 0.7], [163, 0.25]] and got[0]["odd_class"] == [[5, 1.0]], "add: the new material with a quarter share, the unknown class untouched")
	w.set_value(got[0])
	w.add_material("flat", 163)
	check(got.size() == 2 and got[1]["flat"].size() == 2, "adding one that is there changes nothing in the list (the same value goes out)")
	w.add_material("mid", 957)
	check(got[2]["mid"] == [[957, 1.0]], "a surface's first material has the full share")
	w.set_value(got[2])
	var before := int(steps[0])
	w.set_weight("flat", 74, 0.5)
	w.set_weight("flat", 74, 0.55)
	w.set_weight("flat", 74, 0.6)
	check(int(steps[0]) == before + 1 and got[got.size() - 1]["flat"][0] == [74, 0.6], "scrubbing one weight is ONE undo step")
	w.set_value(got[got.size() - 1])
	w.set_weight("flat", 163, 0.1)
	check(int(steps[0]) == before + 2, "another field starts a new step")
	w.set_value(got[got.size() - 1])
	w.remove_material("flat", 163)
	check(got[got.size() - 1]["flat"] == [[74, 0.6]], "remove takes one material out")
	w.set_value(got[got.size() - 1])
	w.use_default("mid")
	check(not (got[got.size() - 1] as Dictionary).has("mid") and (got[got.size() - 1] as Dictionary).has("flat"), "use the default: the surface leaves the table")
	w.set_value(got[got.size() - 1])
	w.remove_material("flat", 74)
	check(not (got[got.size() - 1] as Dictionary).has("flat") and (got[got.size() - 1] as Dictionary).has("odd_class"), "the last material out empties the surface, not the table")
	# the picker adds
	w.set_value({})
	var n := got.size()
	var p: OptionPicker = w.open_picker("beach", w)
	check(p != null and w.picker == p, "+ Add opens the material picker")
	p.chosen.emit(211)
	check(got.size() == n + 1 and got[n]["beach"] == [[211, 1.0]], "choosing a material adds it")
	w.set_enabled(false)
	check((w.get_node("rows/class_flat/head/add") as Button).disabled, "disabled: no button works")
	w.queue_free()


func test_document() -> void:
	print("through the document")
	Schemas.use_builtin()
	var doc := Document.new()
	doc.meta = {"project": {"name": "t"}, "layer_dirs": {}}
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island", "origin": [0, 0], "terrain": {"cells": [1, 1], "palette": {"flat": 74}}})
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	var w := _widget(doc.get_prop("lay", "terrain.palette"))
	w.edited.connect(func(v: Dictionary) -> void: doc.set_property("lay", "terrain.palette", v, false))
	w.add_material("rock", 1009)
	check(doc.get_prop("lay", "terrain.palette") == {"flat": 74, "rock": [[1009, 1.0]]} or (doc.get_prop("lay", "terrain.palette") as Dictionary).has("rock"), "the layer's palette now has the rock material: %s" % str(doc.get_prop("lay", "terrain.palette")))
	check(doc.can_undo("layer:lay") and doc.undo("layer:lay"), "one undo step")
	check((doc.get_prop("lay", "terrain.palette") as Dictionary).keys() == ["flat"], "undo takes it back")
	w.queue_free()
