extends SceneTree
## PG tests: Play puts the player on the ground. Link answer (`ground X Z`, ray / ghf) + the python probe (baked / source / lod9 / ghf)
## are merged by PlayFlow.choose_ground; over vanilla land the player is never sent "200 m up with --float". Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_pg_tests.gd
## Exit code 0 = all passed. No process is started, no game is touched.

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
	test_parsers()
	test_choose()
	test_vanilla_height()
	test_targets()
	test_crash_headline()
	test_restart_choice_store()
	await test_flow()
	await test_restart_and_stop()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


class FakeLink extends GameLink:
	var asked: Array = []
	var reply: Dictionary = {}
	var hold := false  ## keep the callback until release()
	var _held := Callable()

	func request(line: String, cb: Callable = Callable(), _timeout_ms: int = 5000) -> int:
		asked.append(line)
		if hold:
			_held = cb.bind(reply)
		else:
			cb.call(reply)
		return 1

	func release() -> void:
		_held.call()


func test_parsers() -> void:
	print("PG: parsing the two sources")
	var a := PlayFlow.parse_ground_answer(PackedStringArray(["GROUND 12.50 baked"]))
	check(a == {"m": 12.5, "src": "baked"}, "python answer with its source: " + str(a))
	check(PlayFlow.parse_ground_answer(PackedStringArray(["GROUND 3.25 ghf"])) == {"m": 3.25, "src": "ghf"}, "ghf source")
	check(PlayFlow.parse_ground_answer(PackedStringArray(["GROUND 12.50"])) == {"m": 12.5, "src": ""}, "an answer without a source still parses")
	check(PlayFlow.parse_ground_answer(PackedStringArray(["GROUND none"]))["m"] == -1.0 and PlayFlow.parse_ground(PackedStringArray(["x", "GROUND 7.0 lod9"])) == 7.0, "none = -1; parse_ground keeps its old meaning")
	var r := PlayFlow.ground_from_link({"ok": true, "points": [{"x": 1.0, "z": 2.0, "y": 1034.5, "src": "ray"}]})
	check(r == {"m": 10.5, "src": "ray"}, "link reply: y is a world height (sea 1024): " + str(r))
	check(PlayFlow.ground_from_link({"ok": true, "points": [{"y": 1030.0, "src": "ghf"}]})["src"] == "ghf", "ghf reply keeps its source")
	check(PlayFlow.ground_from_link({"ok": true, "points": [{"y": 1000.0, "src": "ray"}]})["m"] == 0.0, "below sea clamps to 0")
	check(PlayFlow.ground_from_link({"ok": false, "error": "timeout"})["m"] == -1.0 and PlayFlow.ground_from_link({})["m"] == -1.0, "a failed request / timeout = unknown")


func test_choose() -> void:
	print("PG: which ground wins")
	var none := {"m": -1.0, "src": ""}
	var ray := {"m": 20.0, "src": "ray"}
	var ghf := {"m": 30.0, "src": "ghf"}
	var m := PlayFlow.COARSE_MARGIN_M
	check(PlayFlow.choose_ground(ray, {"m": 6.0, "src": "baked"}) == {"m": 6.0, "src": "baked"}, "our island's baked heightmap beats the game's old terrain")
	check(PlayFlow.choose_ground(ray, {"m": 21.0, "src": "lod9"}) == {"m": 20.0, "src": "ray"}, "the collision ray beats the decoded LOD 9 patch")
	check(PlayFlow.choose_ground(ghf, {"m": 21.0, "src": "lod9"}) == {"m": 21.0, "src": "lod9"}, "a coarse game answer loses to the LOD 9 patch")
	check(PlayFlow.choose_ground(ray, none) == {"m": 20.0, "src": "ray"}, "link only: the ray")
	check(PlayFlow.choose_ground(ghf, none) == {"m": 30.0 + m, "src": "ghf (game)"}, "link only, coarse: plus the safety margin")
	check(PlayFlow.choose_ground(none, {"m": 40.0, "src": "ghf"}) == {"m": 40.0 + m, "src": "ghf"}, "python only, coarse: plus the safety margin")
	check(PlayFlow.choose_ground(none, none, 50.0) == {"m": 50.0 + m, "src": "ghf (offline)"}, "nothing else: the offline global heightfield plus margin")
	check(PlayFlow.choose_ground(none, none)["m"] < 0.0, "nothing known at all = unknown")
	check(PlayFlow.choose_ground(none, {"m": 0.0, "src": "lod9"})["m"] == 0.0, "ground 0 (the beach) is a real answer, not 'unknown'")
	var args := BuildRunner.tp_args(Vector2(100, 200), 40.0 + m, 0.0)
	check(not args.has("--float") and args[1] == str(1024.0 + 40.0 + m + 2.0), "a known ground never floats")


