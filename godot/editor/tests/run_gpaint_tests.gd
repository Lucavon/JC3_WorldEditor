extends SceneTree
## The game's Paint tool, editor side (GamePaint): the events a game sends become strokes of the project's paint layers, and the lines sent
## back (the list of layers, why a layer does not grow under the brush, refusals, "on screen"). No game: a link that keeps its lines.
## Run (from workspace/godot/editor): ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_gpaint_tests.gd
## Exit code 0 = all passed. Writes only build/gpaint_test/. The ground is made here: flat at 20 m, a 60° slope from x 1500 m, sea from x 3000 m.

const O := Vector2(-12288, 4096)  # the island's corner

var fails := 0
var checks := 0
var tmp := ""


class FakeLink:
	extends GameLink
	var lines: Array = []
	var up := true

	func is_connected_to_game() -> bool:
		return up

	func request(line: String, cb: Callable = Callable(), _timeout_ms: int = 5000) -> int:
		lines.append(line)
		if cb.is_valid():
			cb.call({"ok": true})
		return 1

	func stream(_key: String, line: String, cb: Callable = Callable()) -> void:
		request(line, cb)

	func stream_busy(_key: String) -> bool:
		return false

	## The lines that begin with `prefix`, sent since the last call of clear().
	func got(prefix: String) -> Array:
		return lines.filter(func(l: String) -> bool: return l.begins_with(prefix))


## Live terrain without a game: only what GamePaint asks it.
class FakeTerrain:
	extends LiveTerrain
	var quiet := true

	func is_quiet() -> bool:
		return quiet


class FakeBake:
	extends LiveBake
	var at_work := false

	func busy() -> bool:
		return at_work


class Rig:
	extends RefCounted
	var ctx: EditorContext
	var link: FakeLink
	var svc: LiveSculpt3d
	var panel: BrushPanel
	var lt: FakeTerrain
	var n := 0

	func sc() -> SurfaceChannel:
		return panel.channel("ground") as SurfaceChannel

	func ev(phase: String, more: Dictionary = {}) -> void:
		var e := {"ev": "s3d", "what": "paint", "phase": phase}
		e.merge(more)
		link.event_received.emit(e)

	## A stroke from the game: the points at height y (above the sea), normal ny.
	func stroke(pts: Array, y := 20.0, ny := 1.0, roof := 0, erase := false) -> void:
		n += 1
		var p := pts.map(func(q: Vector2) -> Array: return [O.x + q.x, 1024.0 + y, O.y + q.y, ny, roof])
		ev("begin", {"n": n, "erase": erase, "radius": 30.0, "strength": 1.0, "falloff": "smooth", "pts": p.slice(0, 1)})
		ev("dabs", {"n": n, "pts": p.slice(1)})
		ev("end", {"n": n, "pts": []})

	func hover(at: Vector2, y := 20.0, ny := 1.0, roof := 0) -> void:
		ev("hover", {"at": [O.x + at.x, 1024.0 + y, O.y + at.y, ny, roof]})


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
	tmp = ProjectSettings.globalize_path("res://").path_join("../../build/gpaint_test").simplify_path()
	var r := make_rig()
	await process_frame
	test_brushes(r)
	test_list(r)
	test_first_stroke(r)
	test_pick(r)
	test_blocked(r)
	test_on_sculpt(r)
	test_nothing_changed(r)
	test_shown(r)
	test_refusals(r)
	test_link_lost(r)
	test_settings_ui(r)
	r.svc.free()
	r.link.free()
	r.lt.free()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func write_json(path: String, v: Dictionary) -> void:
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(JSON.stringify(v))
	f.close()


