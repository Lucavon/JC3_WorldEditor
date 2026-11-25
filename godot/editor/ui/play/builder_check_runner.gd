class_name BuilderCheckRunner
extends Node
## R3-e: runs the builder's pre-check (BuilderCheck) in the background 1.5 s after the edits pause, one at a time (a newer state asks
## again when the running one ends); its marks are dimmed (stale) while it runs. `run_now()` = a fresh check on the calling thread
## (Play / Build pre-flight). `auto` is off in headless suites (they call run_now).

const DEBOUNCE_S := 1.5

var ctx: EditorContext
var auto := true
var running := false
var last: BuilderCheck
var _timer: Timer
var _thread: Thread
var _again := false


func setup(p_ctx: EditorContext) -> void:
	ctx = p_ctx
	name = "builder_check"
	auto = DisplayServer.get_name() != "headless"
	_timer = Timer.new()
	_timer.one_shot = true
	_timer.wait_time = DEBOUNCE_S
	_timer.timeout.connect(_kick)
	add_child(_timer)
	var edited := func() -> void:
		if auto:
			_timer.start()
	ctx.doc.bus.entity_changed.connect(func(_i: String, _p: Array) -> void: edited.call())
	ctx.doc.bus.entity_added.connect(func(_i: String) -> void: edited.call())
	ctx.doc.bus.entity_removed.connect(func(_i: String) -> void: edited.call())
	if ctx.validator != null:
		ctx.validator.refresher(BuilderCheck.SOURCE, run_now)
	if auto:
		_timer.start(0.5)  # the opened project's state


func project_dir() -> String:
	return str(ctx.project.get("dir", "")) if ctx != null and ctx.project != null else ""


func _kick() -> void:
	if project_dir() == "" or ctx.validator == null:
		return
	if running:
		_again = true
		return
	var f := BuilderCheck.write_overlay(ctx.doc)
	if f == "":
		return
	running = true
	ctx.validator.set_stale(BuilderCheck.SOURCE, true)
	_thread = Thread.new()
	_thread.start(BuilderCheck.run_file.bind(project_dir(), f))
	_poll()


func _poll() -> void:
	if _thread == null:
		return
	if _thread.is_alive():
		get_tree().create_timer(0.2).timeout.connect(_poll)
		return
	var r: BuilderCheck = _thread.wait_to_finish()
	_thread = null
	running = false
	_take(r)
	if _again:
		_again = false
		_kick()


func _take(r: BuilderCheck) -> void:
	last = r
	if r == null or r.failed != "":
		ctx.validator.set_stale(BuilderCheck.SOURCE, false)
		return
	r.publish(ctx.validator)


## A fresh check now (waits for it); false when no answer came (no project, python missing): the caller goes on with what it has.
func run_now() -> bool:
	if project_dir() == "" or ctx.validator == null:
		return false
	if _thread != null:
		_take(_thread.wait_to_finish())
		_thread = null
		running = false
	var r := BuilderCheck.run_sync(project_dir(), ctx.doc)
	_take(r)
	return r.failed == ""


func _exit_tree() -> void:
	if _thread != null:
		_thread.wait_to_finish()
		_thread = null
