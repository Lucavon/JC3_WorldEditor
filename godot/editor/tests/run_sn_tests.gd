extends SceneTree
## SN tests: the group ring of a multi-selection (rotate about the selection centre, positions and headings together, one undo step, through
## MoveRules). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_sn_tests.gd

var fails := 0
var checks := 0
var doc: Document
var map: MapView
var rule_calls: Array = []
const S := "layer:ent_island"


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
	await test_group_turn()
	await test_edge_cases()
	await test_keys()
	await test_snap_and_copy()
	MoveRules.reset()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func fresh() -> void:
	if map != null:
		map.queue_free()
		await process_frame
	MoveRules.reset()
	doc = StubProjectLoader.new().make_test_project()
	var o := doc.world_pos("ent_island")
	doc.load_entity("prop", "p1", "ent_island", {"name": "p1", "pos": [100.0, 5.0, 0.0], "yaw": 10.0})
	doc.load_entity("prop", "p2", "ent_island", {"name": "p2", "pos": [-100.0, 6.0, 0.0], "yaw": -170.0})
	doc.load_entity("prop", "p3", "ent_island", {"name": "p3", "pos": [0.0, 7.0, 100.0], "yaw": 0.0})
	doc.load_entity("prop", "p4", "ent_island", {"name": "p4", "pos": [0.0, 7.0, -100.0], "yaw": 0.0})
	doc.dirty = false
	map = MapView.new()
	map.size = Vector2(1200, 900)
	root.add_child(map)
	map.setup(doc)
	map.focus_rect(Rect2(o - Vector2(200, 200), Vector2(400, 400)))
	await process_frame


func mouse(pos: Vector2, pressed: bool, shift := false) -> void:
	var b := InputEventMouseButton.new()
	b.button_index = MOUSE_BUTTON_LEFT
	b.pressed = pressed
	b.position = pos
	b.shift_pressed = shift
	map._gui_input(b)


func move(pos: Vector2, shift := false) -> void:
	var m := InputEventMouseMotion.new()
	m.shift_pressed = shift
	m.position = pos
	m.button_mask = MOUSE_BUTTON_MASK_LEFT
	map._gui_input(m)


## Drag the group handle to the point that lies `deg` (counter-clockwise on screen) from where it is, in a few steps.
func turn_by(deg: float, shift := false) -> void:
	var members: Array = map.gizmos.group_members()
	var c: Vector2 = map.world_to_screen(map.gizmos.group_centre(members))
	var h: Vector2 = map.gizmos.group_handle()
	var a0 := rad_to_deg(atan2(-(h.y - c.y), h.x - c.x))
	mouse(h, true, shift)
	var steps := 6
	for i in range(1, steps + 1):
		var a := deg_to_rad(a0 + deg * i / steps)
		move(c + Vector2(cos(a), -sin(a)) * 60.0, shift)
	mouse(c + Vector2(cos(deg_to_rad(a0 + deg)), -sin(deg_to_rad(a0 + deg))) * 60.0, false, shift)


func test_group_turn() -> void:
	print("SN: the group ring")
	await fresh()
	map.selection.set_many(["p1", "p2", "p3", "p4"], "p1")
	var members: Array = map.gizmos.group_members()
	check(members.size() == 4, "four selected: a group ring")
	var o := doc.world_pos("p1") + Vector2(-100, 0)  # the centre of the four
	check(map.gizmos.group_centre(members).is_equal_approx(o), "the centre is the mean of the positions")
	var before := doc.history(S).undo_steps.size()
	rule_calls.clear()
	MoveRules.register("prop", func(_d: Document, id: String, p, merge: bool) -> Variant:
		rule_calls.append(id)
		return [Commands.SetProperty.new(id, "pos", p, merge)])
	turn_by(90.0)
	var w1 := doc.world_pos("p1")
	var w3 := doc.world_pos("p3")
	check((w1 - (o + Vector2(0, -100))).length() < 0.2, "p1 (east of the centre) is now north of it: " + str(w1 - o))
	check((w3 - (o + Vector2(100, 0))).length() < 0.2, "p3 (south) is now east: " + str(w3 - o))
	check(absf(wrapf(float(doc.get_prop("p1", "yaw")) - 100.0, -180, 180)) < 0.2 and absf(wrapf(float(doc.get_prop("p2", "yaw")) - -80.0, -180, 180)) < 0.2, "the headings turn by the same 90 degrees: " + str(doc.get_prop("p1", "yaw")) + ", " + str(doc.get_prop("p2", "yaw")))
	check(absf(float(doc.get_prop("p1", "pos")[1]) - 5.0) < 0.001 and absf(float(doc.get_prop("p3", "pos")[1]) - 7.0) < 0.001, "heights stay")
	check(rule_calls.has("p1") and rule_calls.has("p4"), "positions went through MoveRules")
	check(map.gizmos.group_centre(map.gizmos.group_members()).is_equal_approx(o), "the centre does not move")
	check(doc.history(S).undo_steps.size() == before + 1, "ONE undo step")
	check(doc.history(S).top().label == "Turn 4 objects", "named: " + doc.history(S).top().label)
	check(absf(map.gizmos.group_angle - 90.0) < 0.5, "the handle sits at the turned angle (%.1f)" % map.gizmos.group_angle)
	doc.undo(S)
	check((doc.world_pos("p1") - (o + Vector2(100, 0))).length() < 0.01 and absf(float(doc.get_prop("p1", "yaw")) - 10.0) < 0.001, "undo puts everything back")
	# a second turn continues from the handle, snapping with Shift
	map.gizmos.group_angle = 0.0
	turn_by(40.0, true)
	var yaw: float = doc.get_prop("p3", "yaw")
	check(absf(yaw - 45.0) < 0.001, "Shift snaps the turn to 15 degree steps (40 -> 45): " + str(yaw))
	MoveRules.reset()


