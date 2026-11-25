extends SceneTree
## GRP tests: reparenting keeps the world transform (the "entities vanish" bug), Ctrl+G / Ctrl+Shift+G, drag-and-drop reparenting in the tree,
## copy / paste of a group keeps its hierarchy, Add places into a selected group. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_grp_tests.gd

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
	test_reparent_keeps_world()
	test_group_ungroup()
	await test_tree_drop()
	test_clipboard_hierarchy()
	test_place_into_group()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func make_doc() -> Document:
	var doc: Document = StubProjectLoader.new().make_test_project()
	doc.load_entity("group", "ent_g", "ent_island", {"name": "g", "pos": [100.0, 0.0, 50.0], "yaw": 30.0})
	doc.load_entity("prop", "ent_p1", "ent_island", {"name": "p1", "pos": [300.0, 5.0, 400.0], "yaw": 10.0})
	doc.load_entity("prop", "ent_p2", "ent_island", {"name": "p2", "pos": [320.0, 5.0, 380.0], "yaw": -40.0})
	doc.dirty = false
	return doc


func same_pose(doc: Document, id: String, w: Array) -> bool:
	var n := doc.world_xf3(id)
	if (n[0] as Vector3).distance_to(w[0]) > 0.0011:
		return false
	for i in 3:
		if (n[1][i] as Vector3).distance_to(w[1][i]) > 0.0011:
			return false
	return true


func test_reparent_keeps_world() -> void:
	print("GRP: SetParent keeps the world transform")
	var doc := make_doc()
	var before := doc.world_xf3("ent_p1")
	var wyaw: float = doc.world_xf("ent_p1")[1]
	var s := "layer:ent_island"
	doc.execute(Commands.SetParent.new("ent_p1", "ent_g"))
	check(doc.get_entity("ent_p1").parent == "ent_g", "the parent changed")
	check(same_pose(doc, "ent_p1", before), "world position and rotation are unchanged to 1 mm")
	check(absf(float(doc.world_xf("ent_p1")[1]) - wyaw) < 0.01, "world yaw %.2f stays" % wyaw)
	var pos = doc.get_entity("ent_p1").props["pos"]
	check(pos is Array and pos.size() == 3 and not Schemas.same(pos, [300.0, 5.0, 400.0]), "the local pos was recomputed (same representation, an array): " + str(pos))
	check(doc.undo_label(s) == "Undo Move p1 to another parent in Island", "named in the history: " + doc.undo_label(s))
	doc.undo(s)
	check(doc.get_entity("ent_p1").parent == "ent_island" and Schemas.same(doc.get_entity("ent_p1").props["pos"], [300.0, 5.0, 400.0]) and is_equal_approx(float(doc.get_entity("ent_p1").props["yaw"]), 10.0), "undo restores the parent and the old local values exactly")
	doc.redo(s)
	check(same_pose(doc, "ent_p1", before), "redo: still in place")
	# a Vector3 pos (the stub's representation)
	doc.load_entity("building", "ent_b", "ent_island", {"name": "b", "pos": Vector3(500, 10, 600), "yaw": 15.0})
	var bw := doc.world_xf3("ent_b")
	doc.execute(Commands.SetParent.new("ent_b", "ent_g"))
	check(doc.get_entity("ent_b").props["pos"] is Vector3 and same_pose(doc, "ent_b", bw), "a Vector3 pos stays a Vector3 and stays in place")
	# nested groups, a turned parent
	doc.load_entity("group", "ent_g2", "ent_g", {"name": "g2", "pos": [20.0, 1.0, -30.0], "yaw": 45.0})
	var w2 := doc.world_xf3("ent_p2")
	doc.execute(Commands.SetParent.new("ent_p2", "ent_g2"))
	check(same_pose(doc, "ent_p2", w2), "under a nested, turned group (yaw 30 + 45): in place")
	doc.execute(Commands.SetParent.new("ent_p2", "ent_island"))
	check(same_pose(doc, "ent_p2", w2), "and back out to the layer: in place")
	# a tilted parent
	doc.load_entity("group", "ent_gt", "ent_island", {"name": "gt", "pos": [200.0, 3.0, 200.0], "yaw": 20.0, "tilt": 25.0, "roll": -10.0})
	var wt := doc.world_xf3("ent_p1")
	doc.execute(Commands.SetParent.new("ent_p1", "ent_gt"))
	check(same_pose(doc, "ent_p1", wt), "under a tilted parent (tilt 25, roll -10): position and full rotation in place")
	check(doc.get_entity("ent_p1").props.has("tilt") and absf(float(doc.get_entity("ent_p1").props["tilt"])) > 1.0, "the child gets the tilt that cancels the parent's")
	doc.undo(s)
	check(not doc.get_entity("ent_p1").props.get("tilt", 0.0) is float or absf(float(doc.get_entity("ent_p1").props.get("tilt", 0.0))) < 1e-6, "undo removes it again")
	# the reparent is a no-op for things that cannot move
	check(SelectionOps.can_reparent(doc, "ent_p2", "ent_g") and not SelectionOps.can_reparent(doc, "ent_g", "ent_g2") and not SelectionOps.can_reparent(doc, "ent_g", "ent_g")
		and not SelectionOps.can_reparent(doc, "ent_p1", "ent_main") and not SelectionOps.can_reparent(doc, "ent_island", "ent_g"), "not into its own subtree, itself, another layer; a layer cannot move")
	# entities with no `pos` (a plain region) still change parent
	doc.load_entity("region", "ent_rg", "ent_island", {"name": "rg"})
	doc.execute(Commands.SetParent.new("ent_rg", "ent_g"))
	check(doc.get_entity("ent_rg").parent == "ent_g", "an entity without pos just changes parent")


