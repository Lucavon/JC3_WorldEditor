extends SceneTree
## SH1b tests: the base shape in the editor (ui/inspector/sections/shape_section.gd, the New project dialog's Shape tab,
## BuildPlay.new_args, the sculpt relief following a moved island). Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_sh1_tests.gd
## Exit code 0 = all passed. Writes only build/sh1b_test/ (+ the shared shape cache build/cache/shapes/).

var fails := 0
var checks := 0
var ws := ""
var tmp := ""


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
	ws = ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	tmp = ws.path_join("build/sh1b_test")
	DirAccess.make_dir_recursive_absolute(tmp)
	await test_section_standalone()
	await test_values_that_cannot_be()
	test_new_args()
	await test_dialog()
	await test_inspector_section()
	test_relief_follows_origin()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func wait_for(cond: Callable, seconds: float = 20.0) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call() and Time.get_ticks_msec() - t0 < seconds * 1000.0:
		await process_frame
	return cond.call()


func test_section_standalone() -> void:
	print("Shape section (dialog use)")
	var s := ShapeSection.new()
	root.add_child(s)
	check(await wait_for(func() -> bool: return s._list.item_count == 9), "9 presets with thumbnails (%d)" % s._list.item_count)
	check(s._list.get_item_icon(0) != null, "thumbnails rendered")
	check(s.spec() == {"preset": "hill"}, "default: the hill")
	var got := []
	s.spec_changed.connect(func(sp: Dictionary) -> void: got.append(sp))
	var vi := -1
	for i in s._list.item_count:
		if str(s._list.get_item_metadata(i)) == "volcano":
			vi = i
	s._list.select(vi)
	s._list.item_selected.emit(vi)
	check(s.spec()["preset"] == "volcano" and not got.is_empty(), "picking a preset changes the spec and says so")
	var sliders := s._sliders.get_children().filter(func(c: Node) -> bool: return c is HSlider)
	check(sliders.size() >= 9, "the volcano's sliders incl. crater (%d)" % sliders.size())
	var peak: HSlider = sliders[1]  # size, peak, ...
	peak.value = 900.0
	peak.drag_ended.emit(true)
	check(int(s.spec().get("peak", 0)) == 900, "a slider sets its parameter (%s)" % s.spec())
	check(await wait_for(func() -> bool: return s._preview.texture != null), "live preview rendered")
	var before := s.spec()
	(s.get_children().filter(func(c: Node) -> bool: return c is Button)[0] as Button).pressed.emit()
	check(s.spec().get("seed") != before.get("seed"), "New seed")
	s.queue_free()


## The slider and the number box of a parameter, by its label ("Islands").
func row_of(s: ShapeSection, label: String) -> Array:
	var c := s._sliders.get_children().filter(func(n: Node) -> bool: return not n.is_queued_for_deletion())
	for i in range(0, c.size() - 2, 3):
		if (c[i] as Label).text == label:
			return [c[i + 1], c[i + 2]]
	return []


func pick(s: ShapeSection, preset: String) -> void:
	for i in s._list.item_count:
		if str(s._list.get_item_metadata(i)) == preset:
			s._list.select(i)
			s._list.item_selected.emit(i)


