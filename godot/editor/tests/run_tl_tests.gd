extends SceneTree
## TL tests: a test run can never reach the real game. Since a pipe `quit` from a scene test once killed a tester's game, the rules are:
##   - a headless run's GameLink / GameIni default to files that do not exist (JC3_LINK_FILE / JC3_INI_FILE override, run_godot_tests.py sets them);
##   - BuildRunner refuses, in a headless run, every job that runs game.py, game_link.py or build.py install / uninstall / finish-live
##     (exit 99, "TL-BLOCKED" in the output: tools/editor/run_godot_tests.py fails any suite that prints it).
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_tl_tests.gd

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
	BuildRunner.quiet_blocks = true  # this suite triggers the guard on purpose: no TL-BLOCKED mark (the runner would fail it)
	test_defaults()
	test_classifier()
	await test_guard()
	await test_scene()
	await test_stale_chip()
	BuildRunner.quiet_blocks = false
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_defaults() -> void:
	print("TL: link and ini defaults in a test run")
	check(DisplayServer.get_name() == "headless", "this is a headless run")
	var lf := GameLink.default_link_file()
	check(not FileAccess.file_exists(lf) and lf != GameLink.real_link_file(), "the default link file is not the game's (%s)" % lf.get_file())
	var ini := GameIni.default_path()
	check(not FileAccess.file_exists(ini) and ini != GameIni.real_path(), "the default ini is not the game's (%s)" % ini.get_file())
	check(GameLink.real_link_file().ends_with("jc3mod_link.json") and GameIni.real_path().ends_with("jc3mod.ini"), "the real paths are still known (for the real editor)")
	var saved := OS.get_environment("JC3_LINK_FILE")
	OS.set_environment("JC3_LINK_FILE", "X:/elsewhere/link.json")
	check(GameLink.default_link_file() == "X:/elsewhere/link.json", "JC3_LINK_FILE overrides")
	if saved == "":
		OS.unset_environment("JC3_LINK_FILE")
	else:
		OS.set_environment("JC3_LINK_FILE", saved)
	var l := GameLink.new()
	check(l.link_file == GameLink.default_link_file() and GameLink.read_link_file(l.link_file).is_empty(), "a new GameLink has no game to find")
	l.free()
	var r := GameIni.set_link(true)
	check(not r["ok"], "enable_link on the default ini changes nothing (no such file in a test run)")


func test_classifier() -> void:
	print("TL: which jobs touch the game")
	var ws := BuildRunner.workspace()
	var game := BuildRunner.py_job("x", "tools/game.py", ["stop"])
	var link := BuildRunner.py_job("x", "tools/game_link.py", ["sync", "plan.json"])
	var inst := BuildRunner.py_job("x", "tools/editor/build.py", ["install", ws + "/build/x"])
	var uninst := BuildRunner.py_job("x", "tools/editor/build.py", ["uninstall", "hm_island"])
	var fin := BuildRunner.py_job("x", "tools/editor/build.py", ["finish-live"])
	var live := BuildRunner.py_job("x", "tools/editor/build.py", ["install", "d", "--live"])
	check(BuildRunner.touches_game(game) and BuildRunner.touches_game(link) and BuildRunner.touches_game(inst) and BuildRunner.touches_game(uninst) and BuildRunner.touches_game(fin) and BuildRunner.touches_game(live),
		"game.py, game_link.py, build.py install / uninstall / finish-live are game jobs")
	var build := BuildRunner.py_job("x", "tools/editor/build.py", ["build", "p.jc3proj", "--out", "o"])
	var plan := BuildRunner.py_job("x", "tools/editor/build.py", ["plan", "a", "b", "--json", "p"])
	var np := BuildRunner.py_job("x", "tools/editor/new_project.py", ["ground", "p", "1", "2"])
	var win := {"title": "w", "exe": "python", "args": ["-u", "E:\\x\\tools\\game.py", "tp"]}
	check(not BuildRunner.touches_game(build) and not BuildRunner.touches_game(plan) and not BuildRunner.touches_game(np), "build, plan and new_project are not")
	check(BuildRunner.touches_game(win), "backslash paths too")


func run_chain(jobs: Array) -> Array:
	var r := BuildRunner.new()
	root.add_child(r)
	r.start(jobs)
	var res = await r.chain_finished
	r.queue_free()
	return res


func test_guard() -> void:
	print("TL: the runner refuses game jobs (nothing is spawned)")
	BuildRunner.blocked_jobs.clear()
	for job: Dictionary in [BuildRunner.py_job("stop the game", "tools/game.py", ["stop"]), BuildRunner.py_job("install", "tools/editor/build.py", ["install", "x"]),
			BuildRunner.py_job("reload", "tools/game_link.py", ["sync", "p"])]:
		var res: Array = await run_chain([job])
		var done: Array = res[0]
		check(not res[1] and done[0]["exit"] == 99 and str(done[0]["lines"]).contains("blocked"), "%s: refused with exit 99" % job["title"])
	check(BuildRunner.blocked_jobs == ["stop the game", "install", "reload"], "every refusal is recorded: " + str(BuildRunner.blocked_jobs))
	var ok: Array = await run_chain([{"title": "harmless", "exe": BuildRunner.python(), "args": ["-c", "print('hello')"]}])
	check(ok[1] and ok[0][0]["exit"] == 0 and str(ok[0][0]["lines"]).contains("hello"), "an ordinary python job still runs")


func test_scene() -> void:
	print("TL: the editor scene in a test run")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var link: GameLink = main.ctx.link
	check(not FileAccess.file_exists(link.link_file) and link.state != GameLink.CONNECTED, "the shell's GameLink has no game to attach to")
	var bp: BuildPlay = main.build_play
	BuildRunner.blocked_jobs.clear()
	bp.stop_game()
	var res = await bp.runner.chain_finished
	check(BuildRunner.blocked_jobs == ["stop the game"] and res[0][0]["exit"] == 99, "Stop game from the editor in a test run is refused, not executed")
	bp._on_menu(BuildPlay.Menu.ENABLE_LINK)
	check(not FileAccess.file_exists(GameIni.default_path()), "Switch the game link on does not create or edit an ini in a test run")
	main.queue_free()
	host.queue_free()
	await process_frame


func test_stale_chip() -> void:
	print("TL: a connected game that goes quiet is not 'following'")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var map := MapView.new()
	map.size = Vector2(800, 600)
	host.add_child(map)
	var doc: Document = StubProjectLoader.new().make_test_project()
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.selection = Selection.new()
	ctx.link = GameLink.new()
	map.setup(doc, ctx)
	var ov: GameOverlay = map.game_overlay
	var now := [1000]
	ctx.link.clock = func() -> int: return now[0]
	ctx.link.state = GameLink.CONNECTED
	ctx.link.last_pose_ms = 1000
	ov.follow.follow = true
	ov.follow.sent_count = 1  # LV2: "following" needs a frame the game applied in a loaded world
	ctx.link.world_ready = true
	ctx.link.camera = {"mode": "target"}
	check(ov.chip_state() == "following", "fresh poses: following")
	now[0] = 1000 + GameOverlay.STALE_MS + 1000
	check(ov.chip_state() == "no_signal" and ov.chip_text().contains("no signal"), "no pose for %d s: %s" % [GameOverlay.STALE_MS / 1000, ov.chip_text()])
	ctx.link.last_pose_ms = now[0]
	check(ov.chip_state() == "following", "a new pose clears it")
	ctx.link.state = GameLink.OFFLINE
	check(ov.chip_state() != "following" and ov.chip_state() != "connected", "no connection: never following")
	host.queue_free()
	await process_frame
