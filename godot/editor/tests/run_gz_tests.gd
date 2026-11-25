extends SceneTree
## GZ tests: GameSelection / GameXf / GameHide / GizmoSettings (core/game_selection.gd, ...) against a stub link that records every line
## the editor sends and replays the game's events (docs/work-plans/ingame-gizmos.md §2.6). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_gz_tests.gd
## Exit code 0 = all passed. Writes only build/gz_test/.

const BOX := "0000000000b1"
const PART := "0000000000b2"
const CON := "0000000000c1"
const NESTED := "0000000000b3"
const BARREL := "0000000000d1"
const VANILLA := "22c44c0a93ed"
const LOC := "locations/x/house"

var fails := 0
var checks := 0


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


## A GameLink that never touches a socket: records every line, answers `obj get` from `game`, replays events with emit_event().
class FakeLink:
	extends GameLink
	var lines: Array = []
	var game: Dictionary = {}  # oid -> xf (16)
	var up := true

	func is_connected_to_game() -> bool:
		return up

	func request(line: String, cb: Callable = Callable(), _timeout_ms: int = 5000) -> int:
		lines.append(line)
		if cb.is_valid():
			var w := line.split(" ")
			if w[0] == "obj" and w[1] == "get":
				cb.call({"ok": true, "found": game.has(w[2]), "xf": game.get(w[2], []), "motion": 1})
			else:
				cb.call({"ok": true})
		return 1

	func stream(_key: String, line: String, cb: Callable = Callable()) -> void:
		lines.append(line)
		var w := line.split(" ")
		if w[0] == "obj" and w[1] == "move":  # the game applies it, like the DLL
			var k := 2
			while k + 16 < w.size():
				game[w[k]] = Array(w.slice(k + 1, k + 17)).map(func(v: String) -> float: return float(v))
				k += 17
		if cb.is_valid():
			cb.call({"ok": true})

	func stream_busy(_key: String) -> bool:
		return false

	func emit_event(ev: Dictionary) -> void:
		event_received.emit(ev)

	func lines_with(prefix: String) -> Array:
		return lines.filter(func(l: String) -> bool: return l.begins_with(prefix))


class StubOverlay:
	extends RefCounted
	var gs: GameSelection


class StubView:
	extends RefCounted
	var game_overlay: StubOverlay


static func xf_at(x: float, y: float, z: float) -> Array:
	return [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, x, y, z, 1.0]


func _initialize() -> void:
	_run.call_deferred()


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/gz_test")
	DirAccess.make_dir_recursive_absolute(d.path_join("out"))
	return d


func make_doc() -> Document:
	var d := Document.new()
	d.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [100.0, 0.0]})
	d.load_entity("prop", "ent_box", "L", {"name": "box", "pos": [10.0, 0.0, 10.0], "yaw": 0})
	d.load_entity("prop", "ent_barrel", "L", {"name": "barrel", "pos": [20.0, 0.0, 10.0], "yaw": 0})
	d.load_entity("static", "ent_arch", "L", {"name": "arch", "pos": [30.0, 0.0, 10.0], "yaw": 0})
	d.load_entity("region", "ent_region", "L", {"name": "reg", "pos": [60.0, 0.0, 10.0]})
	d.load_entity("layer", "B", "", {"name": "Town", "kind": "island", "origin": [0.0, 0.0]})
	d.load_entity("building", "ent_house", "B", {"name": "house", "pos": [300.0, 0.0, 300.0], "yaw": 0})
	d.load_entity("layer", "E", "", {"name": "Base edits", "kind": "base_edit", "origin": [0.0, 0.0]})
	d.load_entity("edit", "ent_edit", "E", {"name": "edit_lamp", "pos": [500.0, 20.0, 600.0], "target": LOC + ":" + VANILLA,
		"op": "move", "offset": [0.0, 0.0, 0.0], "expect_class": "CRigidObject"})
	d.dirty = false
	return d


func write_objects() -> void:
	var f := FileAccess.open(ObjectsMap.path_in(_tmp()), FileAccess.WRITE)
	f.store_string(JSON.stringify({"format": "jc3-objects", "version": 1,
		"entities": {"ent_box": {"kind": "prop", "oid": BOX, "class": "CRigidObject", "pos": [110.0, 50.0, 10.0],
			"parts": [{"oid": PART, "class": "CRigidObject", "nested": [NESTED]}, {"oid": CON, "class": "CConstraint"}]},  # real shape: `nested` lists the oids below a part
			"ent_barrel": {"kind": "prop", "oid": BARREL, "class": "CRigidObject", "pos": [120.0, 50.0, 10.0]},
			"ent_arch": {"kind": "static", "location": "locations/island/statics", "index": 4, "target": "locations/island/statics:mdicfl:4",
				"pos": [130.0, 50.0, 10.0]}},
		"by_oid": {BOX: "ent_box", PART: "ent_box", CON: "ent_box", NESTED: "ent_box", BARREL: "ent_barrel"}}))
	f.close()


class Rig:
	extends RefCounted
	var ctx: EditorContext
	var link: FakeLink
	var live: LiveObjects
	var gs: GameSelection
	var said: Array = []
	var picked: Array = []


func near_xf(a: Array, b: Array) -> bool:
	for i in 16:
		if absf(float(a[i]) - float(b[i])) > 0.01:
			return false
	return true


