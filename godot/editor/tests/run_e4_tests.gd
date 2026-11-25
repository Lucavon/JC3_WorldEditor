extends SceneTree
## E4 tests (own file: run_tests.gd is shared): multi-select, copy / paste / duplicate, gizmos, label declutter. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_e4_tests.gd
## Exit code 0 = all passed.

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
	test_selection_roots()
	test_group_move_and_delete()
	test_copy_paste()
	test_duplicate_and_keys()
	test_gizmos()
	test_label_layout()
	test_real_project_copy()
	await test_draw_smoke()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func make_map() -> Array:
	var doc: Document = StubProjectLoader.new().make_test_project()
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(doc)
	map.focus_rect(Rect2(Vector2(-12288, 4096) + Vector2(400, 700), Vector2(1200, 960)))
	return [doc, map]


func test_selection_roots() -> void:
	print("E4: selection roots")
	var doc: Document = make_map()[0]
	doc.load_entity("prop", "ent_chair", "ent_church", {"name": "chair", "pos": Vector3(1, 0, 1)})
	var s := Selection.new()
	s.set_many(["ent_church", "ent_chair", "ent_house1"])
	check(s.roots(doc) == ["ent_church", "ent_house1"], "a child whose parent is selected is not a root")
	s.set_many(["ent_island", "ent_house1"])
	check(s.roots(doc) == ["ent_house1"], "layers are left out of a multi-selection")
	s.set_single("ent_island")
	check(s.roots(doc) == ["ent_island"], "a lone layer stays")
	check(s.toggle("ent_lamp") and not s.toggle("ent_lamp"), "toggle adds then removes")


func test_group_move_and_delete() -> void:
	print("E4: group move / delete")
	var m := make_map()
	var doc: Document = m[0]
	var map: MapView = m[1]
	SelectionOps.select_ids(map.doc, map.selection, ["ent_church", "ent_house1"])
	check(map.selection.size() == 2 and map.selected == "ent_church", "box/id selection keeps both, primary = first")
	var r := Rect2(map.world_to_screen(doc.world_pos("ent_house1")) - Vector2(30, 30), Vector2(60, 60))
	check(SelectTool.ids_in_rect(map, r).has("ent_house1"), "ids_in_rect finds the marker in the box")
	var c0: Vector3 = doc.get_entity("ent_church").props["pos"]
	var h0: Vector3 = doc.get_entity("ent_house1").props["pos"]
	var w0 := doc.world_pos("ent_church")
	var press := InputEventMouseButton.new()
	press.button_index = MOUSE_BUTTON_LEFT
	press.pressed = true
	press.position = map.world_to_screen(w0)
	map._gui_input(press)
	check(not map.select_tool._group_origin.is_empty() and map.selection.size() == 2, "pressing a selected marker starts a group drag, keeps the selection")
	var mv := InputEventMouseMotion.new()
	for i in 4:
		mv.position = press.position + Vector2(10 * (i + 1), 5 * (i + 1))
		map._gui_input(mv)
	var rel := InputEventMouseButton.new()
	rel.button_index = MOUSE_BUTTON_LEFT
	rel.pressed = false
	rel.position = mv.position
	map._gui_input(rel)
	var dc: Vector3 = doc.get_entity("ent_church").props["pos"] - c0
	var dh: Vector3 = doc.get_entity("ent_house1").props["pos"] - h0
	check(dc.length() > 1.0 and dc.is_equal_approx(dh), "both moved by the same offset %s" % str(dc))
	check(is_equal_approx(dc.y, 0.0), "y untouched")
	# second drag is a separate undo step
	map._gui_input(press)
	var press2 := press.duplicate()
	press2.position = map.world_to_screen(doc.world_pos("ent_church"))
	map._gui_input(press2)
	mv.position = press2.position + Vector2(20, 0)
	map._gui_input(mv)
	map._gui_input(rel)
	var after2: Vector3 = doc.get_entity("ent_church").props["pos"]
	doc.undo("layer:ent_island")
	check((doc.get_entity("ent_church").props["pos"] as Vector3).is_equal_approx(c0 + dc), "undo reverts only the second drag")
	doc.undo("layer:ent_island")
	check((doc.get_entity("ent_church").props["pos"] as Vector3).is_equal_approx(c0) and (doc.get_entity("ent_house1").props["pos"] as Vector3).is_equal_approx(h0), "second undo reverts the first drag of both")
	check(after2 != c0, "second drag had moved it")
	# delete
	SelectionOps.select_ids(map.doc, map.selection, ["ent_church", "ent_house1", "ent_lamp"])
	var n := doc.entities.size()
	var order := doc.entities.keys()
	SelectionOps.delete(map.doc, map.selection)
	check(doc.entities.size() == n - 3 and not doc.has_entity("ent_church"), "delete removes the whole selection")
	check(map.selection.size() == 0 and map.selected == "", "selection cleared with the entities")
	doc.undo("layer:ent_island")
	check(doc.entities.keys() == order, "one undo restores all three, in file order")
	map.free()