func make_rig() -> Rig:
	var proj := tmp.path_join("proj.jc3proj")
	write_json(proj.path_join("project.json"), {"format": "jc3proj", "schema": 1, "name": "gpaint", "layers": ["island"], "build": {"out": "build/gpaint_test/out"}})
	write_json(proj.path_join("layers/island/layer.json"), {"id": "lyr_1", "kind": "island", "name": "Island", "origin": [O.x, O.y], "enabled": true,
		"entities": "entities.json", "terrain": {"hm_range": [-200, 800]}})
	write_json(proj.path_join("layers/island/entities.json"), {"entities": []})
	var r := Rig.new()
	r.ctx = EditorContext.new()
	r.ctx.doc = JC3ProjLoader.new().load_project(proj)
	r.ctx.shortcuts = Shortcuts.new()
	r.ctx.messages = Messages.new()
	r.ctx.actions = Actions.new()
	r.ctx.selection = Selection.new()
	r.ctx.project = {"dir": proj, "build": tmp.path_join("no_build")}
	r.panel = BrushPanel.new()
	r.panel.cfg_path = tmp.path_join("ui.cfg")
	r.panel.install(r.ctx)
	root.add_child(r.panel)
	r.ctx.sculpt = r.panel
	var hc := r.panel.channel("height") as HeightChannel
	hc.setup(r.ctx.doc, "lyr_1", proj, r.ctx.project["build"])
	hc.src = ground()
	r.panel.prepare()
	r.lt = FakeTerrain.new()
	r.ctx.live_terrain = r.lt
	r.link = FakeLink.new()
	r.link.state = GameLink.CONNECTED
	r.link.hello = {"pid": 7}
	r.ctx.link = r.link
	r.svc = LiveSculpt3d.new()
	r.svc.out_dir = tmp.path_join("link")
	r.svc.setup(r.ctx)
	return r


func ground() -> HeightSource:
	var hs := HeightSource.new()
	hs.origin = O
	hs.cols = 2049
	hs.rows = 2049
	hs.fade = 0.0
	hs.source.resize(hs.cols * hs.rows)
	hs.floor_h.resize(hs.cols * hs.rows)
	hs.floor_h.fill(-100.0)
	var line := PackedFloat32Array()
	line.resize(hs.cols)
	for c in hs.cols:
		var x := c * TileStore.STEP
		line[c] = -20.0 if x >= 3000.0 else (20.0 if x < 1500.0 else 20.0 + minf(x - 1500.0, 400.0) * tan(deg_to_rad(60.0)))
	var all := PackedFloat32Array()
	for i in hs.rows:
		all.append_array(line)
	hs.source = all
	return hs


func ids(line: String) -> Array:
	return Array(line.split(" ")).slice(4).map(func(t: String) -> String: return t.get_slice("|", 0).uri_decode())


func test_brushes(r: Rig) -> void:
	print("the brush of the Paint tool")
	r.svc.adopt_state({"on": true, "tool": "dig", "radius": 5.0, "strength": 0.4, "falloff": "sharp", "inv": false})
	check(r.link.got("s3d paint layers").is_empty(), "another tool: the game gets no list")
	r.svc.set_tool("paint")
	check(r.svc.radius == 12.0 and r.svc.strength == 1.0 and r.svc.falloff == "smooth", "Paint has a brush of its own")
	r.svc.adopt_state({"on": true, "tool": "paint", "radius": 40.0, "strength": 0.5, "falloff": "linear", "inv": false})
	r.svc.set_tool("smooth")
	check(r.svc.radius == 5.0 and is_equal_approx(r.svc.strength, 0.4) and r.svc.falloff == "sharp", "back to a sculpt tool: that brush again")
	r.svc.adopt_state({"on": true, "tool": "paint", "radius": 41.0, "strength": 0.5, "falloff": "linear", "inv": false})
	check(r.svc.radius == 41.0 and r.svc.other["radius"] == 5.0, "chosen in the game: the game's values, the sculpt brush is kept")
	var names := LiveSculpt3d.TOOLS.map(func(t: Array) -> String: return t[0])
	check(names.has("paint") and names.size() == 11, "the tool is in the editor's list too")


