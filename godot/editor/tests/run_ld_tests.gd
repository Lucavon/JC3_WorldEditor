extends SceneTree
## LD-b tests: level design button / capabilities, camera drag + goto, middle double click, S3 cursor. A fake link records the exact
## command lines (nothing talks to a game). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_ld_tests.gd

var fails := 0
var checks := 0


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


## A link that is "connected", records every line and answers `ground X Z` with ground_y.
class FakeLink:
	extends GameLink
	var lines: Array = []
	var ground_y := 1100.0
	var t := 100000
	var refuse := {}  ## command word line prefix -> error the fake game answers (#4)

	func _init() -> void:
		super()
		enabled = false
		state = GameLink.CONNECTED
		clock = func() -> int: return t

	func request(line: String, cb: Callable = Callable(), _timeout_ms: int = 5000) -> int:
		lines.append(line)
		if cb.is_valid():
			var r := {"ok": true}
			for pre: String in refuse:
				if line.begins_with(pre):
					r = {"ok": false, "error": refuse[pre]}
			if line.begins_with("ground "):
				var a := line.split(" ")
				r["points"] = [{"x": float(a[1]), "z": float(a[2]), "y": ground_y, "src": "ray"}]
			cb.call(r)
		return 1

	func take() -> Array:
		var l := lines.duplicate()
		lines.clear()
		return l


## UF-5: a camera dragged on the map gets back to Rico.
func test_camera_back(ov: GameOverlay, ld: GameLd, link: FakeLink, map: MapView) -> void:
	print("UF-5: back to Rico")
	link.take()
	link.camera = {"mode": "game", "pos": [100.0, 1130.0, -200.0], "yaw": 90.0, "pitch": -20.0, "fov": 50.0}
	check(not ov.camera_away() and ov.camera_back_reason() == "The camera is already with Rico", "the game's own camera: nothing to do, and it says so")
	link.camera["mode"] = "fixed"
	check(ov.camera_away() and ov.camera_back_reason() == "", "fixed (what a map drag leaves): away, the actions run")
	check(GamePill.evaluate({"link": "connected", "camera_away": true})["first"][0] == "game.camera_to_rico", "the Game pill says so and offers it first")
	ov.camera_to_rico()
	check(link.take() == ["cam off"], "Camera back to Rico: cam off")
	link.camera["mode"] = "fly"
	check(not ov.camera_away(), "Level design's fly camera is not away")
	ld.on = true
	ld.caps["flycam"] = true
	check(ov.camera_back_reason().begins_with("Level design's fly camera"), "greyed with Level design's reason")
	ld.on = false
	link.camera["mode"] = "fixed"
	ov.drive_here()
	check(link.take().has("cam off"), "Drive here hands a dragged camera back")
	link.camera["mode"] = "fixed"
	ov.set_follow(true)
	check(ov.follow.editor_mode and not ov.camera_away(), "Follow on: Editor mode with it, and the camera is meant to be away")
	ov.set_follow(false)
	check(not ov.follow.editor_mode, "Follow off: Editor mode goes off with it (Rico does not stay floating)")
	link.take()
	ov.set_follow(true)
	ld.taking_camera.emit()
	check(not ov.follow.follow and ov.follow.editor_mode, "a map drag lets Follow go but keeps Editor mode: Rico stays with the world there")
	link.camera["mode"] = "fixed"
	ov.camera_to_rico()
	check(not ov.follow.editor_mode and link.take().has("cam off"), "and the way back ends Editor mode too")
	link.camera["mode"] = "fixed"
	GameOverlay.release_dragged_camera(link)
	check(link.take() == ["cam off"], "release_dragged_camera: a fixed camera")
	link.camera["mode"] = "target"
	GameOverlay.release_dragged_camera(link)
	check(link.take().is_empty(), "never Follow's camera")


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	Schemas.use_builtin()
	test_state()
	test_refused()
	await test_map()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func make_ld(link: FakeLink) -> GameLd:
	var doc: Document = StubProjectLoader.new().make_test_project()
	var fol := GameFollow.new()
	fol.setup(doc, link)
	var ld := GameLd.new()
	ld.setup(link, fol)
	root.add_child(fol)
	root.add_child(ld)
	return ld


