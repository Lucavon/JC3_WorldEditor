class_name BuildPlay
extends Node
## E1 + U1 + B2: the one-button "▶ Play" (save, build, install, start / sync the running game, teleport) with the single steps in a menu next
## to it, the Sync chip, and the Output tab of the drawer (UI-2: progress card + result toast through ctx.messages; the build's problems are
## the "build" source of the Problems tab). Every external call (python
## build.py / game.py / game_link.py / new_project.py) runs through the BuildRunner in the background: the UI never waits for a process.
## B2 split this file: the Project menu is `ProjectMenu` (ui/shell/project_menu.gd), the Play / Install / Restart / Stop chains are
## `PlayController` (ui/play/play_controller.gd), the edits not in the game are `SyncTracker` / `SyncState` (ui/play/; shown by the Play badge and the `GamePill`), the pins are `ErrorLayer`, a build's result is told by `BuildReport`. What stays here is
## the state they share (`_ctx`, `_stop`, `_last_kind`, the dialogs, the landing), the Build job, and thin delegates for the names
## the editor and the suites call. ui/main.gd creates it and hands it the EditorContext (A2): the runner and the one game link come from there.

const RECENT_FILE := ""  ## "" = this session's list (RecentProjects.file())
const RECENT_MAX := RecentProjects.MAX
const OPEN_META := "jc3_open_project"  ## Engine meta read by Main._ready: the project to open after a scene reload
const LINK_GROUND_TIMEOUT_MS := 6000  ## how long Play waits for the game's `ground` answer before using what the python side knows
const LAND_UP_M := 2.0  ## Play puts Rico this far above the terrain collision ray
const LINK_WAIT_MS := 12000  ## after switching the link on in the ini of a running game: how long to wait for it to connect

## Menu next to the Play button.
enum Menu { BUILD, INSTALL, PLAY_ONLY, RESTART, ENABLE_LINK, STOP_GAME, FORGET_RESTART }

var main: Control
var doc: Document
var map: MapView
var ctx: EditorContext
var runner: BuildRunner
var log_pane: BuildLog
var play_btn: Button
var more_btn: MenuButton
var play_badge: Label  ## UI-8a: the count of edits not in the game files, on ▶ Play
var pill: GamePill  ## UI-8a: the Game pill (link state)
var preflight: Preflight  ## R3-b: Play / Build refuse to start while an error exists (the popover at ▶ Play)
var project_menu: MenuButton
var menu_ctl: ProjectMenu
var play_ctl: PlayController
var settle_ctl: SettleController  ## LT-5 auto-settle
var sync_tracker: SyncTracker
var error_layer: ErrorLayer
var report: BuildReport
var landing: PlayLanding  ## first-arrival landing over the link (Rico held until the terrain collision exists, then placed on it)
var prefs_path := PlayFlow.PREFS_FILE  ## the remembered restart choice (tests point this at a temp file)
var _new_dialog: NewProjectDialog:
	get: return menu_ctl.new_dialog
var _last_kind := ""  ## what the running / last chain is: build | install | play | play_only | restart | new | copy | convert | stop | uninstall | package | duplicate
var _ctx: Dictionary = {}  ## the running flow: {target, ground, build_job, plan, mode, new_path}
var _stop: Dictionary = {}  ## why a chain ended on purpose: {kind: restart|wait_link|fail, msg}
var _restart_dialog: ConfirmationDialog
var _restart_remember: CheckBox
var _ground_pending := false  ## a `ground` request over the link is out (Play has not started its chain yet)
var _wait_timer: Timer
var _after_chain := Callable()  ## runs when the current chain ends fine (uninstall -> the action that was asked for)
var _issues: Array = []  ## the `@issue` lines of the running / last build (C1)