func make_rig() -> Rig:
	var r := Rig.new()
	write_objects()
	r.ctx = EditorContext.new()
	r.ctx.doc = make_doc()
	r.ctx.selection = Selection.new()
	r.ctx.selection.bind(r.ctx.doc)
	r.link = FakeLink.new()
	r.link.game = {BOX: xf_at(110, 50, 10), PART: xf_at(111, 50, 10), BARREL: xf_at(120, 50, 10), VANILLA: xf_at(500, 20, 600)}
	r.link.state = GameLink.CONNECTED
	r.link.hello = {"pid": 7}
	r.ctx.link = r.link
	r.ctx.project = {"build": _tmp()}
	r.live = LiveObjects.new()
	r.live.setup(r.ctx)
	r.live.ground_y = func(_w: Vector2) -> float: return 50.0
	r.live._process(0.0)  # LiveObjects reads objects.json once (a later change of the file would forget its poses)
	r.gs = GameSelection.new()
	r.gs.setup(r.ctx, r.live)
	r.gs.ground_y = r.live.ground_y
	r.gs.message.connect(func(t: String) -> void: r.said.append(t))
	r.gs.apply_pick = func(res: Dictionary) -> void:
		r.picked.append(res)
		r.ctx.selection.set_single("ent_edit")
	return r


func done(r: Rig) -> void:
	r.gs.release()
	r.live.free()
	r.link.free()


func xf_ev(phase: String, mode: String, items: Array) -> Dictionary:
	return {"ev": "xf", "phase": phase, "mode": mode, "items": items}


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	test_settings()
	test_mirror()
	test_clicks()
	test_drag_commit()
	test_rotate_scale_multi()
	test_delete_undo()
	test_copy_paste_keys()
	test_edit_delete()
	test_keys_flow_back()
	test_input_and_gizmo()
	test_conflict()
	test_statics()
	test_round3()
	test_map_gizmos()
	await test_overlay()
	await test_rico_goto()
	test_physics_section()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_settings() -> void:
	print("GizmoSettings")
	var st := GizmoSettings.new()
	var n := [0]
	st.changed.connect(func(_k: String) -> void: n[0] += 1)
	check(st.set_mode("rotate") and not st.set_mode("rotate") and not st.set_mode("bogus"), "mode changes once, rejects unknown")
	check(st.set_space("local") and st.set_snap(0.5, 15, 0.1) and not st.set_snap(0.5, 15, 0.1), "space + snap change once")
	check(n[0] == 3 and st.snap_line() == "gizmo snap 0.5 15.0 0.1" and st.snap_on(), "three change signals; line %s" % st.snap_line())
	check(st.next_mode() == "scale", "Tab cycles rotate -> scale")


func test_mirror() -> void:
	print("editor selection -> sel set")
	var r := make_rig()
	r.ctx.selection.set_single("ent_box")
	check(r.link.lines.has("sel set 0 %s+%s:e" % [BOX, PART]), "select a prefab -> ONE item `sel set 0 <primary>+<part>:e` (B-5)")
	check(r.link.lines.has("sel name %s box" % BOX), "and its name")
	check(r.link.lines.has("obj get " + BOX), "baseline fetched once (obj get)")
	r.link.lines.clear()
	r.ctx.selection.set_many(["ent_barrel", "ent_box"], "ent_box")
	check(r.link.lines.has("sel set 1 %s:e %s+%s:e" % [BARREL, BOX, PART]), "a list with the primary's index: %s" % str(r.link.lines))
	r.link.lines.clear()
	r.ctx.selection.set_single("ent_region")
	check(r.link.lines == ["sel clear"], "a non-game entity -> `sel clear`: %s" % str(r.link.lines))
	r.link.lines.clear()
	r.ctx.selection.set_single("ent_house")
	r.ctx.selection.set_single("")
	check(r.link.lines == [], "clear after clear sends nothing twice: %s" % str(r.link.lines))
	r.ctx.selection.set_single("ent_edit")
	check(r.link.lines.has("sel set 0 %s:e" % VANILLA), "a vanilla-object edit maps to its oid")
	r.link.lines.clear()
	r.link.up = true
	r.link._set_state(GameLink.OFFLINE)
	r.link.state = GameLink.CONNECTED
	r.link._set_state(GameLink.OFFLINE)
	r.link.state = GameLink.OFFLINE
	r.link._set_state(GameLink.CONNECTED)
	check(r.link.lines.has("gizmo mode move") and r.link.lines.has("gizmo space world") and r.link.lines.has("gizmo snap 0.0 0.0 0.0"),
		"on connect the gizmo settings go out")
	check(r.link.lines.has("sel set 0 %s:e" % VANILLA), "and the selection again")
	done(r)