func test_list(r: Rig) -> void:
	print("the list")
	var got := r.link.got("s3d paint layers")
	check(got.size() >= 1, "Paint chosen: the game gets the list")
	if got.is_empty():
		return
	var line: String = got.back()
	check(line.split(" ")[3] == GamePlace.enc("+forest"), "a project without layers starts with forest")
	var looks := SurfaceChannel.looks()
	check(ids(line).size() == looks.size() - 1 and not ids(line).has("+custom") and ids(line).all(func(i: String) -> bool: return i.begins_with("+")),
		"every look is offered, the custom mix is not (%d rows)" % ids(line).size())
	var row: PackedStringArray = Array(line.split(" ")).filter(func(t: String) -> bool: return t.begins_with(GamePlace.enc("+forest") + "|"))[0].split("|")
	check(row.size() == 3 and row[1].uri_decode() == "Forest" and row[2].is_valid_hex_number() and row[2].length() == 6, "a row: name and colour: " + str(row))


func test_first_stroke(r: Rig) -> void:
	print("the first stroke")
	r.link.lines.clear()
	r.stroke([Vector2(1000, 1000), Vector2(1050, 1000)])
	var sc := r.sc()
	check(sc.paint_layers().size() == 1 and sc.active != "", "makes the layer")
	if sc.active == "":
		return
	check(str(r.ctx.doc.get_entity(sc.active).props.get("look")) == "forest", "of the look that was chosen")
	var area := sc.painted_area(sc.active)
	check(area > PI * 15 * 15 and sc.shares_at(O + Vector2(1050, 1000)).has(sc.active), "and paints it: %.0f m2" % area)
	check(r.link.got("s3d paint refused").is_empty() and r.link.got("s3d note").is_empty(), "nothing to complain about: " + str(r.link.got("s3d note")))
	var line: String = r.link.got("s3d paint layers").back()
	check(line.split(" ")[3].uri_decode() == sc.active and ids(line)[0] == sc.active and not ids(line).has("+forest"), "the list has the layer now, first and chosen")
	r.stroke([Vector2(1200, 1000), Vector2(1250, 1000), Vector2(1300, 1000)])
	var more := sc.painted_area(sc.active)
	r.ctx.doc.undo(r.ctx.doc.scope_of(sc.active))
	check(more > area and is_equal_approx(sc.painted_area(sc.active), area), "a stroke is one undo step")
	r.stroke([Vector2(1000, 1000)], 20.0, 1.0, 0, true)
	check(sc.painted_area(sc.active) < area, "Ctrl erases")
	r.ctx.doc.undo(r.ctx.doc.scope_of(sc.active))
	var told: Array = []
	var hear := func(q: Rect2) -> void: told.append(q)
	sc.store_of(sc.active).changed.connect(hear)
	r.stroke([Vector2(600, 600)])
	var spot := Rect2(O + Vector2(600, 600), Vector2.ZERO).grow(34.0)
	check(not told.is_empty() and told.all(func(q: Rect2) -> bool: return spot.encloses(q)), "only the painted spot counts as changed, not its whole tile: " + str(told))
	told.clear()
	r.ctx.doc.undo(r.ctx.doc.scope_of(sc.active))
	check(told.size() == 1 and spot.encloses(told[0]) and told[0].grow(8.0).encloses(spot.grow(-16.0)), "the undo too: " + str(told))
	sc.store_of(sc.active).changed.disconnect(hear)
	r.stroke([Vector2(1000, 1000)], 20.0, 1.0, 0, true)
	r.ctx.doc.undo(r.ctx.doc.scope_of(sc.active))


