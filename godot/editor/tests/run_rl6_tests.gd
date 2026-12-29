extends SceneTree
## RL-6 tests, editor side (core/live_roads.gd "RL-6", core/point_edits.gd; report build/reports/rl6-handles.md §3): the game's road handles.
## Against the LT-4 stub link (answers like the DLL; game events are pushed through its socket, so GameLink parses them as from the game) and
## the LT-4 stub worker (the RL-5 feed's `roads` op). Checks: the selected road goes out as `rl handles <id> <world X Y Z ...> flags= closed=
## label=` (X / Z = Curves.world_points, junction points `j`), once per change, at most every HANDLES_MS during a map drag, `clear <old>` when
## another road is selected, `clear` when none, nothing more after a refusal; `rl_edit` gestures from the game become the map's own edits as ONE
## undo step each (move with the height kept, vertical, insert at the press with the mid height, extend at both ends, an end joining another
## road within GAME_SNAP_M and losing it again, remove with the minimum kept), the RL-5 feed previews them while they last and sends the final
## request at their end, cancel takes them back with no undo step, an editor interaction makes the game's gesture wait out, a lost end is
## committed by the next gesture, no `rl handles` during a game gesture and the result after it; a road click (`sel_click` kind road, its piece
## oid in objects.json) selects the road through GameSelection and its handles go out. A road that follows the ground has its points where the worker laid
## it (`heights`), others shown and points just put down included; an edit made while the round of the one before, a build or another gesture still runs
## shows at once, is never lost and never thrown back by an older answer (`seen`, previews beside a round, a round's overtaken pieces).
## Run (from workspace/godot/editor):  ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_rl6_tests.gd

const LT4 = preload("res://tests/run_lt4_tests.gd")
const TOKEN := "rl6-token"
const PIECE := "0123456789ab"
const S := "layer:ent_island"

var fails := 0
var checks := 0
var stub
var wk
var now_ms := 1000000
var lt: LiveTerrain
var lr: LiveRoads
var ctx: EditorContext
var doc: Document
var map: MapView
var origin: Vector2
var outd := ""
var said: Array = []
var handles_reply := {}
var w_region := false  # a final's ground goes as a ground region (3D-sculpted ground)
var w_pieces := false  # every reply has a piece file
var w_heights := false  # the worker says where the roads lie
var w_n := 0
var building := false
var old_mod := false  # the game's mod is from before `seen=` and `via=`
var live: LiveObjects
var gs: GameSelection


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/rl6/test")
	DirAccess.make_dir_recursive_absolute(d)
	return d


func W(x: float, z: float) -> Vector2:
	return origin + Vector2(x, z)


func pts_of(id: String) -> Array:
	return doc.get_prop(id, "points")


func until(cond: Callable, ms: int = 5000) -> bool:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		pump()
		if cond.call():
			return true
		await process_frame
	return false


func pump() -> void:
	stub.pump()
	ctx.link.poll()
	lt.tick(now_ms)
	lr.tick(now_ms)


func step(ms: int) -> void:
	now_ms += ms
	for i in 8:
		pump()
		await process_frame


## A game event, sent through the stub link's socket (GameLink reads it like one from the game).
func push(ev: Dictionary) -> void:
	for p in stub.peers:
		stub._send(p["peer"], ev)
	for i in 6:
		pump()
		await process_frame


func ev(phase: String, op: String, road: String, index: int, w: Vector2, y: float, drag: int, extra := {}) -> Dictionary:
	var e := {"ev": "rl_edit", "phase": phase, "op": op, "road": road, "index": index, "pos": [w.x, y, w.y], "ground": y - 0.05, "vertical": false,
		"drag": drag}
	e.merge(extra, true)
	return e


func handles_lines(prefix := "rl handles") -> Array:
	return stub.lines.filter(func(l: String) -> bool: return l.begins_with(prefix))


func roads_reqs(preview: bool) -> Array:
	return wk.ops("roads").filter(func(r: Dictionary) -> bool: return not r.has("warm") and bool(r["preview"]) == preview)


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	test_point_edits()
	await test_handles()
	await test_game_edits()
	await test_on_rock()
	await test_edit_during_round()
	await test_edit_during_build()
	await test_answers()
	await test_road_click()
	print("%d checks, %d failed" % [checks, fails])
	if gs != null:
		gs.release()
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


# --- the world ---------------------------------------------------------------------------------

func fresh() -> void:
	if map != null:
		map.queue_free()
	for n: Node in [lr, lt, live, ctx.link if ctx != null else null]:
		if n != null and is_instance_valid(n):
			n.queue_free()
	if gs != null:
		gs.release()
		gs = null
	lr = null
	lt = null
	live = null
	await process_frame
	doc = StubProjectLoader.new().make_test_project()
	doc.get_entity("ent_island").props["kind"] = "island"
	doc.remove_entity("ent_road1")
	origin = doc.world_pos("ent_island")
	doc.load_entity("road", "ra", "ent_island", {"name": "A", "pos": Vector2(0, 0), "closed": false, "segments": 1,
		"points": [[0.0, 10.0, 0.0], [100.0, 12.0, 0.0], [200.0, 14.0, 0.0]]})
	doc.load_entity("road", "rb", "ent_island", {"name": "B", "pos": Vector2(0, 0), "closed": false, "segments": 1,
		"points": [[200.0, 14.0, 100.0], [200.0, 14.0, 300.0], [400.0, 14.0, 300.0]]})
	doc.load_entity("road", "rc", "ent_island", {"name": "C", "pos": Vector2(0, 0), "closed": false, "segments": 1,
		"points": [[0.0, 10.0, 500.0], [100.0, 10.0, 500.0]]})
	doc.dirty = false
	map = MapView.new()
	map.size = Vector2(1200, 900)
	root.add_child(map)
	map.setup(doc)
	map.focus_rect(Rect2(W(-60, -60), Vector2(520, 620)))
	ctx = EditorContext.new()
	ctx.doc = doc
	ctx.tools = map.tools
	ctx.selection = map.selection
	stub = LT4.Stub.new()
	check(stub.start(), "stub link listening")
	var lf := _tmp().path_join("jc3mod_link.json")
	var f := FileAccess.open(lf, FileAccess.WRITE)
	f.store_string(JSON.stringify({"proto": 1, "port": stub.port, "token": TOKEN, "pid": 4444}))
	f.close()
	ctx.link = GameLink.new()
	ctx.link.link_file = lf
	ctx.link.retry_ms = 50
	root.add_child(ctx.link)
	outd = _tmp().path_join("out")
	DirAccess.make_dir_recursive_absolute(outd)
	lt = LiveTerrain.new()
	root.add_child(lt)
	lt.clock = func() -> int: return now_ms
	lt.setup(ctx)
	lt.dropzone = _tmp().path_join("dropzone")
	lt.out_dir = outd
	wk = LT4.StubWorker.new()
	lt.worker = wk
	wk.responder = _worker
	stub.responder = _game
	lr = LiveRoads.new()
	root.add_child(lr)
	lr.clock = func() -> int: return now_ms
	lr.setup(ctx, lt)
	lr.warm_enabled = false
	lt.building = func() -> bool: return building
	building = false
	w_region = false
	w_pieces = false
	w_heights = false
	said = []
	lr.message.connect(func(t: String) -> void: said.append(t))
	handles_reply = {}
	check(await until(func() -> bool: return ctx.link.is_connected_to_game()), "link up")
	check(await until(func() -> bool: return lr.dll == "ok"), "`rl status` answered")
	await step(10)