func test_vanilla_height() -> void:
	print("PG: the offline vanilla heightfield")
	if not VanillaLand.available():
		print("  (global_heightfield.rawc not extracted: skipped)")
		return
	var f := VanillaLand._field
	var found := -1
	for k in range(0, f.size(), 997):
		if f[k] > VanillaLand.SEA_Y + 30.0:
			found = k
			break
	check(found >= 0, "the heightfield has land")
	var i := found % VanillaLand.SIDE
	var j := found / VanillaLand.SIDE
	var w := Vector2(VanillaLand.WORLD_MIN + (i + 0.5) * VanillaLand.NODE, VanillaLand.WORLD_MIN + (j + 0.5) * VanillaLand.NODE)
	check(absf(VanillaLand.height(w) - (f[found] - VanillaLand.SEA_Y)) < 0.01, "at a node centre the bilinear value is the node: %.2f" % VanillaLand.height(w))
	check(VanillaLand.height(Vector2(0.0, 16300.0)) >= 0.0 and not is_nan(VanillaLand.height(Vector2(-99999.0, 99999.0))), "outside the world clamps; never negative")
	var mid := w + Vector2(VanillaLand.NODE * 0.5, 0.0)
	var h := VanillaLand.height(mid)
	var lo := minf(f[found], f[found + 1]) - VanillaLand.SEA_Y
	var hi := maxf(f[found], f[found + 1]) - VanillaLand.SEA_Y
	check(h >= lo - 0.01 and h <= hi + 0.01 or (h >= 0.0 and h <= maxf(hi, 0.0) + 0.01), "between two nodes it lies between them")


func test_targets() -> void:
	print("PG: where Play puts the player for a curve or an area")
	var doc: Document = StubProjectLoader.new().make_test_project()
	var o: Vector2 = doc.world_pos("ent_island")
	doc.load_entity("road", "ent_r", "ent_island", {"name": "Road R", "pos": Vector3(0, 0, 0), "closed": false, "points": [[100, 0, 100], [100, 0, 500], [400, 0, 500]]})
	var t := PlayFlow.target_of(doc, "ent_r")
	check(t["pos"] == o + Vector2(100, 100) and t["pos"] != o, "a road: its first point, not the layer corner: " + str(t["pos"]))
	check(absf(float(t["heading"]) - 180.0) < 0.2 and "first point" in str(t["what"]), "facing along the road (south here = 180): %s, %s" % [t["heading"], t["what"]])
	doc.load_entity("region", "ent_rg", "ent_island", {"name": "Reg", "pos": Vector3(0, 0, 0), "points": [[0, 0, 0], [200, 0, 0], [200, 0, 100], [0, 0, 100]]})
	var r := PlayFlow.target_of(doc, "ent_rg")
	check((r["pos"] as Vector2).is_equal_approx(o + Vector2(100, 50)) and "centre" in str(r["what"]), "a region: the centroid of its border: " + str(r["pos"]))
	check(PlayFlow.polygon_centroid(PackedVector2Array([Vector2(0, 0), Vector2(10, 0), Vector2(0, 10)])).is_equal_approx(Vector2(10.0 / 3.0, 10.0 / 3.0)), "the centroid is area-weighted (a triangle)")
	var c := PlayFlow.target_of(doc, "ent_church")
	check((c["pos"] as Vector2).x == doc.world_pos("ent_church").x and "selected" in str(c["what"]), "a point entity: in front of it (see run_pg2_tests)")
	check(PlayFlow.target_of(doc, "ent_island").is_empty() and PlayFlow.target_of(doc, "nope").is_empty(), "a layer / unknown id: no target of its own")


