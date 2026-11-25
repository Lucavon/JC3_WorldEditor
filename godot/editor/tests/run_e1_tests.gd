extends SceneTree
## E1 tests (build runner, summaries, recent projects, new project). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_e1_tests.gd
## Exit code 0 = all passed. Writes only build/e1_test/ (workspace-relative).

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
	test_summarize()
	test_check_results()
	test_game_helpers()
	test_recent()
	test_new_project()
	await test_runner()
	await test_shell()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/e1_test")
	DirAccess.make_dir_recursive_absolute(d)
	return d


func test_summarize() -> void:
	print("E1: build summary")
	var good := PackedStringArray(["x -> y: origin [0]", "  terrain check (5 s)", "done in 87 s; ran: terrain, navmesh",
		"template-leak lint: 1 prop", "total: 26 leaked fields in 4 classes (add the field)"])
	var s := BuildRunner.summarize(good, 0)
	check(s["ok"] and s["leaks"] == 26 and s["ran"] == ["terrain", "navmesh"] and s["seconds"] == 87.0, "success parsed: ran, seconds, leaks")
	check(String(s["headline"]).begins_with("Build OK in 87 s"), "success headline")
	s = BuildRunner.summarize(PackedStringArray(["a", "done in 1 s; ran: nothing (all unchanged)", "total: 0 leaked fields in 0 classes"]), 0)
	check(s["ok"] and s["ran"].is_empty() and s["leaks"] == 0, "all unchanged is a pass")
	var bad := PackedStringArray(["navmesh: building", "BUILD FAILED", "navmesh: check navcheck.py FAILED: tile 3 has errors (log x)", "  tile 3: 2 errors"])
	s = BuildRunner.summarize(bad, 1)
	check(not s["ok"] and s["headline"] == "BUILD FAILED" and s["details"].size() == 3, "failure: headline + the failing lines")
	check(not BuildRunner.summarize(good, 1)["ok"], "a non-zero exit is a failure even with a done line")
	check(not BuildRunner.summarize(PackedStringArray(["half"]), 0)["ok"], "no 'done' line is not a pass")
	check(BuildRunner.summarize(good, 1, true)["headline"] == "Build cancelled", "cancelled")
	check(not BuildRunner.summarize(PackedStringArray(["project invalid:", "  layer x: bad"]), 1)["ok"], "invalid project")


func test_check_results() -> void:
	print("E1: check results from the work logs")
	var out := _tmp().path_join("checks")
	for d in ["terrain", "navmesh", "tracks"]:
		DirAccess.make_dir_recursive_absolute(out.path_join("work/" + d))
	_write(out.path_join("work/terrain/check.log"), "lots\nfiles with errors: 0 of 85\n")
	_write(out.path_join("work/navmesh/navcheck.log"), "x\n38 tiles (a, b), 0 with errors\n")
	_write(out.path_join("work/tracks/r6_track.log"), "blah\nCHECK OK\n")
	var r := BuildRunner.check_results(out)
	check(r.size() == 3 and r.all(func(c): return c["ok"]), "three passing checks")
	_write(out.path_join("work/terrain/check.log"), "files with errors: 2 of 85\n")
	_write(out.path_join("work/tracks/r6_track.log"), "no ok here\n")
	r = BuildRunner.check_results(out)
	check(not r[0]["ok"] and "2 of 85" in r[0]["text"], "terrain errors fail")
	check(not r[2]["ok"], "tracks without CHECK OK fail")
	check(BuildRunner.check_results(_tmp().path_join("nothing_here")).is_empty(), "no logs, no results")


func _write(p: String, t: String) -> void:
	var f := FileAccess.open(p, FileAccess.WRITE)
	f.store_string(t)