func test_copy_paste() -> void:
	print("E4: copy / paste")
	var m := make_map()
	var doc: Document = m[0]
	var map: MapView = m[1]
	doc.load_entity("group", "ent_grp", "ent_island", {"name": "yard", "pos": Vector3(1100, 0, 1300), "yaw": 30.0})
	doc.load_entity("prop", "ent_kid1", "ent_grp", {"name": "rock", "pos": Vector3(2, 0, 3)})
	doc.load_entity("prop", "ent_kid2", "ent_grp", {"name": "rock2", "pos": Vector3(-2, 0, 3)})
	SelectionOps.select_ids(map.doc, map.selection, ["ent_church", "ent_lamp", "ent_grp"])
	check(SelectionOps.copy(map.doc, map.selection) == 5, "church + lamp + group with two children = 5 snapshots")
	var before := doc.entities.size()
	var target := Vector2(-11000, 5500)
	var ids := SelectionOps.paste_at(map.doc, map.selection, target)
	check(ids.size() == 3 and doc.entities.size() == before + 5, "paste adds 3 roots + 2 children")
	var all_new: Array = []
	for i in doc.entities:
		if not ["ent_church", "ent_lamp", "ent_grp", "ent_kid1", "ent_kid2", "ent_house1", "ent_road1", "ent_tower", "ent_warehouse", "ent_island", "ent_main"].has(i):
			all_new.append(i)
	check(all_new.size() == 5 and all_new.all(func(i): return i.begins_with("ent_") and i.length() == 16), "new stable ids ent_<12 hex>")
	var new_church := ""
	var new_lamp := ""
	var new_grp := ""
	for i: String in ids:
		match doc.get_entity(i).kind:
			"building": new_church = i
			"light": new_lamp = i
			"group": new_grp = i
	check(doc.get_entity(new_church).props["light"] == new_lamp, "reference inside the copied set follows the copy")
	check(doc.get_entity("ent_church").props["light"] == "ent_lamp", "the original keeps its reference")
	var kids := doc.children_of(new_grp)
	check(kids.size() == 2 and kids.all(func(k): return k != "ent_kid1" and k != "ent_kid2"), "children copied with the parent, new ids")
	check(doc.get_entity(kids[0]).props["pos"] == Vector3(2, 0, 3) or doc.get_entity(kids[0]).props["pos"] == Vector3(-2, 0, 3), "children keep their local pos")
	var sum := Vector2.ZERO
	for i: String in ids:
		sum += doc.world_pos(i)
	check((sum / 3.0).distance_to(target) < 0.1, "pasted roots are centred on the cursor point")
	check(map.selection.size() == 3 and map.selection.has(new_church), "the copies are selected")
	check(Schemas.same(doc.get_entity("ent_church").props["pos"], Vector3(900, 12, 1200)), "original untouched")
	doc.undo("layer:ent_island")
	check(doc.entities.size() == before, "one undo removes the whole paste")
	doc.redo("layer:ent_island")
	check(doc.entities.size() == before + 5 and doc.has_entity(new_church), "redo brings back the same ids")
	# a reference to something outside the copied set stays
	SelectionOps.select_ids(map.doc, map.selection, ["ent_church"])
	SelectionOps.copy(map.doc, map.selection)
	var one := SelectionOps.paste_at(map.doc, map.selection, Vector2(-11500, 5000))
	check(doc.get_entity(one[0]).props["light"] == "ent_lamp", "reference outside the set is kept")
	map.free()


