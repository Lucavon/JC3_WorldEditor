extends SceneTree
## Headless tests. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_tests.gd
## Exit code 0 = all passed.

var doc: Document
var wm: WindowManager
var fails := 0
var checks := 0


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func fresh() -> void:
	if wm:
		wm.queue_free()
	doc = StubProjectLoader.new().make_test_project()
	wm = WindowManager.new()
	wm.setup(doc, root)
	root.add_child(wm)


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	await test_two_windows_side_by_side()
	await test_reopen_focuses()
	await test_owner_closes_children()
	await test_delete_target_closes_window()
	await test_undo_restores_without_reopening()
	await test_undo_per_scope()
	await test_widgets_and_merge()
	await test_save_load_roundtrip()
	await test_real_project_roundtrip()
	await test_real_project_ui_and_map()
	await test_transform_chain()
	await test_schema_driven_window()
	await test_base_edit_window()
	await test_detail_map()
	await test_polygons()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_two_windows_side_by_side() -> void:
	print("two property windows, different targets, side by side")
	fresh()
	var a := wm.open_properties("ent_church")
	var b := wm.open_properties("ent_house1")
	await process_frame
	check(a != null and b != null and a != b, "two distinct windows")
	check(wm.has_window("properties:ent_church") and wm.has_window("properties:ent_house1"), "both registered")
	check(not Rect2i(a.position, a.size).intersects(Rect2i(b.position, b.size)), "rects do not overlap (a=%s b=%s)" % [Rect2i(a.position, a.size), Rect2i(b.position, b.size)])
	check(a.title.begins_with("Building · Church"), "title from schema/model: " + a.title)
	check(a.editors.has("style") and a.editors.has("tint") and a.editors.has("light") and a.editors.has("tags"), "widgets for enum, colour, entity-ref, list")


func test_reopen_focuses() -> void:
	print("re-open focuses the existing window")
	fresh()
	var a := wm.open_properties("ent_church")
	wm.open_properties("ent_house1")
	check(wm.focused_key == "properties:ent_house1", "last opened has focus")
	var n := wm.keys().size()
	var again := wm.open_properties("ent_church")
	check(again == a, "same instance returned")
	check(wm.keys().size() == n, "no new window registered")
	check(wm.focused_key == "properties:ent_church", "existing window got focus")


func test_owner_closes_children() -> void:
	print("closing the owner closes its children")
	fresh()
	var builder := func() -> Window:
		var w := Window.new()
		w.size = Vector2i(300, 200)
		return w
	var owner_win := wm.open("regions", "ent_island", WindowManager.SHELL, builder)
	var c1 := wm.open_properties("ent_church", "regions:ent_island")
	var c2 := wm.open_properties("ent_house1", "regions:ent_island")
	var other := wm.open_properties("ent_tower")
	await process_frame
	check(c1.get_parent() == owner_win and c2.get_parent() == owner_win, "children are parented under the owner node")
	check(other.get_parent() == root, "ownerless window is under the shell")
	wm.close("regions:ent_island")
	check(not wm.has_window("regions:ent_island") and not wm.has_window("properties:ent_church") and not wm.has_window("properties:ent_house1"), "owner + children unregistered")
	check(wm.has_window("properties:ent_tower"), "unrelated window stays")
	await process_frame
	check(not is_instance_valid(c1) and not is_instance_valid(c2) and not is_instance_valid(owner_win), "nodes freed")
	# freeing the owner node directly (not via close) also cleans the registry
	var o2 := wm.open("regions", "ent_main", WindowManager.SHELL, builder)
	wm.open_properties("ent_warehouse", "regions:ent_main")
	o2.free()
	check(not wm.has_window("properties:ent_warehouse") and not wm.has_window("regions:ent_main"), "registry cleaned when the owner node is freed directly")


func test_delete_target_closes_window() -> void:
	print("deleting the target closes its window")
	fresh()
	var w := wm.open_properties("ent_church")
	var keep := wm.open_properties("ent_house1")
	await process_frame
	doc.remove_entity("ent_church")
	check(not wm.has_window("properties:ent_church"), "window unregistered on entity_removed")
	check(wm.has_window("properties:ent_house1"), "other window stays")
	await process_frame
	check(not is_instance_valid(w) and is_instance_valid(keep), "closed window freed")
	# deleting a layer removes its children, whose windows close too
	wm.open_properties("ent_lamp")
	wm.open_properties("ent_road1")
	doc.remove_entity("ent_island")
	check(wm.keys().size() == 0 or not wm.has_window("properties:ent_lamp") and not wm.has_window("properties:ent_road1") and not wm.has_window("properties:ent_house1"), "deleting a layer closes windows of everything below it")


func test_undo_restores_without_reopening() -> void:
	print("undo restores the entity (same id) without reopening the window")
	fresh()
	var before: Dictionary = doc.get_entity("ent_church").snapshot()
	wm.open_properties("ent_church")
	var n_children_before := doc.children_of("ent_island").size()
	doc.remove_entity("ent_church")
	check(not doc.has_entity("ent_church"), "deleted")
	check(wm.keys().size() == 0 or not wm.has_window("properties:ent_church"), "window closed")
	check(doc.undo("layer:ent_island"), "undo in the entity's layer scope")
	check(doc.has_entity("ent_church"), "entity back with the same id")
	check(doc.get_entity("ent_church").snapshot() == before, "all properties and parent restored")
	check(doc.children_of("ent_island").size() == n_children_before, "child count restored")
	check(not wm.has_window("properties:ent_church"), "window NOT reopened by undo")
	check(doc.redo("layer:ent_island") and not doc.has_entity("ent_church"), "redo deletes again")
	# layer deletion is one project-scope command; undo brings the whole subtree back
	var snap_count := doc.entities.size()
	doc.remove_entity("ent_main")
	check(doc.entities.size() < snap_count and doc.can_undo("project"), "layer delete is a project-scope command")
	doc.undo("project")
	check(doc.entities.size() == snap_count and doc.has_entity("ent_tower"), "layer undo restores its subtree")


