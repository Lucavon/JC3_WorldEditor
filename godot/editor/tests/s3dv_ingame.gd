extends SceneTree
## S3D-V in the game (not a suite): the 3D view's game camera actions against the RUNNING game, through the editor's real link.
## Needs the game in the world, started by the caller through the slot lease (build/s3d/RULES.md §4). Windowed (the 3D view renders);
## opens a copy of the S3D test project (build/s3dv_test/scene.jc3proj, made by run_s3dv_tests.gd), saves nothing.
## Checks: Camera from game (the 3D eye = the game camera), Game camera to the 3D view (the game camera arrives at the 3D pose, yaw and
## pitch), Follow (a game camera move is followed). Shots: the 3D view and the game from the same pose, in build/s3d/v/ingame/.
## Ends with `cam off` (the camera back to Rico). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64.exe --path . -s res://tests/s3dv_ingame.gd --log-file <abs path>

var out := ""
var main: Control
var v: View3D
var failed := 0
var passed := 0


func _initialize() -> void:
	_run.call_deferred()


func check(ok: bool, what: String) -> void:
	if ok:
		passed += 1
		print("  ok   ", what)
	else:
		failed += 1
		print("  FAIL ", what)


func _run() -> void:
	out = Paths.workspace().path_join("build/s3d/v/ingame")
	DirAccess.make_dir_recursive_absolute(out)
	Engine.set_meta(BuildPlay.OPEN_META, Paths.workspace().path_join("build/s3dv_test/scene.jc3proj"))
	root.size = Vector2i(1600, 900)
	main = load("res://main.tscn").instantiate()
	root.add_child(main)
	for i in 10:
		await process_frame
	v = main.view_3d
	var acts: Actions = main.ctx.actions
	var link: GameLink = main.ctx.link
	acts.run("view.3d_view")
	print("link file ", link.link_file)
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < 90000 and (not v.game_connected() or v.game_camera().is_empty()):
		await process_frame
	check(v.game_connected() and not v.game_camera().is_empty(), "the editor is connected and the game sends its camera (%d ms)" % (Time.get_ticks_msec() - t0))
	if failed > 0:
		_end()
		return
	print("game camera ", link.camera)
	# 1. Camera from game
	check(acts.available("view3d.camera_from_game")["reason"] == "", "Camera from game is available with the game")
	var g := v.game_camera()
	acts.run("view3d.camera_from_game")
	check(v.cam.eye().distance_to(g["pos"]) < 0.5 and absf(angle_difference(deg_to_rad(v.cam.yaw), deg_to_rad(g["yaw"]))) < 0.02
		and absf(v.cam.pitch - float(g["pitch"])) < 1.0, "Camera from game: the 3D eye is the game camera (%s yaw %.1f pitch %.1f)" % [v.cam.eye(), v.cam.yaw, v.cam.pitch])
	await _settle()
	await _pair("20_from_game")
	# 2. Game camera to the 3D view: 60 m higher, turned 90 degrees, looking down 30 degrees
	check(v.cam.eye().distance_to(g["pos"]) < 0.5, "... and stays there once the ground has loaded (no home framing over it): %s" % v.cam.eye())
	var p2: Vector3 = g["pos"] + Vector3(0, 60, 0)
	var yaw2 := fposmod(float(g["yaw"]) + 90.0, 360.0)
	v.cam.set_eye(p2, yaw2, -30.0)
	check(acts.available("view3d.go_to_in_game")["reason"] == "", "Game camera to the 3D view is available with the game")
	print("go to line: ", v.go_to_line())
	acts.run("view3d.go_to_in_game")
	t0 = Time.get_ticks_msec()
	var arrived := false
	while Time.get_ticks_msec() - t0 < 15000:
		await process_frame
		var c := v.game_camera()
		if not c.is_empty() and (c["pos"] as Vector3).distance_to(p2) < 2.0:
			arrived = true
			break
	var c2 := v.game_camera()
	print("game camera after go to: ", link.camera)
	check(arrived, "Game camera to the 3D view: the game camera arrives (%s, wanted %s)" % [c2.get("pos"), p2])
	check(not c2.is_empty() and absf(angle_difference(deg_to_rad(float(c2["yaw"])), deg_to_rad(yaw2))) < 0.03 and absf(float(c2["pitch"]) + 30.0) < 1.5,
		"... with the 3D view's heading and pitch (yaw %.1f / %.1f, pitch %.1f / -30)" % [float(c2.get("yaw", 0)), yaw2, float(c2.get("pitch", 0))])
	await _settle()
	await _pair("21_go_to")
	# 3. Follow: the game camera moves (a goto sent like any other sender would), the 3D view follows
	acts.run("view3d.follow_game")
	check(v.follow_game, "Follow is on")
	var p3 := p2 + Vector3(120, 0, -80)
	var g3 := v.probe.height(Vector2(p3.x, p3.z))
	if not is_nan(g3):
		p3.y = maxf(p3.y, g3 + 60.0)  # over the ground (the first run put the camera 2.5 m under a slope)
	link.fire("cam goto %.2f %.2f %.2f %.1f %.1f" % [p3.x, p3.y, p3.z, yaw2, -20.0])
	t0 = Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < 15000 and v.cam.eye().distance_to(p3) > 2.0:
		await process_frame
	check(v.cam.eye().distance_to(p3) < 2.0, "Follow: the 3D view follows a game camera move (%s, wanted %s)" % [v.cam.eye(), p3])
	await _settle()
	await _pair("22_follow")
	acts.run("view3d.follow_game")
	check(not v.follow_game, "Follow is off again")
	_end()


func _end() -> void:
	if main != null and main.ctx.link != null and v != null and v.game_connected():
		main.ctx.link.fire("cam off")
		for i in 30:
			await process_frame
	print("%d checks, %d failed" % [passed + failed, failed])
	quit(1 if failed > 0 else 0)


func _settle() -> void:
	var t0 := Time.get_ticks_msec()
	for i in 6:
		await process_frame
	while Time.get_ticks_msec() - t0 < 15000:
		await process_frame
		if v.terrain.pending() == 0:
			break
	for i in 10:
		await process_frame


## The 3D view and the game from the same pose (the game's shot through the harness pipe).
func _pair(name: String) -> void:
	await RenderingServer.frame_post_draw
	var img := v.viewport.get_texture().get_image()
	if img != null:
		img.save_png(out.path_join(name + "_3d.png"))
	var o: Array = []
	var code := OS.execute(Paths.python(), ["-X", "utf8", "-E", Paths.workspace().path_join("tools/game.py"), "shot", "--scale", "2", "--out",
		out.path_join(name + "_game.png")], o, true)
	print("pair ", name, " game shot exit ", code, " ", str(o[0]).strip_edges().right(200) if not o.is_empty() else "", " | ", v.info.text)
