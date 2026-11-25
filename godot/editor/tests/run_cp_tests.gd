extends SceneTree
## CP tests: moving an island on the world map (ui/cell_picker.gd, WorldPicker.fixed_cells, the origin row's Map… button in
## PropEditor) and the SH1b follow-up (island names laid out without overlaps, the project's own place not counted as taken).
## Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_cp_tests.gd
## Exit code 0 = all passed. Reads projects/hm_island.jc3proj (no writes).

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
	var proj := ws.path_join("projects/hm_island.jc3proj")
	var ctx := EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(proj)
	ctx.project = {"dir": proj}
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	var lid: String = ctx.doc.ids_of_kind("layer")[0]
	ctx.selection.set_single(lid)
	CellPicker.ctx = ctx
	await process_frame

	print("the origin row")
	var d := Schemas.prop_def("layer", "origin")  # island layers are kind "layer"
	check(d.get("widget") == "cell_picker", "island origin: widget cell_picker")
	InspectorWidgets.register("cell_picker", "res://ui/cell_picker_widget.gd")  # as BrushPanel.install does
	var row := InspectorWidgets.make(d)
	root.add_child(row)
	row.set_value(ctx.doc.get_entity(lid).props["origin"])
	var btn: Button = null
	for c in row.get_children():
		if c is Button:
			btn = c
	check(btn != null and btn.text == "Map…", "the origin widget has a Map… button")
	var got: Array = []
	row.edited.connect(func(v) -> void: got.append(v))
	var pe := PropEditor.new(d)
	check(pe._custom != null, "PropEditor uses the registered widget for the origin row")

	print("the dialog")
	var dlg := CellPicker.open_for(row)
	await process_frame
	check(dlg != null and dlg.visible and dlg.picker.fixed_cells, "Map… opens the dialog with the island's size fixed")
	var o := Document.xz(ctx.doc.get_entity(lid).props["origin"])
	check(dlg.picker.origin().is_equal_approx(o), "it starts at the island's place (%s)" % dlg.picker.origin())
	var own := false
	for occ: Dictionary in dlg.picker.occupied:
		own = own or occ["name"] == "hm_island"
	check(not own, "this project's own place is not drawn as taken")
	dlg.picker.occupied = [{"name": "other_island", "kind": "project", "cells": [Vector2i(5, 5)]}]
	dlg.picker.set_selection(Vector2i(5, 5), dlg.picker.cells)
	dlg._update()
	check(dlg.get_ok_button().disabled and "other_island" in dlg._label.text, "over another island: refused, named (%s)" % dlg._label.text)
	dlg.picker.set_selection(Vector2i(2, 2), dlg.picker.cells)
	dlg._update()
	check(not dlg.get_ok_button().disabled, "free cells: Move here is enabled")
	dlg.confirmed.emit()
	check(got.size() == 1 and Document.xz(got[0]).is_equal_approx(Vector2(-16384 + 2 * 4096, -16384 + 2 * 4096)),
		"OK emits the new origin through the row (%s)" % [got])
	var ev := InputEventMouseButton.new()
	ev.button_index = MOUSE_BUTTON_LEFT
	ev.pressed = true
	ev.position = dlg.picker.world_to_screen(Vector2(-16384 + 3.5 * 4096, -16384 + 4.5 * 4096))
	dlg.picker._gui_input(ev)
	var mv := InputEventMouseMotion.new()
	mv.button_mask = MOUSE_BUTTON_MASK_LEFT
	mv.position = ev.position + Vector2(120, 120)
	dlg.picker._gui_input(mv)
	check(dlg.picker.cells == Vector2i(Placement.layer_cells(ctx.doc, lid)), "a drag does not resize the island")
	dlg.queue_free()

	print("names laid out (SH1b follow-up)")
	var font := ThemeDB.fallback_font
	var cands: Array = []
	for n in ["first_island", "second_island", "third_one"]:
		cands.append({"text": n, "anchor": Vector2(200, 200), "size": font.get_string_size(n, HORIZONTAL_ALIGNMENT_LEFT, -1, 12),
			"prio": 1, "mode": "centre", "color": Color.WHITE})
	var placed := WorldPicker.label_rects(cands, Rect2(0, 0, 400, 400))
	var clash := false
	for i in placed.size():
		for j in range(i + 1, placed.size()):
			clash = clash or (placed[i]["rect"] as Rect2).intersects(placed[j]["rect"])
	check(placed.size() >= 2 and not clash, "three islands at one spot: %d names, none over another" % placed.size())
	print("\n%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)