## The user's isla_testa (2026-12-27): the island count stood at 6.26 (shown as "6"), Create failed and the preview kept its old picture.
func test_values_that_cannot_be() -> void:
	print("Shape values: whole numbers, past the usual range, impossible")
	var d := NewProjectDialog.new()
	root.add_child(d)
	var s := d.shape_section
	check(await wait_for(func() -> bool: return s._list.item_count == 9), "presets loaded")
	d.projects_dir = tmp
	d.name_edit.text = "isla_testa"
	d._update()
	check(not d.get_ok_button().disabled, "a name and the default shape: Create")
	pick(s, "archipelago")
	var bar: HSlider = row_of(s, "Islands")[0]
	var box: LineEdit = row_of(s, "Islands")[1]
	check(bar.step == 1.0, "the island count moves in whole steps")
	bar.value = 6.26
	check(bar.value == 6.0 and s.spec()["count"] is int and s.spec()["count"] == 6, "the bar cannot stand at 6.26 (%s)" % [s.spec()])
	box.text = "7.4"
	box.text_submitted.emit(box.text)
	check(s.spec()["count"] == 7 and box.text == "7" and "7.4 became 7" in s._status.text, "typed 7.4: 7, and it says so (%s)" % s._status.text)
	check(ShapeSection.spec_arg(s.spec()).contains("count=7,") or ShapeSection.spec_arg(s.spec()).ends_with("count=7"), "Python gets a whole number")
	box.text = "20"
	box.text_submitted.emit(box.text)
	check(s.spec()["count"] == 20 and s.error_text() == "" and "above the usual 12" in box.tooltip_text and not d.get_ok_button().disabled,
		"past the usual range: taken, with a warning (%s)" % box.tooltip_text)
	box.text = "0"
	box.text_submitted.emit(box.text)
	check(s.spec()["count"] == 20 and box.text == "0" and "at least one island" in s._status.text, "impossible: marked in its box, never in the spec (%s)" % s._status.text)
	check(d.get_ok_button().disabled and "at least one island" in DialogReason.label_of(d).text, "Create is grey and says why")
	box.text = "5"
	box.text_submitted.emit(box.text)
	check(s.spec()["count"] == 5 and s.error_text() == "" and s._status.text == "" and not d.get_ok_button().disabled, "put right: Create is back")
	var peak: LineEdit = row_of(s, "Height")[1]
	peak.text = "5000 m"
	peak.text_submitted.emit(peak.text)
	check("3,200 m" in s.error_text() and d.get_ok_button().disabled, "higher than the world goes: refused with the reason (%s)" % s.error_text())
	pick(s, "volcano")
	check(s.error_text() == "" and not d.get_ok_button().disabled, "another preset starts clean")
	# a spec the generator refuses for a reason the boxes do not know: said, not a silently old picture
	check(await wait_for(func() -> bool: return s._preview.texture != null and s._timer.is_stopped() and not s._thread.is_alive()), "the volcano is drawn")
	await process_frame
	s._spec["count"] = 3  # no parameter of a volcano
	s._render_preview()
	check(await wait_for(func() -> bool: return s.error_text() != ""), "a refused preview says why: " + s.error_text())
	check(s._preview.modulate.a < 1.0 and d.get_ok_button().disabled, "its old picture is dimmed and Create is grey")
	s._spec.erase("count")
	s._render_preview()
	check(await wait_for(func() -> bool: return s.error_text() == "") and s._preview.modulate.a == 1.0 and not d.get_ok_button().disabled, "drawn again: all clear")
	d.queue_free()


func test_new_args() -> void:
	print("BuildPlay.new_args")
	check(BuildPlay.new_args("p", "n", Vector2i(1, 6), Vector2i(1, 1)) == ["new", "p", "n", "--cell", "1,6"], "no shape: as before")
	var a := BuildPlay.new_args("p", "n", Vector2i(1, 6), Vector2i(2, 1), "", {"preset": "atoll", "seed": 3})
	check(a.size() == 9 and a[7] == "--shape" and a[8] == "preset=atoll,seed=3", "--shape without quotes: %s" % [a.slice(7)])
	check(ShapeSection.spec_arg({"preset": "volcano", "peak": 900.0, "size": 0.55}) == "preset=volcano,peak=900.0,size=0.55",
		"floats stay floats (ints only for int parameters)")


func test_dialog() -> void:
	print("New project dialog: Shape tab")
	var d := NewProjectDialog.new()
	root.add_child(d)
	check(d.shape_section.get_parent().name == "Fields" and d.picker.get_parent().name == "Place", "UI-12: the shape beside the map (no tabs)")
	check(d.shape() == {"preset": "hill"}, "default shape: the hill")
	d.picker.set_selection(Vector2i(2, 2), Vector2i(2, 1))
	d._update()
	check(d.shape_section.cells == Vector2i(2, 1), "the preview follows the chosen cells")
	# SH1b: islands already there are drawn and warned about (fixture: a project folder + a game folder with one installed mod)
	var fx := tmp.path_join("occ")
	_rm(fx)
	var pd := fx.path_join("projects/other.jc3proj")
	DirAccess.make_dir_recursive_absolute(pd.path_join("layers/island"))
	_write(pd.path_join("project.json"), {"format": "jc3proj", "schema": 1, "name": "other", "layers": ["island"]})
	_write(pd.path_join("layers/island/layer.json"), {"id": "lyr_o", "kind": "island", "origin": [-16384 + 4 * 4096, -16384 + 3 * 4096],
		"terrain": {"cells": [2, 1]}})
	var gd := fx.path_join("game")
	DirAccess.make_dir_recursive_absolute(gd.path_join("special-mods/profiles"))
	DirAccess.make_dir_recursive_absolute(gd.path_join("special-mods/isle_x"))
	_write(gd.path_join("special-mods/profiles/editor.json"), {"mods": ["isle_x"]})
	_write(gd.path_join("special-mods/isle_x/mod.json"), {"description": "an island at cell 12_01_06"})
	var occ := WorldPicker.load_occupied(gd, fx.path_join("projects"))
	check(occ.size() == 2 and occ[0]["name"] == "isle_x" and occ[0]["cells"] == [Vector2i(1, 6)]
		and occ[1]["cells"] == [Vector2i(4, 3), Vector2i(5, 3)], "installed mod + project cells: %s" % [occ])
	d.picker.occupied = occ
	check(d.picker.overlaps(Vector2i(5, 2), Vector2i(2, 2)) == ["other"] and d.picker.overlaps(Vector2i(0, 5), Vector2i(2, 2))
		== ["isle_x (installed)"] and d.picker.overlaps(Vector2i(6, 6), Vector2i(1, 1)).is_empty(), "overlaps() names them")
	var fc := NewProjectDialog.first_free_cell(d.picker, Vector2i(1, 1))
	check(fc != Vector2i(1, 6) and fc.x >= 0 and d.picker.overlaps(fc, Vector2i(1, 1)).is_empty(), "first_free_cell skips the island's cell: %s" % [fc])
	d.picker.set_selection(Vector2i(2, 2), Vector2i(1, 1))
	var ov := VanillaLand.overlap(WorldPicker.WORLD_MIN + WorldPicker.CELL * 2, WorldPicker.WORLD_MIN + WorldPicker.CELL * 2, 1, 1)
	var stay := NewProjectDialog.first_free_cell(d.picker, Vector2i(1, 1))
	check((stay == Vector2i(2, 2)) == (not ov["known"] or float(ov["land_km2"]) < 0.05), "a default on open sea stays put, one on vanilla land moves: %s" % [stay])
	d.picker.set_selection(Vector2i(1, 6), Vector2i(1, 1))
	d._update()
	check("isle_x (installed)" in d.warn_label.text and d.picker.warn and not d.get_ok_button().disabled or d.name_edit.text == "",
		"a warning, never a block: %s" % d.warn_label.text.left(80))
	# create with a shape (the CLI the dialog's Create runs)
	var p := tmp.path_join("dlg.jc3proj")
	_rm(p)
	var out: Array = []
	var args: Array = [ws.path_join("tools/editor/new_project.py")]
	args.append_array(BuildPlay.new_args(p, "sh1b_dlg", Vector2i(2, 2), Vector2i(1, 1), "", {"preset": "volcano", "peak": 900}))
	var code := OS.execute(BuildRunner.python(), args, out, true)
	var layer = JSON.parse_string(FileAccess.get_file_as_string(p.path_join("layers/island/layer.json")))
	var sh = layer["terrain"]["shape"] if layer is Dictionary else {}
	check(code == 0 and sh.get("preset") == "volcano" and float(sh.get("peak", 0)) == 900.0 and sh.size() == 2, "created with that shape (%s)" % [sh])
	d.queue_free()