func _worker(req: Dictionary) -> Dictionary:
	if req["op"] != "roads":
		return {"ok": true}
	w_n += 1
	var rep := {"ok": true, "stroke": int(req.get("stroke", 0)), "pieces": null, "payloads": [], "issues": [], "settle": null, "ms": {"op": 1.0}, "sent": []}
	if w_heights:
		rep["heights"] = {}
		for e: Dictionary in req["entities"]:
			if (req["heights"] as Array).has(e["id"]):
				rep["heights"][e["id"]] = laid(e["props"]["points"])
	if w_pieces and not req.has("warm"):
		rep["pieces"] = outd.path_join("rlp_%d_%s.bin" % [w_n, "p" if req["preview"] else "f"])
		var f := FileAccess.open(rep["pieces"], FileAccess.WRITE)
		f.store_string("RLP1")
		f.close()
		rep["sent"] = (req["changed"] as Array).map(func(id: String) -> Dictionary: return {"oid": PIECE if id == "ra" else "0123456789" + id, "name": id})
	if w_region and not req["preview"]:
		rep["s3d_regions"] = [{"path": outd.path_join("reg.f32"), "cols": 2, "rows": 2, "x0": 0, "z0": 0, "step": 2, "key": "1"}]
	return rep


## The rock of the stub worker: 1000 m high, 1 m up every 10 m of local X, 1 m per 10 m of local Z; one point of the road's own between two of its points, 3 m higher.
func rock(x: float, z: float) -> float:
	return 1000.0 + x * 0.1 + z * 0.1


func laid(points: Array) -> Dictionary:
	var h := {"at": [], "y": [], "via": []}
	for i in points.size():
		var p: Array = points[i]
		h["at"].append([p[0], p[2]])
		h["y"].append(rock(p[0], p[2]))
		if i + 1 < points.size():
			var m := W((p[0] + points[i + 1][0]) * 0.5, (p[2] + points[i + 1][2]) * 0.5)
			h["via"].append([[m.x, rock(m.x - origin.x, m.y - origin.y) + 3.0, m.y]])
	return h


func _game(cmd: String) -> Dictionary:
	if cmd.begins_with("rl handles ") and old_mod and cmd.contains(" seen="):
		return {"ok": false, "error": "rl handles %s: unknown option 'seen=7' (flags= closed= ground= passive= snap= label=)" % cmd.split(" ")[2]}
	if cmd.begins_with("rl handles ") and not handles_reply.is_empty():
		return handles_reply
	if cmd.begins_with("rl handles "):
		return {"ok": true, "road": cmd.split(" ")[2], "n": 3, "roads": 1, "deferred": false}
	return {"ok": true}


# --- PointEdits (core, no view) ------------------------------------------------------------------

func test_point_edits() -> void:
	print("PointEdits")
	var d := StubProjectLoader.new().make_test_project()
	d.load_entity("road", "pa", "ent_island", {"name": "PA", "pos": Vector2(0, 0), "closed": false, "segments": 1,
		"points": [[0.0, 10.0, 0.0], [100.0, 12.0, 0.0]]})
	var o := d.world_pos("ent_island")
	PointEdits.insert(d, "pa", 1, o + Vector2(50, 5))
	var p: Array = d.get_prop("pa", "points")
	check(p.size() == 3 and is_equal_approx(float(p[1][1]), 11.0) and is_equal_approx(float(p[1][0]), 50.0) and is_equal_approx(float(p[1][2]), 5.0),
		"insert: the new point at the world X/Z, the mid height (%s)" % str(p[1]))
	check(PointEdits.extend(d, "pa", false, o + Vector2(150, 0)) == 3 and is_equal_approx(float(d.get_prop("pa", "points")[3][1]), 12.0),
		"extend at the end: index 3, the end's height")
	check(PointEdits.extend(d, "pa", true, o + Vector2(-50, 0)) == 0 and is_equal_approx(float(d.get_prop("pa", "points")[0][0]), -50.0), "extend at the start: index 0")
	check(PointEdits.move(d, "pa", 2, o + Vector2(60, 9)) and is_equal_approx(float(d.get_prop("pa", "points")[2][1]), 11.0), "move: the height kept")
	var y0 := (d.world_xf3("pa")[0] as Vector3).y
	check(PointEdits.move(d, "pa", 2, o + Vector2(60, 9), y0 + 30.0) and is_equal_approx(float(d.get_prop("pa", "points")[2][1]), 30.0), "move with a world height")
	check(PointEdits.remove(d, "pa", 2) and (d.get_prop("pa", "points") as Array).size() == 4, "remove")
	check(not PointEdits.move(d, "pa", 9, o), "move out of range: no edit")
	d.load_entity("road", "pb", "ent_island", {"name": "PB", "pos": Vector2(0, 0), "closed": false, "segments": 1,
		"points": [[0.0, 10.0, 0.0], [100.0, 12.0, 0.0]]})
	check(not PointEdits.remove(d, "pb", 0), "a 2-point road keeps its points (PointEdits.min_points %d)" % PointEdits.min_points(d, "pb"))
	# a joined point: the ends joined onto it come with it; unjoin drops the join, the points stay
	d.load_entity("road", "pc", "ent_island", {"name": "PC", "pos": Vector2(0, 0), "closed": false, "segments": 1,
		"points": [[0.0, 10.0, 50.0], [100.0, 12.0, 50.0]], "junctions": [{"at": "end", "to": {"road": "PB", "point": 0}}]})
	check(Junctions.joined_points(d, "pb").has(0) and not Junctions.joined_points(d, "pb").has(1) and Junctions.joined_points(d, "pc").has(1), "joined points: the target's and the end's")
	check(PointEdits.move(d, "pb", 0, o + Vector2(7, 8)), "move the joined point")
	var pc: Array = d.get_prop("pc", "points")
	check(is_equal_approx(float(pc[1][0]), 7.0) and is_equal_approx(float(pc[1][2]), 8.0) and is_equal_approx(float(pc[1][1]), 12.0) and is_equal_approx(float(pc[0][0]), 0.0),
		"the end joined onto it comes along, its own height kept, its other points stay (%s)" % str(pc))
	PointEdits.move(d, "pb", 0, o + Vector2(9, 9), y0 + 40.0)
	check(is_equal_approx(float(d.get_prop("pc", "points")[1][1]), 40.0), "a height drag of the joined point lifts the joined end too")
	PointEdits.move(d, "pb", 1, o + Vector2(300, 9))
	check(is_equal_approx(float(d.get_prop("pc", "points")[1][0]), 9.0), "another point of that road moves nothing else")
	check(PointEdits.unjoin(d, "pb", 0) and Junctions.entries(d, "pc").is_empty() and is_equal_approx(float(d.get_prop("pc", "points")[1][0]), 9.0), "unjoin at the target: the row goes, the points stay")
	check(not PointEdits.unjoin(d, "pb", 0), "no join there any more")
	PointEdits.move(d, "pb", 0, o + Vector2(20, 20))
	check(is_equal_approx(float(d.get_prop("pc", "points")[1][0]), 9.0), "after that the end stays behind")
	d.set_property("pc", "junctions", [{"at": "end", "to": {"road": "PB", "point": 0}}])
	check(PointEdits.unjoin(d, "pc", 1) and Junctions.entries(d, "pc").is_empty(), "unjoin at the joined end")