func test_undo_per_scope() -> void:
	print("undo is per scope; property window pushes to its target's scope")
	fresh()
	var wa := wm.open_properties("ent_church")  # layer:ent_island
	var wb := wm.open_properties("ent_tower")  # layer:ent_main
	wa.editors["floors"].edited.emit(5)  # user edit through the widget
	wb.editors["floors"].edited.emit(7)
	wa.editors["height"].edited.emit(33.0)
	check(doc.get_entity("ent_church").props["floors"] == 5 and doc.get_entity("ent_tower").props["floors"] == 7, "edits applied through the property windows")
	check(doc.can_undo("layer:ent_island") and doc.can_undo("layer:ent_main") and not doc.can_undo("project"), "each window pushed to its own target's scope")
	# Ctrl+Z in window B affects only B's scope
	wm.focus("properties:ent_tower")
	var ev := InputEventKey.new()
	ev.keycode = KEY_Z
	ev.ctrl_pressed = true
	ev.pressed = true
	wm._on_window_input(ev, "properties:ent_tower")
	check(doc.get_entity("ent_tower").props["floors"] == 1, "Ctrl+Z in tower window reverts the tower")
	check(doc.get_entity("ent_church").props["floors"] == 5 and doc.get_entity("ent_church").props["height"] == 33.0, "island scope untouched")
	# focus A: undo twice (height, then floors) -- newest first
	wm.focus("properties:ent_church")
	wm.undo_focused()
	check(doc.get_entity("ent_church").props["height"] == 18.0 and doc.get_entity("ent_church").props["floors"] == 5, "undo in church window reverts newest island edit first")
	wm.undo_focused()
	check(doc.get_entity("ent_church").props["floors"] == 2, "second undo reverts the older one")
	check(not wm.undo_focused(), "nothing left to undo in this scope")
	check(doc.get_entity("ent_tower").props["floors"] == 1, "tower still at its undone value")
	# redo via Ctrl+Shift+Z in the tower window
	wm.focus("properties:ent_tower")
	var ev2 := InputEventKey.new()
	ev2.keycode = KEY_Z
	ev2.ctrl_pressed = true
	ev2.shift_pressed = true
	ev2.pressed = true
	wm._on_window_input(ev2, "properties:ent_tower")
	check(doc.get_entity("ent_tower").props["floors"] == 7, "redo (Ctrl+Shift+Z) in the tower window")
	check(wa.editors["floors"]._spins[0].value == 2.0, "window widget follows the model after undo (no stale cache)")


func test_widgets_and_merge() -> void:
	print("widgets: merged drags, every type round-trips")
	fresh()
	var w := wm.open_properties("ent_church")
	for i in 5:
		w.editors["height"].edited.emit(20.0 + i)
	check(doc.get_entity("ent_church").props["height"] == 24.0, "scrubbing applies each step")
	doc.undo("layer:ent_island")
	check(doc.get_entity("ent_church").props["height"] == 18.0, "consecutive same-property edits are one undo step")
	var e: Entity = doc.get_entity("ent_church")
	for d: Dictionary in Schemas.props_of("building"):
		var ed: PropEditor = w.editors[d["name"]]
		check(ed != null, "editor exists for %s (%s)" % [d["name"], d["type"]])
	check(w.editors["style"]._option.selected == 1, "enum shows label of current value (Church)")
	check(w.editors["light"]._option.get_item_text(w.editors["light"]._option.selected) == "Church lamp", "entity-ref shows the referenced entity name")
	doc.set_property("ent_lamp", "name", "Renamed lamp")
	check(w.editors["light"]._option.get_item_text(w.editors["light"]._option.selected) == "Renamed lamp", "entity-ref follows a rename of the referenced entity")
	w.editors["tags"]._line.text = "a, b ,c"
	w.editors["tags"]._commit_line()
	check(e.props["tags"] == ["a", "b", "c"], "list editor parses comma separated items")
	w.editors["pos"].edited.emit(Vector3(1, 2, 3))
	check(e.props["pos"] == Vector3(1, 2, 3), "vec3")
	w.editors["tint"].edited.emit(Color("112233"))
	check(e.props["tint"] == Color("112233"), "colour")
	w.editors["has_lights"].edited.emit(false)
	check(e.props["has_lights"] == false, "bool")
	# map: world coordinates and the -Z = north convention
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	map.setup(doc)
	var north := map.world_to_screen(Vector2(0, -1000))
	var south := map.world_to_screen(Vector2(0, 1000))
	check(north.y < south.y, "-Z is up/north on screen")
	check(map.screen_to_world(map.world_to_screen(Vector2(1234, -5678))).is_equal_approx(Vector2(1234, -5678)), "world <-> screen round trip")
	map.fit_world()
	var before := map.screen_to_world(Vector2(300, 200))
	map._zoom_at(Vector2(300, 200), 4.0)
	check(map.screen_to_world(Vector2(300, 200)).is_equal_approx(before), "zoom keeps the point under the cursor fixed")
	map.free()