func test_crash_headline() -> void:
	print("PG: a crashed build says what crashed")
	var lines := PackedStringArray(["== Build x ==", "# no special security", "terrain ...", "Traceback (most recent call last):",
		"  File \"tools/editor/build.py\", line 10, in <module>", "    run()", "  File \"x.py\", line 3, in run", "    open(p)",
		"FileNotFoundError: [Errno 2] No such file or directory: 'a/very/long/path'"])
	var s := BuildRunner.summarize(lines, 1, false, ["terrain"])
	check(s["crashed"] and s["headline"] == "BUILD CRASHED in the terrain step: a file or folder was not found: 'a/very/long/path'", "headline = step + the exception in words: " + str(s["headline"]))
	check(not str(s["headline"]).contains("no special security") and s["details"][0].begins_with("FileNotFoundError") and "full log" in str(s["details"][1]), "not a random log line; the traceback stays in the full log")
	check(BuildRunner.summarize(lines, 1, false, [])["headline"].begins_with("BUILD CRASHED: a file or folder was not found"), "no step known: just the exception")
	var chained := PackedStringArray(["Traceback (most recent call last):", "  File \"a\"", "KeyError: 'x'", "", "During handling of the above exception, another exception occurred:", "",
		"Traceback (most recent call last):", "  File \"b\"", "RuntimeError: step failed"])
	check(BuildRunner.traceback_exception(chained) == "RuntimeError: step failed", "a chained traceback: the last exception wins")
	var plain := BuildRunner.summarize(PackedStringArray(["BUILD FAILED", "check terrain FAILED"]), 1)
	check(plain["headline"] == "BUILD FAILED" and not plain["crashed"], "a failed check (no traceback) keeps the old headline")
	check(BuildRunner.summarize(PackedStringArray(["done in 12 s; ran: terrain"]), 0)["ok"], "a good build is still ok")
	var long_line := "Weird: " + "x".repeat(400)
	check(str(BuildRunner.summarize(PackedStringArray(["Traceback (most recent call last):", "  File a", long_line]), 1)["headline"]).length() < 260, "a very long exception line is cut in the headline")


func test_restart_choice_store() -> void:
	print("PG: the remembered restart choice")
	var f := ProjectSettings.globalize_path("res://").path_join("../../build/pg_test/play_prefs.cfg").simplify_path()
	DirAccess.make_dir_recursive_absolute(f.get_base_dir())
	DirAccess.remove_absolute(f)
	check(PlayFlow.restart_choice(f) == "ask", "no file: ask")
	PlayFlow.set_restart_choice("always", f)
	check(PlayFlow.restart_choice(f) == "always", "remembered: always")
	PlayFlow.set_restart_choice("never", f)
	check(PlayFlow.restart_choice(f) == "never", "remembered: never")
	PlayFlow.set_restart_choice("nonsense", f)
	check(PlayFlow.restart_choice(f) == "ask", "anything else = ask")
	DirAccess.remove_absolute(f)