# --- handles: the selected road goes to the game ---------------------------------------------------

func test_handles() -> void:
	print("handles")
	await fresh()
	check(handles_lines() == ["rl handles clear"], "a new link: the handles of a session before go; nothing selected: nothing else")
	ctx.selection.set_single("ra")
	await step(10)
	var ls := handles_lines("rl handles ra ")
	check(ls.size() == 1, "selecting road A sends its handles once (%d)" % ls.size())
	var line: String = ls[0] if not ls.is_empty() else ""
	var words := line.split(" ")
	var wp := Curves.world_points(doc, "ra")
	var y0 := (doc.world_xf3("ra")[0] as Vector3).y
	var ok := words.size() == 3 + 9 + 1 + 4 and words[12] == "seen=0"
	for i in 3:
		ok = ok and absf(float(words[3 + 3 * i]) - wp[i].x) < 0.001 and absf(float(words[5 + 3 * i]) - wp[i].y) < 0.001
		ok = ok and absf(float(words[4 + 3 * i]) - (y0 + [10.0, 12.0, 14.0][i])) < 0.001
	check(ok, "world X / Z = Curves.world_points, Y = the frame's height + the point's (%s)" % line)
	check(line.ends_with(" flags=--- closed=0 snap=4.0 label=A"), "flags, closed, the snap radius of an open road, label")
	await step(200)
	check(handles_lines("rl handles ra ").size() == 1, "no change: not sent again")
	doc.set_property("ra", "junctions", [{"at": "end", "to": {"road": "B", "point": 0}}])
	await step(10)
	ls = handles_lines("rl handles ra ")
	check(ls.size() == 2 and (ls[1] as String).contains("flags=--j "), "a junction row on the end: flag j, sent at once after the change")
	doc.set_property("ra", "junctions", Absent.instance)
	await step(10)
	# incident F1 (rl6-handles.md §13): a road that follows the ground says so (the game then offers no height drag on it)
	doc.set_property("ra", "terrain", "follow")
	await step(10)
	ls = handles_lines("rl handles ra ")
	check(not ls.is_empty() and (ls[-1] as String).ends_with(" closed=0 ground=1 snap=4.0 label=A"), "a follow road: ground=1 before the label (%s)" % (ls[-1] if not ls.is_empty() else ""))
	doc.set_property("ra", "terrain", "graded")
	await step(10)
	ls = handles_lines("rl handles ra ")
	check(not ls.is_empty() and not (ls[-1] as String).contains("ground="), "a graded road: no ground option")
	doc.set_property("ra", "terrain", Absent.instance)
	await step(10)
	# a map drag (an editor interaction): at most every HANDLES_MS
	var n0 := handles_lines("rl handles ra ").size()
	doc.begin_interaction("drag")
	for k in 10:
		var p: Array = pts_of("ra").duplicate()
		p[1] = [100.0, 12.0, float(k + 1)]
		doc.set_property("ra", "points", p)
		await step(30)
	var during := handles_lines("rl handles ra ").size() - n0
	doc.end_interaction()
	await step(10)
	var last: String = handles_lines("rl handles ra ").back()
	check(during >= 2 and during <= 4, "a map drag of 300 ms sends the handles 2..4 times (%d), not per change" % during)
	check(last.contains(" %.3f %.3f %.3f " % [wp[1].x, y0 + 12.0, wp[1].y + 10.0]), "the release sends the final points")
	# another road, then none
	ctx.selection.set_single("rb")
	await step(10)
	var i_clear: int = stub.lines.find("rl handles clear ra")
	var i_rb := -1
	for i in stub.lines.size():
		if (stub.lines[i] as String).begins_with("rl handles rb "):
			i_rb = i
	check(i_clear >= 0 and i_rb > i_clear, "another road: `rl handles clear ra`, then road B's handles")
	ctx.selection.clear()
	await step(10)
	check(stub.lines.back() == "rl handles clear", "nothing selected: `rl handles clear`")
	ctx.selection.set_single("ent_island")
	await step(10)
	check(stub.lines.back() == "rl handles clear", "a layer selected: no handles (nothing sent)")
	# the other roads near the game camera are shown too (what an end can join), not editable; what leaves the area is cleared
	var b0 := Curves.world_points(doc, "rb")[0]
	ctx.link.camera = {"pos": [b0.x, 100.0, b0.y]}
	ctx.selection.set_single("ra")
	await step(10)
	var bl := handles_lines("rl handles rb ")
	check(not bl.is_empty() and (bl[-1] as String).contains(" passive=1 label=B") and not (bl[-1] as String).contains("snap="), "another road near the camera goes out passive, without a snap radius (%s)" % (bl[-1] if not bl.is_empty() else ""))
	var n_rb := bl.size()
	await step(200)
	check(handles_lines("rl handles rb ").size() == n_rb, "no change: not sent again")
	doc.set_property("rb", "name", "B2")
	await step(10)
	bl = handles_lines("rl handles rb ")
	check(bl.size() == n_rb + 1 and (bl[-1] as String).ends_with("label=B2"), "a change of the other road goes out")
	ctx.link.camera = {"pos": [b0.x + 90000.0, 100.0, b0.y]}
	await step(10)
	check(handles_lines("rl handles clear rb").size() == 1, "far away: cleared in the game")
	# the game's warning: the refusal in the worker's words at the point it names, the point red; gone with the refusal
	lr.settle_why = "the road network is refused: road A: its end at (%d, %d) is 17 m from road B" % [Curves.world_points(doc, "ra")[2].x, Curves.world_points(doc, "ra")[2].y]
	lr._refused_ids = ["ra"]
	lr._handles_soon()
	await step(10)
	var wl := handles_lines("rl handles warn ra ")
	check(wl.size() == 1 and (wl[0] as String).contains(" error ") and (wl[0] as String).contains("Road refused: the road network is refused: road A"), "a refused road: the warning goes to the game (%s)" % (wl[0] if not wl.is_empty() else ""))
	ls = handles_lines("rl handles ra ")
	check(not ls.is_empty() and (ls[-1] as String).contains("flags=--x "), "the point it names is red (flag x)")
	await step(200)
	check(handles_lines("rl handles warn ra ").size() == 1, "no change: not sent again")
	lr._refused_ids = ["rb"]
	lr._handles_soon()
	await step(10)
	check(handles_lines("rl handles warn ra").size() == 2 and handles_lines("rl handles warn ra").back() == "rl handles warn ra", "a refusal of another road: cleared")
	lr.settle_why = ""
	lr._refused_ids = []
	ctx.link.camera = {}
	ctx.selection.set_single("ent_island")  # (as before this block: a layer, so that selecting the road below sends its line again)
	await step(10)
	# a refusal stops it for the session
	handles_reply = {"ok": false, "error": "live roads are off: set [live_roads] enabled=1 in jc3mod.ini"}
	ctx.selection.set_single("ra")
	await step(10)
	check(lr.handles_off != "" and said.any(func(t: String) -> bool: return t.contains("no road handles")), "a refusal is said once")
	var c0 := handles_lines().size()
	ctx.selection.set_single("rb")
	await step(10)
	check(handles_lines().size() == c0, "after a refusal nothing more is sent this session")