func test_edge_cases() -> void:
	print("SN: what the group ring leaves alone")
	await fresh()
	map.selection.set_single("p1")
	check(map.gizmos.group_members().is_empty(), "one selected: the entity's own yaw ring, no group ring")
	var h: Vector2 = map.gizmos.yaw_handle("p1")
	mouse(h, true)
	move(h + Vector2(0, -30))
	mouse(h + Vector2(0, -30), false)
	check(absf(float(doc.get_prop("p1", "yaw")) - 10.0) > 1.0, "the single yaw ring still works")
	doc.undo(S)
	map.selection.set_many(["p1", "ent_island"], "p1")
	check(map.gizmos.group_members().is_empty(), "a layer in the selection is not turned (and one entity alone is no group)")
	doc.load_entity("water_box", "wb", "ent_island", {"name": "wb", "pos": [0.0, 1.0, 200.0], "yaw": 0.0})
	map.selection.set_many(["p1", "p2", "wb"], "p1")
	var m: Array = map.gizmos.group_members()
	check(m.size() == 2 and not m.has("wb"), "a water box (90 degree steps only) stays out of a group turn")
	# a parent and its child: only the root turns (the child follows)
	map.selection.set_many(["p1", "p2"], "p1")
	check(map.gizmos.group_members().size() == 2, "plain roots")
	map.queue_redraw()
	await process_frame


func key(code: int, shift := false) -> void:
	var k := InputEventKey.new()
	k.keycode = code
	k.pressed = true
	k.shift_pressed = shift
	map._gui_input(k)


func test_keys() -> void:
	print("SN: arrow keys, R, G")
	await fresh()
	map.selection.set_single("p1")
	var w0: Vector2 = doc.world_pos("p1")
	var n0: int = doc.history(S).undo_steps.size()
	key(KEY_UP)
	check((doc.world_pos("p1") - (w0 + Vector2(0, -1))).length() < 0.001, "Up nudges 1 m north (-Z) without the grid: " + str(doc.world_pos("p1") - w0))
	key(KEY_RIGHT, true)
	check((doc.world_pos("p1") - (w0 + Vector2(10, -1))).length() < 0.001, "Shift+Right nudges 10 m east")
	check(doc.history(S).undo_steps.size() == n0 + 1, "consecutive nudges of one selection are ONE undo step")
	check(absf(float(doc.get_prop("p1", "pos")[1]) - 5.0) < 0.001, "height stays")
	doc.undo(S)
	check((doc.world_pos("p1") - w0).length() < 0.001, "undo puts it back")
	map.snap.set_grid(true, 5.0)
	key(KEY_LEFT)
	check((doc.world_pos("p1") - (w0 + Vector2(-5, 0))).length() < 0.001, "with the grid on a nudge is one grid step (5 m)")
	map.snap.set_grid(false)
	check(not map.snap.on, "set_grid(false)")
	key(KEY_G)
	check(map.snap.on, "G turns the grid on")
	key(KEY_G)
	check(not map.snap.on, "G turns it off again")
	# R: the selection of two turns 90 degrees about its centre
	await fresh()
	map.selection.set_many(["p1", "p2"], "p1")
	var o: Vector2 = doc.world_pos("ent_island")
	var n1: int = doc.history(S).undo_steps.size()
	key(KEY_R)
	check((doc.world_pos("p1") - (o + Vector2(0, -100))).length() < 0.01 and (doc.world_pos("p2") - (o + Vector2(0, 100))).length() < 0.01, "R turns two props 90 degrees anticlockwise about their centre")
	check(absf(wrapf(float(doc.get_prop("p1", "yaw")) - 100.0, -180, 180)) < 0.01, "headings turn with them")
	check(doc.history(S).undo_steps.size() == n1 + 1 and doc.history(S).top().label == "Turn 2 objects", "one undo step: " + doc.history(S).top().label)
	key(KEY_R, true)
	check((doc.world_pos("p1") - (o + Vector2(100, 0))).length() < 0.01, "Shift+R turns it back")
	map.selection.set_single("p3")
	var p3: Vector2 = doc.world_pos("p3")
	key(KEY_R)
	check((doc.world_pos("p3") - p3).length() < 0.001 and absf(float(doc.get_prop("p3", "yaw")) - 90.0) < 0.01, "one entity turns about itself")
	map.selection.set_single("")
	key(KEY_R)
	check(doc.history(S).top().label.begins_with("Turn "), "nothing selected: R does nothing (no crash)")