func test_restart_and_stop() -> void:
	print("PG: a restart is never silent; Stop game")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 4:
		await process_frame
	var bp: BuildPlay = main.build_play
	bp.prefs_path = ProjectSettings.globalize_path("res://").path_join("../../build/pg_test/play_prefs2.cfg").simplify_path()
	DirAccess.remove_absolute(bp.prefs_path)
	bp.runner.running = true  # nothing may start a real process in this test: restart_game() refuses while a command runs
	bp._offer_restart("Restart needed for 1 file (regions.bl): regions load at world start.")
	check(bp._restart_dialog != null and bp._restart_dialog.visible, "by default a dialog asks (Restart / Not now)")
	check(bp.main.status.text.begins_with("Restart needed for 1 file") and bp.log_pane.banner.text.contains("regions load at world start"), "the status bar and the banner say why")
	check((bp._restart_dialog.find_child("text", true, false) as Label).text.contains("regions load at world start"), "the dialog repeats the one-line reason")
	check(bp._restart_dialog.ok_button_text == "Restart" and bp._restart_dialog.cancel_button_text == "Not now", "buttons Restart / Not now")
	bp._restart_remember.button_pressed = true
	bp._restart_dialog.canceled.emit()
	check(PlayFlow.restart_choice(bp.prefs_path) == "never", "Not now + remember: never ask again, never restart on its own")
	bp._restart_dialog.hide()
	bp._offer_restart("again")
	check(not bp._restart_dialog.visible and bp.log_pane.action_btn.visible, "'never': no dialog, the Restart button stays in the log")
	PlayFlow.set_restart_choice("always", bp.prefs_path)
	bp._offer_restart("Restart needed: reason X.")
	check(not bp._restart_dialog.visible and bp.main.status.text.contains("Restarting the game (your saved choice)"), "'always' says in the status bar that it restarts and why: " + bp.main.status.text)
	check(bp.log_pane.text.get_parsed_text().contains("your saved choice"), "and in the log")
	PlayFlow.set_restart_choice("ask", bp.prefs_path)
	bp._offer_restart("q")
	bp._restart_remember.button_pressed = true
	bp._restart_dialog.confirmed.emit()
	check(PlayFlow.restart_choice(bp.prefs_path) == "always", "Restart + remember: always")
	bp._on_menu(BuildPlay.Menu.FORGET_RESTART)
	check(PlayFlow.restart_choice(bp.prefs_path) == "ask", "Play > Forget my restart choice: ask again")
	# Stop game
	check(main.shell.menus.item_action(PlayToolbar.PLAY_MENU, "Stop game") == "game.stop" and main.shell.menus.item_texts("Game").has("Stop game") and main.shell.menus.item_action("Game", "Stop game") == "game.stop"
		and bp.pill.menu_texts(main.shell).has("Stop game"), "UI-8a: Stop game is in the Play ▾ menu, the Game menu and the Game pill's menu (action game.stop); no toolbar Stop button")
	bp._last_kind = "stop"
	bp._on_chain_finished([{"title": "stop the game", "lines": PackedStringArray(["not running"]), "canceled": false, "exit": 0}], true)
	check(bp.log_pane.banner.text == "The game was not running", "stopping a game that is not running says so")
	bp._on_chain_finished([{"title": "stop the game", "lines": PackedStringArray(["quit: {}", "stopped"]), "canceled": false, "exit": 0}], true)
	check(bp.log_pane.banner.text == "Game stopped" and bp.main.status.text == "Game stopped", "a stopped game: banner and status bar")
	bp.runner.running = false
	DirAccess.remove_absolute(bp.prefs_path)
	main.queue_free()
	host.queue_free()
	await process_frame