## #4: `ld on` refused by the game ([level_design] enabled=0) turns the button back off and says why; the reason greys it.
## #8: an older DLL without the physics cap gets no `physics=` (it refuses names it does not know).
func test_refused() -> void:
	print("LD: refused ld on, older DLL")
	var link := FakeLink.new()
	var ld := make_ld(link)
	var said: Array = []
	ld.refused.connect(func(s: String) -> void: said.append(s))
	link.refuse = {"ld on": "level design is disabled ([level_design] enabled=0 in jc3mod.ini)"}
	ld.set_on(true)
	check(not ld.on and said.size() == 1 and said[0].contains("enabled=0"), "refused: LD back off, the reason posted: %s" % [said])
	link.take()
	link.ld = {"on": false, "enabled": false, "caps": {}}
	check(ld.refused_reason() == "Level design is switched off in the game itself (its jc3mod.ini)", "the game's enabled=false gives the greyed reason (one quiet line, no button to write the ini): " + ld.refused_reason())
	link.refuse = {}
	link.ld = {"on": false, "enabled": true, "caps": {"hud": 0, "spawns": 0, "trains": 0, "time": 0, "weather": 0, "flycam": 1}}
	check(ld.refused_reason() == "", "enabled: no reason")
	check(ld.on_line() == "ld on hud=0 spawns=0 trains=0 time=0 weather=0 flycam=1", "older DLL (no physics cap reported): no physics=: " + ld.on_line())
	ld.set_on(true)
	link.take()
	ld.set_cap("physics", true)
	check(link.take().is_empty() and ld.caps["physics"], "older DLL: the physics switch is stored, not sent")
	link.ld["caps"]["physics"] = 0
	check(ld.on_line().ends_with("flycam=1 physics=1"), "a DLL that reports physics gets it: " + ld.on_line())


func test_state() -> void:
	print("LD: state, caps, reconnect")
	var link := FakeLink.new()
	var ld := make_ld(link)
	check(ld.on_line() == "ld on hud=0 spawns=0 trains=0 time=0 weather=0 flycam=1 physics=0", "defaults: " + ld.on_line())
	ld.set_cap("hud", true)
	ld.set_speed(25.0)
	check(link.take().is_empty(), "caps and speed set before the mode is on are stored, nothing is sent")
	ld.set_on(true)
	check(link.take() == ["ld on hud=1 spawns=0 trains=0 time=0 weather=0 flycam=1 physics=0", "flycam speed 25.0"], "ld on carries the stored caps, then the speed")
	ld.set_cap("trains", true)
	ld.set_cap("trains", true)
	ld.set_cap("flycam", false)
	ld.set_speed(60.0)
	check(link.take() == ["ld set trains 1", "ld set flycam 0", "flycam speed 60.0"], "live changes: one line each, none for a no-op")
	link.link_state.emit(GameLink.CONNECTED)
	check(link.take() == ["ld on hud=1 spawns=0 trains=1 time=0 weather=0 flycam=0 physics=0", "flycam speed 60.0"], "reconnect re-sends the LD state")
	link.world_ready_changed.emit(true)
	check(link.take().size() == 2, "world ready re-sends it too")
	link.ld = {"on": false, "caps": {"hud": false}, "flycam": {"speed": 40.0}}
	link.pose_changed.emit({}, Vector3.ZERO)
	check(ld.on, "an older pose right after our command does not switch LD off")
	link.t += GameLd.ADOPT_HOLD_MS + 1
	link.pose_changed.emit({}, Vector3.ZERO)
	check(not ld.on and not ld.caps["hud"] and ld.fly_speed == 40.0 and link.take().is_empty(), "later the pose's ld is adopted (nothing sent back)")
	ld.set_on(true)
	link.take()
	ld.set_on(false)
	check(link.take() == ["ld off"], "ld off")
	ld.follow.set_editor_mode(true)
	link.take()
	ld.set_on(true)
	check(link.take() == ["editor off", ld.on_line(), "flycam speed 40.0"], "starting LD first ends Editor mode")
	var dir := BuildRunner.workspace().path_join("build/ld_test")
	DirAccess.make_dir_recursive_absolute(dir)
	var cfg := dir.path_join("ld.cfg")
	DirAccess.remove_absolute(cfg)
	ld.cfg_path = cfg
	ld.set_cap("spawns", true)
	ld.set_speed(77.0)
	var ld2 := GameLd.new()
	ld2.cfg_path = cfg
	ld2.load_settings()
	check(ld2.caps["spawns"] and ld2.fly_speed == 77.0 and not ld2.caps["weather"], "caps and speed persist in the settings file")
	ld2.free()