func setup(p_main: Control, p_doc: Document, p_map: MapView, p_ctx: EditorContext) -> void:
	main = p_main
	doc = p_doc
	map = p_map
	ctx = p_ctx
	var shell: Shell = ctx.shell
	runner = ctx.runner if ctx.runner != null else BuildRunner.new()
	if runner.get_parent() == null:
		add_child(runner)
	play_ctl = PlayController.new(self)
	report = BuildReport.new(self)
	settle_ctl = SettleController.new(self)
	menu_ctl = ProjectMenu.new()
	runner.line.connect(func(t: String, e: bool) -> void: log_pane.append_line(t, e))
	runner.progress.connect(func(ev: Dictionary) -> void: log_pane.on_progress(ev))
	runner.issue.connect(func(d: Dictionary) -> void: _issues.append(d))
	runner.job_started.connect(_on_job_started)
	runner.chain_finished.connect(_on_chain_finished)
	log_pane = BuildLog.new()
	log_pane.messages = ctx.messages
	log_pane.cancel_requested.connect(cancel_chain)
	landing = PlayLanding.new()
	add_child(landing)
	landing.message.connect(func(t: String) -> void: log_pane.append_line(t, false))
	log_pane.action_pressed.connect(restart_game)
	log_pane.entity_clicked.connect(select_and_frame)
	shell.add_tab("bottom", "log", "Output", log_pane, "build.show_output", false, "output")
	shell.set_slot_visible("bottom", false)
	_wait_timer = Timer.new()
	_wait_timer.wait_time = 1.0
	_wait_timer.timeout.connect(play_ctl.poll_link_wait)
	add_child(_wait_timer)
	error_layer = ErrorLayer.new(ctx)
	map.add_layer(error_layer)
	var road_check := RoadCheckLayer.new(ctx)  # S2: roads / rails the build would refuse, red (the builder's own check)
	road_check.attach(map)
	map.add_layer(road_check)
	var lamp_layer := LampLayer.new(ctx)  # S3D-L: the street lights of the roads (the builder's own rules, tools/editor/lamp_preview.py)
	lamp_layer.attach(map)
	map.add_layer(lamp_layer)
	menu_ctl.setup(self)
	project_menu = menu_ctl.button
	PlayToolbar.install(self, shell)  # UI-1a: the Play / Build / Game actions, their menus and the toolbar items


## Shows or hides the Output tab of the drawer (Build > Show Output, the toasts' Show Output). Flows do not open it: they show a progress
## card. When it opens the map re-centres on what Play is about to teleport to, so the target does not slide out of view behind it.
func _show_log(on: bool) -> void:
	var was: bool = ctx.shell.is_slot_visible("drawer") and ctx.shell.current_tab("drawer") == "log"
	if on:
		ctx.shell.show_tab("log")
	elif was:
		ctx.shell.close_bottom_drawer()
	if on and not was and _ctx.has("target"):
		var pos: Vector2 = (_ctx["target"] as Dictionary).get("pos", map.center)
		(func() -> void:
			await get_tree().process_frame
			await get_tree().process_frame
			map.center = pos
			map.queue_redraw()).call_deferred()


func _on_menu(id: int) -> void:
	match id:
		Menu.BUILD:
			_on_build()
		Menu.INSTALL:
			play_ctl.on_install()
		Menu.PLAY_ONLY:
			play_ctl.on_play_only()
		Menu.RESTART:
			restart_game()
		Menu.STOP_GAME:
			stop_game()
		Menu.FORGET_RESTART:
			PlayFlow.set_restart_choice("ask", prefs_path)
			_say("Play will ask again before restarting the game", Messages.SUCCESS)
		Menu.ENABLE_LINK:
			var r := GameIni.enable_link()
			if r["ok"]:
				_say("Game link switched on in jc3mod.ini" if r["changed"] else "Game link was already on", Messages.SUCCESS)  # the chip follows the ini within 2 s
			else:
				_say("Could not switch the game link on: %s" % r["error"], Messages.WARNING)


# ---------------------------------------------------------------- paths / state

static func projects_dir() -> String:
	return BuildRunner.workspace().path_join("projects")


func project_path() -> String:
	return main.save_path


## `path` is the project the editor has open.
func is_open(path: String) -> bool:
	return project_path() != "" and ProjectCatalog.same_path(path, project_path())


func project_name() -> String:
	return str(doc.meta.get("project", {}).get("name", ""))


## Build directory (absolute): project.json build.out, relative to workspace/, default build/<name>.
func build_dir() -> String:
	return EditorContext.build_dir_of(doc.meta.get("project", {}))


## R3-b: the warnings of the passing pre-flight as notes on the progress card and in the Output (they never block).
func put_notes() -> void:
	if preflight == null:
		return
	var n := preflight.notes()
	for line: String in n:
		log_pane.append_line(line, false)
	if not n.is_empty() and log_pane.job_id != 0:
		ctx.messages.update_job(log_pane.job_id, {"note": "%d warning%s (does not block): %s" % [n.size(), "" if n.size() == 1 else "s",
			str(n[0]).trim_prefix("note: ")]})