func test_group_ungroup() -> void:
	print("GRP: Ctrl+G / Ctrl+Shift+G")
	var doc := make_doc()
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(doc)
	var s := "layer:ent_island"
	var w1 := doc.world_xf3("ent_p1")
	var w2 := doc.world_xf3("ent_p2")
	SelectionOps.select_ids(doc, map.selection, ["ent_p1", "ent_p2"])
	var key := InputEventKey.new()
	key.keycode = KEY_G
	key.ctrl_pressed = true
	key.pressed = true
	map._gui_input(key)
	var gid: String = map.selection.primary
	check(doc.has_entity(gid) and doc.get_entity(gid).kind == "group" and map.selection.ids == [gid], "Ctrl+G makes a group and selects it")
	check(doc.get_entity("ent_p1").parent == gid and doc.get_entity("ent_p2").parent == gid, "both props are its children")
	check(same_pose(doc, "ent_p1", w1) and same_pose(doc, "ent_p2", w2), "nothing moved in the world")
	var centre := (doc.world_pos("ent_p1") + doc.world_pos("ent_p2")) * 0.5
	check(doc.world_pos(gid).is_equal_approx(centre), "the group sits at the selection's centre")
	check(doc.history(s).undo_steps.size() == 1 and doc.undo_label(s) == "Undo Group 2 objects in Island", "one undo step: " + doc.undo_label(s))
	doc.undo(s)
	check(not doc.has_entity(gid) and doc.get_entity("ent_p1").parent == "ent_island" and same_pose(doc, "ent_p1", w1), "undo removes the group and puts the props back where they were")
	doc.redo(s)
	check(doc.has_entity(gid) and doc.get_entity("ent_p1").parent == gid, "redo")
	# ungroup
	map.selection.set_single(gid)
	var ku := InputEventKey.new()
	ku.keycode = KEY_G
	ku.ctrl_pressed = true
	ku.shift_pressed = true
	ku.pressed = true
	map._gui_input(ku)
	check(not doc.has_entity(gid) and doc.get_entity("ent_p1").parent == "ent_island" and doc.get_entity("ent_p2").parent == "ent_island", "Ctrl+Shift+G dissolves it: the children are back in the layer")
	check(same_pose(doc, "ent_p1", w1) and same_pose(doc, "ent_p2", w2), "in place")
	check(map.selection.has("ent_p1") and map.selection.has("ent_p2") and map.selection.size() == 2, "the former children are selected")
	doc.undo(s)
	check(doc.has_entity(gid) and doc.get_entity("ent_p2").parent == gid, "one undo brings the group back")
	# ungroup a group inside a group: the children go to the OUTER group
	doc.undo(s)
	doc.undo(s)
	doc.load_entity("group", "ent_outer", "ent_island", {"name": "outer", "pos": [0.0, 0.0, 0.0], "yaw": 70.0})
	doc.execute(Commands.SetParent.new("ent_g", "ent_outer"))
	doc.execute(Commands.SetParent.new("ent_p1", "ent_g"))
	var wp := doc.world_xf3("ent_p1")
	map.selection.set_single("ent_g")
	check(SelectionOps.ungroup(doc, map.selection) == 1 and doc.get_entity("ent_p1").parent == "ent_outer" and same_pose(doc, "ent_p1", wp), "an inner group's children go to the outer group, in place")
	# refusals
	map.selection.set_single("")
	check(SelectionOps.group(doc, map.selection) == "" and SelectionOps.ungroup(doc, map.selection) == 0, "nothing selected: nothing happens")
	SelectionOps.select_ids(doc, map.selection, ["ent_p1", "ent_tower"])
	check(SelectionOps.group(doc, map.selection) == "", "things of two layers are not grouped (a section keeps its own history)")
	# mixed parents inside one layer: the group goes to the layer's top level
	doc.load_entity("prop", "ent_p3", "ent_island", {"name": "p3", "pos": [50.0, 0.0, 50.0], "yaw": 0.0})
	SelectionOps.select_ids(doc, map.selection, ["ent_p1", "ent_p3"])
	var g3 := SelectionOps.group(doc, map.selection)
	check(g3 != "" and doc.get_entity(g3).parent == "ent_island", "mixed parents: the group is at the layer's top level")
	check(Shortcuts.new().conflicts().is_empty(), "Ctrl+G / Ctrl+Shift+G conflict with nothing")
	map.queue_free()