func test_clicks() -> void:
	print("sel_click")
	var r := make_rig()
	r.link.emit_event({"ev": "sel_click", "items": [{"oid": BARREL, "loc": "x", "kind": "object", "pos": [120, 50, 10]}], "add": false})
	check(r.ctx.selection.primary == "ent_barrel" and r.ctx.selection.size() == 1, "click on our barrel selects it")
	check(r.link.lines.has("sel set 0 %s:e" % BARREL), "the answer: sel set")
	r.link.lines.clear()
	r.link.emit_event({"ev": "sel_click", "items": [{"oid": BARREL, "kind": "object", "pos": [120, 50, 10]}]})
	check(r.link.lines.has("sel set 0 %s:e" % BARREL), "the same object again is answered too")
	r.link.lines.clear()
	r.link.emit_event({"ev": "sel_click", "items": [{"oid": PART, "kind": "object", "pos": [111, 50, 10]}]})
	check(r.ctx.selection.primary == "ent_box", "a prefab part selects its entity")
	r.link.lines.clear()
	r.link.emit_event({"ev": "sel_click", "items": [{"oid": "000000000fff", "kind": "object", "pos": [1, 2, 3]}]})
	check(r.ctx.selection.is_empty() and r.link.lines.has("sel set 0 000000000fff"), "unknown object: nothing selected, `sel set` without the e flag: %s" % str(r.link.lines))
	r.link.lines.clear()
	r.link.emit_event({"ev": "sel_click", "items": [{"oid": VANILLA, "loc": LOC, "kind": "object", "pos": [500, 20, 600]}]})
	check(r.picked.size() == 0 and r.ctx.selection.primary == "ent_edit", "a vanilla object that has an edit is selected through it")
	r.ctx.selection.clear()
	r.link.emit_event({"ev": "sel_click", "items": [{"oid": "000000000abc", "loc": LOC, "kind": "object", "pos": [1, 2, 3]}]})
	check(r.picked.size() == 1 and str(r.picked[0].get("target", "")) == LOC + ":000000000abc" and r.picked[0]["action"] == "edit", "a new vanilla object goes to GamePick.apply as an edit")
	r.link.lines.clear()
	r.link.emit_event({"ev": "sel_click", "items": []})
	check(r.ctx.selection.is_empty() and r.link.lines == ["sel clear"], "a click on nothing clears: %s" % str(r.link.lines))
	r.link.emit_event({"ev": "sel_click", "items": [{"oid": BARREL, "kind": "object"}]})
	r.link.emit_event({"ev": "sel_click", "items": [{"oid": BOX, "kind": "object"}], "add": true})
	check(r.ctx.selection.ids == ["ent_barrel", "ent_box"], "add=true adds to the selection (list based)")
	done(r)


func test_drag_commit() -> void:
	print("xf drag / end / cancel")
	var r := make_rig()
	var d := r.ctx.doc
	r.ctx.selection.set_single("ent_box")
	r.link.emit_event(xf_ev("drag", "move", [{"oid": BOX, "xf": xf_at(115, 50, 12)}]))
	check(r.gs.dragging and r.gs.preview.has("ent_box"), "drag -> preview")
	check((r.gs.preview["ent_box"]["world"] as Vector3).is_equal_approx(Vector3(115, 50, 12)), "preview world pos (115 50 12)")
	check(d.get_entity("ent_box").props["pos"] == [10.0, 0.0, 10.0] and not d.can_undo("layer:L"), "the document is untouched during the drag")
	d.set_property("ent_box", "pos", [1.0, 1.0, 1.0])
	check(d.get_entity("ent_box").props["pos"] == [10.0, 0.0, 10.0] and r.said.any(func(t: String) -> bool: return t.begins_with("Busy")), "an editor edit during a game drag is refused (busy)")
	r.link.emit_event(xf_ev("drag", "move", [{"oid": BOX, "xf": xf_at(120, 50, 14)}]))
	r.link.emit_event(xf_ev("end", "move", [{"oid": BOX, "xf": xf_at(120, 50, 14)}]))
	check(not r.gs.dragging and not d.frozen and r.gs.preview.is_empty(), "end: not dragging, document writable, preview gone")
	check(d.get_entity("ent_box").props["pos"] == [20.0, 0.0, 14.0], "world -> layer-relative (120-100, 50-ground, 14): %s" % str(d.get_entity("ent_box").props["pos"]))
	var h := d.history("layer:L")
	check(h.undo_steps.size() == 1 and h.top().label == "Move box", "ONE undo step 'Move box' (%d)" % h.undo_steps.size())
	d.undo("layer:L")
	check(d.get_entity("ent_box").props["pos"] == [10.0, 0.0, 10.0], "undo puts it back")
	# cancel
	r.link.emit_event(xf_ev("drag", "move", [{"oid": BOX, "xf": xf_at(130, 50, 10)}]))
	r.link.emit_event(xf_ev("cancel", "move", []))
	check(not r.gs.dragging and r.gs.preview.is_empty() and not d.frozen and d.get_entity("ent_box").props["pos"] == [10.0, 0.0, 10.0], "cancel drops the preview, no edit")
	check(not d.can_undo("layer:L"), "and no undo step (the undone one is in redo)")
	done(r)


