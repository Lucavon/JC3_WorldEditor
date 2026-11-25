extends SceneTree
## B2 tests: the Sync chip states, the `@issue` lines (C1) and their pins on the map, the problem list in the log pane, and the split of
## build_play.gd (file sizes, the delegates the editor and the other suites call). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_b2_tests.gd

var fails := 0
var checks := 0

## A recorded build log: text lines as before, plus `@issue` lines (the lines of a build the editor ran with --progress).
const LOG := [
	"== Build my_island ==", "@progress {\"ev\": \"begin\", \"t\": 1.0, \"steps\": [\"heightmap\"], \"n\": 1}",
	"@issue {\"severity\": \"error\", \"step\": \"road rules\", \"entity\": \"__ENT__\", \"pos\": null, \"msg\": \"slope 14 % over the limit\"}",
	"@issue {\"severity\": \"warning\", \"step\": \"water\", \"entity\": null, \"pos\": [120.5, -340.0], \"msg\": \"lake rim is below the surface\"}",
	"@issue {\"severity\": \"warning\", \"step\": \"water\", \"entity\": null, \"pos\": [120.5, -340.0], \"msg\": \"lake rim is below the surface\"}",
	"@issue {\"severity\": \"warning\", \"step\": \"layers\", \"entity\": null, \"pos\": null, \"msg\": \"a file is written twice\"}",
	"@issue not json", "@issue {\"severity\": \"error\", \"step\": \"x\"}",
	"done in 3 s; ran: heightmap",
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
	test_sync_state()
	test_issue_parse()
	test_python_issue()
	await test_editor()
	test_sizes()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_sync_state() -> void:
	print("B2: Sync state")
	var s := SyncState.evaluate({"running": true})
	check(s["state"] == SyncState.IN_GAME and s["text"] == "In the game" and s["level"] == "ok", "nothing changed, game linked: In the game")
	s = SyncState.evaluate({"running": false})
	check(s["state"] == SyncState.NOT_RUNNING and s["text"] == "Game not running", "no link: Game not running")
	s = SyncState.evaluate({"running": true, "changed": ["House 1", "Road 2", "Lamp"]})
	check(s["state"] == SyncState.CHANGES and s["text"] == "3 changes not in the game", "three edits: " + s["text"])
	check(s["tip"].contains("House 1") and s["tip"].contains("Road 2") and s["tip"].contains("Lamp"), "the tooltip lists the entities")
	s = SyncState.evaluate({"running": false, "changed": ["A"]})
	check(s["text"] == "1 change not in the game", "singular, also when the game is not running: " + s["text"])
	var many: Array = []
	for i in 15:
		many.append("e%d" % i)
	check(SyncState.names(many).ends_with("and 3 more") and SyncState.names(["a", "b"]) == "a, b", "long lists are cut with 'and N more'")
	s = SyncState.evaluate({"running": true, "moved_live": 4})
	check(s["state"] == SyncState.MOVED_LIVE and s["text"] == "Moved live, not in the game files" and s["tip"].contains("Sync"), "live moves: " + s["text"])
	s = SyncState.evaluate({"running": true, "moved_live": 4, "changed": ["A"]})
	check(s["state"] == SyncState.CHANGES, "unbuilt edits outrank live moves")
	s = SyncState.evaluate({"running": true, "changed": ["A"], "moved_live": 2, "restart": "Restart needed for 1 file (x): regions load at world start."})
	check(s["state"] == SyncState.RESTART and s["text"] == "Restart needed" and s["tip"].contains("regions") and s["level"] == "warn", "a restart reason outranks everything")
	s = SyncState.evaluate({"running": false, "saved_older": true})
	check(s["state"] == SyncState.CHANGES and s["text"] == "Saved changes not in the game", "edits saved in an earlier session: " + s["text"])
	check(SyncState.saved_older(200, 100) and not SyncState.saved_older(100, 200) and not SyncState.saved_older(200, 0), "project file newer than the installed build; not installed = nothing to compare")


func test_issue_parse() -> void:
	print("B2: @issue lines")
	var good: Array = []
	for l: String in LOG:
		var d := BuildRunner.parse_issue(l)
		if not d.is_empty():
			good.append(d)
	check(good.size() == 4, "four valid issue lines (bad json and a line without a message are skipped): %d" % good.size())
	check(good[1]["pos"] == Vector2(120.5, -340.0) and good[1]["entity"] == "" and good[1]["severity"] == "warning", "position, no entity")
	check(good[0]["pos"] == null and BuildRunner.parse_issue("regions: WARNING: x").is_empty(), "plain text lines are not issues")
	check(BuildRunner.parse_progress(LOG[1]).get("ev") == "begin", "@progress lines still parse next to them")
	var s := BuildRunner.summarize(PackedStringArray(LOG), 0)
	check(s["ok"] and (s["warnings"] as Array).is_empty(), "the summary does not mistake an @issue line for a warning line")


func test_python_issue() -> void:
	print("B2: the builder's helper (steps/context.py issue)")
	var ws := BuildRunner.workspace()
	var out: Array = []
	var code := OS.execute(BuildRunner.python(), ["-c",
		"import sys; sys.path.insert(0, sys.argv[1]); from steps.context import issue; issue('error', 'road rules', 'slope too steep', entity='road_1', pos=[12.34, -5]); issue('warning', 'water', 'low rim')",
		ws.path_join("tools/editor")], out, true)
	var lines := str(out[0] if not out.is_empty() else "").split("\n", false)
	check(code == 0 and lines.size() == 2, "python prints two @issue lines (exit %d)" % code)
	if lines.size() == 2:
		var a := BuildRunner.parse_issue(lines[0].strip_edges())
		var b := BuildRunner.parse_issue(lines[1].strip_edges())
		check(a["severity"] == "error" and a["entity"] == "road_1" and a["pos"] == Vector2(12.3, -5.0) and a["msg"] == "slope too steep", "the fields arrive: " + str(a))
		check(b["severity"] == "warning" and b["pos"] == null and b["entity"] == "", "no entity / position = null")


func test_editor() -> void:
	print("B2: chip, pins and problem list in the editor")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var bp: BuildPlay = main.build_play
	var doc: Document = main.doc
	var map: MapView = main.map
	var ent := ""
	for id: String in doc.entities:
		if doc.get_entity(id).kind != "layer" and doc.has_pos(id) and doc.display_name(id).length() >= 4:
			ent = id
			break
	check(ent != "", "the default project has an entity to point at")
	check(bp.play_ctl != null and bp.menu_ctl != null and bp.sync_tracker != null and bp.error_layer != null and map.layer("errors") == bp.error_layer, "BuildPlay owns the controller, the menu, the chip, and the error layer is on the map")
	check(bp.sync_tracker.get_parent() == bp and bp.play_badge.get_parent() == bp.play_btn and bp.pill.get_parent() == main.shell.bar,
		"UI-8a: the tracker has no widget; the Play badge and the Game pill show it")

	# chip
	var chip := bp.sync_tracker
	chip.changed.clear()
	chip.restart = ""
	chip.saved_older = false
	chip.refresh()
	check(chip.state["state"] in [SyncState.NOT_RUNNING, SyncState.IN_GAME] and chip.state["text"] != "" and chip.pending_count() == 0, "no edits: " + chip.state["text"])
	doc.bus.entity_changed.emit(ent, ["pos"])
	doc.bus.entity_changed.emit(ent, ["yaw"])
	check(chip.state["text"] == "1 change not in the game" and chip.state["tip"].contains(doc.display_name(ent)) and chip.pending_count() == 1, "two edits of one entity count once: " + chip.state["text"])
	chip.begin_flow()  # a build starts: it carries this edit
	doc.bus.entity_changed.emit(ent, ["pos"])  # edited again while it ran
	chip.synced()
	check(chip.changed.has(ent), "an edit made while the build ran is still not in the game")
	chip.begin_flow()
	chip.synced()
	check(chip.changed.is_empty() and chip.state["state"] != SyncState.CHANGES, "synced clears what the build carried: " + chip.state["text"])
	chip.set_restart("Restart needed for 1 file (global/x): regions load at world start.")
	check(chip.state["text"] == "Restart needed" and chip.state["level"] == "warn", "a plan that needs a restart is in the state (the pill says it)")
	chip.synced()
	check(chip.restart == "", "a restart / install that finishes clears it")
	bp._offer_restart("Restart needed: test.")  # (prefs file: never opens a dialog twice; the dialog is closed below)
	check(chip.restart != "", "offering the restart tells the chip")
	if bp._restart_dialog != null:
		bp._restart_dialog.hide()
	chip.set_restart("")

	# pins from the recorded log
	var lines: Array = LOG.map(func(l: String) -> String: return l.replace("__ENT__", ent))
	bp._issues = []
	for l: String in lines:
		var d := BuildRunner.parse_issue(l)
		if not d.is_empty():
			bp._issues.append(d)
	var job := {"lines": PackedStringArray(lines), "exit": 0, "canceled": false}
	check(bp._finish_build(job, true), "a build with issues passes")
	var el := bp.error_layer
	check(el.issues.size() == 3, "three pins (the repeated warning is shown once): %d" % el.issues.size())
	check(el.issues[0]["n"] == 1 and el.issues[2]["n"] == 3 and el.counts() == {"errors": 1, "warnings": 2}, "numbered in order: 1 error, 2 warnings")
	check(bp.log_pane.banner.text.begins_with("Build OK, 1 error, 2 warnings in 3 s") and bp.log_pane.banner.get_theme_color("font_color") == BuildLog.FAIL_COLOR, "the banner counts the errors too and is red: " + bp.log_pane.banner.text)
	var pp: ProblemsPanel = main.shell.problems_panel  # UI-2: the list moved from the log pane to the Problems tab (source "build")
	var prow: Array = pp.rows.filter(func(r: Dictionary) -> bool: return r["problem"]["source"] == "build" and int(r["problem"]["n"]) > 0)
	check(prow.size() == 3 and int(prow[0]["problem"]["n"]) == 1 and (prow[0]["btn"] as Button).text.begins_with("1  ") and main.doc.has_entity(prow[0]["problem"]["entity"]),
		"the Problems tab lists them with the pin numbers")
	check(main.shell.message_center.counts_box.visible and main.shell.message_center.error_count.text == "1" and main.shell.message_center.warn_count.text == "2",
		"the status bar counts them: %s errors, %s warnings" % [main.shell.message_center.error_count.text, main.shell.message_center.warn_count.text])
	check(ErrorLayer.pin_world(doc, el.issues[0]) != null and ErrorLayer.pin_world(doc, el.issues[1]) == Vector2(120.5, -340.0) and ErrorLayer.pin_world(doc, el.issues[2]) == null,
		"pin spots: the entity, the given position, none (listed only)")

	# click: select + frame the entity
	map.selection.set_single("")
	map.center = Vector2(9000, 9000)
	var p = el.pin_screen(map, el.issues[0])
	check(p != null, "the entity's pin has a screen spot")
	map.size = Vector2(1000, 700)
	var spot = el.pin_screen(map, el.issues[0])
	check(el.hit(map, spot) == "problem 1", "hit test finds the pin")
	map.center = doc.world_pos(ent) if doc.has_pos(ent) else map.center
	spot = el.pin_screen(map, el.issues[0])
	el.describe(map, spot)
	check(map.selection.has(ent), "a click on the pin selects the entity")
	check(map.center.distance_to(doc.world_pos(ent)) < 500.0 or Curves.is_curve(doc, ent), "and frames it")
	# click: position only -> centre the map there
	map.center = Vector2.ZERO
	var msg := el.activate_issue(map, 2)
	check(map.center.distance_to(Vector2(120.5, -340.0)) < 1.0 and msg.begins_with("Warning 2 (water)"), "a position pin centres the map on it: " + msg)
	check(el.activate_issue(map, 3).begins_with("Warning 3") and el.activate_issue(map, 99) == "", "an issue without a spot still answers; an unknown number does not")
	# the list row does the same
	map.center = Vector2.ZERO
	prow[1]["btn"].pressed.emit()
	check(map.center.distance_to(Vector2(120.5, -340.0)) < 1.0, "a row of the problem list centres the map too")
	# filter
	(pp.filters["warning"] as Button).button_pressed = false
	check(prow[0]["row"].visible and not prow[1]["row"].visible and not prow[2]["row"].visible, "the Warnings toggle hides the warning rows")
	(pp.filters["warning"] as Button).button_pressed = true
	check(prow[2]["row"].visible, "and shows them again")
	map.queue_redraw()
	await process_frame
	# a new build clears the pins
	bp._last_kind = "build"
	bp._build_job()
	check(el.issues.is_empty() and bp._issues.is_empty(), "the next build starts with no pins")

	# delegates other suites rely on
	for m: String in ["play_target", "restart_game", "stop_game", "request_open", "show_start", "my_cells", "entity_of", "select_and_frame", "_finish_build",
			"_on_chain_finished", "_tp_args", "_ground_job", "_status_job", "_settle_ground", "_play_via_link", "_offer_restart", "_after_plan", "_ask_link_ground"]:
		check(bp.has_method(m), "BuildPlay.%s still exists" % m)
	check(bp._new_dialog != null and bp.project_menu != null and BuildPlay.check_new("x", "Bad Name") != "" and BuildPlay.new_args("p", "n", Vector2i(1, 6), Vector2i(1, 1)) == ["new", "p", "n", "--cell", "1,6"], "the Project menu parts answer through BuildPlay")
	check(bp.play_target().has("pos"), "Play's target is unchanged (the middle of the view / the selection)")
	host.queue_free()
	await process_frame


func test_sizes() -> void:
	print("B2: file sizes (editor-architecture.md 12.9)")
	for f: String in ["ui/build_play.gd", "ui/play/play_controller.gd", "ui/play/sync_state.gd", "ui/play/sync_tracker.gd", "ui/shell/project_menu.gd",
			"ui/map/layers/error_layer.gd", "ui/build_log.gd", "ui/build_runner.gd"]:
		var n := FileAccess.get_file_as_string("res://" + f).count("\n")
		check(n <= 500, "%s has %d lines (limit 500)" % [f, n])