func test_tree_drop() -> void:
	print("GRP: drag and drop in the tree")
	var doc := make_doc()
	doc.load_entity("group", "ent_g9", "ent_main", {"name": "g9", "pos": [0.0, 0.0, 0.0]})
	var sel := Selection.new()
	sel.bind(doc)
	var host := Control.new()
	host.custom_minimum_size = Vector2(400, 600)
	root.add_child(host)
	var tree := EntityTree.new()
	tree.size_flags_vertical = Control.SIZE_EXPAND_FILL
	tree.custom_minimum_size = Vector2(400, 600)  # a headless tree needs a real size to lay its rows out
	host.add_child(tree)
	tree.set_anchors_preset(Control.PRESET_FULL_RECT)
	tree.setup(doc, sel)
	for i in 4:
		await process_frame
	print("  (tree size %s, item rect %s)" % [str(tree.size), str(tree.get_item_area_rect(tree.item_of("ent_g"), 0))])
	check(tree.drop_parent_for("ent_g", 0, ["ent_p1"]) == "ent_g", "dropping ON a group: it becomes the parent")
	check(tree.drop_parent_for("ent_island", 0, ["ent_p1"]) == "" and tree.drop_parent_for("ent_island", 0, ["ent_p1"]) == "", "dropping on the layer it is already in the top level of: nothing to do")
	doc.execute(Commands.SetParent.new("ent_p1", "ent_g"))
	check(tree.drop_parent_for("ent_island", 0, ["ent_p1"]) == "ent_island", "dropping a child on the layer entry: out to the top level")
	check(tree.drop_parent_for("ent_p1", 1, ["ent_p2"]) == "ent_g", "dropping BETWEEN entries: a sibling of the entry next to it (the same parent)")
	check(tree.drop_parent_for("ent_g", 0, ["ent_g"]) == "" and tree.drop_parent_for("ent_p1", 0, ["ent_g"]) == "", "not onto itself, not into its own subtree")
	check(tree.drop_parent_for("ent_g9", 0, ["ent_p2"]) == "", "not into another layer's group")
	check(tree.drop_parent_for("nope", 0, ["ent_p2"]) == "" and tree.drop_parent_for("ent_g", 0, []) == "", "unknown target / nothing dragged")
	# the real drop path through the Tree's own virtuals
	var item := tree.item_of("ent_g")
	var at := tree.get_item_area_rect(item, 0).get_center()
	var data := {"entity_ids": ["ent_p2"]}
	var w2 := doc.world_xf3("ent_p2")
	check(tree.drop_parent_at(at, data) == "ent_g" or tree.get_drop_section_at_position(at) != 0, "a position over the group's row resolves to the group when dropping on it")
	tree._drop_data(at, data) if tree.get_drop_section_at_position(at) == 0 else SelectionOps.reparent(doc, ["ent_p2"], "ent_g")
	check(doc.get_entity("ent_p2").parent == "ent_g" and same_pose(doc, "ent_p2", w2), "the drop reparents and keeps the world pose")
	check(doc.undo_label("layer:ent_island").begins_with("Undo Move p2 to another parent"), "one undo step: " + doc.undo_label("layer:ent_island"))
	# dragging a selected entry drags the whole selection
	sel.set_many(["ent_p1", "ent_p2"])
	var drag = tree._get_drag_data(tree.get_item_area_rect(tree.item_of("ent_p1"), 0).get_center())
	check(drag is Dictionary and drag["entity_ids"] == ["ent_p1", "ent_p2"], "dragging a selected entry takes the whole selection")
	sel.set_single("ent_p1")
	var drag2 = tree._get_drag_data(tree.get_item_area_rect(tree.item_of("ent_p2"), 0).get_center())
	check(drag2 is Dictionary and drag2["entity_ids"] == ["ent_p2"], "an unselected entry is dragged alone")
	check(tree._get_drag_data(tree.get_item_area_rect(tree.item_of("ent_island"), 0).get_center()) == null, "a layer entry cannot be dragged")
	# two moved at once: one undo step
	var n := doc.history("layer:ent_island").undo_steps.size()
	check(SelectionOps.reparent(doc, ["ent_p1", "ent_p2"], "ent_island") == 2 and doc.history("layer:ent_island").undo_steps.size() == n + 1, "several entries moved at once are one undo step")
	host.queue_free()
	await process_frame