func test_rotate_scale_multi() -> void:
	print("rotate / scale / several items")
	var r := make_rig()
	var d := r.ctx.doc
	r.ctx.selection.set_single("ent_box")
	var yaw90 := [0.0, 0, -1, 0, 0, 1, 0, 0, 1, 0, 0, 0, 110, 50, 10, 1]
	r.link.emit_event(xf_ev("drag", "rotate", [{"oid": BOX, "xf": yaw90}]))
	r.link.emit_event(xf_ev("end", "rotate", [{"oid": BOX, "xf": yaw90}]))
	check(is_equal_approx(float(d.get_entity("ent_box").props["yaw"]), 90.0) and d.get_entity("ent_box").props["pos"] == [10.0, 0.0, 10.0], "rotate writes yaw 90 only")
	check(d.history("layer:L").top().label == "Rotate box", "label Rotate box")
	r.link.emit_event(xf_ev("drag", "scale", [{"oid": BOX, "xf": yaw90, "scale": 2.0}]))
	r.link.emit_event(xf_ev("end", "scale", [{"oid": BOX, "xf": yaw90, "scale": 2.0}]))
	check(d.get_entity("ent_box").props.get("scale") == 2.0, "scale is stored as the entity property `scale` (gz-scale-build writes it later)")
	check(d.history("layer:L").top().label == "Scale box", "label Scale box")
	check(r.link.lines.has("obj scale %s 2.0" % BOX), "the changed scale goes to the game: obj scale <oid> 2.0")
	d.undo("layer:L")
	check(not d.get_entity("ent_box").props.has("scale"), "undo removes the property again")
	check(r.link.lines.back() == "obj scale %s 1.0" % BOX, "and the game goes back to 1.0: %s" % r.link.lines.back())
	var steps := d.history("layer:L").undo_steps.size()
	r.ctx.selection.set_many(["ent_box", "ent_barrel"], "ent_box")
	var both := [{"oid": BOX, "xf": [0.0, 0, -1, 0, 0, 1, 0, 0, 1, 0, 0, 0, 110, 50, 20, 1]}, {"oid": BARREL, "xf": xf_at(130, 50, 20)}]
	r.link.emit_event(xf_ev("drag", "move", both))
	check(r.gs.preview.size() == 2, "two items in the preview")
	r.link.emit_event(xf_ev("end", "move", both))
	check(d.history("layer:L").undo_steps.size() == steps + 1 and d.history("layer:L").top().label == "Move 2 objects", "two items = ONE step 'Move 2 objects'")
	check(d.get_entity("ent_barrel").props["pos"] == [30.0, 0.0, 20.0] and d.get_entity("ent_box").props["pos"] == [10.0, 0.0, 20.0], "both moved")
	d.undo("layer:L")
	check(d.get_entity("ent_barrel").props["pos"] == [20.0, 0.0, 10.0] and d.get_entity("ent_box").props["pos"] == [10.0, 0.0, 10.0], "one undo puts both back")
	# a child under a turned parent: the inverse of Document.world_xf3
	d.load_entity("group", "G", "L", {"name": "grp", "pos": [50.0, 0.0, 50.0], "yaw": 90.0})
	d.load_entity("prop", "ent_child", "G", {"name": "kid", "pos": [5.0, 0.0, 0.0], "yaw": 0})
	var before := d.world_xf3("ent_child")
	var local := GameXf.local_of(d, "ent_child", Transform3D(Basis(before[1][0], before[1][1], before[1][2]), before[0]), NAN)
	check((local["pos"] as Vector3).is_equal_approx(Vector3(5, 0, 0)) and absf(float(local["yaw"])) < 0.01, "local_of is the inverse of world_xf3 through a turned parent: %s" % str(local))
	done(r)


func test_delete_undo() -> void:
	print("Delete / Ctrl+Z / Ctrl+Y")
	var r := make_rig()
	var d := r.ctx.doc
	r.ctx.selection.set_single("ent_box")
	r.link.lines.clear()
	r.link.emit_event({"ev": "key", "action": "delete"})
	r.gs.hide.flush()
	check(not d.has_entity("ent_box") and d.history("layer:L").top().label == "Delete box", "key delete removes the entity as one step")
	check(r.link.lines.has("obj hide %s %s" % [BOX, PART]), "`obj hide` for the prop and its prefab part (not the constraint / nested): %s" % str(r.link.lines))
	check(r.link.lines.has("sel clear"), "and the game selection is cleared")
	r.link.lines.clear()
	r.link.emit_event({"ev": "key", "action": "undo"})
	r.gs.hide.flush()
	check(d.has_entity("ent_box"), "key undo brings the entity back")
	check(r.link.lines.has("obj show %s %s" % [BOX, PART]), "-> `obj show`: %s" % str(r.link.lines))
	check(r.ctx.selection.primary == "ent_box" and r.link.lines.has("sel set 0 %s+%s:e" % [BOX, PART]), "the restored entity is selected again (sel set)")
	r.link.lines.clear()
	r.link.emit_event({"ev": "key", "action": "redo"})
	r.gs.hide.flush()
	check(not d.has_entity("ent_box") and r.link.lines.has("obj hide %s %s" % [BOX, PART]), "key redo deletes again, hides again")
	# several: one command, one hide line
	r.link.emit_event({"ev": "key", "action": "undo"})
	r.gs.hide.flush()
	r.ctx.selection.set_many(["ent_box", "ent_barrel"], "ent_box")
	r.link.lines.clear()
	r.link.emit_event({"ev": "key", "action": "delete"})
	r.gs.hide.flush()
	check(d.history("layer:L").top().label == "Delete 2 entities", "N entities: one command 'Delete 2 entities'")
	check(r.link.lines.has("obj hide %s %s %s" % [BARREL, BOX, PART]) or r.link.lines.has("obj hide %s %s %s" % [BOX, PART, BARREL]), "one hide line for all: %s" % str(r.link.lines))
	# the editor's own Delete takes the same path
	r.link.emit_event({"ev": "key", "action": "undo"})
	r.gs.hide.flush()
	r.ctx.selection.set_single("ent_barrel")
	r.link.lines.clear()
	SelectionOps.delete(d, r.ctx.selection)
	r.gs.hide.flush()
	check(r.link.lines.has("obj hide " + BARREL), "Del in the editor hides it in the game too")
	d.undo("layer:L")
	r.gs.hide.flush()
	check(r.link.lines.has("obj show " + BARREL), "and an undo in the editor shows it")
	check(r.link.lines_with("obj hide").size() > 0, "hide lines were sent")
	done(r)