func test_game_helpers() -> void:
	print("E1: game status and teleport arguments")
	check(not BuildRunner.parse_game_status("error: cannot open \\\\.\\pipe\\jc3mod", 2)["running"], "no pipe = not running")
	check(BuildRunner.parse_game_status("{\"ok\": true, \"frames\": 5}", 0)["running"], "answering pipe = running")
	check(BuildRunner.tp_args(Vector2(-10120, 5796), 8.21, 90.0) == ["-10120.0", "1034.21", "5796.0", "--heading", "90.0", "--land"], "tp args on the ground (--land: held until the collision ray hits)")
	var fl := BuildRunner.tp_args(Vector2(1, 2), -1.0, 0.0)
	check(fl[1] == "1224.0" and fl.has("--float"), "unknown ground: 200 m up with --float")


func test_recent() -> void:
	print("E1: recent projects")
	var l := BuildPlay.push_recent(["a", "B", "c"], "b")
	check(l == ["b", "a", "c"], "moved to the front, case-insensitive duplicate dropped")
	var many: Array = []
	for i in 12:
		many = BuildPlay.push_recent(many, "p%d" % i)
	check(many.size() == BuildPlay.RECENT_MAX and many[0] == "p11", "capped at %d" % BuildPlay.RECENT_MAX)
	var f := _tmp().path_join("recent.json")
	var proj := _tmp().path_join("recent_proj")
	DirAccess.make_dir_recursive_absolute(proj)
	_write(proj.path_join("project.json"), "{}")
	BuildPlay.save_recent([proj, _tmp().path_join("gone")], f)
	check(BuildPlay.load_recent(f) == [proj], "load drops folders that are gone")
	check(BuildPlay.load_recent(_tmp().path_join("none.json")).is_empty(), "no file, no list")


func test_new_project() -> void:
	print("E1: new project")
	var p := _tmp().path_join("new_proj.jc3proj")
	if DirAccess.dir_exists_absolute(p):
		_rm(p)
	check(BuildPlay.create_project(p, "Bad Name", 1, 6) != "", "bad name refused")
	var err := BuildPlay.create_project(p, "e1_test_proj", 2, 5)
	check(err == "", "created (%s)" % err)
	check(BuildPlay.create_project(p, "e1_test_proj", 2, 5) != "", "existing project refused")
	var doc: Document = JC3ProjLoader.new().load_project(p)
	check(doc != null and doc.ids_of_kind("layer").size() == 1, "the editor loads it")
	if doc:
		var o := doc.world_pos(doc.ids_of_kind("layer")[0])
		check(o == Vector2(-16384 + 2 * 4096, -16384 + 5 * 4096), "layer origin from the cell")
		check(str(doc.meta["project"]["name"]) == "e1_test_proj" and doc.meta["project"]["build"]["out"] == "build/e1_test_proj", "project.json")
	var out: Array = []
	var code := OS.execute(BuildRunner.python(), [BuildRunner.workspace().path_join("tools/editor/jc3proj.py"), "check", p], out, true)
	check(code == 0 and "0 errors" in str(out[0]), "the builder's validator accepts it")
	out.clear()
	OS.execute(BuildRunner.python(), [BuildRunner.workspace().path_join("tools/editor/new_project.py"), "ground", p, str(o_x(2) + 2048), str(o_z(5) + 2048)], out, true)
	check("GROUND 6" in str(out[0]) or "GROUND 7" in str(out[0]), "ground height at the island centre: %s" % str(out[0]).strip_edges())


func _rm(d: String) -> void:
	for f in DirAccess.get_files_at(d):
		DirAccess.remove_absolute(d.path_join(f))
	for sub in DirAccess.get_directories_at(d):
		_rm(d.path_join(sub))
	DirAccess.remove_absolute(d)


func o_x(k: int) -> int:
	return -16384 + 4096 * k


func o_z(k: int) -> int:
	return -16384 + 4096 * k


