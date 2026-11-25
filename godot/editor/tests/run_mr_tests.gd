extends SceneTree
## MR tests: MoveRules is the one place a move becomes commands (default: SetProperty pos; a kind registers a rule); the select tool's entity /
## group / height-handle drags, paste, duplicate and the Inspector's pos row all go through it; the layer click contract (a click describes, a
## drag past the threshold activates); the "after the next game start" note. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_mr_tests.gd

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
	test_default_and_rule()
	test_callers()
	test_layer_contract()
	test_later_message()
	MoveRules.reset()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


## A layer with one clickable object at a fixed screen point (the contract of w-objects' vanilla layer).
class FakeLayer extends MapLayer:
	var at := Vector2(300, 300)
	var described := 0
	var activated := 0
	var made := ""

	func _init() -> void:
		id = "fake"
		z = 70

	func hit(_map: MapView, screen: Vector2) -> String:
		return "fake object" if screen.distance_to(at) <= 9.0 else ""

	func describe(_map: MapView, screen: Vector2) -> String:
		if screen.distance_to(at) > 9.0:
			return ""
		described += 1
		return "A fake object"

	func activate(map: MapView, _screen: Vector2) -> String:
		activated += 1
		made = map.doc.add_entity("prop", "ent_island", {"name": "made_by_fake", "pos": [0.0, 0.0, 0.0], "yaw": 0.0})
		return made


func make_doc() -> Document:
	var doc: Document = StubProjectLoader.new().make_test_project()
	doc.load_entity("prop", "ent_p1", "ent_island", {"name": "p1", "pos": [300.0, 5.0, 400.0], "yaw": 10.0})
	doc.load_entity("prop", "ent_p2", "ent_island", {"name": "p2", "pos": [320.0, 5.0, 380.0], "yaw": 0.0})
	doc.dirty = false
	return doc


func test_default_and_rule() -> void:
	print("MR: the default and a registered rule")
	MoveRules.reset()
	var doc := make_doc()
	var cmds := MoveRules.commands_for(doc, "ent_p1", [310.0, 5.0, 400.0])
	check(cmds.size() == 1 and cmds[0] is Commands.SetProperty and cmds[0].prop == "pos" and cmds[0].id == "ent_p1", "default: one SetProperty on pos")
	check(MoveRules.commands_for(doc, "nope", [0, 0, 0]).is_empty(), "an unknown entity: no commands")
	check(cmds[0].merge_key != "" and MoveRules.commands_for(doc, "ent_p1", [1, 2, 3], false)[0].merge_key == "", "merge on by default; off when asked (group drags)")
	# a rule: a prop's move also records the new east position in `roll` (a stand-in for an edit entity's recorded offset)
	MoveRules.register("prop", func(d: Document, id: String, p, merge: bool) -> Variant:
		rule_calls.append([id, p])
		return [Commands.SetProperty.new(id, "pos", p, merge), Commands.SetProperty.new(id, "roll", float(p[0]) / 100.0, merge)])
	check(MoveRules.has_rule("prop") and not MoveRules.has_rule("building"), "registered for prop only")
	var c2 := MoveRules.commands_for(doc, "ent_p1", [310.0, 5.0, 400.0])
	check(c2.size() == 2 and rule_calls.size() == 1, "the rule's commands are returned")
	MoveRules.register("light", func(_d, _i, _p, _m) -> Variant: return null)
	doc.load_entity("light", "ent_l", "ent_island", {"name": "l", "pos": [1.0, 2.0, 3.0]})
	check(MoveRules.commands_for(doc, "ent_l", [9.0, 2.0, 3.0]).size() == 1, "a rule that returns null: the default")
	MoveRules.move(doc, "ent_p1", [330.0, 5.0, 400.0])
	check(Schemas.same(doc.get_entity("ent_p1").props["pos"], [330.0, 5.0, 400.0]) and is_equal_approx(float(doc.get_entity("ent_p1").props["roll"]), 3.3), "move() runs them all")
	MoveRules.reset()
	check(not MoveRules.has_rule("prop"), "reset forgets the rules")