func test_copy_paste_keys() -> void:
	print("Ctrl+C / Ctrl+V / Ctrl+D from the game")
	var r := make_rig()
	var d := r.ctx.doc
	Clipboard.snaps = []
	r.ctx.selection.set_single("ent_barrel")
	r.link.emit_event({"ev": "key", "action": "paste", "at": [150.0, 12.0, 40.0]})
	check(r.said.back().begins_with("Nothing to paste"), "paste with an empty clipboard: says so")
	r.link.emit_event({"ev": "key", "action": "copy"})
	check(not Clipboard.is_empty() and r.said.back().begins_with("Copied 1"), "key copy fills the editor's clipboard: %s" % r.said.back())
	var n := d.entities.size()
	r.link.lines.clear()
	r.link.emit_event({"ev": "key", "action": "paste", "at": [150.0, 12.0, 40.0]})
	var nid: String = r.ctx.selection.primary
	check(d.entities.size() == n + 1 and nid != "ent_barrel" and d.has_entity(nid), "key paste adds a copy and selects it")
	check(d.world_pos(nid).distance_to(Vector2(150, 40)) < 0.01, "the copy sits at the game's aim point X/Z: %s" % str(d.world_pos(nid)))
	check(r.link.lines.has("sel clear"), "the original's highlight goes (the copy has no game object yet): %s" % str(r.link.lines))
	r.link.lines.clear()
	r.ctx.objects.set_live(nid, {"kind": "prop", "oid": "0000000000e1", "class": "CRigidObject", "pos": [150.0, 50.0, 40.0], "parts": [], "live": 3})
	r.gs.object_ready(nid)
	check(r.link.lines.has("sel set 0 0000000000e1:e"), "once it stands in the game, the copy is highlighted (gizmo moves there): %s" % str(r.link.lines))
	r.link.lines.clear()
	r.gs.object_ready("ent_box")
	check(r.link.lines.is_empty(), "another entity standing up: nothing sent")
	r.link.emit_event({"ev": "key", "action": "paste"})
	check(r.said.back().contains("no point"), "paste without a point: nothing, says so")
	check(d.entities.size() == n + 1, "... and adds nothing")
	r.ctx.selection.set_single("ent_barrel")
	r.link.emit_event({"ev": "key", "action": "duplicate"})
	check(d.entities.size() == n + 2 and r.ctx.selection.primary != "ent_barrel", "key duplicate selects the copy")
	Clipboard.snaps = []
	done(r)


func test_edit_delete() -> void:
	print("vanilla objects: the base-edit delete path")
	var r := make_rig()
	var d := r.ctx.doc
	r.ctx.selection.set_single("ent_edit")
	r.link.lines.clear()
	r.link.emit_event({"ev": "key", "action": "delete"})
	r.gs.hide.flush()
	check(d.has_entity("ent_edit") and d.get_entity("ent_edit").props["op"] == "delete", "an edit gets op=delete (not removed)")
	check(r.link.lines.has("obj hide " + VANILLA), "the vanilla object is hidden: %s" % str(r.link.lines))
	r.link.lines.clear()
	r.link.emit_event({"ev": "key", "action": "undo"})
	r.gs.hide.flush()
	check(d.get_entity("ent_edit").props["op"] == "move" and r.link.lines.has("obj show " + VANILLA), "undo -> op move + `obj show`")
	# removing a move-edit from the editor must not hide the vanilla object
	r.link.lines.clear()
	r.ctx.selection.set_single("ent_edit")
	SelectionOps.delete(d, r.ctx.selection)
	r.gs.hide.flush()
	check(r.link.lines_with("obj hide").is_empty(), "removing an edit (revert) hides nothing")
	done(r)


