extends SceneTree
## S3D-L tests: the road's street-light options in the Inspector (schema/kinds/road.json `lamps` + `lamp_*`, ui/inspector/lamp_style_widget.gd).
## Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_lamps_tests.gd
## Exit code 0 = all passed. Reads projects/hm_island.jc3proj (no writes: the edits stay in memory).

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
	var ws := ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	var doc: Document = JC3ProjLoader.new().load_project(ws.path_join("projects/hm_island.jc3proj"))
	InspectorWidgets.register("lamp_style", "res://ui/inspector/lamp_style_widget.gd")  # as ui/main.gd does

	print("the schema")
	var names := ["lamps", "lamp_spacing", "lamp_side", "lamp_offset", "lamp_yaw_jitter", "lamp_seed", "lamp_junction_clear", "lamp_on_bridges"]
	for n in names:
		var d := Schemas.prop_def("road", n)
		check(not d.is_empty() and d.get("group") == "Street lights" and d.get("optional", false), "road.%s: in the Street lights group, optional" % n)
	var ld := Schemas.prop_def("road", "lamps")
	check(ld.get("widget") == "lamp_style" and (ld.get("presets") as Array).size() >= 2, "road.lamps: the lamp_style widget with presets")
	check(Schemas.default_value(ld) == "off", "lamps defaults to off (no lamps in an old project)")

	print("the widget")
	var w := InspectorWidgets.make(ld)
	root.add_child(w)
	var got: Array = []
	var got_props: Array = []
	w.edited.connect(func(v) -> void: got.append(v))
	w.edited_props.connect(func(v: Dictionary) -> void: got_props.append(v))
	w.set_value("modern")
	check(w.combo.get_item_text(w.combo.selected).begins_with("Modern") and got.is_empty(), "set_value selects the style without an edit")
	w.combo.item_selected.emit(1)
	check(got == ["rural"], "choosing a style is one edit (%s)" % [got])
	var village: Button = w.presets_row.get_child(0)
	check(village.text == "Village road", "the first preset is Village road")
	village.pressed.emit()
	check(got_props.size() == 1 and got_props[0] == {"lamps": "rural", "lamp_spacing": 40.0, "lamp_side": "both"}, "a preset sets style, spacing and side in one edit (%s)" % [got_props])
	w.set_enabled(false)
	village.pressed.emit()
	check(got_props.size() == 1, "a disabled widget sends nothing")

	print("the Inspector panel")
	var rid: String = doc.ids_of_kind("road")[0]
	var panel := PropertyPanel.new()
	root.add_child(panel)
	panel.setup(doc, EntitySource.new(doc, rid))
	await process_frame
	check(panel.rows.has("lamps") and (panel.rows["lamps"] as Control).visible, "the road shows the Street lights row")
	check(not (panel.rows["lamp_spacing"] as Control).visible and not (panel.rows["lamp_side"] as Control).visible,
		"...and hides spacing / side / offset while the lamps are off")
	check(panel._group_heads.has("Street lights"), "the Street lights group header is there")
	var ed: PropEditor = panel.editors["lamps"]
	var lw: Control = ed._custom
	check(lw != null and lw.name == "lamp_style", "the row uses the lamp_style widget")
	lw.edited_props.emit({"lamps": "modern_solar", "lamp_spacing": 80.0, "lamp_side": "alternate"})
	await process_frame
	var e := doc.get_entity(rid)
	check(e.props.get("lamps") == "modern_solar" and e.props.get("lamp_spacing") == 80.0 and e.props.get("lamp_side") == "alternate",
		"a preset writes the three properties to the entity")
	check((panel.rows["lamp_spacing"] as Control).visible and (panel.rows["lamp_side"] as Control).visible, "...and the spacing and side rows appear")
	doc.undo(doc.scope_of(rid))
	await process_frame
	check(not e.props.has("lamps") and not e.props.has("lamp_spacing") and not e.props.has("lamp_side"), "one undo takes the whole preset back")
	check(not (panel.rows["lamp_spacing"] as Control).visible, "...and hides the rows again")

	print("the map dots (core/lamp_preview.gd, ui/map/layers/lamp_layer.gd)")
	var m := LampPreview.parse("noise
" + JSON.stringify({"ok": true, "lamps": 2, "ground": false, "warnings": [], "roads": {"r": {"style": "rural", "lamps": 2, "dropped": {"junction": 1}, "at": [[1.0, 2.0], [3.0, 4.0]]}}}), "k")
	check(m != null and m.key == "k" and m.lamps == 2 and not m.ground and (m.roads["r"]["at"] as PackedVector2Array)[1] == Vector2(3, 4), "the script's answer is parsed (last JSON line)")
	check(LampPreview.parse("no json here") == null, "no answer = null")
	check(LampPreview.signature(doc) == "" and not LampPreview.wanted(doc), "no road asks for lamps: no signature, no process")
	var rsrc := EntitySource.new(doc, rid)
	doc.execute(rsrc.set_value("lamps", "rural"), rsrc.scope())
	var sig := LampPreview.signature(doc)
	check(sig != "" and LampPreview.wanted(doc), "a road with lamps: a signature")
	doc.execute(rsrc.set_value("lamp_spacing", 60.0), rsrc.scope())
	check(LampPreview.signature(doc) != sig, "a changed spacing is a new state")
	var dots := LampPreview.run_sync(ws.path_join("projects/hm_island.jc3proj"), doc, LampPreview.signature(doc))
	check(dots != null and dots.error == "" and dots.lamps > 10, "the builder's rules answer for the islet road (%s lamps)" % [dots.lamps if dots != null else "no answer"])
	if dots != null and dots.lamps > 0:
		var road_name: String = str(doc.get_entity(rid).props.get("name"))
		check(dots.roads.has(road_name) and (dots.roads[road_name]["at"] as PackedVector2Array).size() == dots.lamps, "the dots belong to the road")
	panel.queue_free()
	w.queue_free()
	await process_frame
	print("\n%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)
