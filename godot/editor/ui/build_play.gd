class_name BuildPlay
extends Node
## E1 + U1 + B2: the one-button "▶ Play" (save, build, install, start / sync the running game, teleport) with the single steps in a menu next
## to it, the Sync chip, and the Output tab of the drawer (UI-2: progress card + result toast through ctx.messages; the build's problems are
## the "build" source of the Problems tab). Every external call (python
## build.py / game.py / game_link.py / new_project.py) runs through the BuildRunner in the background: the UI never waits for a process.
## B2 split this file: the Project menu is `ProjectMenu` (ui/shell/project_menu.gd), the Play / Install / Restart / Stop chains are
## `PlayController` (ui/play/play_controller.gd), the edits not in the game are `SyncTracker` / `SyncState` (ui/play/; shown by the Play badge and the `GamePill`), the pins are `ErrorLayer`. What stays here is
## the state they share (`_ctx`, `_stop`, `_last_kind`, the dialogs, the landing), the Build job and its result, and thin delegates for the names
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
var landing: PlayLanding  ## first-arrival landing over the link (Rico held until the terrain collision exists, then placed on it)
var prefs_path := PlayFlow.PREFS_FILE  ## the remembered restart choice (tests point this at a temp file)
var _new_dialog: NewProjectDialog:
	get: return menu_ctl.new_dialog
var _last_kind := ""  ## what the running / last chain is: build | install | play | play_only | restart | new | copy | convert | stop | uninstall | package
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


## The lint result in words for people without a command line.
static func lint_note(leaks: int) -> String:
	return "%d fields use template values (details in the Full log)" % leaks


## Summary + checks of a finished build in the log. final = the flow ends here (banner ok / fail), else it goes on.
## Returns true when the build and its checks passed.
func _finish_build(job: Dictionary, final: bool) -> bool:
	var s := BuildRunner.summarize(job["lines"], job["exit"], job["canceled"], log_pane.open_steps())
	var checks := BuildRunner.check_results(build_dir()) if s["ok"] else []
	var extra: Array = []
	if s["ok"]:
		var leaks: int = s["leaks"]
		if leaks > 0:
			extra.append(lint_note(leaks))
		elif leaks == 0:
			extra.append("lint: no leaked fields")
		for c: Dictionary in checks:
			if not c["ok"]:
				s["ok"] = false
		if not s["ok"]:
			s["headline"] = "Build finished, but a check FAILED"
	else:
		extra = s["details"]
	extra = extra.map(func(x) -> String: return BuildRunner.strip_advice(str(x))).filter(func(x: String) -> bool: return x.strip_edges() != "")  # no command-line advice
	error_layer.set_issues(_issues)  # B2: the `@issue` lines become pins; UI-2: and the Problems tab (source "build", same numbers)
	var warns: Array = s["warnings"] if s["ok"] else []
	warns = warns.filter(func(w: String) -> bool: return not _issues.any(func(d: Dictionary) -> bool: return w.contains(str(d["msg"]))))  # an issue row says it already
	log_pane.show_checks(checks, extra, entity_of, warns)
	ctx.messages.set_problems("build", build_problems(s, checks, extra))
	map.queue_redraw()
	if not s["ok"]:
		var hit := ""
		for l in extra:
			hit = entity_of(str(l))
			if hit != "":
				break
		if hit != "":
			select_and_frame(hit)
	var n_warn: int = warns.size() + int(error_layer.counts()["warnings"])
	var n_err: int = int(error_layer.counts()["errors"])
	if s["ok"] and n_err > 0:  # the banner never disagrees with the problem list: errors are counted too
		s["headline"] = RegEx.create_from_string(", \\d+ warnings?").sub(str(s["headline"]), "").replace("Build OK", "Build OK, %d error%s%s" % [n_err, "" if n_err == 1 else "s",
			", %d warning%s" % [n_warn, "" if n_warn == 1 else "s"] if n_warn > 0 else ""])
	if final or not s["ok"]:
		log_pane.set_banner(s["headline"], ("fail" if n_err > 0 else "warn" if n_warn > 0 else "ok") if s["ok"] else "fail",
			BuildRunner.failure_status(s["headline"], extra) if not s["ok"] and not s["crashed"] else "")
	else:
		log_pane.banner.text = s["headline"]
	if s["ok"]:
		main.reload_detail_map()
	return s["ok"]


## UI-2: the "build" source of the Problems tab: for a failed build its headline and the failure lines that name an entity, failed checks,
## and the `@issue` pins (same numbers as on the map).
func build_problems(s: Dictionary, checks: Array, extra: Array) -> Array:
	var out: Array = []
	if not s["ok"]:
		out.append({"severity": "error", "text": BuildRunner.failure_status(s["headline"], extra) if not s["crashed"] else str(s["headline"]),
			"action": {"label": "Show Output", "action": "build.show_output"}})
		for l in extra:
			var hit := entity_of(str(l))
			if hit != "":
				out.append({"severity": "error", "text": str(l).strip_edges(), "entity": hit})
	for c: Dictionary in checks:
		if not c["ok"]:
			out.append({"severity": "error", "text": "Check failed: " + str(c["text"])})
	for d: Dictionary in error_layer.issues:
		var st := str(d.get("step", ""))
		out.append({"severity": d["severity"], "text": (st + ": " if st != "" else "") + str(d["msg"]),  # an @issue names its entity by id or name: the row selects it either way
			"entity": (func(e: String) -> String: return e if doc.has_entity(e) else entity_of(e)).call(str(d.get("entity", ""))), "pos": d.get("pos"), "n": int(d["n"])})
	return out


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


# ---------------------------------------------------------------- U1: errors point at entities

## The id of the entity a log line is about: its id (ent_...) or its display name as a whole word (longest names first), "" = none.
func entity_of(line: String) -> String:
	var best := ""
	var best_len := 0
	for id: String in doc.entities:
		if doc.get_entity(id).kind == "layer":
			continue
		var nm := doc.display_name(id)
		for key: String in [id, nm]:
			if key.length() >= 4 and key.length() > best_len and line.contains(key) and _whole_word(line, key):
				best = id
				best_len = key.length()
	return best


static func _whole_word(line: String, key: String) -> bool:
	var i := line.find(key)
	while i >= 0:
		var before := line[i - 1] if i > 0 else " "
		var after := line[i + key.length()] if i + key.length() < line.length() else " "
		if not _is_word(before) and not _is_word(after):
			return true
		i = line.find(key, i + 1)
	return false


static func _is_word(c: String) -> bool:
	return c == "_" or (c >= "a" and c <= "z") or (c >= "A" and c <= "Z") or (c >= "0" and c <= "9")


## Selects an entity and centres the map on it (a clickable error line, or the first entity a failed build names).
func select_and_frame(id: String) -> void:
	if not doc.has_entity(id):
		return
	map.selection.set_single(id)
	map.frame_selection()  # a building: centred and close; a road / rail / region: its whole extent (not its layer-corner origin)