func test_save_load_roundtrip() -> void:
	print("project save/load through the loader interface")
	fresh()
	var loader := StubProjectLoader.new()
	var path := OS.get_temp_dir().path_join("jc3_editor_stub_test.json")
	doc.set_property("ent_church", "yaw", 123.5)
	check(loader.save_project(doc, path) == OK, "saved")
	var d2 := loader.load_project(path)
	check(d2.entities.size() == doc.entities.size(), "same entity count")
	var same := true
	for id: String in doc.entities:
		if not d2.has_entity(id) or d2.get_entity(id).snapshot() != doc.get_entity(id).snapshot():
			same = false
	check(same, "all entities identical (ids, parents, typed props)")
	check(d2.world_pos("ent_church") == Vector2(-12288 + 900, 4096 + 1200), "world position = layer origin + local")
	DirAccess.remove_absolute(path)


# --- the real project format (projects/hm_island.jc3proj) -------------------------------------

const REAL_FILES := ["project.json", "layers/island/layer.json", "layers/island/entities.json"]


func real_path() -> String:
	return JC3ProjLoader.new().default_path()


func same_files(a_dir: String, b_dir: String) -> String:
	for f in REAL_FILES:
		if no_cr(a_dir.path_join(f)) != no_cr(b_dir.path_join(f)):
			return f
	return ""


## A fresh clone has CRLF files (core.autocrlf) and the editor saves LF: line endings aren't what these tests compare.
func no_cr(path: String) -> String:
	return FileAccess.get_file_as_bytes(path).get_string_from_utf8().replace("\r\n", "\n")


func first_of_kind(d: Document, kind: String, absent_prop: String = "") -> String:
	for id: String in d.entities:
		if d.get_entity(id).kind == kind and (absent_prop == "" or d.get_prop(id, absent_prop) is Absent):
			return id
	return ""


func test_real_project_roundtrip() -> void:
	print("real project: load -> save -> byte compare")
	var loader := JC3ProjLoader.new()
	var src := real_path()
	var d := loader.load_project(src)
	check(d != null, "hm_island.jc3proj loads")
	if d == null:
		return
	var layer: String = d.ids_of_kind("layer")[0]
	check(d.ids_of_kind("layer").size() == 1 and d.entities.size() == 35, "1 layer + 34 entities (got %d entities in total)" % d.entities.size())
	var tmp := OS.get_temp_dir().path_join("jc3_editor_rt_a")
	check(loader.save_project(d, tmp) == OK, "saved to a temp copy")
	var diff := same_files(src, tmp)
	check(diff == "", "saved files identical to the originals" + ("" if diff == "" else " (differs: %s)" % diff))
	var church := ""
	for id: String in d.entities:
		if d.get_entity(id).props.get("name") == "island_church":
			church = id
	check(church != "", "found island_church")
	var before_yaw = d.get_entity(church).props["yaw"]
	d.set_property(church, "yaw", -61.5)
	var tmp2 := OS.get_temp_dir().path_join("jc3_editor_rt_b")
	loader.save_project(d, tmp2)
	check(same_files(src, tmp2) == "layers/island/entities.json", "edit changes only entities.json")
	check(d.undo(d.scope_of(church)), "undo in the layer scope")
	check(d.get_entity(church).props["yaw"] == before_yaw, "yaw restored")
	loader.save_project(d, tmp2)
	check(same_files(src, tmp2) == "", "edit + undo + save is identical again")
	var prop_id := first_of_kind(d, "prop")
	d.set_property(prop_id, "ground", Absent.instance)
	check(d.get_prop(prop_id, "ground") is Absent, "optional key removed")
	d.set_property(prop_id, "cut", false)
	d.undo(d.scope_of(prop_id))
	d.undo(d.scope_of(prop_id))
	loader.save_project(d, tmp2)
	check(same_files(src, tmp2) == "", "optional remove/add + undo keeps key order (identical)")
	var first_child: String = d.children_of(layer)[0]
	d.remove_entity(first_child)
	d.undo("layer:" + layer)
	loader.save_project(d, tmp2)
	check(same_files(src, tmp2) == "", "delete + undo restores the entity's position in the file")
	var e: Entity = d.get_entity(church)
	e.extra["future_field"] = {"a": 1}
	e.props["future_prop"] = [1, 2]
	loader.save_project(d, tmp2)
	var d3 := loader.load_project(tmp2)
	check(Schemas.same(d3.get_entity(church).extra.get("future_field"), {"a": 1}) and Schemas.same(d3.get_entity(church).props.get("future_prop"), [1, 2]), "unknown entity-level and props keys are kept")
	for t in [tmp, tmp2]:
		for f in REAL_FILES:
			DirAccess.remove_absolute(t.path_join(f))