## A message with its level (UI-2): INFO = the status bar; WARNING = a refusal (toast with the fix); see Messages.
func _say(msg: String, level: int = Messages.INFO, opts: Dictionary = {}) -> void:
	ctx.messages.post(level, msg, opts)


## A chain (Play, Build, Install, ...) or its ground question / landing is running now (▶ Play shows ■ Stop meanwhile).
func chain_running() -> bool:
	return runner.running or _ground_pending or landing.active() or (_wait_timer != null and not _wait_timer.is_stopped())


## ■ Stop on the Play button: cancels the running chain (the same as the progress card's Cancel).
func cancel_chain() -> void:
	runner.cancel()
	play_ctl.cancel_ground()
	landing.cancel()
	if _wait_timer != null and not _wait_timer.is_stopped():
		_wait_timer.stop()
		log_pane.set_banner("Stopped waiting for the game's link", "")


func _busy() -> bool:
	if runner.running or _ground_pending or landing.active():
		_say("A command is still running: cancel it first (its card, or the Output)", Messages.WARNING, {"show": "output"})
		return true
	_wait_timer.stop()
	return false


func _no_project() -> bool:
	if project_path() == "" or not doc.meta.has("project"):
		_say("No project loaded (stub project): open or create one first", Messages.WARNING, {"action": {"label": "Open project...", "action": "file.open"}})
		return true
	return false


## Saves unsaved changes; false (and says why) when that fails.
func _save_if_dirty() -> bool:
	if doc.dirty:
		var err: Error = main.loader.save_project(doc, project_path())
		if err != OK:
			_say("Save failed (%s): stopping" % (main.loader.why if main.loader.why != "" else error_string(err)), Messages.ERROR)
			return false
		_say("Saved %s" % project_path())
	return true


func game_link() -> GameLink:
	return ctx.link if ctx != null else null


func link_connected() -> bool:
	var l := game_link()
	return l != null and l.state == GameLink.CONNECTED


## Switches [editor_link] on in jc3mod.ini (that one line) so the game that is about to start (or runs) offers the link. A note in the log.
func _link_on() -> void:
	var r := GameIni.enable_link()
	if not r["ok"]:
		log_pane.append_line("note: could not switch the game link on: %s" % r["error"], true)
	elif r["changed"]:
		log_pane.append_line("note: [editor_link] enabled=1 written to jc3mod.ini (the game reads it live)", false)


func _on_job_started(job: Dictionary) -> void:
	if job.get("quiet", false):
		return
	log_pane.set_job(str(job["title"]), runner.jobs_done + 1, runner.jobs_total)


# ---------------------------------------------------------------- Build

func _build_job() -> Dictionary:
	var args := ["build", project_path(), "--out", build_dir(), "--progress"]
	if _last_kind == "settle" and link_connected():  # LT-6R: the settle keeps the navmesh step (navreload); R2a §8: below normal, the game keeps its frames
		args.append_array(["--sync-nav", "--priority", "below"])
	elif _last_kind == "play" and link_connected():  # FS (w-terrain hunk): a live Sync defers navmesh + lint
		args.append("--sync")
	var j := BuildRunner.py_job("build " + project_name(), "tools/editor/build.py", args)
	j["after"] = _after_build
	j["before"] = PlayFlow.before_build(map)  # RL-5c: the live road worker lets go of the ground files it maps (Windows cannot replace them)
	_issues = []  # B2: a new build, new problems
	error_layer.clear()
	sync_tracker.begin_flow()  # what is edited now is what this build carries
	var ov = map.get("game_overlay") if map != null else null
	if ov != null and ov.get("terrain") != null:
		ov.terrain.begin_build()  # R2a: the live feeds' baselines are the project as it is now (LiveTerrain.after_sync, LiveRoads._on_synced)
	map.queue_redraw()
	return j


## The build of a project that is not open (exporting it from the project list).
func _other_build_job(path: String, p_name: String, out: String) -> Dictionary:
	var j := BuildRunner.py_job("build " + p_name, "tools/editor/build.py", ["build", path, "--out", out, "--progress"])
	j["other_build_dir"] = out
	j["after"] = _after_build
	_issues = []
	return j


func _on_build() -> void:
	if _busy() or _no_project() or not _save_if_dirty():
		return
	if preflight != null and not preflight.passes("Build"):
		return
	_last_kind = "build"
	_ctx = {}
	_stop = {}
	log_pane.begin("Build %s" % project_name())
	put_notes()
	runner.start([_build_job()])