func test_flow() -> void:
	print("PG: Play's ground steps (BuildPlay, no process started)")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 4:
		await process_frame
	var bp: BuildPlay = main.build_play
	var t := {"pos": Vector2(-10120.0, 5796.0), "heading": 90.0, "what": "a vanilla town"}
	# no link: the next step runs at once, no link answer
	main.ctx.link = GameLink.new()  # a link of our own that is never connected (a game may really be running)
	var ran := [0]
	bp._ctx = {"target": t, "ground": -1.0}
	bp._ask_link_ground(t, func() -> void: ran[0] += 1)
	check(ran[0] == 1 and bp._ctx["link_ground"] == {} and not bp._ground_pending, "without the link nothing is asked and Play goes on")
	# with the link: `ground X Z` is asked, Play waits for the answer
	var fake := FakeLink.new()
	fake.state = GameLink.CONNECTED
	fake.hold = true
	fake.reply = {"ok": true, "points": [{"x": -10120.0, "z": 5796.0, "y": 1052.0, "src": "ray"}]}
	main.ctx.link = fake
	bp._ctx = {"target": t, "ground": -1.0}
	ran[0] = 0
	bp._ask_link_ground(t, func() -> void: ran[0] += 1)
	check(fake.asked == ["ground -10120.00 5796.00"] and ran[0] == 0 and bp._ground_pending, "the game is asked for the ground and Play waits: " + str(fake.asked))
	check(bp._busy(), "a second Play press while it waits is refused")
	fake.release()
	check(ran[0] == 1 and not bp._ground_pending and bp._ctx["link_ground"] == {"m": 28.0, "src": "ray"}, "the answer is stored and Play goes on: " + str(bp._ctx["link_ground"]))
	bp._settle_ground(t, {"m": -1.0, "src": ""})
	check(bp._ctx["ground"] == 28.0 and bp._ctx["ground_src"] == "ray", "no python answer: the ray's ground is used")
	check(not bp._tp_args().has("--float") and bp._tp_args()[1] == "1054.0", "the teleport lands 2 m above it, no --float: " + str(bp._tp_args()))
	bp._settle_ground(t, {"m": 5.0, "src": "baked"})
	check(bp._ctx["ground"] == 5.0 and bp._ctx["ground_src"] == "baked", "our island's baked ground wins when there is one")
	# a coarse answer gets the margin; a request that times out is "unknown", not a hang
	bp._ctx = {"target": t, "ground": -1.0, "link_ground": PlayFlow.ground_from_link({"ok": true, "points": [{"y": 1100.0, "src": "ghf"}]})}
	bp._settle_ground(t, {"m": -1.0, "src": ""})
	check(bp._ctx["ground"] == 76.0 + PlayFlow.COARSE_MARGIN_M, "coarse ghf: the player is dropped a margin above it (%.1f)" % bp._ctx["ground"])
	fake.hold = false
	fake.reply = {"ok": false, "error": "timeout"}
	bp._ctx = {"target": t, "ground": -1.0}
	ran[0] = 0
	bp._ask_link_ground(t, func() -> void: ran[0] += 1)
	check(ran[0] == 1 and bp._ctx["link_ground"]["m"] == -1.0 and not bp._ground_pending, "a timeout = unknown ground, Play still goes on")
	# unknown everywhere over vanilla land: the offline heightfield, never 200 m up
	if VanillaLand.available():
		var f := VanillaLand._field
		var k := 0
		while k < f.size() and f[k] < VanillaLand.SEA_Y + 40.0:
			k += 997
		var w := Vector2(VanillaLand.WORLD_MIN + (k % VanillaLand.SIDE + 0.5) * VanillaLand.NODE, VanillaLand.WORLD_MIN + (k / VanillaLand.SIDE + 0.5) * VanillaLand.NODE)
		var tt := {"pos": w, "heading": 0.0, "what": "vanilla hills"}
		bp._ctx = {"target": tt, "ground": -1.0}
		bp._settle_ground(tt, {"m": -1.0, "src": ""})
		check(bp._ctx["ground"] > 30.0 and bp._ctx["ground_src"] == "ghf (offline)" and not bp._tp_args().has("--float"), "unknown over vanilla land: the offline heightfield + margin, no --float (%.1f m)" % bp._ctx["ground"])
	# a road selected: Play goes to its first point; an error link frames the whole road
	var roads: Array = bp.doc.ids_of_kind("road")
	if not roads.is_empty():
		var rid: String = roads[0]
		bp.select_and_frame(rid)
		var pts := Curves.world_points(bp.doc, rid)
		var tgt := bp.play_target()
		check(tgt["pos"] == pts[PlayFlow.nearest_point(pts, bp.map.center)] and tgt["pos"] != bp.doc.world_pos(bp.doc.layer_of(rid)) and "point" in str(tgt["what"]), "Play with a road selected: the point nearest the map view centre (%s)" % str(tgt["what"]))
		var r := Rect2(pts[0], Vector2.ZERO)
		for p in pts:
			r = r.expand(p)
		check(bp.map.selected == rid and absf(bp.map.center.x - r.get_center().x) < 1.0, "the error link for a road centres the map on the road itself, not its layer corner")
	main.queue_free()
	host.queue_free()
	await process_frame