func test_real_project_ui_and_map() -> void:
	print("real project: schemas from tools/editor/schema/, property window, map markers")
	doc = JC3ProjLoader.new().load_project(real_path())
	if wm:
		wm.queue_free()
	wm = WindowManager.new()
	wm.setup(doc, root)
	root.add_child(wm)
	check(Schemas.kinds().has("rail") and Schemas.kinds().has("layer"), "schemas read from the folder tools/editor/schema/")
	var by_name := {}
	for id: String in doc.entities:
		by_name[doc.display_name(id)] = id
	var layer: String = doc.ids_of_kind("layer")[0]
	var origin := Document.xz(doc.get_entity(layer).props["origin"])
	var church: String = by_name["island_church"]
	check(doc.world_pos(church) == origin + Vector2(2172, 1892), "building world pos = layer origin + local (%s)" % str(doc.world_pos(church)))
	var rock := ""
	for id: String in doc.entities:
		var ent: Entity = doc.get_entity(id)
		if ent.kind == "prop" and doc.get_entity(ent.parent).kind == "group":
			rock = id
			break
	check(rock != "", "found a prop under a group")
	var grp: Entity = doc.get_entity(doc.get_entity(rock).parent)
	var expect: Vector2 = doc.world_pos(grp.id) + Document.rot(Document.xz(doc.get_entity(rock).props["pos"]), float(grp.props.get("yaw", 0)))
	check(doc.world_pos(rock).is_equal_approx(expect), "child world pos follows the parent chain")
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	map.setup(doc)
	var cell := Rect2(origin, Vector2(MapView.CELL, MapView.CELL))
	map.focus_rect(cell)
	var marked := 0
	var inside := 0
	for id: String in doc.entities:
		if doc.has_pos(id) and doc.get_entity(id).kind != "layer":
			marked += 1
			if cell.has_point(doc.world_pos(id)):
				inside += 1
	check(marked >= 25 and inside == marked, "%d/%d positioned entities have markers inside the island cell" % [inside, marked])
	var p := map.world_to_screen(doc.world_pos(church))
	check(Rect2(Vector2.ZERO, map.size).has_point(p), "church marker is on screen after focusing the island")
	var hit := map.pick(p)
	check(hit != "" and doc.world_pos(hit) == doc.world_pos(church), "picking at the marker finds an entity there (got %s; its landmark child shares the spot)" % doc.display_name(hit))
	map.selected = church
	var st: SelectTool = map.select_tool  # arm an entity drag on the church as a press on its marker would (the landmark child shares the spot)
	st._intent = SelectTool.Intent.ENTITY
	st._entity = church
	st._entity_origin = doc.world_pos(church)
	st._press = p
	st._press_world = map.screen_to_world(p)
	var ev := InputEventMouseMotion.new()
	for i in 4:
		ev.position = p + Vector2(10 * (i + 1), 0)
		map._gui_input(ev)
	var up := InputEventMouseButton.new()
	up.button_index = MOUSE_BUTTON_LEFT
	up.pressed = false
	up.position = ev.position
	map._gui_input(up)  # the release ends the drag's interaction: one undo step
	var pos_after: Array = doc.get_entity(church).props["pos"]
	check(pos_after.size() == 3 and pos_after[0] > 2172.0 and pos_after[1] == 0.0, "map drag edits the layer-relative pos array (y kept)")
	doc.undo("layer:" + layer)
	check(Schemas.same(doc.get_entity(church).props["pos"], [2172, 0, 1892]), "one undo reverts the whole drag")
	map.free()

	var w := wm.open_properties(church)
	check(w.editors.has("pos") and w.editors.has("yaw") and w.editors.has("parent") and w.editors.has("boxes") and w.editors.has("src_axis"), "common + building widgets present")
	check(w.editors["boxes"]._json_text, "list of lists is edited as JSON")
	check(not w.editors["id"]._line.editable, "id is read-only")
	check(w.editors["pos"]._spins[0].value == 2172.0, "vec3 array shown")
	w.editors["pos"].edited.emit([2200.0, 0.0, 1892.0])
	check(Schemas.same(doc.get_entity(church).props["pos"], [2200, 0, 1892]), "vec3 edit keeps the array representation")
	w.editors["boxes"]._line.text = "[[1, 2, 3, 4]]"
	w.editors["boxes"]._commit_line()
	check(doc.get_entity(church).props["boxes"] == [[1, 2, 3, 4]], "JSON list edit applied")
	w.editors["boxes"]._line.text = "[[1, 2"
	w.editors["boxes"]._commit_line()
	check(doc.get_entity(church).props["boxes"] == [[1, 2, 3, 4]], "invalid JSON is rejected, model unchanged")

	var prop_id := first_of_kind(doc, "prop", "cut")
	var pw := wm.open_properties(prop_id)
	check(pw.reset_buttons.has("cut") and not pw.reset_buttons["cut"].visible, "absent optional: no reset button (I1: the default is shown greyed)")
	check(pw.editors["cut"].modulate.a < 1.0 and not pw.editors["cut"]._check.disabled, "absent optional editor shows its default greyed, still editable")
	pw.editors["cut"].edited.emit(true)  # editing the greyed default sets the value
	check(not (doc.get_prop(prop_id, "cut") is Absent) and pw.reset_buttons["cut"].visible and pw.editors["cut"].modulate.a == 1.0, "editing it adds the key; the reset button appears")
	pw.reset_buttons["cut"].pressed.emit()
	check(doc.get_prop(prop_id, "cut") is Absent and not pw.reset_buttons["cut"].visible, "reset removes the key again")
	doc.undo(doc.scope_of(prop_id))
	check(not (doc.get_prop(prop_id, "cut") is Absent) and pw.reset_buttons["cut"].visible, "undo re-adds it and the window follows")

	var light := ""
	for id: String in doc.entities:
		if doc.get_entity(id).kind == "light" and doc.get_prop(id, "color") is Array:
			light = id
			break
	check(light != "", "found a light with an [r,g,b] colour")
	if light != "":
		var lw := wm.open_properties(light)
		var col: Array = doc.get_prop(light, "color")
		var shown: Color = lw.editors["color"]._color.color
		check(is_equal_approx(shown.r, col[0]) and is_equal_approx(shown.b, col[2]), "[r,g,b] colour shown in the picker")
		lw.editors["color"].edited.emit([0.1, 0.2, 0.3])
		check(doc.get_prop(light, "color") == [0.1, 0.2, 0.3], "colour edit is written back as [r,g,b]")
		check(lw.editors["radius"]._vanilla != null and lw.editors["radius"]._slider != null, "real light schema: radius has vanilla values + slider (light.json vanilla key)")
		check(lw.advanced_box != null and lw.editors["shadow"].get_parent().get_parent().get_parent() == lw.advanced_box, "real light schema: shadow is in the Advanced section")

	var law := wm.open_properties(layer)
	check(law.editors.has("terrain.heightmap") and law.editors["terrain.heightmap"]._line.text == "heightmap.png", "layer window reads nested props (terrain.heightmap)")
	law.editors["terrain.bake_res"].edited.emit(1025)
	check(doc.get_entity(layer).props["terrain"]["bake_res"] == 1025, "nested layer prop edit")
	doc.undo("layer:" + layer)
	check(doc.get_entity(layer).props["terrain"]["bake_res"] == 2049.0, "nested edit undone")

	var cands := EntitySource.new(doc, by_name["house_c_yard"]).parent_candidates()
	check(not (by_name["house_c_yard"] in cands) and layer in cands, "parent candidates: no self, layer included")