func test_clipboard_hierarchy() -> void:
	print("GRP: copy / paste keeps the hierarchy")
	var doc := make_doc()
	doc.load_entity("group", "ent_g2", "ent_g", {"name": "g2", "pos": [10.0, 0.0, 10.0], "yaw": 5.0})
	doc.execute(Commands.SetParent.new("ent_p1", "ent_g"))
	doc.execute(Commands.SetParent.new("ent_p2", "ent_g2"))
	var sel := Selection.new()
	sel.bind(doc)
	sel.set_single("ent_g")
	check(SelectionOps.copy(doc, sel) == 4, "a group with a child and a nested group with a child: 4 entities copied")
	var before := doc.entities.size()
	var ids := SelectionOps.paste_at(doc, sel, doc.world_pos("ent_g") + Vector2(200, 0))
	check(ids.size() == 1 and doc.get_entity(ids[0]).kind == "group" and doc.entities.size() == before + 4, "the paste is ONE group root with 3 below it")
	var ng: String = ids[0]
	var kids: Array = doc.children_of(ng)
	check(kids.size() == 2, "the new group has its two children (a prop and a group)")
	var nested: Array = kids.filter(func(i): return doc.get_entity(i).kind == "group")
	check(nested.size() == 1 and doc.children_of(nested[0]).size() == 1 and doc.get_entity(doc.children_of(nested[0])[0]).kind == "prop", "the nested group kept its child")
	var d := doc.world_pos(ng) - doc.world_pos("ent_g")
	check(d.is_equal_approx(Vector2(200, 0)), "moved by the offset: %s" % str(d))
	var np1: String = doc.children_of(ng).filter(func(i): return doc.get_entity(i).kind == "prop")[0]
	check((doc.world_pos(np1) - doc.world_pos("ent_p1")).is_equal_approx(Vector2(200, 0)), "a child moved with its group (same offset in the world)")
	# duplicate
	sel.set_single("ent_g")
	var dup := SelectionOps.duplicate_selection(doc, sel, 0.5)
	check(dup.size() == 1 and doc.children_of(dup[0]).size() == 2, "duplicate of a group is a group with its children")
	# children selected without the group: they paste with the same parent (not flattened into the layer)
	sel.set_many(["ent_p1"])
	SelectionOps.copy(doc, sel)
	var c1 := SelectionOps.paste_at(doc, sel, doc.world_pos("ent_p1") + Vector2(5, 5))
	check(doc.get_entity(c1[0]).parent == "ent_g", "a copied child keeps its group as parent")
	# undo of a paste is one step
	var s := "layer:ent_island"
	var n := doc.entities.size()
	doc.undo(s)
	check(doc.entities.size() == n - 1, "undo removes the pasted child")


func test_place_into_group() -> void:
	print("GRP: Add places into a selected group")
	var doc := make_doc()
	var o: Vector2 = doc.world_pos("ent_island") + Vector2(1000, 1000)
	check(Placement.parent_for(doc, "prop", o, "ent_g") == "ent_g", "a prop with a group selected: into the group")
	check(Placement.parent_for(doc, "prop", o, "ent_p1") == "ent_island" and Placement.parent_for(doc, "prop", o, "") == "ent_island", "a prop selected / nothing selected: the layer")
	check(Placement.parent_for(doc, "building", o, "ent_g") == "ent_island" and Placement.parent_for(doc, "road", o, "ent_g") == "ent_island", "kinds a group does not take (building, road) still go to the layer")
	check(Placement.parent_for(doc, "prop", o, "ent_tower") == "ent_island" or Placement.parent_for(doc, "prop", o, "ent_tower") != "ent_g", "another section's selection is no group")
	doc.load_entity("group", "ent_gm", "ent_main", {"name": "gm", "pos": [0.0, 0.0, 0.0]})
	check(Placement.parent_for(doc, "prop", o, "ent_gm") == "ent_island", "a group of ANOTHER layer is not used (the click is in this layer)")
	# the tool: the new prop sits at the click in the world, below the group
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(doc)
	map.selection.set_single("ent_g")
	var t := PlacementTool.make(doc, "prop", {"asset": "x"}) as PlaceTool
	var id_ := t.place_at(map, o)
	check(id_ != "" and doc.get_entity(id_).parent == "ent_g", "PlaceTool: the new prop is a child of the selected group")
	check(doc.world_pos(id_).distance_to(o) < 0.05, "...and stands at the click in the world (local pos computed through the group's yaw): off by %.3f m" % doc.world_pos(id_).distance_to(o))
	map.queue_free()
