extends SceneTree
## S3D-V shots (windowed, not a suite): the 3D view on a copy of the S3D test project, saved to build/s3d/v/shots/*.png.
## Run (from workspace/godot/editor, JC3_LINK_FILE pointing at a stub):
##   ..\Godot_v4.7.2-stable_win64_console.exe --path . -s res://tests/s3dv_shots.gd --log-file <abs path> -- [project dir]
## Views: the island from above, a road with objects, the selection, side by side with the map, the window at 1280x720.

var out := ""
var main: Control
var v: View3D


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	out = Paths.workspace().path_join("build/s3d/v/shots")
	DirAccess.make_dir_recursive_absolute(out)
	var args := OS.get_cmdline_user_args()
	var proj := args[0] if args.size() > 0 else Paths.workspace().path_join("build/s3dv_test/scene.jc3proj")
	Engine.set_meta(BuildPlay.OPEN_META, proj)
	root.size = Vector2i(1600, 900)
	main = load("res://main.tscn").instantiate()
	root.add_child(main)
	for i in 10:
		await process_frame
	v = main.view_3d
	main.ctx.actions.run("view.3d_view")
	await _settle()
	await _shot("01_island_overview")
	# a road and the objects near it
	var road := ""
	for id: String in v.roads.ids():
		road = id
		break
	if road != "":
		main.ctx.selection.set_single(road)
		v.frame_selection()
		v.cam.pitch = -25.0
		await _settle()
		await _shot("02_road_selected")
	var obj := ""
	for id: String in v.objects.ids():
		if (main.doc.get_entity(id) as Entity).kind == "building":
			obj = id
			break
	if obj == "" and not v.objects.ids().is_empty():
		obj = v.objects.ids()[0]
	if obj != "":
		main.ctx.selection.set_single(obj)
		v.frame_selection()
		v.cam.dist *= 1.6
		v.cam.pitch = -20.0
		await _settle()
		await _shot("03_object_selected")
	var prop := ""
	for id: String in v.objects.ids():
		if v.objects.has_model(id):
			prop = id
			break
	print("model previews drawn: ", v.objects.ids().filter(func(i: String) -> bool: return v.objects.has_model(i)).size())
	if prop != "":
		main.ctx.selection.set_single(prop)
		v.frame_selection()
		v.cam.pitch = -18.0
		await _settle()
		await _shot("04_model_preview")
	# low over the coast
	v.frame_home()
	v.cam.dist *= 0.25
	v.cam.pitch = -12.0
	await _settle()
	await _shot("05_low_view")
	# the 3D sculpt (S3D-B's sample: a tunnel along z 6140 from x -10605, an overhang at (-10652, 6052))
	var t0 := Time.get_ticks_msec()
	while v.sculpt.runs == 0 and Time.get_ticks_msec() - t0 < 30000:
		await process_frame
	print("sculpt meshes: ", v.sculpt.mesh_count(), " chunks ", v.sculpt.chunk_count, " ", v.sculpt.last_error)
	var gy := v.probe.height(Vector2(-10620, 6140))
	v.cam.pivot = Vector3(-10605, gy - 2.0, 6140)
	v.cam.yaw = 90.0
	v.cam.pitch = -8.0
	v.cam.dist = 70.0
	await _settle()
	await _shot("07_tunnel_mouth")
	v.set_show("sculpt", false)
	await _settle()
	await _shot("07b_tunnel_mouth_sculpt_hidden")
	v.set_show("sculpt", true)
	v.cam.pivot = Vector3(-10560, gy - 2.0, 6140)
	v.cam.yaw = 90.0
	v.cam.pitch = -3.0
	v.cam.dist = 6.0
	await _settle()
	await _shot("08_inside_bore")
	var oy := v.probe.height(Vector2(-10652, 6052))
	v.cam.pivot = Vector3(-10652, oy, 6052)
	v.cam.yaw = 0.0
	v.cam.pitch = -12.0
	v.cam.dist = 60.0
	await _settle()
	await _shot("09_overhang")
	v.cam.yaw = 270.0
	await _settle()
	await _shot("09b_overhang_side")
	# side by side with the map
	main.shell.set_side_by_side(true)
	await _settle()
	await _shot("06_side_by_side", true)
	main.shell.set_side_by_side(false)
	# ui-guidelines §9: the smallest supported window at Interface scale 150 %, the whole window (bar, hint, menus fit)
	root.size = Vector2i(1280, 720)
	EditorTheme.set_scale(main.get_window(), 1.5)
	v.frame_home()
	await _settle()
	await _shot("10_window_1280x720_150", true)
	print("1280x720 150 %%: view %s at %s, min %s; container min %s; bar %s min %s; info %s; parent %s %s" % [v.size, v.global_position,
		v.get_combined_minimum_size(), v.container.get_combined_minimum_size(), v.info.get_parent().size,
		(v.info.get_parent() as Control).get_combined_minimum_size(), v.info.size, v.get_parent().name, (v.get_parent() as Control).size])
	main.shell.set_side_by_side(true)
	await _settle()
	await _shot("11_side_by_side_1280x720_150", true)
	main.shell.set_side_by_side(false)
	EditorTheme.set_scale(main.get_window(), 1.0)
	quit(0)


func _settle() -> void:
	var t0 := Time.get_ticks_msec()
	for i in 6:
		await process_frame
	while Time.get_ticks_msec() - t0 < 15000:
		await process_frame
		if v.terrain.pending() == 0:
			break
	for i in 6:
		await process_frame


func _shot(name: String, window: bool = false) -> void:
	await RenderingServer.frame_post_draw
	var img: Image = root.get_texture().get_image() if window else v.viewport.get_texture().get_image()
	if img == null:
		print("no image for ", name)
		return
	img.save_png(out.path_join(name + ".png"))
	print("shot ", name, " ", img.get_size(), " | ", v.info.text)