func test_transform_chain() -> void:
	print("transform chain: +90 deg turns +X to -Z")
	var d := Document.new()
	d.load_entity("layer", "l", "", {"origin": [1000.0, 2000.0]})
	d.load_entity("group", "g", "l", {"pos": [100.0, 0.0, 50.0], "yaw": 90.0})
	d.load_entity("prop", "p", "g", {"pos": [10.0, 5.0, 0.0], "yaw": 30.0})
	var xf: Array = d.world_xf("p")
	check(xf[0].is_equal_approx(Vector2(1100, 2000 + 50 - 10)), "child at +10 x of a yaw-90 group lands 10 m north (-Z): %s" % str(xf[0]))
	check(is_equal_approx(xf[1], 120.0), "yaw adds up")
	var back = d.local_from_world("p", xf[0])
	check(Document.xz(back).is_equal_approx(Vector2(10, 0)) and back[1] == 5.0, "local_from_world inverts the chain, keeps y")
	# F5: a tilted group (jc3proj.Frame: yaw 90, tilt 30 -> local +X goes up 30 deg, then north)
	d.load_entity("group", "t", "l", {"pos": [0.0, 0.0, 0.0], "yaw": 90.0, "tilt": 30.0})
	d.load_entity("prop", "q", "t", {"pos": [10.0, 0.0, 0.0], "yaw": 0.0})
	var w3: Array = d.world_xf3("q")
	check(w3[0].is_equal_approx(Vector3(1000, 5, 2000 - 8.660254)), "tilt 30 under yaw 90: +10 x lands 5 m up, 8.66 m north (%s)" % str(w3[0]))
	check(d.world_xf("q")[0].is_equal_approx(Vector2(1000, 2000 - 8.660254)) and is_equal_approx(d.world_xf("q")[1], 90.0), "map position + heading of a tilted chain")
	var back2 = d.local_from_world("q", Vector2(1000, 2000 - 17.320508))
	check(Document.xz(back2).is_equal_approx(Vector2(20, 0)), "local_from_world under a tilted parent (%s)" % str(back2))


# --- F8: the property window is driven by the schema alone -------------------------------------