func mouse(pos: Vector2, button: int, pressed: bool, alt: bool = false, dbl: bool = false) -> InputEventMouseButton:
	var e := InputEventMouseButton.new()
	e.position = pos
	e.button_index = button
	e.pressed = pressed
	e.alt_pressed = alt
	e.double_click = dbl
	return e


func click(map: MapView, w: Vector2, alt: bool = false) -> void:
	map._gui_input(mouse(map.world_to_screen(w), MOUSE_BUTTON_LEFT, true, alt))
	map._gui_input(mouse(map.world_to_screen(w), MOUSE_BUTTON_LEFT, false, alt))


func motion(pos: Vector2) -> InputEventMouseMotion:
	var e := InputEventMouseMotion.new()
	e.position = pos
	e.relative = Vector2(5, 0)
	return e


func test_map() -> void:
	print("LD: bar, camera drag, goto, cursor")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var map := MapView.new()
	map.size = Vector2(800, 600)
	host.add_child(map)
	var ctx := EditorContext.new()
	ctx.doc = StubProjectLoader.new().make_test_project()
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	var link := FakeLink.new()
	ctx.link = link
	map.setup(ctx.doc, ctx)
	await process_frame
	var ov: GameOverlay = map.game_overlay
	var ld := ov.ld
	map.center = Vector2.ZERO
	map.scale_px = 1.0
	link.camera = {"mode": "free", "pos": [100.0, 1130.0, -200.0], "yaw": 90.0, "pitch": -20.0, "fov": 50.0}
	ov._refresh()
	link.take()  # UI-8b: the switches are actions now (game.ld_cap.*, game.level_design: suite ui); here the services they run
	ld.set_cap("spawns", true)
	check(link.take().is_empty() and ld.caps["spawns"], "option switch before LD: stored only")
	ld.set_on(true)
	check(link.take() == ["ld on hud=0 spawns=1 trains=0 time=0 weather=0 flycam=1 physics=0", "flycam speed 40.0"] and ld.on, "Level design: ld on + speed")
	ld.set_cap("hud", true)
	ld.set_speed(55.0)
	check(link.take() == ["ld set hud 1", "flycam speed 55.0"], "options live: ld set hud 1, flycam speed 55.0")
	link.ld = {"on": false}
	link.t += 5000
	link.pose_changed.emit(link.camera, Vector3.ZERO)
	check(not ld.on, "Level design follows the game's ld (pose)")
	ld.set_on(true)
	link.take()
	# camera drag
	var sel_changes := [0]
	ctx.selection.changed.connect(func(_p, _i) -> void: sel_changes[0] += 1)
	var cam_px := map.world_to_screen(Vector2(100, -200))
	check(not ld.map_input(map, mouse(cam_px + Vector2(40, 0), MOUSE_BUTTON_LEFT, true)), "a press away from the camera dot is not taken")
	ld._ground[ld._cell(Vector2(100, -200))] = 1100.0  # the camera is 30 m above the ground
	ld._ground[ld._cell(Vector2(400, -200))] = 1200.0
	var pressed := ld.map_input(map, mouse(cam_px + Vector2(3, 2), MOUSE_BUTTON_LEFT, true))
	check(pressed and ld.dragging, "a press on the camera dot starts a drag")
	check(ov.markers()["camera"]["pos"] == Vector2(100, -200), "the dot stays under the mouse grab point")
	ld.map_input(map, motion(map.world_to_screen(Vector2(250, -200)) + Vector2(3, 2)))
	check(ld.flush(1000), "first drag line goes out")
	ld.map_input(map, motion(map.world_to_screen(Vector2(300, -200)) + Vector2(3, 2)))
	check(not ld.flush(1030), "<= 20 Hz: a second motion within 50 ms waits")
	check(ld.flush(1060), "... and goes out after it")
	var lines := link.take()
	lines = lines.filter(func(l: String) -> bool: return not l.begins_with("ground "))  # unknown ground cells are asked once
	check(lines == ["cam goto 250.00 1130.00 -200.00", "cam goto 300.00 1130.00 -200.00"],
		"drag lines keep the height (ground unknown there: absolute): " + str(lines))
	ld.map_input(map, motion(map.world_to_screen(Vector2(400, -200)) + Vector2(3, 2)))
	ld.map_input(map, mouse(map.world_to_screen(Vector2(400, -200)) + Vector2(3, 2), MOUSE_BUTTON_LEFT, false))
	lines = link.take()
	check(not ld.dragging and lines == ["cam goto 400.00 1230.00 -200.00"], "release sends the final line at once, 30 m above the ground there: " + str(lines))
	check(sel_changes[0] == 0 and not ctx.doc.dirty and ctx.selection.primary == "", "the camera drag never touches selection or the document")
	# through MapView
	link.camera["pos"] = [100.0, 1130.0, -200.0]
	map._gui_input(mouse(map.world_to_screen(Vector2(100, -200)), MOUSE_BUTTON_LEFT, true))
	check(ld.dragging, "MapView hands the press to the camera drag")
	map._gui_input(mouse(map.world_to_screen(Vector2(100, -200)), MOUSE_BUTTON_LEFT, false))
	link.take()
	var spot := Vector2(500, 300)
	map._gui_input(mouse(map.world_to_screen(spot), MOUSE_BUTTON_MIDDLE, true, false, false))
	map._gui_input(mouse(map.world_to_screen(spot), MOUSE_BUTTON_MIDDLE, false))
	check(link.take().is_empty(), "a single middle click sends nothing")
	map._gui_input(mouse(map.world_to_screen(spot), MOUSE_BUTTON_MIDDLE, true, false, true))
	map._gui_input(mouse(map.world_to_screen(spot), MOUSE_BUTTON_MIDDLE, false))
	lines = link.take()
	check(lines == ["ground 500.00 300.00", "cam goto 500.00 1130.00 300.00 90.0 -30.0"], "middle double click: ground, then cam goto ground + 30 m, yaw kept, pitch -30: " + str(lines))
	var c0 := map.center
	map._gui_input(mouse(Vector2(300, 300), MOUSE_BUTTON_MIDDLE, true))
	var mm := motion(Vector2(340, 300))
	mm.relative = Vector2(40, 0)
	map._gui_input(mm)
	map._gui_input(mouse(Vector2(340, 300), MOUSE_BUTTON_MIDDLE, false))
	check(map.center.x < c0.x and link.take().is_empty(), "middle drag still pans")
	# S3 marker clicks: Level design is on, "Mark clicks" defaults to on
	check(ld.cursor_on and ld.on, "Mark clicks is on by default, Level design is on")
	var empty := Vector2(-60, 70)
	check(map.pick(map.world_to_screen(empty)) == "", "(test) the spot is empty map")
	click(map, empty)
	lines = link.take()
	check(lines == ["ground -60.00 70.00", "marker -60.00 1100.00 70.00"] and ld.has_cursor, "plain click on empty map: marker X Y Z at ground height: " + str(lines))
	check(ctx.selection.primary == "", "... and selects nothing")
	map._gui_input(mouse(map.world_to_screen(empty), MOUSE_BUTTON_LEFT, true))
	map._gui_input(motion(map.world_to_screen(empty) + Vector2(30, 20)))
	map._gui_input(mouse(map.world_to_screen(empty) + Vector2(30, 20), MOUSE_BUTTON_LEFT, false))
	check(link.take().is_empty(), "a box-select drag marks nothing")
	var eid := ""
	for id: String in ctx.doc.entities.keys():
		var wp: Vector2 = ctx.doc.world_pos(id)
		if map.pick(map.world_to_screen(wp)) == id and ctx.doc.get_entity(id).kind != "layer":
			eid = id
			break
	check(eid != "", "(test) an entity can be picked on the map")
	var ep: Vector2 = ctx.doc.world_pos(eid)
	click(map, ep)
	lines = link.take()
	check(ctx.selection.primary == eid and lines == ["ground %.2f %.2f" % [ep.x, ep.y], "marker %.2f 1100.00 %.2f" % [ep.x, ep.y]],
		"click on an entity: selected and its position marked: " + str(lines))
	ctx.selection.set_single("")
	# water: the marker sits on the surface, the camera never goes below it
	link.ground_y = 1000.0
	click(map, Vector2(-80, 90))
	lines = link.take()
	check(lines == ["ground -80.00 90.00", "marker -80.00 1024.00 90.00"], "ground under the sea: the marker is on the water surface: " + str(lines))
	ld._ground[ld._cell(Vector2(100, -200))] = 1000.0
	ld._ground[ld._cell(Vector2(250, -200))] = 990.0
	link.camera["pos"] = [100.0, 1004.0, -200.0]  # 4 m above the ground
	ld.map_input(map, mouse(map.world_to_screen(Vector2(100, -200)), MOUSE_BUTTON_LEFT, true))
	ld.map_input(map, motion(map.world_to_screen(Vector2(250, -200))))
	ld.flush(5000)
	ld.map_input(map, mouse(map.world_to_screen(Vector2(250, -200)), MOUSE_BUTTON_LEFT, false))
	lines = link.take().filter(func(l: String) -> bool: return not l.begins_with("ground "))
	check(lines == ["cam goto 250.00 1026.00 -200.00", "cam goto 250.00 1026.00 -200.00"], "drag over the sea: y floored at 1024 + 2 m: " + str(lines))
	link.ground_y = 980.0
	var wet := Vector2(-700, -500)
	map._gui_input(mouse(map.world_to_screen(wet), MOUSE_BUTTON_MIDDLE, true, false, true))
	map._gui_input(mouse(map.world_to_screen(wet), MOUSE_BUTTON_MIDDLE, false))
	lines = link.take()
	check(lines == ["ground -700.00 -500.00", "cam goto -700.00 1026.00 -500.00 90.0 -30.0"], "middle double click over the sea: floored at 1026: " + str(lines))
	var lake := Entity.new()
	lake.id = "lake_t"
	lake.kind = "water_box"
	lake.props = {"size": [400, 400], "pos": [3000.0, 1200.0, 3000.0]}
	check(ctx.doc.entities.has("lake_t") == false, "(test) lake id is free")
	ctx.doc.entities["lake_t"] = lake
	var lake_w := ld.water_level(Vector2(3000, 3000))
	ctx.doc.entities.erase("lake_t")
	check(lake_w == 1200.0, "a lake box raises the water level there: " + str(lake_w))
	check(ld.water_level(Vector2(-700, -500)) == 1024.0 and is_equal_approx(ld.above_water(Vector2(-700, -500), 900.0), 1026.0), "no lake: sea level 1024 + margin")
	# Alt+click works with Level design off, plain clicks do not mark
	ld.set_on(false)
	link.take()
	link.ground_y = 1100.0
	click(map, Vector2(-40, 50))
	check(link.take().is_empty(), "Level design off: a plain click marks nothing")
	click(map, Vector2(-50, 60), true)
	lines = link.take()
	check(lines == ["marker -50.00 1100.00 60.00"] and ld.has_cursor, "Alt+click with Level design off: marker: " + str(lines))
	link.link_state.emit(GameLink.CONNECTED)
	check(link.take().has("marker -50.00 1100.00 60.00"), "reconnect re-sends the marker")
	# opt-out
	ld.set_cursor(false)
	check(link.take() == ["marker off"] and not ld.has_cursor, "Mark clicks off: marker off")
	ld.set_on(true)
	link.take()
	click(map, Vector2(-30, 40))
	click(map, Vector2(-50, 60), true)
	check(link.take().is_empty(), "Mark clicks off: neither plain nor Alt clicks mark")
	ld.set_cursor(true)
	ov.drive_here()
	check(not ld.on and link.take().has("ld off"), "Drive here leaves Level design (visible, walking Rico)")
	test_camera_back(ov, ld, link, map)
	link.state = GameLink.OFFLINE
	host.queue_free()
	await process_frame