func test_runner() -> void:
	print("E1: runner (real subprocesses)")
	var r := BuildRunner.new()
	root.add_child(r)
	var lines: Array = []
	r.line.connect(func(t: String, e: bool) -> void: lines.append([t, e]))
	var py := BuildRunner.python()
	var ok_job := {"title": "two lines", "exe": py, "args": ["-u", "-c", "import sys;print('a');print('b');print('err',file=sys.stderr)"]}
	check(r.start([ok_job, ok_job.duplicate()]), "chain starts")
	check(not r.start([ok_job]), "a second chain is refused while one runs")
	var res: Array = await r.chain_finished
	check(res[1] and res[0].size() == 2, "both jobs ran and passed")
	check(lines.filter(func(l): return l[0] == "a").size() == 2 and lines.any(func(l): return l[0] == "err" and l[1]), "stdout and stderr streamed as lines")
	check(res[0][0]["lines"].size() == 3, "the job keeps its lines")
	lines.clear()
	var bad := {"title": "fails", "exe": py, "args": ["-u", "-c", "import sys;print('x');sys.exit(3)"]}
	r.start([bad, ok_job])
	res = await r.chain_finished
	check(not res[1] and res[0].size() == 1 and res[0][0]["exit"] == 3, "the chain stops at the first failing job, exit code kept")
	var nope := {"title": "missing", "exe": "no_such_program_e1", "args": []}
	r.start([nope])
	res = await r.chain_finished
	check(not res[1], "a program that does not start fails the chain")
	var slow := {"title": "slow", "exe": py, "args": ["-u", "-c", "import time;print('go',flush=True);time.sleep(30)"]}
	r.start([slow])
	await r.job_started
	var t0 := Time.get_ticks_msec()
	while r.current.get("lines", PackedStringArray()).is_empty() and Time.get_ticks_msec() - t0 < 10000:
		await process_frame
	r.cancel()
	res = await r.chain_finished
	check(not res[1] and res[0][0]["canceled"] and Time.get_ticks_msec() - t0 < 15000, "cancel stops a running command")
	check(not r.running, "idle again")
	r.queue_free()


func test_shell() -> void:
	print("E1: the shell with the Build / Install / Play buttons")
	var main: Control = load("res://main.tscn").instantiate()
	root.add_child(main)
	await process_frame
	var bp: BuildPlay = main.build_play
	check(bp != null and bp.play_btn != null and bp.more_btn != null, "Play button and the step menu exist (U1)")
	var pm := bp.project_menu.get_popup()
	var texts: Array = []
	for i in pm.item_count:
		texts.append(pm.get_item_text(i))
	check(texts.has("Save") and texts.has("New island...") and texts.has("Open project...") and texts.has("Save as copy...") and texts.has("Recent"), "Project menu has Save, New, Open, Save as copy, Recent (other features may add items): " + str(texts))
	check(bp.build_dir().ends_with("build/hm_island"), "build dir from project.json: " + bp.build_dir())
	var t := bp.play_target()
	check(t["pos"] == main.map.center and "map view" in t["what"], "Play without a selection: from the map view centre (U1)")
	var ids: Array = main.doc.ids_of_kind("building")
	if not ids.is_empty():
		main.map.selected = ids[0]
		t = bp.play_target()
		check((t["pos"] as Vector2).x == main.doc.world_pos(ids[0]).x and t["pos"].y > main.doc.world_pos(ids[0]).y and "selected" in t["what"] and "facing" in t["what"], "Play with a selection: in front of that entity, facing it (PG2)")
	bp.log_pane.begin("t")
	check(bp.log_pane.cancel_btn.disabled == false, "log pane: Cancel enabled while running")
	bp.log_pane.set_banner("done", "ok")
	check(bp.log_pane.cancel_btn.disabled, "log pane: Cancel disabled when idle")
	bp.log_pane.append_line("a [b] line", false)
	main.queue_free()
	for i in 6:  # let the shell and its worker threads go before quit() (a quit during teardown crashed the engine at exit)
		await process_frame