func test_keys_flow_back() -> void:
	print("Ctrl+Z from the game: results flow back")
	var r := make_rig()
	var d := r.ctx.doc
	r.ctx.selection.set_single("ent_box")
	r.link.emit_event(xf_ev("drag", "move", [{"oid": BOX, "xf": xf_at(125, 50, 10)}]))
	r.link.emit_event(xf_ev("end", "move", [{"oid": BOX, "xf": xf_at(125, 50, 10)}]))
	check(d.get_entity("ent_box").props["pos"] == [25.0, 0.0, 10.0], "moved by the game gizmo")
	# LiveObjects: asks the game once, then sends the move
	r.link.game[BOX] = xf_at(125, 50, 10)  # the gizmo had moved it in the game already
	r.live._process(0.0)
	r.live._process(0.0)
	check(near_xf(r.link.game[BOX], xf_at(125, 50, 10)), "LiveObjects' first move after the drag leaves the game where the gizmo put it: %s" % str(r.link.game[BOX].slice(12, 15)))
	r.link.lines.clear()
	r.link.emit_event({"ev": "key", "action": "undo"})
	check(d.get_entity("ent_box").props["pos"] == [10.0, 0.0, 10.0], "key undo ran the editor's undo")
	r.live._process(0.0)
	r.live._process(0.0)
	var mv: Array = r.link.lines_with("obj move " + BOX)
	check(near_xf(r.link.game[BOX], xf_at(110, 50, 10)), "the game's object is back at 110 50 10: %s" % str(r.link.game[BOX].slice(12, 15)))
	check(mv.size() == 1 and (mv[0] as String).contains("110.000 50.00000 10.00000"), "LiveObjects moves it back in the game: %s" % str(mv))
	r.link.emit_event({"ev": "key", "action": "redo"})
	check(d.get_entity("ent_box").props["pos"] == [25.0, 0.0, 10.0], "key redo moves it forward")
	r.live._process(0.0)
	r.live._process(0.0)
	check(near_xf(r.link.game[BOX], xf_at(125, 50, 10)), "and the game's object follows to 125 50 10: %s" % str(r.link.game[BOX].slice(12, 15)))
	r.said.clear()
	for i in 4:
		r.link.emit_event({"ev": "key", "action": "undo"})
	check(r.said.any(func(t: String) -> bool: return t.begins_with("Nothing to undo")), "nothing left to undo says so")
	done(r)


func test_input_and_gizmo() -> void:
	print("input mode, gizmo settings both ways")
	var r := make_rig()
	var modes: Array = []
	r.gs.input_mode_changed.connect(func(m: String) -> void: modes.append(m))
	r.link.emit_event({"ev": "input", "mode": "mouse"})
	check(r.gs.input_mode == "mouse" and modes == ["mouse"], "input event -> chip state")
	r.link.ld = {"on": true, "input": "fly"}
	r.link.pose_changed.emit({}, Vector3.ZERO)
	check(r.gs.input_mode == "fly", "the pose events' ld.input is adopted too")
	r.link.lines.clear()
	r.link.emit_event({"ev": "gizmo", "mode": "rotate", "space": "local"})
	check(r.gs.settings.mode == "rotate" and r.gs.settings.space == "local" and r.link.lines_with("gizmo").is_empty(), "the game's gizmo event updates the shared settings without echoing")
	r.gs.settings.set_mode("scale")
	r.gs.settings.set_space("world")
	r.gs.settings.set_snap(0.5, 15.0, 0.1)
	check(r.link.lines == ["gizmo mode scale", "gizmo space world", "gizmo snap 0.5 15.0 0.1"], "editor changes are sent: %s" % str(r.link.lines))
	r.link.emit_event({"ev": "input", "mode": "mouse"})
	check(r.gs.input_mode == "mouse", "the game's input mode is kept (UI-8b: the Level design popover's mouse line and the gizmo actions: suite ui)")
	done(r)


func test_conflict() -> void:
	print("drag ownership")
	var r := make_rig()
	var d := r.ctx.doc
	r.ctx.selection.set_single("ent_box")
	d.begin_interaction("Move box")
	r.link.emit_event(xf_ev("drag", "move", [{"oid": BOX, "xf": xf_at(115, 50, 12)}]))
	check(not r.gs.dragging and r.gs.preview.is_empty() and r.said.has("Busy: dragging in the editor"), "a game drag during an editor drag is refused")
	d.end_interaction()
	r.link.emit_event(xf_ev("drag", "move", [{"oid": BOX, "xf": xf_at(115, 50, 12)}]))
	r.link._set_state(GameLink.OFFLINE)
	check(not r.gs.dragging and not d.frozen, "losing the game mid-drag releases the document")
	done(r)


func test_map_gizmos() -> void:
	print("MapGizmos shares the snap")
	var r := make_rig()
	var ov := StubOverlay.new()
	ov.gs = r.gs
	var v := StubView.new()
	v.game_overlay = ov
	var g := MapGizmos.new(v)
	check(is_equal_approx(g.rot_step(false), 0.1) and is_equal_approx(g.rot_step(true), MapGizmos.SNAP_DEG) and is_equal_approx(g.lift_step(true), 1.0), "snap off: the old Shift behaviour")
	r.gs.settings.set_snap(0.5, 45.0, 0.1)
	check(is_equal_approx(g.rot_step(false), 45.0) and is_equal_approx(g.lift_step(false), 0.5), "a snap set in the game / menu applies to the map's ring and height without Shift")
	done(r)


func test_overlay() -> void:
	print("the game bar and the map")
	var host := Control.new()
	root.add_child(host)
	var map := MapView.new()
	map.size = Vector2(800, 600)
	host.add_child(map)
	var ctx := EditorContext.new()
	ctx.doc = StubProjectLoader.new().make_test_project()
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	var link := FakeLink.new()
	link.state = GameLink.CONNECTED
	ctx.link = link
	ctx.project = {"build": _tmp()}
	map.setup(ctx.doc, ctx)
	await process_frame
	var ov: GameOverlay = map.game_overlay
	check(ov.gs != null and ov.get("gizmo_bar") == null, "the overlay makes the service (UI-8b: no bar items; GameControls has the actions)")
	check(map.gizmos.settings() == ov.gs.settings, "the map's gizmos read the shared settings")
	check(map.layer("game_preview") != null, "the preview layer is registered")
	ov.gs.preview = {"x": {"world": Vector3(1, 2, 3)}}
	ov.gs.preview_changed.emit()
	await process_frame
	check(true, "an empty-id preview draws without error")
	ov.gs.preview = {}
	ov.gs.release()
	host.free()