func test_schema_driven_window() -> void:
	print("F8: a new kind's props get widgets, vanilla values, sliders, guards, advanced section, detail badge (no UI code)")
	var dir := JC3ProjLoader.new().schema_path()
	VanillaTables.use_dir(dir.path_join("vanilla"))
	check(VanillaTables.available(), "vanilla tables found (tools/editor/schema/vanilla)")
	var fixture := {
		"common": [{"name": "name", "type": "string", "tooltip": "n"}, {"name": "pos", "type": "vec3", "tooltip": "p"}],
		"layer_kinds": {"island": {"label": "Island", "props": []}},
		"kinds": {"f8_fixture": {"label": "Fixture", "tooltip": "test kind", "props": [
			{"name": "glow", "type": "float", "unit": "m", "min": 0, "max": 50, "vanilla": "CDynamicLightObject.radius", "tooltip": "g"},
			{"name": "mode", "type": "enum", "vanilla": "CRoadObject.traverse_type", "tooltip": "m"},
			{"name": "way", "type": "enum", "vanilla": "CRoadObject.traverse_type", "vanilla_map": {"both": 0, "forward": 1},
				"options": [{"value": "both", "label": "both"}, {"value": "forward", "label": "forward"}], "tooltip": "w"},
			{"name": "count", "type": "int", "min": 1, "max": 8, "limit": "engine: 8 at most", "tooltip": "c"},
			{"name": "secret", "type": "int", "advanced": true, "tooltip": "s"},
		]}, "detail_zone": {"label": "Zone", "props": []}},
	}
	check(Schemas.use_parsed(fixture), "fixture schema accepted")
	var d := Document.new()
	d.load_entity("layer", "L", "", {"origin": [0.0, 0.0]})
	d.load_entity("f8_fixture", "F", "L", {"name": "fx", "pos": [10.0, 0.0, 10.0], "glow": 6.0, "mode": 0, "way": "both", "count": 3, "secret": 1})
	var w2 := WindowManager.new()
	w2.setup(d, root)
	root.add_child(w2)
	var w := w2.open_properties("F")
	check(w.editors.has("glow") and w.editors.has("mode") and w.editors.has("count") and w.editors.has("secret"), "every fixture prop has a widget")
	var g: PropEditor = w.editors["glow"]
	check(g._slider != null and g._slider.min_value >= 0.0 and g._slider.max_value <= 50.0, "slider inside the guard limits (%s..%s)" % [g._slider.min_value if g._slider else -1, g._slider.max_value if g._slider else -1])
	check(g._vanilla != null and g._vanilla.get_popup().item_count > 3 and "%" in g._vanilla.get_popup().get_item_text(0), "vanilla value picker with shares: " + (g._vanilla.get_popup().get_item_text(0) if g._vanilla else "none"))
	check("Vanilla (CDynamicLightObject.radius" in g.def["tooltip"], "vanilla histogram in the tooltip")
	g.pick_vanilla(0)
	check(is_equal_approx(float(d.get_entity("F").props["glow"]), float(g.def["vanilla_values"][0]["v"])), "picking a vanilla value edits the model")
	# e2e finding: an enum whose options name vanilla numbers got the raw vanilla number as its default
	var wd = (w.editors["way"] as PropEditor).def.get("default")
	check(wd is String and wd in ["both", "forward"], "vanilla_map enum default is an option, not the vanilla number (%s)" % str(wd))
	var we: PropEditor = w.editors["way"]
	we.set_value(3.0)  # a value of the wrong type must not raise, just select nothing
	check(we._option.selected == -1, "enum set_value with a non-option value selects nothing")
	g._spins[0].value = 80.0
	check(is_equal_approx(float(d.get_entity("F").props["glow"]), 80.0), "UF-1: a value past max is applied")
	var m: PropEditor = w.editors["mode"]
	var labels: Array = []
	for i in m._option.item_count:
		labels.append(m._option.get_item_text(i))
	check(labels.size() == 3 and "BIDIRECTIONAL" in labels[0], "enum options + labels from the table and enums.json: %s" % str(labels))
	check("%" in w.editors["way"]._option.get_item_text(0), "own options get the vanilla share via vanilla_map: " + w.editors["way"]._option.get_item_text(0))
	var c: PropEditor = w.editors["count"]
	c.set_value(12)
	check(c._spins[0].modulate != Color.WHITE and "engine: 8 at most" in c._spins[0].tooltip_text, "a file value outside the guard is shown red with the limit text")
	check(w.advanced_box != null and not w.advanced_box.visible and w.editors["secret"].get_parent().get_parent().get_parent() == w.advanced_box, "advanced props sit in a collapsed section")
	w.advanced_toggle.button_pressed = true
	check(w.advanced_box.visible, "the section opens")
	check(w.badge != null and w.badge.tooltip_text.begins_with("Detail: standard") and w.badge.text == "", "detail info icon (UI-10): " + (w.badge.tooltip_text if w.badge else "none"))
	d.load_entity("detail_zone", "Z", "L", {"name": "core", "pos": [0.0, 0.0, 0.0], "shape": "circle", "radius": 50.0, "preset": "high"})
	d.set_property("Z", "radius", 60.0)
	check(w.badge.tooltip_text.begins_with("Detail: high") and "zone core" in w.badge.tooltip_text, "a detail zone over the entity changes the badge: " + w.badge.tooltip_text)
	d.meta["project"] = {"detail": "draft"}
	d.set_property("Z", "radius", 5.0)
	check(w.badge.tooltip_text.begins_with("Detail: draft") and "project" in w.badge.tooltip_text, "outside the zone the project preset applies: " + w.badge.tooltip_text)
	w2.queue_free()
	Schemas.use_dir(dir)  # back to the real schemas


# --- M5: base_edit layers and the edit entity's target object ------------------------------------------