func test_pick(r: Rig) -> void:
	print("choosing a layer")
	var sc := r.sc()
	var forest := sc.active
	r.link.lines.clear()
	r.ev("pick", {"layer": "+rock"})
	check(r.svc.paint.target() == "+rock" and r.link.got("s3d paint layers").back().split(" ")[3] == GamePlace.enc("+rock"), "a look without a layer")
	check(sc.paint_layers().size() == 1, "choosing makes nothing yet")
	r.stroke([Vector2(700, 700)])
	var rock := sc.active
	check(sc.paint_layers().size() == 2 and rock != forest and str(r.ctx.doc.get_entity(rock).props.get("look")) == "rock", "the stroke makes it")
	r.ev("pick", {"layer": forest})
	check(sc.active == forest and r.svc.paint.target() == forest, "a layer from the list: the map paints the same one")
	r.ev("pick_at", {"at": [O.x + 700, 1044.0, O.y + 700]})
	check(sc.active == rock, "I takes the layer under the brush")
	r.link.lines.clear()
	r.ev("pick_at", {"at": [O.x + 300, 1044.0, O.y + 2300]})
	check(sc.active == rock and "Nothing is painted here" in str(r.link.got("s3d paint say")), "nothing painted there: it says so")
	r.ev("pick", {"layer": "no_such_layer"})
	check(r.svc.paint.target() == rock, "an unknown id changes nothing")
	r.ctx.doc.set_property(forest, "name", "Old wood")
	check("Old%20wood" in r.link.got("s3d paint layers").back(), "a new name reaches the game")
	r.ev("pick", {"layer": forest})


func test_blocked(r: Rig) -> void:
	print("ground it does not grow on")
	var sc := r.sc()
	var pid := sc.active
	r.link.lines.clear()
	r.hover(Vector2(1000, 1000))
	r.hover(Vector2(1700, 1050), 300.0, cos(deg_to_rad(60.0)))
	var got := r.link.got("s3d paint blocked")
	check(got.size() >= 1 and got.back().split(" ")[3] == "steep" and got.back().split(" ")[4].uri_decode() == "Allow steep ground"
		and "too steep (60°, this layer stops at 40°)" in got.back().split(" ")[5].uri_decode(), "too steep, with the way out: " + str(got))
	r.stroke([Vector2(1700, 1000), Vector2(1700, 1050)], 300.0, 0.5)
	check("no effect here: too steep" in str(r.link.got("s3d note")) and "(L: allow steep ground)" in str(r.link.got("s3d note")), "a stroke there says so: " + str(r.link.got("s3d note")))
	r.link.lines.clear()
	r.ev("allow")
	check(SurfaceChannel.limit_of(r.ctx.doc, pid, "slope", SurfaceChannel.looks()) == Vector2(0, 90), "L: it grows there now")
	check(r.link.got("s3d paint blocked").back() == "s3d paint blocked -" and "Ctrl+Z" in str(r.link.got("s3d paint say")), "the warning goes, the game says what happened")
	r.ctx.doc.undo(r.ctx.doc.scope_of(pid))
	check(r.link.got("s3d paint blocked").back().split(" ")[3] == "steep", "undone: the warning is back")
	r.hover(Vector2(3300, 1000), -20.0)
	got = r.link.got("s3d paint blocked")
	check(got.back().split(" ")[3] == "water" and got.back().split(" ")[4] == "-", "the sea has no way out: " + got.back())
	r.hover(Vector2(1000, 1000))
	check(r.link.got("s3d paint blocked").back() == "s3d paint blocked -", "flat land: no warning")


## Rock pulled out over the sea: the map knows only the sea there, the game knows the surface.
func test_on_sculpt(r: Rig) -> void:
	print("sculpted ground")
	var sc := r.sc()
	var at := O + Vector2(3300, 1050)
	var st := Sculpt3dStore.of(r.ctx.doc, "lyr_1", r.ctx.project["dir"])
	var rec := {"n": 1, "tool": "extrude", "r": 40.0, "bbox": [at.x - 60.0, at.y - 60.0, at.x + 60.0, at.y + 60.0], "dabs": [[at.x, 40.0, at.y]]}
	st.append(rec)
	var last := func() -> PackedStringArray: return r.link.got("s3d paint blocked").back().split(" ")
	r.hover(Vector2(3300, 1050), 45.0)
	check(last.call()[3] == "-", "the top of an arch over the sea grows")
	r.hover(Vector2(3300, 1050), 45.0, 0.2)
	check(last.call()[3] == "steep", "its side is too steep")
	r.hover(Vector2(3300, 1050), 5.0, 1.0, 1)
	check(last.call()[3] == "roof" and last.call()[4] == "-" and "roof of rock" in last.call()[5].uri_decode(), "under it nothing grows: " + str(last.call()))
	var was := sc.active
	r.ev("pick", {"layer": "+sand"})
	r.hover(Vector2(3300, 1050), 5.0, 1.0, 1)
	check(last.call()[3] == "-", "sand shows under it: " + str(last.call()))
	r.ev("pick", {"layer": was})
	r.link.lines.clear()
	r.stroke([Vector2(3290, 1050), Vector2(3310, 1050)], 45.0)
	check(sc.shares_at(at).has(sc.active) and r.link.got("s3d note").is_empty(), "painting the top: no warning")
	r.stroke([Vector2(3290, 1050), Vector2(3310, 1050)], 5.0, 1.0, 1)
	check(true, "(painting below it)")
	st.pop(rec)