# --- game gestures -> the document ---------------------------------------------------------------

func test_game_edits() -> void:
	print("game edits")
	await fresh()
	ctx.selection.set_single("ra")
	await step(10)
	var y0 := (doc.world_xf3("ra")[0] as Vector3).y
	var before: Array = pts_of("ra").duplicate(true)
	var h0 := handles_lines().size()
	var pv0 := roads_reqs(true).size()
	var fn0 := roads_reqs(false).size()
	# move: the height kept
	await push(ev("drag", "move", "ra", 1, W(100, 20), 999.0, 1))
	check(doc.in_interaction() and lr.game_dragging(), "the first drag event opens one Document interaction")
	check(is_equal_approx(float(pts_of("ra")[1][2]), 20.0) and is_equal_approx(float(pts_of("ra")[1][1]), 12.0), "the point moved on X / Z, its height kept")
	await step(120)
	await push(ev("drag", "move", "ra", 1, W(100, 30), 999.0, 1))
	await step(120)
	check(roads_reqs(true).size() > pv0, "the RL-5 feed previews the road while the game drags it (%d)" % (roads_reqs(true).size() - pv0))
	check(handles_lines().size() == h0, "no `rl handles` during the game's gesture (the game draws it itself)")
	await push(ev("end", "move", "ra", 1, W(100, 35), 999.0, 1))
	await step(10)
	check(not doc.in_interaction() and not lr.game_dragging() and is_equal_approx(float(pts_of("ra")[1][2]), 35.0), "end: the last position, the interaction closed")
	check(doc.undo_label(S).begins_with("Undo Move point"), "one undo step: %s" % doc.undo_label(S))
	check(roads_reqs(false).size() > fn0, "the end sends the final request")
	check(handles_lines().size() == h0 + 1, "after the gesture the game gets the committed points once")
	doc.undo(S)
	check(Schemas.same(pts_of("ra"), before), "one undo puts the point back")
	doc.redo(S)
	doc.undo(S)
	# vertical
	await push(ev("end", "move", "ra", 1, W(100, 0), y0 + 25.0, 2, {"vertical": true}))
	check(is_equal_approx(float(pts_of("ra")[1][1]), 25.0), "vertical: the height from the game (%s)" % str(pts_of("ra")[1]))
	doc.undo(S)
	# insert with a drag
	await push(ev("drag", "insert", "ra", 1, W(50, 5), y0 + 99.0, 3))
	check(pts_of("ra").size() == 4 and is_equal_approx(float(pts_of("ra")[1][1]), 11.0) and is_equal_approx(float(pts_of("ra")[1][2]), 5.0),
		"insert: a new point 1 at the press, the mid height")
	await push(ev("drag", "insert", "ra", 1, W(50, 12), y0 + 99.0, 3))
	await push(ev("end", "insert", "ra", 1, W(55, 15), y0 + 99.0, 3))
	check(pts_of("ra").size() == 4 and is_equal_approx(float(pts_of("ra")[1][0]), 55.0) and is_equal_approx(float(pts_of("ra")[1][2]), 15.0),
		"the drag moves the new point; end keeps it")
	doc.undo(S)
	check(Schemas.same(pts_of("ra"), before), "one undo removes the inserted point")
	# extend at both ends
	await push(ev("end", "extend", "ra", 3, W(260, 0), 0.0, 4, {"at": "end"}))
	check(pts_of("ra").size() == 4 and is_equal_approx(float(pts_of("ra")[3][0]), 260.0) and is_equal_approx(float(pts_of("ra")[3][1]), 14.0),
		"extend at the end: appended, the end's height")
	doc.undo(S)
	await push(ev("end", "extend", "ra", 0, W(-60, 0), 0.0, 5, {"at": "start"}))
	check(pts_of("ra").size() == 4 and is_equal_approx(float(pts_of("ra")[0][0]), -60.0), "extend at the start: a new point 0")
	doc.undo(S)
	# an end lands on road B's first point within GAME_SNAP_M: joined; dragged away: the join goes
	await push(ev("drag", "move", "ra", 2, W(202.0, 98.0), 0.0, 6))
	check(is_equal_approx(float(pts_of("ra")[2][0]), 200.0) and is_equal_approx(float(pts_of("ra")[2][2]), 100.0) and
		Junctions.entries(doc, "ra").size() == 1, "an end within %.0f m of road B's point lands on it and joins it" % LiveRoads.GAME_SNAP_M)
	await push(ev("end", "move", "ra", 2, W(200.0, 60.0), 0.0, 6))
	check(Junctions.entries(doc, "ra").is_empty() and is_equal_approx(float(pts_of("ra")[2][2]), 60.0), "dragged away again: the join is dropped")
	doc.undo(S)
	check(Schemas.same(pts_of("ra"), before) and Junctions.entries(doc, "ra").is_empty(), "the whole gesture is one undo step")
	# remove, and the minimum
	doc.set_property("ra", "junctions", [{"at": "end", "to": {"road": "B", "point": 0}}])
	await push(ev("end", "unjoin", "ra", (doc.get_prop("ra", "points") as Array).size() - 1, W(100, 0), 0.0, 77))
	check(Junctions.entries(doc, "ra").is_empty(), "a double click in the game on the joined point: the join goes")
	await push(ev("end", "remove", "ra", 1, W(100, 0), 0.0, 7))
	check(pts_of("ra").size() == 2, "remove: point 1 gone in one step")
	doc.undo(S)
	said.clear()
	await push(ev("end", "remove", "rc", 0, W(0, 500), 0.0, 8))
	check(pts_of("rc").size() == 2 and said.any(func(t: String) -> bool: return t.contains("keeps at least")), "a 2-point road keeps its points (said)")
	# cancel
	var hist := doc.undo_label(S)
	await push(ev("drag", "move", "ra", 1, W(100, 40), 0.0, 9))
	await push(ev("cancel", "move", "ra", 1, W(100, 0), 0.0, 9))
	check(not doc.in_interaction() and Schemas.same(pts_of("ra"), before), "cancel: the point back, the interaction gone")
	check(hist == doc.undo_label(S), "cancel records no undo step (%s)" % doc.undo_label(S))
	# busy: an editor interaction is open
	said.clear()
	doc.begin_interaction("map drag")
	await push(ev("drag", "move", "ra", 1, W(100, 40), 0.0, 10))
	check(Schemas.same(pts_of("ra"), before) and said.any(func(t: String) -> bool: return t.contains("Busy")), "a game gesture during an editor drag is not made (said)")
	doc.end_interaction()
	# a gesture whose end never came is kept when the next one starts
	await push(ev("drag", "move", "ra", 1, W(100, 44), 0.0, 11))
	await push(ev("drag", "move", "ra", 0, W(0, 4), 0.0, 12))
	check(is_equal_approx(float(pts_of("ra")[1][2]), 44.0) and lr.game_dragging(), "a new gesture keeps the open one's edit and starts its own")
	await push(ev("end", "move", "ra", 0, W(0, 4), 0.0, 12))
	doc.undo(S)
	doc.undo(S)
	check(Schemas.same(pts_of("ra"), before), "each gesture is its own undo step")
	# junk
	check(not lr.game_edit({"ev": "rl_edit", "phase": "drag", "op": "move", "road": "nope", "index": 0, "pos": [0, 0, 0], "drag": 99}), "an unknown road: nothing")
	check(not lr.game_edit({"ev": "rl_edit", "phase": "drag", "op": "move", "road": "ra", "index": 7, "pos": [0, 0, 0], "drag": 98}) and not doc.in_interaction(),
		"a point out of range: nothing, no interaction left open")
	check(not lr.game_edit({"ev": "rl_edit", "phase": "drag", "op": "move", "road": "ra", "index": 0, "pos": "x", "drag": 97}), "a bad pos: nothing")
	# Live roads off: the edit is still made (the game's handles are an editing tool), nothing previewed
	lr.set_enabled(false)
	var pv1 := roads_reqs(true).size()
	await push(ev("drag", "move", "ra", 1, W(100, 50), 0.0, 13))
	await step(150)
	await push(ev("end", "move", "ra", 1, W(100, 50), 0.0, 13))
	check(is_equal_approx(float(pts_of("ra")[1][2]), 50.0) and roads_reqs(true).size() == pv1, "with Live roads off the edit is made, nothing previewed")
	lr.set_enabled(true)
	check(lr.game_edits >= 9, "game_edits counts the gestures (%d)" % lr.game_edits)