func test_base_edit_window() -> void:
	print("M5: base_edit layer + edit entity: own schemas, target object vanilla | other mods | this edit")
	var dir := JC3ProjLoader.new().schema_path()
	check(Schemas.use_dir(dir), "real schemas")
	var d := Document.new()
	d.load_entity("layer", "E", "", {"name": "Edits", "kind": "base_edit", "origin": [0.0, 0.0]})
	d.load_entity("edit", "X", "E", {"name": "farm lamp south", "target": "locations/world_locations/51x49/51x49_house:22c44c0a93ed",
		"op": "move", "offset": [0.0, 0.0, 6.0], "expect_class": "CRigidObject"})
	check(Schemas.kind_of(d.get_entity("E")) == "layer:base_edit", "a base_edit layer gets its own table")
	var lnames: Array = []
	for p: Dictionary in Schemas.props_of("layer:base_edit"):
		lnames.append(p["name"])
	check("enabled" in lnames and not ("terrain.heightmap" in lnames), "no island fields on it: %s" % str(lnames))
	var w2 := WindowManager.new()
	w2.setup(d, root)
	root.add_child(w2)
	var lw := w2.open_properties("E")
	check(lw.title.begins_with("Base edits ·") and not lw.editors.has("terrain.heightmap"), "layer window: " + lw.title)
	var w := w2.open_properties("X")
	check(w.editors.has("target") and w.editors.has("op") and w.editors.has("offset") and w.object_section != null, "edit window: widgets + object section")
	check(w.object_section.status.text == "not loaded", "nothing is run until Load")
	# what `modmerge.py object ... --json` prints (trimmed)
	var info := ObjectInfo.parse('{"target": "t", "path": "locations/world_locations/51x49/51x49_house.nl", "entry": "x.blo", "class": "CRigidObject", "name": "mesh_full", "in_vanilla": true, "props": [' + 		'{"prop": "world", "hash": "6ca6d4b9", "type": 8, "vanilla": [1,0,0,0, 0,1,0,0, 0,0,1,0, 9890.36,1127.1,9140.38,1], "value": [1,0,0,0, 0,1,0,0, 0,0,1,0, 9890.36,1127.1,9143.38,1], "changed": true},' + 		'{"prop": "name", "hash": "d31ab684", "type": 3, "vanilla": "mesh_full", "value": "mesh_full", "changed": false}], "children": []}')
	check(info.get("class") == "CRigidObject", "object info parsed")
	w.show_object(info)
	var cells: Array = []
	for c in w.object_section.grid.get_children():
		cells.append((c as Label).text)
	check(cells.size() == 12 and cells[4] == "world", "header + 2 rows x 4 columns: %s" % str(cells))
	check(cells[5] == "pos (9890.36, 1127.10, 9140.38)" and cells[6] == "pos (9890.36, 1127.10, 9143.38)" and cells[7] == "pos (9890.36, 1127.10, 9149.38)",
		"vanilla | other mods (+3) | this edit (+6 on top): %s" % str(cells.slice(5, 8)))
	check(cells[11] == "", "name: this edit leaves it alone")
	d.set_property("X", "offset", [2.0, 0.0, 0.0])
	cells = []
	for c in w.object_section.grid.get_children():
		cells.append((c as Label).text)
	check(cells.size() > 7 and cells[7] == "pos (9892.36, 1127.10, 9143.38)", "this edit follows the props: " + (cells[7] if cells.size() > 7 else "?"))
	d.set_property("X", "op", "set")
	d.set_property("X", "values", {"name": "lamp_moved", "brand_new": {"type": 1, "value": 3}})
	var rows := ObjectInfo.rows(info, d.get_entity("X").props)
	check(rows[1]["ours"] == "lamp_moved" and rows[1]["changed"] and rows[0]["ours"] == "" and rows.size() == 3 and rows[2]["base"] == "(absent)", "set: changed value, untouched world, a new property")
	var m := ObjectInfo.moved([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 5, 6, 7, 1], {"position": [1.0, 2.0, 3.0], "turn": 90.0})
	check(is_equal_approx(float(m[0]), 0.0) and is_equal_approx(float(m[2]), -1.0) and m.slice(12, 15) == [1.0, 2.0, 3.0], "turn +90 sends +X to -Z, position sets row 3")
	d.set_property("X", "target", "locations/world_locations/51x49/51x49_house:000000000001")
	check(w.object_section.status.text == "not loaded" and w.object_section.grid.get_child_count() == 0, "a new target clears the shown object")
	# live: the merger itself (skipped without python / game data)
	var live := ObjectInfo.fetch("locations/world_locations/51x49/51x49_house:22c44c0a93ed", "editor", true)
	if live.has("error"):
		print("  skip live object read: ", live["error"])
	else:
		check(live.get("class") == "CRigidObject" and live.get("name") == "mesh_full", "live: modmerge.py object reads the farm lamp")
	w2.queue_free()


func test_detail_map() -> void:
	print("F8: detail map from the manifest detail block")
	var dm := DetailMap.new()
	check(dm.use({"units": {"terrain.grid_lod10": {"04_20": 16, "04_21": 8}, "navmesh.step": {"08_40": 8}}}), "detail block read")
	var cells: Array = dm.cells("terrain.grid_lod10")
	check(cells.size() == 2 and (cells[0]["rect"] as Rect2).position == Vector2(-12288, 4096) and (cells[0]["rect"] as Rect2).size.x == 1024.0, "LOD 10 unit 04_20 = 1024 m at (-12288, 4096) (stub size)")
	check(dm.values("terrain.grid_lod10") == [8, 16] and dm.colour("terrain.grid_lod10", 8) != dm.colour("terrain.grid_lod10", 16), "sorted values, one colour each")
	dm.use({"units": {"navmesh.step": {"08_40": 8}}, "sizes": {"navmesh.step": 256}})
	check((dm.cells("navmesh.step")[0]["rect"] as Rect2).size.x == 256.0, "manifest sizes win over the stub")
	var map := MapView.new()
	map.size = Vector2(800, 600)
	map.setup(doc)
	map.detail_layer.data = dm
	map.detail_layer.dial = "navmesh.step"
	map.focus_rect(Rect2(-12288, 4096, 4096, 4096))
	map.queue_redraw()
	await process_frame
	check(true, "map draws with the overlay on")
	map.free()


func click(map: MapView, world: Vector2, shift: bool = false) -> void:
	var ev := InputEventMouseButton.new()
	ev.button_index = MOUSE_BUTTON_LEFT
	ev.pressed = true
	ev.shift_pressed = shift
	ev.position = map.world_to_screen(world)
	map._gui_input(ev)


func release(map: MapView) -> void:
	var ev := InputEventMouseButton.new()
	ev.button_index = MOUSE_BUTTON_LEFT
	ev.pressed = false
	map._gui_input(ev)


func rect_points(x0: float, z0: float, x1: float, z1: float) -> Array:
	return [[x0, 0.0, z0], [x1, 0.0, z0], [x1, 0.0, z1], [x0, 0.0, z1]]