func test_callers() -> void:
	print("MR: every mover goes through it")
	MoveRules.reset()
	rule_calls.clear()
	MoveRules.register("prop", func(_d: Document, id: String, p, merge: bool) -> Variant:
		rule_calls.append(id)
		return [Commands.SetProperty.new(id, "pos", p, merge), Commands.SetProperty.new(id, "roll", 7.0, merge)])
	var doc := make_doc()
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(doc)
	map.focus_rect(Rect2(doc.world_pos("ent_p1") - Vector2(100, 80), Vector2(300, 240)))
	var s := "layer:ent_island"
	var p := map.world_to_screen(doc.world_pos("ent_p1"))
	# entity drag
	_mouse(map, p, true)
	_move(map, p + Vector2(20, 0))
	_mouse(map, p + Vector2(20, 0), false)
	check(rule_calls.has("ent_p1") and is_equal_approx(float(doc.get_entity("ent_p1").props.get("roll", 0.0)), 7.0), "the entity drag asks the rule")
	check(doc.history(s).undo_steps.size() == 1, "...and is still one undo step (two commands, one interaction)")
	doc.undo(s)
	check(not doc.get_entity("ent_p1").props.has("roll") and Schemas.same(doc.get_entity("ent_p1").props["pos"], [300.0, 5.0, 400.0]), "undo restores both")
	# group drag
	rule_calls.clear()
	SelectionOps.select_ids(doc, map.selection, ["ent_p1", "ent_p2"])
	_mouse(map, p, true)
	_move(map, p + Vector2(15, 5))
	_mouse(map, p + Vector2(15, 5), false)
	check(rule_calls.has("ent_p1") and rule_calls.has("ent_p2") and doc.history(s).undo_steps.size() == 1, "a group drag asks it for each root, one step")
	doc.undo(s)
	# height handle
	rule_calls.clear()
	map.selection.set_single("ent_p1")
	var lift: Vector2 = map.gizmos.lift_handle("ent_p1")
	_mouse(map, lift, true)
	_move(map, lift + Vector2(0, -30))
	_mouse(map, lift + Vector2(0, -30), false)
	check(rule_calls.has("ent_p1") and float(doc.get_entity("ent_p1").props["pos"][1]) > 5.0, "the height handle is a move too")
	doc.undo(s)
	# paste / duplicate
	rule_calls.clear()
	map.selection.set_single("ent_p1")
	SelectionOps.copy(doc, map.selection)
	var ids := SelectionOps.paste_at(doc, map.selection, doc.world_pos("ent_p1") + Vector2(50, 0))
	check(ids.size() == 1 and rule_calls == [ids[0]] and (doc.world_pos(ids[0]) - (doc.world_pos("ent_p1") + Vector2(50, 0))).length() < 0.05, "paste: the copy is moved to its place through the rule, and lands there")
	var n := doc.history(s).undo_steps.size()
	doc.undo(s)
	check(not doc.has_entity(ids[0]) and doc.history(s).undo_steps.size() == n - 1, "...in ONE undo step (the add and the move)")
	rule_calls.clear()
	map.selection.set_single("ent_p1")
	var dup := SelectionOps.duplicate_selection(doc, map.selection, 0.5)
	check(dup.size() == 1 and rule_calls == [dup[0]], "duplicate too")
	# the Inspector's pos row
	rule_calls.clear()
	var src := EntitySource.new(doc, "ent_p2")
	var cmd := src.set_value("pos", [330.0, 5.0, 380.0])
	check(cmd is Commands.Batch and cmd.parts.size() == 2 and rule_calls == ["ent_p2"], "the Inspector's pos row: the rule's commands as one Batch")
	doc.execute(cmd, src.scope())
	check(is_equal_approx(float(doc.get_entity("ent_p2").props["roll"]), 7.0), "...and they run")
	check(src.set_value("yaw", 5.0) is Commands.SetProperty, "other rows are plain")
	MoveRules.reset()
	check(EntitySource.new(doc, "ent_p2").set_value("pos", [1.0, 5.0, 380.0]) is Commands.SetProperty, "without a rule the pos row is a plain SetProperty")
	map.queue_free()


func test_layer_contract() -> void:
	print("MR: the layer click contract (describe on click, activate on a drag)")
	MoveRules.reset()
	var doc := make_doc()
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(doc)
	var fl := FakeLayer.new()
	map.add_layer(fl)
	var s := "layer:ent_island"
	_mouse(map, fl.at, true)
	_mouse(map, fl.at, false)
	check(fl.described == 1 and fl.activated == 0 and not doc.can_undo(s) and map.selection.is_empty(), "a click describes: no activate, no document change, nothing selected")
	_mouse(map, fl.at, true)
	_move(map, fl.at + Vector2(2, 1))
	_mouse(map, fl.at + Vector2(2, 1), false)
	check(fl.activated == 0 and not doc.can_undo(s), "a wobble under the drag threshold is still a click")
	_mouse(map, fl.at, true)
	_move(map, fl.at + Vector2(30, 0))
	check(fl.activated == 1 and doc.in_interaction() and map.selection.primary == fl.made, "a press that passes the threshold activates once, inside one interaction, and selects the new entity")
	_move(map, fl.at + Vector2(60, 0))
	_mouse(map, fl.at + Vector2(60, 0), false)
	check(fl.activated == 1 and not doc.in_interaction() and doc.history(s).undo_steps.size() == 1, "creating and dragging it: ONE undo step")
	var moved := doc.world_pos(fl.made)
	check(moved.distance_to(doc.world_pos("ent_island")) > 0.0, "the new entity followed the drag")
	doc.undo(s)
	check(not doc.has_entity(fl.made), "one undo removes it again")
	var empty_click := Vector2(700, 600)
	_mouse(map, empty_click, true)
	_mouse(map, empty_click, false)
	check(fl.described == 3 or fl.described == 2, "a click elsewhere does not describe (the layer sees nothing there)")
	map.queue_free()


func test_later_message() -> void:
	print("MR: the note about what waits for the next game start")
	check(PlayFlow.later_message({}) == "" and PlayFlow.later_message({"later": []}) == "", "nothing waits: no note")
	var m := PlayFlow.later_message({"later": ["global/landmarks_gen.blo", "textures/ui/world_map.ddsc", "textures/ui/zoom3/162.ddsc", "global/landmarks_gen.bl.toc"]})
	check(m == "After the next game start: the far view of buildings, the in-game map", "paths become words, once each, in order: " + m)
	check(PlayFlow.later_message({"later": ["odd/thing.bin"]}) == "After the next game start: thing.bin", "an unknown path shows its file name")


func _mouse(map: MapView, pos: Vector2, pressed: bool) -> void:
	var b := InputEventMouseButton.new()
	b.button_index = MOUSE_BUTTON_LEFT
	b.pressed = pressed
	b.position = pos
	map._gui_input(b)


func _move(map: MapView, pos: Vector2) -> void:
	var m := InputEventMouseMotion.new()
	m.position = pos
	m.button_mask = MOUSE_BUTTON_MASK_LEFT
	map._gui_input(m)
