extends SceneTree
## LOG2 tests: "Build OK, N warnings" with the warning lines listed (clickable when they name an entity), a failure headline that is not repeated in
## the status bar, and the reason in the banner when the game is restarted. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_log2_tests.gd

var fails := 0
var checks := 0

const WARN_LOG := [
	"== Build my_island ==", "heightmap: running", "  regions: WARNING: restart point rp1 moved 12 m from (1, 2) to (3, 4): inside water",
	"  terrain: paint lyr_a: warning: patch below the sea", "  regions: WARNING: restart point rp1 moved 12 m from (1, 2) to (3, 4): inside water",
	"road rules: 3 roads, 0 errors, 0 warnings", "done in 12 s; ran: heightmap, regions", "total: 0 leaked fields in 0 classes",
]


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
	await test_pane()
	await test_flow()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_summarize() -> void:
	print("LOG2: warnings in the summary")
	var s := BuildRunner.summarize(PackedStringArray(WARN_LOG), 0)
	check(s["ok"] and (s["warnings"] as Array).size() == 2, "two different warnings (the repeat and the '0 warnings' line don't count): " + str(s["warnings"]))
	check(s["headline"] == "Build OK, 2 warnings in 12 s (heightmap, regions)", "headline: " + s["headline"])
	var one := BuildRunner.summarize(PackedStringArray(["x: warning: a", "done in 3 s; ran: nothing (all unchanged)"]), 0)
	check(one["headline"].begins_with("Build OK, 1 warning in 3 s"), "singular: " + one["headline"])
	var clean := BuildRunner.summarize(PackedStringArray(["done in 3 s; ran: terrain"]), 0)
	check((clean["warnings"] as Array).is_empty() and clean["headline"] == "Build OK in 3 s (terrain)", "no warnings: the old headline")
	var bad := BuildRunner.summarize(PackedStringArray(["warning: w", "BUILD FAILED", "check x FAILED: y"]), 1)
	check(not bad["ok"] and bad["headline"] == "BUILD FAILED", "a failure keeps its headline")
	check(BuildRunner.failure_status("BUILD FAILED", ["BUILD FAILED", "  road r: slope"]) == "BUILD FAILED: road r: slope", "the status bar does not say BUILD FAILED twice")
	check(BuildRunner.failure_status("BUILD FAILED", ["BUILD FAILED: merging the layers: x"]) == "BUILD FAILED: merging the layers: x", "a detail that starts with the headline loses the repeat")
	check(BuildRunner.failure_status("BUILD FAILED", []) == "BUILD FAILED" and BuildRunner.failure_status("BUILD FAILED", ["BUILD FAILED"]) == "BUILD FAILED", "nothing new to add: the headline alone")


func test_pane() -> void:
	print("LOG2: the warning lines in the log pane")
	var pane := BuildLog.new()
	root.add_child(pane)
	await process_frame
	var named := func(line: String) -> String: return "ent_x" if line.contains("rp1") else ""
	var clicked: Array = []
	pane.entity_clicked.connect(func(id: String) -> void: clicked.append(id))
	pane.show_checks([], [], named, ["regions: WARNING: restart point rp1 moved", "terrain: paint lyr_a: warning: patch below the sea"])
	await process_frame
	var kids := pane.checks.get_children().filter(func(c): return not c.is_queued_for_deletion())
	check(kids.size() == 2, "both warnings listed")
	var btn: Button = kids[0] as Button
	check(btn != null and btn.text.begins_with("⚠ ") and btn.text.contains("rp1"), "a warning naming an entity is a button")
	btn.pressed.emit()
	check(clicked == ["ent_x"], "clicking it selects that entity")
	check(kids[1] is Label and (kids[1] as Label).text.contains("⚠"), "the other is a plain warning line")
	pane.queue_free()


func test_flow() -> void:
	print("LOG2: the banner and the status bar")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var bp: BuildPlay = main.build_play
	var job := {"lines": PackedStringArray(WARN_LOG), "exit": 0, "canceled": false}
	check(bp._finish_build(job, true), "a build with warnings passes")
	check(bp.log_pane.banner.text.begins_with("Build OK, 2 warnings"), "the banner says so: " + bp.log_pane.banner.text)
	check(bp.log_pane.banner.get_theme_color("font_color") == BuildLog.RUN_COLOR, "in the amber colour, not the green one")
	check(main.status.text.begins_with("Build OK, 2 warnings"), "the status bar too")
	var bad := {"lines": PackedStringArray(["road_rules: something wrong", "BUILD FAILED", "check heightmap FAILED: road_rules"]), "exit": 1, "canceled": false}
	check(not bp._finish_build(bad, true), "a failed build fails")
	check(not main.status.text.contains("BUILD FAILED: BUILD FAILED") and main.status.text.begins_with("BUILD FAILED"), "status: " + main.status.text)
	bp.log_pane.set_banner("x", "ok")
	check(bp.restart_game.get_argument_count() == 1, "restart_game takes the reason")
	host.queue_free()
	await process_frame