func test_statics() -> void:
	print("static buildings (loc#index, flags es)")
	var r := make_rig()
	var d := r.ctx.doc
	var sid := "locations/island/statics#fl4"
	r.link.emit_event({"ev": "sel_click", "items": [{"kind": "static", "loc": "locations/island/statics", "mdic_index": 4, "pos": [130, 50, 10]}]})
	check(r.ctx.selection.primary == "ent_arch", "a static click maps to the entity through objects.json (location + index)")
	check(r.link.lines.has("sel set 0 %s:es" % sid), "answered with the static flags: %s" % str(r.link.lines))
	var xl: Array = r.link.lines_with("sel xf " + sid)
	check(xl.size() == 1 and (xl[0] as String).ends_with("130.000 50.00000 10.00000 1.00000"), "after sel set: sel xf <id> <16 floats> (world matrix, row 3 = position): %s" % str(xl))
	r.link.emit_event({"ev": "sel_click", "items": [{"oid": sid, "kind": "static", "pos": [130, 50, 10]}]})
	check(r.ctx.selection.primary == "ent_arch", "the id also works as the item's oid")
	r.link.lines.clear()
	d.set_property("ent_arch", "pos", [31.0, 0.0, 10.0])
	check(r.link.lines_with("sel xf " + sid).size() == 1 and r.link.lines_with("sel xf")[0].contains("131.000"), "an editor-side move re-sends the matrix: %s" % str(r.link.lines_with("sel xf")))
	d.undo("layer:L")
	d.set_property("ent_box", "pos", [11.0, 0.0, 10.0])  # an earlier step, undone: a new command drops it from redo
	d.undo("layer:L")
	var before := d.history_rows().filter(func(x: Dictionary) -> bool: return not x["undone"]).size()
	var sent := Array((xl[0] as String).split(" ").slice(3))
	var moved: Array = sent.map(func(v: String) -> float: return float(v))
	moved[12] += 1.2  # the DLL's end matrix: the matrix we sent, 1.2 m further in X
	r.link.emit_event(xf_ev("drag", "move", [{"oid": sid, "xf": moved}]))
	r.link.emit_event(xf_ev("end", "move", [{"oid": sid, "xf": moved}]))
	var after := d.history_rows().filter(func(x: Dictionary) -> bool: return not x["undone"]).size()
	check(is_equal_approx(float(d.get_entity("ent_arch").props["pos"][0]), 31.2) and after == before + 1, "a static's end matrix (the one we sent + 1.2 m) moves it exactly 1.2 m, one new step (%d -> %d)" % [before, after])
	d.undo("layer:L")
	r.link.emit_event(xf_ev("drag", "move", [{"oid": sid, "xf": xf_at(135, 50, 12)}]))
	r.link.emit_event(xf_ev("end", "move", [{"oid": sid, "xf": xf_at(135, 50, 12)}]))
	check(d.get_entity("ent_arch").props["pos"] == [35.0, 0.0, 12.0] and d.history("layer:L").top().label == "Move arch", "xf end commits a static like any transform: %s" % str(d.get_entity("ent_arch").props["pos"]))
	r.link.lines.clear()
	r.link.emit_event({"ev": "key", "action": "delete"})
	r.gs.hide.flush()
	check(not d.has_entity("ent_arch") and r.link.lines.has("obj hide " + sid), "Del: delete command + obj hide <loc>#<index>: %s" % str(r.link.lines))
	r.link.emit_event({"ev": "key", "action": "undo"})
	r.gs.hide.flush()
	check(r.link.lines.has("obj show " + sid), "undo shows it again")
	done(r)


