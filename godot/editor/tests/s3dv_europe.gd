extends SceneTree
## S3D-V: the 3D view on the 65 km Europe project, READ ONLY (no main.tscn: nothing saves, nothing exports into its build). Loads the
## project as the editor does, makes a View3D on a bare context, measures what the view adds to the open (it builds nothing while hidden),
## then shows it, flies 5 km at 300 m over the ground and prints tiles, pending work, resident heights, frame times and memory.
## Run (windowed, from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --path . -s res://tests/s3dv_europe.gd --log-file <abs> -- <project dir>

func _initialize() -> void:
	_run.call_deferred()


func _mem() -> String:
	var out: Array = []
	OS.execute("powershell", ["-NoProfile", "-Command", "(Get-Process -Id %d).PrivateMemorySize64" % OS.get_process_id()], out)
	var priv := float(str(out[0]).strip_edges()) / 1048576.0 if not out.is_empty() else -1.0
	return "private %.0f MB, static %.0f MB, video %.0f MB" % [priv, Performance.get_monitor(Performance.MEMORY_STATIC) / 1048576.0,
		Performance.get_monitor(Performance.RENDER_VIDEO_MEM_USED) / 1048576.0]


func _run() -> void:
	var proj: String = OS.get_cmdline_user_args()[0]
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	print("before load: ", _mem())
	var t0 := Time.get_ticks_msec()
	var doc := JC3ProjLoader.new().load_project(proj)
	print("project loaded in %d ms (%d entities): %s" % [Time.get_ticks_msec() - t0, doc.entities.size(), _mem()])
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.selection = Selection.new()
	ctx.selection.bind(doc)
	ctx.set_project(proj)
	root.size = Vector2i(1280, 720)
	var v := View3D.new()
	t0 = Time.get_ticks_usec()
	v.setup(ctx)
	v.sculpt.out_root = Paths.workspace().path_join("build/s3dv_test/europe_sculpt")
	v.visible = false
	root.add_child(v)
	v.set_anchors_preset(Control.PRESET_FULL_RECT)
	for i in 30:
		await process_frame
	print("view made + 30 hidden frames: setup %.1f ms, tiles %d: %s" % [(Time.get_ticks_usec() - t0) / 1000.0, v.terrain.tile_count(), _mem()])
	v.visible = true
	var w := WorldBounds.of_doc(doc).rect
	var start := w.get_center() + Vector2(-2500, 0)
	t0 = Time.get_ticks_msec()
	var first_tiles := -1
	var worst := 0.0
	var frames := 0
	var path_s := 30.0
	var last_print := 0
	var prev := Time.get_ticks_usec()
	while true:
		var now := Time.get_ticks_msec()
		var t := (now - t0) / 1000.0
		if t > path_s + 10.0:
			break
		var x := start.x + 5000.0 * clampf(t / path_s, 0.0, 1.0)
		var g := v.probe.height(Vector2(x, start.y))
		v.cam.yaw = 90.0
		v.cam.pitch = -20.0
		v.cam.dist = 300.0
		v.cam.pivot = Vector3(x, (g if not is_nan(g) else 1024.0), start.y) + v.cam.forward() * 0.0
		await process_frame
		var us := Time.get_ticks_usec()
		var ft := (us - prev) / 1000.0
		prev = us
		frames += 1
		if frames > 5:
			worst = maxf(worst, ft)
		if first_tiles < 0 and v.terrain.shown_count() > 0:
			first_tiles = now - t0
		if now - last_print > 2000:
			last_print = now
			print("t %4.1f s  x %.0f  ground %.0f  tiles %d shown %d pending %d  heights %.1f MB  built %d (last %.1f ms)  %s" % [t, x,
				g - 1024.0, v.terrain.tile_count(), v.terrain.shown_count(), v.terrain.pending(), v.terrain.resident_bytes() / 1048576.0,
				v.terrain.built_count, v.terrain.last_build_ms, _mem()])
	print("first tiles shown after %d ms; %d frames, worst frame %.1f ms, mean %.1f ms" % [first_tiles, frames, worst, (Time.get_ticks_msec() - t0) / float(frames)])
	print("RESULT tiles %d heights %.1f MB %s" % [v.terrain.tile_count(), v.terrain.resident_bytes() / 1048576.0, _mem()])
	v.queue_free()
	await process_frame
	quit(0)