## after-callback of the build job (exit 0): shows the summary and checks; stops the chain when a check failed.
func _after_build(job: Dictionary) -> Variant:
	_ctx["build_job"] = job
	var ok := _finish_build(job, false)
	if not ok:
		_stop = {"kind": "fail", "msg": ""}
		return {"stop": "fail"}
	if _last_kind == "play":
		return play_ctl.branch_after_build()
	if _last_kind == "settle":  # LT-5: straight to the live branch (the link was up when it started)
		return play_ctl.live_branch() if link_connected() else {"stop": "fail"}
	return null


## (the summary, the checks and the problems of a build: BuildReport)
func _finish_build(job: Dictionary, final: bool) -> bool:
	return report.finish(job, final)


func build_problems(s: Dictionary, checks: Array, extra: Array) -> Array:
	return report.problems(s, checks, extra)


func entity_of(line: String) -> String:
	return report.entity_of(line)


# ---------------------------------------------------------------- delegates (the flows live in PlayController / ProjectMenu)

func _on_play() -> void:
	play_ctl.on_play()


func play_target() -> Dictionary:
	return play_ctl.play_target()


func restart_game(why: String = "") -> void:
	play_ctl.restart_game(why)


func stop_game() -> void:
	play_ctl.stop_game()


func _on_chain_finished(jobs: Array, ok: bool) -> void:
	var rc := map.layer("road_check") as RoadCheckLayer
	if rc != null:
		rc.recheck()  # a build changed the ground the roads are checked on
	if _last_kind == "settle":  # LT-5: the auto-settle ends quietly (decision #4: also a chain cancelled in its build job's `before`: no job ran)
		settle_ctl.finished(jobs, ok and not jobs.is_empty() and not jobs[jobs.size() - 1].get("canceled", false) and runner.stopped == "")
		return
	play_ctl.on_chain_finished(jobs, ok)


func _tp_args() -> Array:
	return play_ctl.tp_args()


func _status_job(after: Callable) -> Dictionary:
	return play_ctl.status_job(after)


func _ground_job(t: Dictionary, after: Callable = Callable()) -> Dictionary:
	return play_ctl.ground_job(t, after)


func _settle_ground(t: Dictionary, py: Dictionary) -> void:
	play_ctl.settle_ground(t, py)


func _ask_link_ground(t: Dictionary, then: Callable) -> void:
	play_ctl.ask_link_ground(t, then)


func _after_plan(job: Dictionary) -> Variant:
	return play_ctl.after_plan(job)


func _offer_restart(msg: String) -> void:
	play_ctl.offer_restart(msg)


func _play_via_link(link: GameLink, t: Dictionary, ground: float, done_msg: String) -> void:
	play_ctl.play_via_link(link, t, ground, done_msg)


func request_open(path: String) -> void:
	menu_ctl.request_open(path)


func show_start() -> void:
	menu_ctl.show_start()


func _show_new() -> void:
	menu_ctl.show_new()


func _show_copy() -> void:
	menu_ctl.show_copy()


func my_cells() -> Array:
	return menu_ctl.my_cells()


static func load_recent(file: String = RECENT_FILE) -> Array:
	return ProjectMenu.load_recent(file)


static func push_recent(list: Array, path: String) -> Array:
	return ProjectMenu.push_recent(list, path)


static func save_recent(list: Array, file: String = RECENT_FILE) -> void:
	ProjectMenu.save_recent(list, file)


static func check_new(path: String, name: String) -> String:
	return ProjectMenu.check_new(path, name)


static func new_args(path: String, name: String, cell: Vector2i, cells: Vector2i, veg: String = "", shape: Dictionary = {}) -> Array:
	return ProjectMenu.new_args(path, name, cell, cells, veg, shape)


static func create_project(path: String, name: String, cell_x: int, cell_z: int, cells: Vector2i = Vector2i(1, 1), veg: String = "") -> String:
	return ProjectMenu.create_project(path, name, cell_x, cell_z, cells, veg)


## Selects an entity and centres the map on it (a clickable error line, or the first entity a failed build names).
func select_and_frame(id: String) -> void:
	if not doc.has_entity(id):
		return
	map.selection.set_single(id)
	map.frame_selection()  # a building: centred and close; a road / rail / region: its whole extent (not its layer-corner origin)