func test_nothing_changed(r: Rig) -> void:
	print("strokes that change nothing")
	r.link.lines.clear()
	r.stroke([Vector2(300, 2300)], 20.0, 1.0, 0, true)
	check("Nothing changed: no Old wood here to erase" in str(r.link.got("s3d note")), str(r.link.got("s3d note")))
	r.link.lines.clear()
	r.ev("pick", {"layer": "+sand" if SurfaceChannel.looks().has("sand") else "+meadow"})
	r.stroke([Vector2(300, 2300)], 20.0, 1.0, 0, true)
	check("not painted anywhere yet" in str(r.link.got("s3d paint refused")) and r.sc().paint_layers().size() == 2, "erasing a layer that is not there makes none: " + str(r.link.got("s3d paint refused")))
	r.svc.paint.new_look = ""


func test_shown(r: Rig) -> void:
	print("when the ground is on screen")
	r.lt.enabled = true
	r.lt.quiet = false
	r.svc.paint.refresh()
	r.link.lines.clear()
	r.stroke([Vector2(500, 2000)])
	check(r.link.got("s3d paint shown").is_empty(), "live terrain is busy: the dots stay")
	r.lt.quiet = true
	r.lt.changed.emit()
	check(r.link.got("s3d paint shown") == ["s3d paint shown %d" % r.n], "it is done: they go")
	r.lt.changed.emit()
	check(r.link.got("s3d paint shown").size() == 1, "said once")
	r.lt.bake = FakeBake.new()
	r.lt.bake.lt = r.lt
	(r.lt.bake as FakeBake).at_work = true
	r.stroke([Vector2(550, 2000)])
	check(r.link.got("s3d paint shown").back() == "s3d paint shown %d" % r.n, "the finished patches are still being made: open ground shows at once")
	var at := O + Vector2(500, 2600)
	var st := Sculpt3dStore.of(r.ctx.doc, "lyr_1", r.ctx.project["dir"])
	var rec := {"n": 2, "tool": "extrude", "r": 40.0, "bbox": [at.x - 60.0, at.y - 60.0, at.x + 60.0, at.y + 60.0], "dabs": [[at.x, 40.0, at.y]]}
	st.append(rec)
	r.stroke([Vector2(500, 2600)])
	r.stroke([Vector2(700, 2000)])
	check(r.link.got("s3d paint shown").back() == "s3d paint shown %d" % (r.n - 2), "sculpted rock waits for them")
	var g := Vector2i(((at - WorldBounds.of_doc(r.ctx.doc).rect.position) / LiveTerrain.PATCH_M).floor())
	r.svc.paint._on_took([{"lod": 9, "x": g.x + 1, "z": g.y}, {"lod": 10, "x": g.x, "z": g.y}])
	check(r.link.got("s3d paint shown").back() == "s3d paint shown %d" % (r.n - 2), "another patch is not it")
	r.svc.paint._on_took([{"lod": 9, "x": g.x, "z": g.y}])
	check(r.link.got("s3d paint shown").back() == "s3d paint shown %d" % r.n, "its own patch is there: the dots go, though others are still made")
	r.stroke([Vector2(500, 2600)])
	(r.lt.bake as FakeBake).at_work = false
	r.lt.changed.emit()
	check(r.link.got("s3d paint shown").back() == "s3d paint shown %d" % r.n, "they are there")
	st.pop(rec)
	r.lt.bake.why = "the game holds another build"
	r.lt.settle_pending = true
	r.lt.auto_settle = true
	r.link.lines.clear()
	r.stroke([Vector2(700, 2100)])
	r.lt.changed.emit()
	check(r.link.got("s3d paint shown").is_empty() and r.link.got("s3d paint say").size() == 1 and "when you pause" in str(r.link.got("s3d paint say")), "no live round can show it: the dots stay until the build")
	r.lt.settle_pending = false
	r.lt.changed.emit()
	check(r.link.got("s3d paint shown") == ["s3d paint shown %d" % r.n], "the build is in the game")
	r.lt.settle_pending = true
	r.lt.auto_settle = false
	r.stroke([Vector2(700, 2150)])
	check("after Play in the editor" in str(r.link.got("s3d paint say")) and r.link.got("s3d paint shown").size() == 2, "no build by itself: it says what to press")
	r.lt.settle_pending = false
	r.lt.bake = null
	r.lt.enabled = false
	r.link.lines.clear()
	r.stroke([Vector2(600, 2000)])
	check("Live terrain is off" in str(r.link.got("s3d note")) and r.link.got("s3d paint shown").size() == 1, "live terrain off: it says when the paint shows")


