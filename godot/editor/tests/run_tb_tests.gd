extends SceneTree
## TB tests: gap 7 of build/reports/stamp-gap-research.md, Tools > Make all thumbnails (ui/model_thumb_batch.gd): the command, the refusal without the model catalogue, the job on a
## thread with its progress card and result message (a stand-in command; the real batch renders thousands of previews), a failing command is an error card, and the Tools menu item.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_tb_tests.gd
## Writes nothing.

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
	test_args()
	await test_job()
	await test_menu()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_args() -> void:
	print("the command")
	var a := ModelThumbBatch.args()
	check(a.size() == 4 and str(a[2]).ends_with("tools/editor/model_previews.py") and a[3] == "batch", "the batch command of the handbook: " + str(a.slice(2)))
	check(ModelThumbBatch.args(6, true).slice(4) == ["--jobs", "6", "--force"], "with workers and force")
	var b := ModelThumbBatch.new()
	check(b.unavailable() == "" or ModelCatalog.available(), "without the catalogue it says so; with it, it can start: '%s'" % b.unavailable())
	if not ModelCatalog.available():
		check(b.unavailable().contains("model catalogue"), "the reason names the fix")
		check(not b.start(Messages.new()), "and it does not start")


func _wait(b: ModelThumbBatch) -> void:
	var t0 := Time.get_ticks_msec()
	while b.running and Time.get_ticks_msec() - t0 < 20000:
		await process_frame


func test_job() -> void:
	print("the job")
	var b := ModelThumbBatch.new()
	var m := Messages.new()
	b.python_args_override = ["-c", "print('rendered 3 previews')"]
	var got: Array = []
	check(b.start(m, func(r: Dictionary) -> void: got.append(r)), "it starts (a stand-in command)")
	check(b.running and b.unavailable().contains("already"), "running: a second start is refused with the reason")
	check(not b.start(m), "and does not start twice")
	await _wait(b)
	check(not b.running and got.size() == 1 and bool(got[0]["ok"]) and str(got[0]["text"]).contains("rendered 3 previews"), "done: the output is kept: %s" % str(b.last))
	var last := m.last()
	check(last.get("level") == Messages.SUCCESS and str(last.get("text", "")).contains("All thumbnails are made") and str(last.get("text", "")).contains("rendered 3"), "the card ends as a success with the tool's last line: " + str(last.get("text", "")))
	var bad := ModelThumbBatch.new()
	var m2 := Messages.new()
	bad.python_args_override = ["-c", "import sys; print('no catalogue'); sys.exit(3)"]
	bad.start(m2)
	await _wait(bad)
	check(not bool(bad.last["ok"]) and int(bad.last["code"]) == 3 and m2.last().get("level") == Messages.ERROR and str(m2.last().get("text", "")).contains("exit 3"), "a failing command is an error with its exit code: " + str(m2.last().get("text", "")))


func test_menu() -> void:
	print("the Tools menu")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var acts: Actions = main.ctx.actions
	check(acts.has_handler("tools.make_thumbnails") and acts.label("tools.make_thumbnails") == "Make all thumbnails" and main.shell._action_items.has("Tools|tools.make_thumbnails"), "Tools > Make all thumbnails is an action and a menu item")
	var av: Dictionary = acts.available("tools.make_thumbnails")
	check(bool(av["ok"]) == (str(av["reason"]) == "") and (bool(av["ok"]) == ModelCatalog.available()), "available exactly when the catalogue exists, else greyed with the reason: " + str(av))
	check(main.ctx.shortcuts.conflicts().is_empty(), "no key conflicts")
	host.queue_free()
