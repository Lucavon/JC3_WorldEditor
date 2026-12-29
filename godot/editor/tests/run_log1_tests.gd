extends SceneTree
## LOG1 tests: what the build banner, the status bar and the log pane show when a build fails. Recorded failing build logs (a Python traceback,
## a road-rule error, the lint line): no traceback in the banner / status bar, exceptions in words, no command-line advice, a result list
## that scrolls, and a clicked error that selects and frames its entity (found by name when it is clicked). Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_log1_tests.gd

var fails := 0
var checks := 0

## Recorded output of a build that crashed in the terrain step (WinError 206 = a path too long).
const CRASH_LOG := [
	"== Build my_island ==", "# no special security", "terrain: 4 patches", "Traceback (most recent call last):",
	"  File \"E:\\jc3\\workspace\\tools\\editor\\build.py\", line 412, in <module>", "    main()",
	"  File \"E:\\jc3\\workspace\\tools\\editor\\steps\\terrain.py\", line 88, in run", "    os.makedirs(path)",
	"OSError: [WinError 206] The filename or extension is too long: 'E:\\\\jc3\\\\workspace\\\\build\\\\my_island\\\\work\\\\terrain\\\\a_very_long_name'",
]
## A road rule failure naming a road of the frozen island project, then the build's own failure marker.
const ROAD_LOG := [
	"== Build hm_island ==", "heightmap: running",
	"road_rules: road jc3mod_islet_road: cross slope +310 m over 8 m (limit 2 m) near point 4 (docs/roads.md 6b)",
	"BUILD FAILED", "check heightmap FAILED: road_rules (see work/heightmap/road_rules.log)",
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
	test_exception_words()
	test_advice()
	test_headlines()
	await test_log_pane_and_click()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_exception_words() -> void:
	print("LOG1: exceptions in words")
	check(BuildRunner.describe_exception("FileNotFoundError: [Errno 2] No such file or directory: 'a.png'") == "a file or folder was not found: 'a.png'", "FileNotFoundError")
	check(BuildRunner.describe_exception("OSError: [WinError 206] The filename or extension is too long: 'x'").begins_with("a path is too long for Windows"), "WinError 206 says what it is")
	check(BuildRunner.describe_exception("PermissionError: [Errno 13] Permission denied: 'f'") == "access to a file was denied: Permission denied: 'f'", "PermissionError")
	check(BuildRunner.describe_exception("KeyError: 'terrain'") == "a value is missing: 'terrain'", "KeyError")
	check(BuildRunner.describe_exception("RuntimeError: the heightmap is 1023 px wide") == "the heightmap is 1023 px wide", "RuntimeError: its own message")
	check(BuildRunner.describe_exception("SomethingOdd: x") == "SomethingOdd: x", "an unknown exception keeps its line")


func test_advice() -> void:
	print("LOG1: no command-line advice")
	check(BuildRunner.strip_advice("26 template-leak lint fields left (advice only: python tools/editor/leak_check.py)") == "26 template-leak lint fields left", "the parenthesis with a command goes")
	check(BuildRunner.strip_advice("run: python tools/editor/new_project.py ground x") == "" and BuildRunner.strip_advice("hint: python tools/x.py") == "", "a line that is only a command goes")
	check(BuildRunner.strip_advice("road X: too steep (docs/roads.md 6b)") == "road X: too steep (docs/roads.md 6b)", "ordinary parentheses stay")
	check(BuildReport.lint_note(26) == "26 fields use template values (details in the Full log)" and not BuildReport.lint_note(3).contains("python"), "the lint line in words")


func test_headlines() -> void:
	print("LOG1: banner and status text of a crashed build")
	var s := BuildRunner.summarize(PackedStringArray(CRASH_LOG), 1, false, ["terrain"])
	var text := str(s["headline"]) + " " + " ".join(s["details"].slice(1))
	check(s["crashed"] and not text.contains("Traceback") and not text.contains("File \"") and not text.contains("no special security"), "no traceback line, no random log line in the headline")
	check(str(s["headline"]).begins_with("BUILD CRASHED in the terrain step: a path is too long for Windows"), "step + words: " + str(s["headline"]))
	check("Full log" in str(s["details"][1]), "pointer to the full log")
	var r := BuildRunner.summarize(PackedStringArray(ROAD_LOG), 1)
	check(not r["crashed"] and r["headline"] == "BUILD FAILED" and str(r["details"][0]).contains("road_rules: road jc3mod_islet_road"), "a road rule failure keeps the failure marker and its explaining line first: " + str(r["details"]))


func test_log_pane_and_click() -> void:
	print("LOG1: the log pane and the error link")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 5:
		await process_frame
	var bp: BuildPlay = main.build_play
	var log := bp.log_pane
	# a crashed build through the real finishing code: banner + status bar
	var steps := ["terrain"]
	log.on_progress({"ev": "start", "step": "terrain", "i": 3, "n": 13})
	var ok := bp._finish_build({"lines": PackedStringArray(CRASH_LOG), "exit": 1, "canceled": false}, true)
	check(not ok and log.banner.text.begins_with("BUILD CRASHED in the %s step" % steps[0]) and not log.banner.text.contains("Traceback"), "banner: " + log.banner.text)
	check(bp.main.status.text == log.banner.text and not bp.main.status.text.contains("File \""), "the status bar says the same, no traceback line: " + bp.main.status.text)
	var errs: Array = main.shell.message_center.toasts().filter(func(t: Toast) -> bool: return t.level == Messages.ERROR)
	check(bp.ctx.messages.last()["level"] == Messages.ERROR and errs.size() == 1 and errs[0].expires == 0 and not errs[0].message_text().contains("Traceback"),
		"UI-2: one signal, a sticky error toast in words (the traceback stays in the Output)")
	# the result list scrolls
	check(log.checks_scroll != null and log.checks.get_parent() == log.checks_scroll, "the results list sits in a ScrollContainer")
	var many: Array = []
	for i in 40:
		many.append("line %d of a long error list" % i)
	log.show_checks([], many)
	await process_frame
	await process_frame
	check(log.checks_scroll.visible and log.checks_scroll.custom_minimum_size.y <= BuildLog.CHECKS_MAX_H, "a long list is capped at %d px and scrolls (%d)" % [int(BuildLog.CHECKS_MAX_H), int(log.checks_scroll.custom_minimum_size.y)])
	log.show_checks([], [])
	await process_frame
	await process_frame
	check(not log.checks_scroll.visible, "an empty list takes no room")
	# a road-rule error: the link selects and frames the road
	var roads: Array = bp.doc.ids_of_kind("road")
	var road_name := ""
	if not roads.is_empty():
		road_name = bp.doc.display_name(roads[0])
		var line := "road_rules: road %s: cross slope +310 m over 8 m (limit 2 m)" % road_name
		check(bp.entity_of(line) == roads[0], "the error line names the road: " + road_name)
		var clicked := []
		log.entity_clicked.connect(func(id: String) -> void: clicked.append(id))
		log.show_checks([], [line], bp.entity_of)
		await process_frame
		var btns := log.checks.get_children().filter(func(c): return c is Button and not c.is_queued_for_deletion())
		check(btns.size() == 1, "the line is a button")
		bp.map.fit_world()
		bp.map.selection.set_single("")
		(btns[0] as Button).pressed.emit()
		check(clicked == [roads[0]], "clicking it reports the road")
		bp.select_and_frame(clicked[0])
		var pts := Curves.world_points(bp.doc, roads[0])
		var r := Rect2(pts[0], Vector2.ZERO)
		for p in pts:
			r = r.expand(p)
		check(bp.map.selected == roads[0] and bp.map.center.is_equal_approx(r.get_center()) and bp.map.scale_px > 0.1, "the road is selected and the map frames its extent even though the view was moved away (scale %.2f px/m)" % bp.map.scale_px)
		# the name is looked up when the button is clicked: the id captured at parse time may be stale
		var other: String = bp.doc.ids_of_kind("building")[0]
		var old_name: String = str(bp.doc.get_entity(other).props.get("name", ""))
		bp.doc.set_property(roads[0], "name", "renamed_road_x", false)
		bp.doc.set_property(other, "name", road_name, false)
		clicked.clear()
		(btns[0] as Button).pressed.emit()
		check(clicked == [other], "the entity is resolved by name at click time (the name moved to another entity): " + str(clicked))
		bp.doc.set_property(other, "name", old_name, false)
	main.queue_free()
	host.queue_free()
	await process_frame
