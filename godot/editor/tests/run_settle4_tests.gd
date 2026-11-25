extends SceneTree
## Decision #4 (build/reports/rl8-settle.md §11): an edit made while a settle builds cancels that build (it is out of date) and the settle runs again after the
## normal quiet window. In the real main window (main.tscn): the settle's build job is a stand-in process tree (a Python process that starts a child, like
## build.py starting its tools); a document change while it runs makes LiveTerrain say `settle_stale`, the SettleController cancels its own build
## (BuildRunner.cancel: that tree, nothing else), the chain ends, and the settle is "restarted", not failed: pending, the words say why, the live feeds are
## no longer held. Not cancelled once the build has finished (the install branch); cancelled also while the build job's `before` step (the road worker's
## release) is still running.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_settle4_tests.gd

var fails := 0
var checks := 0
var main: Control
var bp: BuildPlay
var lt: LiveTerrain
var doc: Document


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
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	main = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 8:
		await process_frame
	bp = main.build_play
	doc = main.doc
	var ov = main.map.get("game_overlay")
	lt = ov.terrain if ov != null else null
	check(bp != null and bp.settle_ctl != null and lt != null, "the main window has its BuildPlay, SettleController and LiveTerrain")
	if lt == null:
		_end()
		return
	check(lt.settle_stale.is_connected(bp.settle_ctl.on_stale), "the SettleController listens for a settle that an edit made out of date (wired at startup)")
	await test_cancel_while_building()
	await test_cancel_in_before()
	await test_not_after_the_build()
	_end()


func _end() -> void:
	print("%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)


## A stand-in for the settle's build job: a Python process that starts a child (build.py starts its tools) and prints the child's pid, then waits.
func tree_job(before := Callable()) -> Dictionary:
	var code := "import subprocess, sys, time; c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); print('child', c.pid, flush=True); time.sleep(120)"
	var j := BuildRunner.py_job("build stand-in", "", [])
	j["args"] = ["-u", "-c", code]
	if before.is_valid():
		j["before"] = before
	return j


## What the SettleController's on_settle does around the runner (without saving or building the project): the settle begins, this is its build.
func start_settle(job: Dictionary) -> void:
	bp._last_kind = "settle"
	bp._ctx = {"mode": "live"}
	bp._stop = {}
	lt.settle_pending = true
	lt.begin_settle()
	bp.settle_ctl._build = job
	bp.settle_ctl._superseded = false
	bp.runner.start([job])


func an_entity() -> String:
	for id: String in doc.entities:
		if doc.get_entity(id).kind != "layer" and doc.has_pos(id):
			return id
	return ""


func wait_chain_end(limit_ms: int) -> int:
	var t0 := Time.get_ticks_msec()
	while bp.runner.running and Time.get_ticks_msec() - t0 < limit_ms:
		await process_frame
	return Time.get_ticks_msec() - t0


## A process of any parent is alive (OS.is_process_running only knows the processes Godot started itself).
func pid_alive(pid: int) -> bool:
	if pid <= 0:
		return false
	var out: Array = []
	OS.execute("tasklist", ["/FI", "PID eq %d" % pid, "/NH"], out)
	return " %d " % pid in (" " + " ".join(out).replace("\t", " ") + " ")


func child_pid(job: Dictionary) -> int:
	for l: String in job.get("lines", PackedStringArray()):
		if l.begins_with("child "):
			return int(l.substr(6))
	return -1


func test_cancel_while_building() -> void:
	print("decision #4: an edit while the settle builds cancels the build; the settle restarts after the quiet window")
	var job := tree_job()
	start_settle(job)
	var t0 := Time.get_ticks_msec()
	while child_pid(job) < 0 and Time.get_ticks_msec() - t0 < 15000:
		await process_frame
	var child := child_pid(job)
	var parent: int = bp.runner._pid
	check(bp.runner.running and pid_alive(child) and pid_alive(parent),
		"the build stand-in runs (pid %d), with a child process (pid %d)" % [parent, child])
	check(lt.held(), "while it runs the live feeds are held")
	lt._scan()  # (what LiveTerrain.tick does first: it listens to the document's bus)
	var ent := an_entity()
	doc.set_property(ent, "name", "settle4 edit", false)  # an edit (the document changes while the settle builds)
	var ms := await wait_chain_end(10000)
	check(not bp.runner.running and ms < 5000, "the build was cancelled at once: the chain ended %d ms after the edit" % ms)
	check(not pid_alive(child) and not pid_alive(parent), "its process tree is gone, the child too (taskkill /T on our build's own pid)")
	check(not lt.settling and not lt.settle_failed and lt.settle_pending and lt.settle_restarted,
		"the settle is over, NOT failed, still pending, marked restarted")
	check(not lt.held(), "nothing holds the live feeds any more: the edit goes out at once")
	var words := LiveTerrain.SETTLE_RESTARTED % (LiveTerrain.SETTLE_IDLE_MS / 1000)
	check(lt.settle_status() == words and lt.settle_hint() == words, "the status bar / popover words: " + lt.settle_status())
	check(lt.settle_restarts >= 1 and not lt.settle_blocked(), "counted, and nothing blocks the next settle (it is asked after the next quiet window, the normal contract)")
	lt.begin_settle()
	check(not lt.settle_restarted and lt.settle_status() == "", "the next settle begins: the restarted words go")
	lt.end_settle(true)


func test_cancel_in_before() -> void:
	print("decision #4: also while the build job's `before` step (the road worker's release) has not answered: the chain ends with no job")
	var pend: Array = []
	var job := tree_job(func(done: Callable) -> void: pend.append(done))
	start_settle(job)
	await process_frame
	await process_frame
	check(bp.runner.running and pend.size() == 1, "the chain waits for the `before` step")
	lt.rearm_settle()  # (what any document change calls)
	await process_frame
	await process_frame
	(pend[0] as Callable).call(true, "")  # the worker answers late
	var ms := await wait_chain_end(10000)
	check(not bp.runner.running and ms < 5000 and not job.has("lines"), "the chain ended without starting the build")
	check(not lt.settling and not lt.settle_failed and lt.settle_restarted and lt.settle_pending, "the settle ended restarted (the empty chain still reaches the SettleController)")
	lt.begin_settle()
	lt.end_settle(true)


func test_not_after_the_build() -> void:
	print("decision #4: not once the build has finished (the install branch: stopping it half way would leave the game's files mixed)")
	var job := tree_job()
	job["exit"] = 0  # (the build job is over; the chain is in its install jobs)
	bp.settle_ctl._build = job
	bp.settle_ctl._superseded = false
	var other := tree_job()
	bp._last_kind = "settle"
	lt.begin_settle()
	bp.runner.start([other])
	await process_frame
	await process_frame
	lt.rearm_settle()
	await process_frame
	await process_frame
	check(bp.runner.running and not bp.settle_ctl._superseded, "an edit now cancels nothing: the install goes on")
	bp.settle_ctl._build = {}
	bp.runner.cancel()
	await wait_chain_end(10000)
	lt.begin_settle()
	lt.end_settle(true)