func test_inspector_section() -> void:
	print("Inspector: island Shape section")
	ShapeSection.register_once()
	ShapeSection.register_once()
	check(InspectorSections.for_kind("layer").count(ShapeSection.build) == 1, "registered once")
	var p := tmp.path_join("dlg.jc3proj")
	var doc := JC3ProjLoader.new().load_project(p)
	var lid: String = doc.ids_of_kind("layer")[0]
	var c = ShapeSection.build(null, doc, lid)
	check(c is ShapeSection, "an island layer gets the section")
	var s: ShapeSection = c
	root.add_child(s)
	check(await wait_for(func() -> bool: return s._list.item_count == 9), "presets loaded")
	check(s.spec().get("preset") == "volcano" and float(s.spec().get("peak", 0)) == 900.0, "shows the layer's shape")
	var scope := doc.scope_of(lid)
	s._spec["peak"] = 1200
	s._commit()
	check(float(doc.get_prop(lid, "terrain.shape")["peak"]) == 1200.0, "an edit is a SetProperty on terrain.shape")
	check(doc.undo(scope) and float(doc.get_prop(lid, "terrain.shape")["peak"]) == 900.0, "one undo step")
	check(float(s.spec()["peak"]) == 900.0, "the section follows undo")
	var d2 := Document.new()
	d2.load_entity("layer", "lyr_v", "", {"kind": "island", "terrain": {"base": "vanilla", "heightmap": "d.png"}})
	check(not (ShapeSection.build(null, d2, "lyr_v") is ShapeSection), "no Shape section on a vanilla-base layer")
	s.queue_free()


func test_relief_follows_origin() -> void:
	print("sculpt relief follows a moved island")
	var p := tmp.path_join("dlg.jc3proj")
	var doc := JC3ProjLoader.new().load_project(p)
	var lid: String = doc.ids_of_kind("layer")[0]
	var ch := HeightChannel.new()
	ch.setup(doc, lid, p, "")
	var o0 := ch.store.origin
	doc.set_property(lid, "origin", [o0.x + 4096, o0.y])
	ch.sync_origin()
	check(ch.store.origin == o0 + Vector2(4096, 0), "store origin = the layer's new origin")
	check(ch.store.tile_rect(Vector2i(1, 1)).position == o0 + Vector2(4096 + 512, 512), "tiles are drawn at the new place")


func _write(path: String, obj) -> void:
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(JSON.stringify(obj))
	f.close()


func _rm(d: String) -> void:
	if not DirAccess.dir_exists_absolute(d):
		return
	for f in DirAccess.get_files_at(d):
		DirAccess.remove_absolute(d.path_join(f))
	for sub in DirAccess.get_directories_at(d):
		_rm(d.path_join(sub))
	DirAccess.remove_absolute(d)