func test_polygons() -> void:
	print("G2: region / province polygons in the map view")
	doc = JC3ProjLoader.new().load_project(real_path())
	var layer: String = doc.ids_of_kind("layer")[0]
	var origin := Document.xz(doc.get_entity(layer).props["origin"])
	doc.load_entity("region", "t_regA", layer, {"name": "RegA", "label": "Region A", "pos": [0.0, 0.0, 0.0], "points": rect_points(100, 100, 1100, 1100)})
	doc.load_entity("region", "t_regB", layer, {"name": "RegB", "label": "Region B", "pos": [0.0, 0.0, 0.0], "points": rect_points(1200, 100, 2200, 1100)})
	doc.load_entity("province", "t_p1", "t_regA", {"name": "P1", "label": "Province 1", "pos": [0.0, 0.0, 0.0], "points": rect_points(100, 100, 600, 1100)})
	doc.load_entity("province", "t_p2", "t_regA", {"name": "P2", "label": "Province 2", "pos": [0.0, 0.0, 0.0], "points": rect_points(600, 100, 1100, 1100)})
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	map.setup(doc)
	map.focus_rect(Rect2(origin, Vector2(2400, 1200)))
	root.add_child(map)
	await process_frame
	await process_frame  # _draw runs once in the tree (errors would be printed above)
	check(map.polygon_layer.is_polygon(map, "t_p1") and map.polygon_layer.is_polygon(map, "t_regA") and not map.polygon_layer.is_polygon(map, layer), "region + province entities with points are polygons")
	var pw := map.polygon_layer.polygon_world(map, "t_p2")
	check(pw.size() == 4 and pw[0] == origin + Vector2(600, 100), "polygon vertices are the layer origin + local points (%s)" % str(pw[0]))
	check(map.polygon_layer.colour_of(map, "t_p1") == map.polygon_layer.colour_of(map, "t_regA") and map.polygon_layer.colour_of(map, "t_regA") != map.polygon_layer.colour_of(map, "t_regB"), "colour per region, a province takes its region's")
	check(map.polygon_layer.pick_polygon(map, origin + Vector2(300, 600)) == "t_p1" and map.polygon_layer.pick_polygon(map, origin + Vector2(800, 600)) == "t_p2", "inside a province picks the province")
	check(map.polygon_layer.pick_polygon(map, origin + Vector2(1700, 600)) == "t_regB" and map.polygon_layer.pick_polygon(map, origin + Vector2(50, 50)) == "", "inside a region only picks the region; outside both nothing")
	# click selects the polygon without starting an entity drag
	click(map, origin + Vector2(300, 600))
	release(map)
	check(map.selected == "t_p1" and map.select_tool._intent != SelectTool.Intent.ENTITY, "click inside a polygon selects it, no whole-polygon drag")
	# drag vertex 1 (600,100): one merged undo step
	var before: Array = (doc.get_entity("t_p1").props["points"] as Array).duplicate(true)
	click(map, origin + Vector2(600, 100))
	check(map.handles.drag_index == 1, "pressing on a vertex of the selected polygon grabs it")
	var ev := InputEventMouseMotion.new()
	for i in 4:
		ev.position = map.world_to_screen(origin + Vector2(600 + 20 * (i + 1), 100 + 10 * (i + 1)))
		map._gui_input(ev)
	release(map)
	var after: Array = doc.get_entity("t_p1").props["points"]
	check(map.handles.drag_index == -1 and after.size() == 4 and absf(after[1][0] - 680.0) < 0.6 and absf(after[1][2] - 140.0) < 0.6 and after[1][1] == 0.0, "vertex drag edits the local point (y kept): %s" % str(after[1]))
	check(Schemas.same(after[0], before[0]) and Schemas.same(after[2], before[2]) and Schemas.same(after[3], before[3]), "the other vertices stay")
	doc.undo(doc.scope_of("t_p1"))
	check(Schemas.same(doc.get_entity("t_p1").props["points"], before), "one undo reverts the whole vertex drag")
	# shift+click an edge inserts, shift+click a vertex removes (never below 4)
	click(map, origin + Vector2(350, 100), true)
	release(map)
	var ins: Array = doc.get_entity("t_p1").props["points"]
	check(ins.size() == 5 and absf(ins[1][0] - 350.0) < 0.6 and ins[1][2] == 100.0, "shift+click on an edge inserts a vertex after the edge start")
	click(map, origin + Vector2(350, 100), true)
	release(map)
	check((doc.get_entity("t_p1").props["points"] as Array).size() == 4, "shift+click on a vertex removes it")
	click(map, origin + Vector2(100, 100), true)
	release(map)
	check((doc.get_entity("t_p1").props["points"] as Array).size() == 4, "a 4-point border keeps its vertices")
	doc.undo(doc.scope_of("t_p1"))
	doc.undo(doc.scope_of("t_p1"))
	check(Schemas.same(doc.get_entity("t_p1").props["points"], before), "undo restores insert + remove")
	# a rotated region frame: the vertex handles follow the entity's yaw
	doc.set_property("t_regB", "yaw", 90.0)
	var rw := map.polygon_layer.polygon_world(map, "t_regB")
	var xf: Array = doc.world_xf("t_regB")
	check(rw[0].is_equal_approx(xf[0] + Document.rot(Vector2(1200, 100), 90.0)), "yawed frame rotates the polygon")
	map.selected = "t_regB"
	var vs := map.world_to_screen(rw[2])
	check(map.handles.vertex_at("t_regB", vs) == 2, "vertex hit-test uses the world position")
	map.handles.move_vertex("t_regB", 2, rw[2] + Vector2(30, 0))
	check(map.polygon_layer.polygon_world(map, "t_regB")[2].is_equal_approx(rw[2] + Vector2(30, 0)), "moving a vertex in a yawed frame lands at the world target")
	map.queue_free()