# --- a road on sculpted rock: its points lie where the road lies ---------------------------------

## The heights of the points in a line of `rl handles`.
func ys(line: String) -> Array:
	var out: Array = []
	var words := line.split(" ")
	for k in range(4, words.size(), 3):
		if words[k - 1].contains("="):
			break
		out.append(snappedf(float(words[k]), 0.01))
	return out


func last_line(id: String) -> String:
	var ls := handles_lines("rl handles %s " % id)
	return ls.back() if not ls.is_empty() else ""


func warms() -> Array:
	return wk.ops("roads").filter(func(r: Dictionary) -> bool: return r.has("warm"))


func test_on_rock() -> void:
	print("points on the rock the road lies on")
	await fresh()
	w_heights = true
	lr.warm_enabled = true
	for id: String in ["ra", "rb"]:
		doc.set_property(id, "terrain", "follow")
	await step(1000)
	var b0 := Curves.world_points(doc, "rb")[0]
	ctx.link.camera = {"pos": [b0.x, 1000.0, b0.y]}
	ctx.selection.set_single("ra")
	await step(10)
	await step(200)
	check(ys(last_line("ra")) == [1000.0, 1010.0, 1020.0], "the selected road's points are on the rock, not at the document's 10 to 14 m (%s)" % last_line("ra"))
	var m := W(50, 0)
	check(last_line("ra").contains(" via=0:%.2f,1008.00,%.2f;1:" % [m.x, m.y]), "...and the line between them runs as the road does")
	check(ys(last_line("rb")) == [1030.0, 1050.0, 1070.0], "so are the points of the other road shown there (%s)" % last_line("rb"))
	var n := warms().size()
	await step(500)
	await step(500)
	check(warms().size() == n and n <= 2, "asked once, not again and again (%d)" % n)
	# a point put down in the game keeps the height the cursor showed, before the worker has said anything
	wk.hold = true
	await push(ev("drag", "move", "ra", 1, W(100, 20), 1055.0, 1, {"ground": 1055.0}))
	await push(ev("end", "move", "ra", 1, W(100, 40), 1056.5, 1, {"ground": 1056.5}))
	await step(10)
	check(ys(last_line("ra")) == [1000.0, 1056.5, 1020.0] and last_line("ra").contains("seen=1 "), "let go: the point stays on the rock under the cursor (%s)" % last_line("ra"))
	check(not last_line("ra").contains("via="), "its two stretches are straight until the worker has laid them")
	await push(ev("end", "extend", "ra", 3, W(260, 0), 1031.0, 2, {"at": "end", "ground": 1031.0}))
	await step(10)
	check(ys(last_line("ra")) == [1000.0, 1056.5, 1020.0, 1031.0], "a point added with +: the same (%s)" % last_line("ra"))
	check(is_equal_approx(float(pts_of("ra")[1][1]), 12.0), "the document keeps its own heights")
	lr._take_heights({"heights": {"ra": laid([[0.0, 10.0, 0.0], [100.0, 12.0, 20.0], [200.0, 14.0, 0.0]])}})
	await step(10)
	check(ys(last_line("ra")) == [1000.0, 1056.5, 1020.0, 1031.0], "an answer to an older state does not move the points put down since (%s)" % last_line("ra"))
	wk.hold = false
	await step(1000)
	await step(200)
	check(ys(last_line("ra")) == [1000.0, 1014.0, 1020.0, 1026.0], "then every point is where the worker laid the road (%s)" % last_line("ra"))
	# an edit on the map: no height from the game; between its neighbours until the worker answers
	wk.hold = true
	PointEdits.insert(doc, "ra", 1, W(50, 20))
	await step(10)
	check(ys(last_line("ra")) == [1000.0, 1007.0, 1014.0, 1020.0, 1026.0], "a point inserted on the map lies between its neighbours meanwhile (%s)" % last_line("ra"))
	wk.hold = false
	await step(1000)
	# an end that joins the other road's point lies on that point
	wk.hold = true
	await push(ev("end", "move", "ra", 4, W(202.0, 98.0), 999.0, 3, {"ground": 999.0}))
	await step(10)
	check(Junctions.entries(doc, "ra").size() == 1 and ys(last_line("ra"))[4] == 1030.0, "a joined end lies on the point it joins (%s)" % last_line("ra"))
	wk.hold = false
	await step(1000)
	# the road moved as a whole: what was known of its place says nothing any more
	check(not lr._laid_of("ra").is_empty(), "its place is known")
	doc.set_property("ra", "pos", Vector2(4, 0))
	check(lr._laid_of("ra").is_empty(), "the frame moved: the old heights are not used")
	# nothing known (Live roads off, no worker): the document's heights, and the one point put down where the cursor was
	await fresh()
	lr.set_enabled(false)
	doc.set_property("ra", "terrain", "follow")
	ctx.selection.set_single("ra")
	await step(10)
	await push(ev("end", "move", "ra", 1, W(100, 40), 1056.5, 1, {"ground": 1056.5}))
	await step(10)
	check(ys(last_line("ra")) == [10.0, 1056.5, 14.0], "without the worker the other points stay (%s)" % last_line("ra"))