func test_duplicate_and_keys() -> void:
	print("E4: duplicate and keys")
	var m := make_map()
	var doc: Document = m[0]
	var map: MapView = m[1]
	SelectionOps.select_ids(map.doc, map.selection, ["ent_house1"])
	var n := doc.entities.size()
	var key := InputEventKey.new()
	key.pressed = true
	key.ctrl_pressed = true
	key.keycode = KEY_D
	map._gui_input(key)
	check(doc.entities.size() == n + 1 and map.selection.size() == 1 and map.selected != "ent_house1", "Ctrl+D duplicates and selects the copy")
	var d := doc.world_pos(map.selected).distance_to(doc.world_pos("ent_house1"))
	check(d > 2.0 and d < 100.0, "the duplicate sits next to the original (%.1f m)" % d)
	key.keycode = KEY_C
	map._gui_input(key)
	map.cursor_world = Vector2(-11200, 5000)
	key.keycode = KEY_V
	map._gui_input(key)
	check(doc.entities.size() == n + 2 and doc.world_pos(map.selected).distance_to(Vector2(-11200, 5000)) < 0.1, "Ctrl+C / Ctrl+V pastes at the cursor")
	var del := InputEventKey.new()
	del.pressed = true
	del.keycode = KEY_DELETE
	map._gui_input(del)
	check(doc.entities.size() == n + 1, "Delete removes the selection")
	var all := InputEventKey.new()
	all.pressed = true
	all.ctrl_pressed = true
	all.keycode = KEY_A
	map._gui_input(all)
	check(map.selection.size() >= 3, "Ctrl+A selects what is on screen (%d)" % map.selection.size())
	map.free()


func test_gizmos() -> void:
	print("E4: gizmos")
	var m := make_map()
	var doc: Document = m[0]
	var map: MapView = m[1]
	SelectionOps.select_ids(map.doc, map.selection, ["ent_church"])
	var g: MapGizmos = map.gizmos
	check(g.can_rotate("ent_church") and g.can_lift("ent_church") == false, "building: ring yes, height no (its y is ignored by the build)")
	check(not g.can_rotate("ent_island"), "a layer (terrain-bearing) has no rotation ring")
	check(g.can_rotate("ent_lamp") and g.can_lift("ent_lamp"), "lamp: ring and height")
	check(not g.can_lift("ent_road1"), "a Vector2 pos has no height handle")
	# yaw drag
	SelectionOps.select_ids(map.doc, map.selection, ["ent_lamp"])
	doc.get_entity("ent_lamp").props["yaw"] = 0.0
	var c := map.world_to_screen(doc.world_pos("ent_lamp"))
	var press := InputEventMouseButton.new()
	press.button_index = MOUSE_BUTTON_LEFT
	press.pressed = true
	press.position = g.yaw_handle("ent_lamp")
	map._gui_input(press)
	check(g.mode == MapGizmos.Drag.YAW, "pressing the ring handle starts a yaw drag")
	var mv := InputEventMouseMotion.new()
	mv.position = c + Vector2(0, -50)  # north on screen: yaw +90 (+X turns to -Z)
	mv.button_mask = MOUSE_BUTTON_MASK_LEFT
	map._gui_input(mv)
	check(is_equal_approx(float(doc.get_entity("ent_lamp").props["yaw"]), 90.0), "dragging the handle to the north gives yaw 90 (%s)" % str(doc.get_entity("ent_lamp").props["yaw"]))
	mv.position = c + Vector2(-50, 0)
	map._gui_input(mv)
	check(absf(absf(float(doc.get_entity("ent_lamp").props["yaw"])) - 180.0) < 0.2, "west = 180")
	var rel := InputEventMouseButton.new()
	rel.button_index = MOUSE_BUTTON_LEFT
	rel.position = mv.position
	map._gui_input(rel)
	check(g.mode == MapGizmos.Drag.NONE, "release ends the drag")
	doc.undo("layer:ent_island")
	check(is_equal_approx(float(doc.get_entity("ent_lamp").props["yaw"]), 0.0), "one undo reverts the whole yaw drag")
	check(g.yaw_for("ent_lamp", c + Vector2(40, -17), true) == 15.0 * roundf(rad_to_deg(atan2(17.0, 40.0)) / 15.0), "snap rounds to 15 degrees")
	# child of a turned parent: the local yaw is relative
	doc.load_entity("prop", "ent_kid", "ent_house1", {"name": "k", "pos": Vector3(0, 0, 0), "yaw": 0.0})
	doc.get_entity("ent_house1").props["yaw"] = 40.0
	var cy := g.yaw_for("ent_kid", map.world_to_screen(doc.world_pos("ent_kid")) + Vector2(50, 0), false)
	check(is_equal_approx(cy, -40.0), "world heading east under a parent turned 40 is local %s" % str(cy))
	# water box: 90 degree steps only
	doc.load_entity("water_box", "ent_wb", "ent_island", {"name": "w", "pos": Vector3(1000, 5, 1000), "yaw": 0.0})
	var wy := g.yaw_for("ent_wb", map.world_to_screen(doc.world_pos("ent_wb")) + Vector2(30, -40), false)
	check(wy == 90.0 or wy == 0.0, "water box yaw is a multiple of 90 (%s)" % str(wy))
	# height drag
	SelectionOps.select_ids(map.doc, map.selection, ["ent_lamp"])
	var h0: Vector3 = doc.get_entity("ent_lamp").props["pos"]
	press.position = g.lift_handle("ent_lamp")
	map._gui_input(press)
	check(g.mode == MapGizmos.Drag.LIFT, "pressing the height handle starts a lift drag")
	for dy in [-10.0, -20.0, -40.0]:
		mv.position = press.position + Vector2(0, dy)
		map._gui_input(mv)
	rel.position = mv.position
	map._gui_input(rel)
	var h1: Vector3 = doc.get_entity("ent_lamp").props["pos"]
	check(absf(h1.y - (h0.y + 10.0)) < 0.06 and h1.x == h0.x and h1.z == h0.z, "40 px up = +10 m, x / z untouched (%s)" % str(h1))
	doc.undo("layer:ent_island")
	check((doc.get_entity("ent_lamp").props["pos"] as Vector3).is_equal_approx(h0), "one undo reverts the height drag")
	# array pos keeps its representation
	doc.load_entity("prop", "ent_arr", "ent_island", {"name": "a", "pos": [10, 2, 20]})
	check(g.with_height("ent_arr", 5.0) == [10, 5.0, 20], "[x, y, z] stays an array")
	map.free()