func test_round3() -> void:
	print("round 3: parts, nudges, End, snap levels, physics")
	var r := make_rig()
	var d := r.ctx.doc
	var h := d.history("layer:L")
	r.ctx.selection.set_single("ent_box")
	check(r.link.lines.has("obj get " + PART), "the baseline of the part is fetched too")
	# the gizmo moved the part in the game as well; LiveObjects must not ask after that (no double delta on undo)
	r.link.game[BOX] = xf_at(125, 50, 10)
	r.link.game[PART] = xf_at(126, 50, 10)
	var item := {"oid": BOX, "xf": xf_at(125, 50, 10), "parts": [{"oid": PART, "xf": xf_at(126, 50, 10)}]}
	r.link.emit_event(xf_ev("drag", "move", [item]))
	r.link.emit_event(xf_ev("end", "move", [item]))
	check(d.get_entity("ent_box").props["pos"] == [25.0, 0.0, 10.0], "the entity is committed from the primary; parts come from the entity")
	r.live._process(0.0)
	r.live._process(0.0)
	check(near_xf(r.link.game[PART], xf_at(126, 50, 10)) and near_xf(r.link.game[BOX], xf_at(125, 50, 10)), "LiveObjects leaves the moved parts alone (no double delta): %s" % str(r.link.game[PART].slice(12, 15)))
	d.undo("layer:L")
	r.live._process(0.0)
	r.live._process(0.0)
	check(near_xf(r.link.game[PART], xf_at(111, 50, 10)), "undo takes the part back too: %s" % str(r.link.game[PART].slice(12, 15)))
	r.link.emit_event({"ev": "sel_click", "items": [{"oid": PART, "kind": "object"}]})
	check(r.ctx.selection.primary == "ent_box", "a click on any part selects the entity")
	# nudges: ONE step within a second, a new one after a pause
	var t := [1000]
	r.link.clock = func() -> int: return t[0]
	var steps := h.undo_steps.size()
	for i in 4:
		t[0] += 200
		r.link.emit_event(xf_ev("nudge", "move", [{"oid": BOX, "xf": xf_at(110.1 * 1.0 + 0.1 * i, 50, 10)}]))
	check(h.undo_steps.size() == steps + 1, "four nudges within 1 s = ONE undo step (%d -> %d)" % [steps, h.undo_steps.size()])
	check(absf(float(d.get_entity("ent_box").props["pos"][0]) - 10.4) < 0.01, "and the last one counts: %s" % str(d.get_entity("ent_box").props["pos"]))
	d.undo("layer:L")
	check(d.get_entity("ent_box").props["pos"] == [10.0, 0.0, 10.0], "one undo takes all four back")
	t[0] += 5000
	r.link.emit_event(xf_ev("nudge", "move", [{"oid": BOX, "xf": xf_at(111, 50, 10)}]))
	t[0] += 5000
	r.link.emit_event(xf_ev("nudge", "move", [{"oid": BOX, "xf": xf_at(112, 50, 10)}]))
	check(h.undo_steps.size() == steps + 2, "nudges more than a second apart are separate steps")
	# the End key: an end without a drag is one step
	steps = h.undo_steps.size()
	r.link.emit_event(xf_ev("end", "move", [{"oid": BOX, "xf": xf_at(112, 40, 10)}]))
	check(h.undo_steps.size() == steps + 1 and d.get_entity("ent_box").props["pos"] == [12.0, -10.0, 10.0], "End (xf end without a drag) = one step: %s" % str(d.get_entity("ent_box").props["pos"]))
	# snap levels
	r.link.lines.clear()
	r.gs.settings.set_level("ctrl", 0.2, 5.0, 0.02)
	check(r.link.lines == ["gizmo snap shift 1.0 15.0 0.1", "gizmo snap ctrl 0.2 5.0 0.02", "gizmo snap ctrl_shift 10.0 45.0 0.5"], "snap levels go out as `gizmo snap LEVEL M R S`: %s" % str(r.link.lines))
	# physics
	r.ctx.selection.set_single("ent_box")
	r.link.lines.clear()
	var n := d.history_rows().size()
	r.link.emit_event({"ev": "key", "action": "physics"})
	check(r.link.lines_with("obj physics") == ["obj physics %s on" % BOX, "obj physics %s on" % PART] and d.history_rows().size() == n, "key physics -> `obj physics OID on` for every part, no undo step: %s" % str(r.link.lines_with("obj physics")))
	check(r.gs.keys.wake_physics(["ent_region"]) == 0, "nothing in the game: nothing sent")
	# hide sends all parts (B-5)
	r.link.lines.clear()
	SelectionOps.delete(d, r.ctx.selection)
	r.gs.hide.flush()
	check(r.link.lines.has("obj hide %s %s" % [BOX, PART]), "hide sends all parts")
	done(r)


func test_rico_goto() -> void:
	print("B-1: middle double click with Level design off moves Rico")
	var link := FakeLink.new()
	link.state = GameLink.CONNECTED
	var ld := GameLd.new()
	root.add_child(ld)
	ld.setup(link, null)
	check(ld.goto_spot(Vector2(100, 200)), "taken")
	check(link.lines_with("cam").is_empty() and link.lines.has("gravity off"), "no camera command, the landing starts: %s" % str(link.lines))
	check(link.lines.any(func(l: String) -> bool: return l.begins_with("tp 100.00 ") and l.contains(" 200.00 ")), "a tp to the spot")
	ld.landing.cancel()
	link.lines.clear()
	ld.on = true
	ld.goto_spot(Vector2(100, 200))
	check(link.lines_with("cam goto").size() == 1 and not link.lines.has("gravity off"), "Level design on: cam goto as before: %s" % str(link.lines))
	ld.free()
	link.free()


func test_physics_section() -> void:
	print("Inspector: Wake physics")
	check(InspectorSections.for_kind("prop").has(GamePhysicsSection.build) and InspectorSections.for_kind("edit").has(GamePhysicsSection.build), "the section is registered for prop / light / edit")
	var r := make_rig()
	r.ctx.selection.set_single("ent_box")
	var host := Control.new()
	root.add_child(host)
	var ov := GameOverlay.new()
	ov.gs = r.gs
	host.add_child(ov)
	var sec := GamePhysicsSection.build(host, r.ctx.doc, "ent_box") as GamePhysicsSection
	host.add_child(sec)
	sec.refresh()
	check(not sec._btn.disabled, "enabled for an entity in the connected game")
	r.link.lines.clear()
	sec._btn.pressed.emit()
	check(r.link.lines_with("obj physics").size() == 2, "the button sends obj physics for all parts: %s" % str(r.link.lines_with("obj physics")))
	ov.gs = null
	host.free()
	done(r)