# --- edits while something else runs ---------------------------------------------------------------

## Road A's first drag, its final round now waits for the game (the ground region of a sculpted patch: seconds).
func round_in_game() -> void:
	await fresh()
	w_region = true
	w_pieces = true
	ctx.selection.set_single("ra")
	await step(10)
	stub.slow = "s3d ground_region"
	await push(ev("end", "move", "ra", 0, W(0, 10), 10.0, 1))
	await step(400)
	check(stub.waiting.size() == 1 and lr._final_busy and handles_lines("rl handles ra ").back().contains("seen=1 "), "the first drag's round waits for the game's ground")


func sets(kind: String) -> Array:
	return stub.lines.filter(func(l: String) -> bool: return l.begins_with("rl set ") and l.ends_with("_%s.bin" % kind))


## The points of the last `roads` request with road A in it.
func asked_points(preview: bool) -> Array:
	var r: Dictionary = roads_reqs(preview).back()
	for e: Dictionary in r["entities"]:
		if e["id"] == "ra":
			return e["props"]["points"]
	return []


## `edit` was made while the round waited: it shows before the round is over, and is what is left at the end.
func check_beside_round(what: String, pv0: int) -> void:
	await step(200)
	check(roads_reqs(true).size() > pv0 and Schemas.same(asked_points(true), pts_of("ra")), "%s: previewed at once, as it is now, while the round still runs" % what)
	check(sets("p").size() > 0 and sets("f").is_empty() and stub.waiting.size() == 1, "%s: the game shows it before the older round is over" % what)
	var n_sets := sets("p").size()
	var fn0 := roads_reqs(false).size()
	var acks: int = wk.ops("ack").size()
	stub.answer_slow({"ok": true, "held": [], "meshed": []})
	await step(10)
	await step(10)
	check(wk.ops("ack").slice(acks).any(func(r: Dictionary) -> bool: return r.get("oids") == [PIECE] and not r["ok"]), "%s: the older round's pieces are not sent, the worker hears it" % what)
	await step(400)
	check(roads_reqs(false).size() == fn0 + 1 and Schemas.same(asked_points(false), pts_of("ra")), "%s: the next final has it" % what)
	check(sets("f").size() == 1 and sets("p").size() == n_sets, "%s: only its pieces go to the game" % what)
	check(not lr._final_busy and lr.dirty.is_empty(), "%s: nothing is left over" % what)


func test_edit_during_round() -> void:
	print("edits while the round of the one before runs")
	await round_in_game()
	var pv0 := roads_reqs(true).size()
	await push(ev("drag", "move", "ra", 1, W(100, 20), 12.0, 2))
	await step(200)
	check(roads_reqs(true).size() > pv0, "a second drag previews while the round runs")
	await push(ev("end", "move", "ra", 1, W(100, 60), 12.0, 2))
	await step(10)
	check(last_line("ra").contains("seen=2 ") and last_line("ra").contains(" %.3f 12.000 %.3f " % [W(100, 60).x, W(100, 60).y]), "let go: the game gets the point where it was left (%s)" % last_line("ra"))
	await check_beside_round("a drag", pv0)
	await round_in_game()
	pv0 = roads_reqs(true).size()
	await push(ev("end", "remove", "ra", 1, W(100, 0), 0.0, 2))
	check(pts_of("ra").size() == 2, "a point is deleted meanwhile")
	await check_beside_round("a deleted point", pv0)
	await round_in_game()
	pv0 = roads_reqs(true).size()
	await push(ev("end", "insert", "ra", 1, W(50, 30), 0.0, 2))
	await push(ev("end", "extend", "ra", 4, W(260, 0), 0.0, 3, {"at": "end"}))
	check(pts_of("ra").size() == 5, "points are added meanwhile")
	await check_beside_round("added points", pv0)
	await round_in_game()
	pv0 = roads_reqs(true).size()
	doc.undo(S)
	await check_beside_round("an undo", pv0)
	# another road meanwhile: nothing of the round is older than what the game shows
	await round_in_game()
	await push(ev("end", "move", "rb", 0, W(200, 130), 0.0, 2))
	await step(200)
	stub.answer_slow({"ok": true, "held": [], "meshed": []})
	await step(400)
	check(sets("p").size() == 1 and sets("f").size() == 2 and lr.dirty.is_empty(), "an edit of another road does not hold the round's pieces up")
	# two quick drags, one right after the other (no time for anything between them)
	await fresh()
	w_pieces = true
	ctx.selection.set_single("ra")
	await step(10)
	await push(ev("drag", "move", "ra", 1, W(100, 10), 0.0, 1))
	await push(ev("end", "move", "ra", 1, W(100, 15), 0.0, 1))
	await push(ev("drag", "move", "ra", 2, W(200, 10), 0.0, 2))
	var h := handles_lines().size()
	await step(200)
	check(handles_lines().size() == h, "no line of the first goes out into the second")
	await push(ev("end", "move", "ra", 2, W(200, 25), 0.0, 2))
	await step(400)
	check(is_equal_approx(float(pts_of("ra")[1][2]), 15.0) and is_equal_approx(float(pts_of("ra")[2][2]), 25.0) and last_line("ra").contains("seen=2 "), "two quick drags: both points are where they were left")
	check(Schemas.same(asked_points(false), pts_of("ra")), "and the last final has both")