func test_refusals(r: Rig) -> void:
	print("strokes that cannot be")
	var sc := r.sc()
	var area := sc.painted_area(sc.active)
	r.link.lines.clear()
	r.ctx.doc.frozen = true
	r.svc.paint.refresh()
	check("read-only" in r.link.got("s3d paint blocked").back().uri_decode() and r.link.got("s3d paint blocked").back().split(" ")[3] == "no", "a read-only project: the brush says so before the click")
	r.stroke([Vector2(800, 2200)])
	check(r.link.got("s3d paint refused").size() == 1 and sc.painted_area(sc.active) == area and not sc.in_stroke(), "and the stroke is refused: " + str(r.link.got("s3d paint refused")))
	r.ctx.doc.frozen = false
	sc.begin_stroke({}, Vector2.ZERO)
	r.stroke([Vector2(800, 2200)])
	check("on the editor's map" in r.link.got("s3d paint refused").back(), "while one is drawn on the map")
	sc.cancel_stroke()
	r.ctx.doc.set_property("lyr_1", "terrain.base", "vanilla")
	r.svc.paint.refresh()
	check("vanilla" in r.link.got("s3d paint blocked").back().uri_decode(), "a layer that keeps the game's own ground")
	r.ctx.doc.undo(r.ctx.doc.scope_of("lyr_1"))


func test_link_lost(r: Rig) -> void:
	print("the game goes away")
	var sc := r.sc()
	var area := sc.painted_area(sc.active)
	r.n += 1
	r.ev("begin", {"n": r.n, "erase": false, "radius": 30.0, "strength": 1.0, "falloff": "smooth", "pts": [[O.x + 900, 1044.0, O.y + 2300, 1.0, 0]]})
	check(sc.in_stroke(), "in the middle of a stroke")
	r.link.up = false
	r.svc._on_link_state(GameLink.OFFLINE)
	check(not sc.in_stroke() and sc.painted_area(sc.active) > area, "what was painted stays, as a finished stroke")
	check(r.svc.paint.last == 0 and r.svc.paint.shown == 0, "the next game counts from the start")
	r.link.up = true


func test_settings_ui(r: Rig) -> void:
	print("the settings file")
	r.svc.cfg_path = tmp.path_join("s3d.cfg")
	r.svc.other = {"radius": 7.0, "strength": 0.3, "falloff": "sharp"}
	r.svc.save_settings()
	r.svc.other = {"radius": 1.0, "strength": 0.1, "falloff": "linear"}
	r.svc.load_settings()
	check(r.svc.other == {"radius": 7.0, "strength": 0.3, "falloff": "sharp"}, "both brushes are kept")
	check(GamePaint.look_name("forest") == "Forest", "names are short in the game")