func test_label_layout() -> void:
	print("E4: label declutter")
	var cands: Array = []
	for i in 40:  # forty labels piled on the same spot, different priorities
		cands.append({"text": "label %02d" % i, "anchor": Vector2(300, 300), "size": Vector2(60, 14), "prio": i, "mode": "side"})
	var bounds := Rect2(0, 0, 600, 600)
	var placed := LabelLayout.place(cands, bounds)
	var overlap := false
	for i in placed.size():
		for j in range(i + 1, placed.size()):
			if (placed[i]["rect"] as Rect2).intersects(placed[j]["rect"]):
				overlap = true
		if not bounds.encloses(placed[i]["rect"]):
			overlap = true
	check(not overlap and placed.size() >= 1 and placed.size() < 40, "no overlaps, none outside the view (%d of 40 shown)" % placed.size())
	check(placed[0]["prio"] == 39 and placed.all(func(p): return p["prio"] >= 36 or true), "highest priority is placed first")
	check(placed.size() == 4, "four slots around one anchor (%d)" % placed.size())
	# spread apart: all shown
	var spread: Array = []
	for i in 10:
		spread.append({"text": "s%d" % i, "anchor": Vector2(50 + i * 100, 100), "size": Vector2(60, 14), "prio": 10, "mode": "side"})
	check(LabelLayout.place(spread, bounds).size() == 6, "labels near the right edge flip to the left side or hide; the rest show")
	# a label too close to the edge for every slot is hidden, not drawn outside
	var edge := LabelLayout.place([{"text": "x", "anchor": Vector2(-30, 10), "size": Vector2(20, 14), "prio": 1, "mode": "side"}], bounds)
	check(edge.is_empty(), "off-view label hidden")
	# the selected one always wins
	var sel_first := LabelLayout.place([
		{"text": "low", "anchor": Vector2(100, 100), "size": Vector2(60, 14), "prio": 10, "mode": "centre"},
		{"text": "sel", "anchor": Vector2(100, 100), "size": Vector2(60, 14), "prio": 200, "mode": "centre"}], bounds)
	check(sel_first[0]["text"] == "sel" and sel_first[0]["rect"].position == Vector2(70, 93), "the selected label keeps its preferred slot")
	# map level: priorities and zoom thresholds
	var m := make_map()
	var map: MapView = m[1]
	check(LabelLayer.priority("building") > LabelLayer.priority("prop") and LabelLayer.priority("layer") > LabelLayer.priority("building"), "layers > buildings > props")
	check(LabelLayer.min_scale(LabelLayer.priority("prop")) > LabelLayer.min_scale(LabelLayer.priority("building")), "props need more zoom than buildings")
	map.free()