func test_edit_during_build() -> void:
	print("edits while a build replaces the game's files")
	await fresh()
	w_pieces = true
	ctx.selection.set_single("ra")
	await step(10)
	await push(ev("drag", "move", "ra", 1, W(100, 10), 0.0, 1))
	await step(200)
	building = true
	await step(10)
	var n: int = wk.ops("roads").size()
	await push(ev("drag", "move", "ra", 1, W(100, 30), 0.0, 1))
	await step(200)
	await push(ev("end", "move", "ra", 1, W(100, 40), 0.0, 1))
	await step(200)
	check(is_equal_approx(float(pts_of("ra")[1][2]), 40.0) and last_line("ra").contains("seen=1 ") and last_line("ra").contains(" %.3f " % W(100, 40).y),
		"a drag that runs when a build begins goes on: the point stays where it was left")
	await push(ev("end", "remove", "ra", 0, W(0, 0), 0.0, 2))
	await push(ev("drag", "move", "ra", 1, W(200, 5), 0.0, 3))
	await step(200)
	check(wk.ops("roads").size() == n and lr.state() == "held", "meanwhile nothing maps the build's files, the chip says that it waits")
	building = false
	await step(200)
	check(wk.ops("roads").size() > n and lr.game_dragging(), "a drag that runs when the build is over goes on and shows")
	await push(ev("end", "move", "ra", 1, W(200, 50), 0.0, 3))
	await step(400)
	check(Schemas.same(asked_points(false), pts_of("ra")) and pts_of("ra").size() == 2 and is_equal_approx(float(pts_of("ra")[1][2]), 50.0),
		"at the end the road has all of it (%s)" % str(asked_points(false)))


## Every gesture that is over is answered, also one that was not made; an older mod and a new link.
func test_answers() -> void:
	print("the answer to a gesture")
	await fresh()
	ctx.selection.set_single("ra")
	await step(10)
	doc.begin_interaction("map drag")
	await push(ev("end", "move", "ra", 1, W(100, 40), 0.0, 5))
	doc.end_interaction()
	await step(200)
	check(last_line("ra").contains("seen=5 ") and last_line("ra").contains(" %.3f 12.000 %.3f " % [W(100, 0).x, W(100, 0).y]), "refused (the editor was busy): answered with the point where it is")
	said.clear()
	await push(ev("end", "move", "ra", 9, W(100, 40), 0.0, 6))
	await step(10)
	check(last_line("ra").contains("seen=6 ") and said.any(func(t: String) -> bool: return t.contains("was not made")), "a point the road does not have: said, and answered")
	await push(ev("drag", "move", "ra", 1, W(100, 40), 0.0, 7))
	await push(ev("cancel", "move", "ra", 1, W(100, 0), 0.0, 7))
	await step(10)
	check(last_line("ra").contains("seen=7 "), "cancelled: answered")
	# a mod from before `seen` / `via`
	old_mod = true
	doc.set_property("ra", "name", "A2")
	await step(10)
	await step(10)
	old_mod = false
	check(lr.handles_off == "" and not last_line("ra").contains("seen=") and last_line("ra").ends_with("label=A2"), "an older mod gets its handles without the new options (%s)" % last_line("ra"))
	# a new link: a game that kept its handles starts from the document
	stub.lines.clear()
	for p in stub.peers:
		(p["peer"] as StreamPeerTCP).disconnect_from_host()
	stub.peers.clear()
	check(await until(func() -> bool: return stub.lines.has("rl handles clear") and last_line("ra") != ""), "a new link: the handles are made anew")
	check(stub.lines.find("rl handles clear") < stub.lines.find(last_line("ra")) and last_line("ra").contains("seen=0 "), "...cleared first, no gesture answered yet (%s)" % last_line("ra"))


# --- a road click selects the road (GameSelection + objects.json) ----------------------------------

func test_road_click() -> void:
	print("road click")
	await fresh()
	var build := _tmp().path_join("build")
	DirAccess.make_dir_recursive_absolute(ObjectsMap.path_in(build).get_base_dir())
	var f := FileAccess.open(ObjectsMap.path_in(build), FileAccess.WRITE)
	f.store_string(JSON.stringify({"format": "jc3-objects", "version": 1,
		"entities": {"ra": {"kind": "road", "name": "A", "step": "tracks", "location": "locations/x/roads", "objects": [{"oid": PIECE, "class": "CRoadObject"}]}},
		"by_oid": {PIECE: "ra"}}))
	f.close()
	ctx.project = {"build": build}
	ctx.objects.load_file(ObjectsMap.path_in(build))
	check(ctx.objects.entity_of(PIECE.to_upper()) == "ra", "objects.json: a road piece's oid -> the road entity")
	live = LiveObjects.new()
	root.add_child(live)
	live.setup(ctx)
	gs = GameSelection.new()
	gs.setup(ctx, live)
	await step(10)
	var n0 := handles_lines("rl handles ra ").size()
	await push({"ev": "sel_click", "items": [{"oid": PIECE, "loc": "locations/x/roads", "kind": "road", "pos": [W(100, 0).x, 12.0, W(100, 0).y], "cls": "CRoadObject"}],
		"add": false})
	await step(10)
	check(ctx.selection.primary == "ra", "a click on the road in the game selects road A (%s)" % ctx.selection.primary)
	check(handles_lines("rl handles ra ").size() == n0 + 1, "and its handles go to the game")
	check(stub.lines.has("sel clear"), "the object mirror is cleared (a road has no gizmo object)")
	await test_road_click_note(build)