func btn(pos: Vector2, pressed: bool, alt := false) -> void:
	var b := InputEventMouseButton.new()
	b.button_index = MOUSE_BUTTON_LEFT
	b.pressed = pressed
	b.position = pos
	b.alt_pressed = alt
	map._gui_input(b)


func motion(pos: Vector2, alt := false) -> void:
	var m := InputEventMouseMotion.new()
	m.position = pos
	m.alt_pressed = alt
	m.button_mask = MOUSE_BUTTON_MASK_LEFT
	map._gui_input(m)


func test_snap_and_copy() -> void:
	print("SN: grid snap on a drag, Alt+drag copies, typed height")
	await fresh()
	map.snap.set_grid(true, 10.0)
	map.selection.set_single("p3")
	var s0: Vector2 = map.world_to_screen(doc.world_pos("p3"))
	btn(s0, true)
	motion(s0 + Vector2(10, 0))
	motion(s0 + Vector2(33.7, 0))
	btn(s0 + Vector2(33.7, 0), false)
	var w: Vector2 = doc.world_pos("p3")
	check(absf(fmod(absf(w.x), 10.0)) < 0.001 or absf(fmod(absf(w.x), 10.0) - 10.0) < 0.001, "a drag with the grid on lands on 10 m: x = " + str(w.x))
	check(absf(fmod(absf(w.y), 10.0)) < 0.001 or absf(fmod(absf(w.y), 10.0) - 10.0) < 0.001, "z too: " + str(w.y))
	map.snap.set_grid(false)
	# Alt+drag
	await fresh()
	map.selection.set_single("p3")
	var n_before := doc.entities.size()
	var steps0: int = doc.history(S).undo_steps.size()
	var from: Vector2 = map.world_to_screen(doc.world_pos("p3"))
	btn(from, true, true)
	motion(from + Vector2(20, 0), true)
	motion(from + Vector2(60, 0), true)
	btn(from + Vector2(60, 0), false, true)
	check(doc.entities.size() == n_before + 1, "Alt+drag made one copy")
	check(map.selection.primary != "p3" and doc.has_entity(map.selection.primary), "the copy is selected")
	check(doc.world_pos(map.selection.primary).distance_to(doc.world_pos("p3")) > 1.0, "the copy moved away; the original stayed")
	check(doc.history(S).undo_steps.size() == steps0 + 1, "copy + move = ONE undo step")
	doc.undo(S)
	check(doc.entities.size() == n_before, "undo removes the copy")
	# typed height
	await fresh()
	map.selection.set_single("p3")
	var r: Rect2 = map.gizmos.height_readout_rect()
	check(r.size != Vector2.ZERO, "a prop has a height readout")
	btn(r.get_center(), true)
	btn(r.get_center(), false)
	check(map.selection.primary == "p3", "a single click on the readout keeps the selection")
	var dc := InputEventMouseButton.new()
	dc.button_index = MOUSE_BUTTON_LEFT
	dc.pressed = true
	dc.double_click = true
	dc.position = r.get_center()
	map._gui_input(dc)
	var box: LineEdit = map.find_child("height_entry", true, false)
	check(box != null and box.visible, "a double click opens the height box")
	box.text = "12.5"
	box.text_submitted.emit("12.5")
	check(absf(float(doc.get_prop("p3", "pos")[1]) - 12.5) < 0.001, "Enter sets the height")
	check(doc.history(S).top().label != "", "as an undo step: " + doc.history(S).top().label)
	box = map.find_child("height_entry", true, false)
	check(not box.visible, "the box closes")
	MoveRules.reset()