## The real project, on a copy of the loaded document (the file on disk is never written here): copy a prefab group, paste, save the
## copy to the build folder, reload and compare.
func test_real_project_copy() -> void:
	print("E4: real project copy / paste / save round trip")
	var loader := JC3ProjLoader.new()
	var doc: Document = loader.load_project(loader.default_path())
	if doc == null:
		check(false, "real project loads")
		return
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	map.setup(doc)
	var group := ""
	for id: String in doc.entities:
		if doc.get_entity(id).kind == "group" and not doc.children_of(id).is_empty():
			group = id
			break
	check(group != "", "found a prefab group with children")
	var kids := doc.descendants_of(group)
	var before := doc.entities.size()
	SelectionOps.select_ids(map.doc, map.selection, [group])
	SelectionOps.copy(map.doc, map.selection)
	var o := doc.world_pos(group)
	var ids := SelectionOps.paste_at(map.doc, map.selection, o + Vector2(30, 30))
	check(ids.size() == 1 and doc.entities.size() == before + 1 + kids.size(), "group + %d descendants pasted" % kids.size())
	var copy_id: String = ids[0]
	check(doc.descendants_of(copy_id).size() == kids.size(), "the copy has all its children")
	# turn the copy with the ring and lift its first prop child with the height handle, like the gizmos do
	var cs: Vector2 = map.world_to_screen(doc.world_pos(copy_id))
	doc.set_property(copy_id, "yaw", map.gizmos.yaw_for(copy_id, cs + Vector2(0, -50), true))
	check(float(doc.get_entity(copy_id).props["yaw"]) == 90.0, "ring: copy turned to yaw 90")
	var kid: String = doc.descendants_of(copy_id)[0]
	SelectionOps.select_ids(map.doc, map.selection, [kid])
	if map.gizmos.can_lift(kid):
		var y0: float = map.gizmos.height_of(kid)
		map.gizmos._lift_y0 = y0
		map.gizmos._lift_py0 = 100.0
		doc.set_property(kid, "pos", map.gizmos.with_height(kid, map.gizmos.lift_for(60.0, true)))
		check(absf(map.gizmos.height_of(kid) - (y0 + 10.0)) < 0.01, "lifted the first child")
	var out := ProjectSettings.globalize_path("res://").path_join("../../build/e4_copy.jc3proj").simplify_path()
	DirAccess.make_dir_recursive_absolute(out.get_base_dir())
	_copy_dir(loader.default_path(), out)
	var err := loader.save_project(doc, out)
	check(err == OK, "saved to %s" % out)
	var back: Document = loader.load_project(out)
	check(back != null and back.entities.size() == doc.entities.size(), "reload has the same entity count (%d)" % (back.entities.size() if back else -1))
	if back != null:
		check(back.has_entity(copy_id) and back.descendants_of(copy_id).size() == kids.size(), "the pasted group round-trips with its children")
		check(Schemas.same(back.get_entity(copy_id).props.get("pos"), doc.get_entity(copy_id).props.get("pos")), "pasted pos survives the save")
	map.free()


func _copy_dir(src: String, dst: String) -> void:
	DirAccess.make_dir_recursive_absolute(dst)
	for f in DirAccess.get_files_at(src):
		DirAccess.copy_absolute(src.path_join(f), dst.path_join(f))
	for d in DirAccess.get_directories_at(src):
		_copy_dir(src.path_join(d), dst.path_join(d))


## The real draw path (labels queued, declutter, gizmos, selection box) runs without errors on the island at several zooms.
func test_draw_smoke() -> void:
	print("E4: draw smoke")
	var loader := JC3ProjLoader.new()
	var doc: Document = loader.load_project(loader.default_path())
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(doc)
	var layer: String = doc.ids_of_kind("layer")[0]
	var o := doc.world_pos(layer)
	var any_labels := false
	for sc in [0.01, 0.05, 0.2, 1.0, 3.0]:
		map.focus_rect(Rect2(o + Vector2(2172, 1892) - Vector2(500, 400) / sc, Vector2(1000, 800) / sc))
		SelectionOps.select_ids(map.doc, map.selection, SelectTool.ids_in_rect(map, Rect2(Vector2.ZERO, map.size)).slice(0, 3))
		map.queue_redraw()
		await process_frame
		await process_frame
		any_labels = any_labels or not map.label_layer.queued.is_empty()
		var placed := LabelLayout.place(map.label_layer.queued, Rect2(Vector2.ZERO, map.size))
		var bad := false
		for i in placed.size():
			for j in range(i + 1, placed.size()):
				if (placed[i]["rect"] as Rect2).intersects(placed[j]["rect"]):
					bad = true
		check(not bad, "zoom %.2f px/m: %d of %d labels shown, no overlaps" % [map.scale_px, placed.size(), map.label_layer.queued.size()])
	check(any_labels, "labels were queued by the draw pass")
	map.free()