## P2c: a road the map does not know says why, with the fix (GameSelection.road_click_note + the post from _click_unknown).
func test_road_click_note(build: String) -> void:
	print("road click without its piece")
	var loc := "locations/x/roads"
	var item := {"oid": "00aa00bb00cc", "loc": loc, "kind": "road", "pos": [0.0, 0.0, 0.0], "cls": "CRoadObject"}
	var old := ObjectsMap.new()
	old.entities = {"ra": {"kind": "road", "name": "A", "step": "tracks", "location": loc}}
	var n := GameSelection.road_click_note(old, item, true)
	check(int(n.get("level", -1)) == Messages.WARNING and str(n.get("text", "")).contains("built before live road editing") and
		str((n.get("fix", {}) as Dictionary).get("action", "")) == "build.build_only", "a build without road pieces: Build once (warning + Build)")
	var empty := ObjectsMap.new()
	n = GameSelection.road_click_note(empty, item, true)
	check(str(n.get("text", "")).contains("built before"), "no build yet, the project has roads: Build once")
	n = GameSelection.road_click_note(ctx.objects, item, true)  # the map from test_road_click: road A with PIECE, not this oid
	check(int(n.get("level", -1)) == Messages.WARNING and str(n.get("text", "")).contains("older build") and
		str((n.get("fix", {}) as Dictionary).get("action", "")) == "game.play", "pieces in the map, not this one: Play once (warning + Play)")
	var other := item.duplicate()
	other["loc"] = "locations/world_locations/vanilla_roads"
	n = GameSelection.road_click_note(ctx.objects, other, true)
	check(int(n.get("level", -1)) == Messages.INFO and not n.has("fix") and str(n.get("text", "")).contains("base game or another project"),
		"another location's road: an info line, no fix")
	# E2 (role-play round 2, Europe): a big world's roads stream in per-cell locations of the project's folder (RD-4), while objects.json
	# names the unsplit road location; Europe's map is from before road pieces
	var eu := ObjectsMap.new()
	eu.entities = {"r1": {"kind": "road", "name": "A1", "step": "tracks", "location": "locations/world_locations/jc3mod_europe65/island_roads"}}
	var cell := item.duplicate()
	cell["loc"] = "locations/world_locations/jc3mod_europe65/island_roads_c07_12"
	n = GameSelection.road_click_note(eu, cell, true)
	check(int(n.get("level", -1)) == Messages.WARNING and str(n.get("text", "")).contains("built before live road editing") and
		str((n.get("fix", {}) as Dictionary).get("action", "")) == "build.build_only", "E2: a per-cell road location of the project: Build once (%s)" % str(n))
	var vanilla_cell := item.duplicate()
	vanilla_cell["loc"] = "locations/world_locations/48x41/48x41_roads"
	check(int(GameSelection.road_click_note(eu, vanilla_cell, true).get("level", -1)) == Messages.INFO,
		"E2: a base-game road on the same map is still another project's")
	var obj := item.duplicate()
	obj["kind"] = "object"
	check(GameSelection.road_click_note(ctx.objects, obj, true).is_empty(), "not a road: no road note (unchanged)")
	# through the click: the message is posted, the road stays grey (sel set without the e flag)
	ctx.messages = Messages.new()
	var got: Array = []
	ctx.messages.posted.connect(func(m: Dictionary) -> void: got.append(m))
	stub.lines.clear()
	await push({"ev": "sel_click", "items": [item], "add": false})
	await step(10)
	check(got.size() == 1 and int(got[0]["level"]) == Messages.WARNING and str(got[0]["text"]).contains("older build") and
		str((got[0]["action"] as Dictionary).get("label", "")) == "Play", "the click posts the note once, with its button (%s)" % str(got))
	var grey: Array = stub.lines.filter(func(l: String) -> bool: return l.begins_with("sel set") and l.contains("00aa00bb00cc"))
	check(grey.size() >= 1 and not str(grey[0]).contains("00aa00bb00cc:e"), "the road is still shown grey in the game (%s)" % str(grey))
	ctx.messages = null
	await test_click_cycle(build)


## N3: a building stands on road A. The game's click names the building (`items`) and the road under it (`under`): the first click selects
## the building and hints at the road, a click on the selected building selects the road, the next one the building again.
func test_click_cycle(build: String) -> void:
	print("click again: the road under an object")
	const HOUSE := "0000000000b1"
	var f := FileAccess.open(ObjectsMap.path_in(build), FileAccess.WRITE)
	f.store_string(JSON.stringify({"format": "jc3-objects", "version": 1, "entities": {
		"ra": {"kind": "road", "name": "A", "step": "tracks", "location": "locations/x/roads", "objects": [{"oid": PIECE, "class": "CRoadObject"}]},
		"ent_house1": {"kind": "building", "name": "House", "step": "locations", "location": "locations/x/house", "oid": HOUSE,
			"objects": [{"oid": HOUSE, "class": "CRigidObject"}]}},
		"by_oid": {PIECE: "ra", HOUSE: "ent_house1"}}))
	f.close()
	ctx.objects.stamp = 0  # (written within the same second as the first map)
	var house := {"oid": HOUSE, "loc": "locations/x/house", "kind": "object", "pos": [W(100, 0).x, 15.0, W(100, 0).y], "cls": "CRigidObject"}
	var road := {"oid": PIECE, "loc": "locations/x/roads", "kind": "road", "pos": [W(100, 0).x, 12.0, W(100, 0).y], "cls": "CRoadObject"}
	var hints: Array = []
	gs.message.connect(func(t: String) -> void: hints.append(t))
	ctx.selection.clear()
	await step(10)
	var click := {"ev": "sel_click", "items": [house], "under": [road], "add": false}
	await push(click)
	await step(10)
	check(ctx.selection.primary == "ent_house1", "first click: the building in front (%s)" % ctx.selection.primary)
	check(hints.size() == 1 and str(hints[0]) == "Click again to select the road under it (A)", "and the hint names the road under it (%s)" % str(hints))
	var n0 := handles_lines("rl handles ra ").size()
	await push(click)
	await step(10)
	check(ctx.selection.primary == "ra", "a click on the selected building: the road under it (%s)" % ctx.selection.primary)
	check(handles_lines("rl handles ra ").size() == n0 + 1 and hints.size() == 1, "its handles go to the game; no hint (nothing further under)")
	await push(click)
	await step(10)
	check(ctx.selection.primary == "ent_house1" and hints.size() == 2, "again: the building in front (a cycle), with the hint")
	await push({"ev": "sel_click", "items": [house], "under": [road], "add": true})
	await step(10)
	check(not ctx.selection.has("ent_house1") and not ctx.selection.has("ra"), "Shift / Ctrl + click toggles the front only (the building off)")
	await push({"ev": "sel_click", "items": [], "under": [road], "add": false})
	await step(10)
	check(ctx.selection.primary == "ra", "only the road in the stack: selected at once (%s)" % ctx.selection.primary)
	await push({"ev": "sel_click", "items": [house], "add": false})
	await step(10)
	await push({"ev": "sel_click", "items": [house], "add": false})
	await step(10)
	check(ctx.selection.primary == "ent_house1" and hints.size() == 2, "no `under` (older DLL, nothing behind): the building stays selected, no hint")
	var unknown := road.duplicate()
	unknown["oid"] = "00aa00bb00cc"
	ctx.messages = Messages.new()
	var got: Array = []
	ctx.messages.posted.connect(func(m: Dictionary) -> void: got.append(m))
	stub.lines.clear()
	await push({"ev": "sel_click", "items": [house], "under": [unknown], "add": false})
	await step(10)
	check(ctx.selection.is_empty() and got.size() == 1 and str(got[0]["text"]).contains("older build"),
		"an unknown road under the selected building: grey, with the P2c note (%s)" % str(got))
	await push({"ev": "sel_click", "items": [house], "under": [unknown], "add": false})
	await step(10)
	check(ctx.selection.primary == "ent_house1", "and the next click: the building again (the grey road was the selected level)")
	ctx.messages = null
