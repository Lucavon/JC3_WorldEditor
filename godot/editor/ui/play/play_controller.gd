class_name PlayController
extends RefCounted
## B2: the Play / Install / Restart / Stop chains of the editor (split out of BuildPlay, behaviour unchanged): Save -> Build ->
## (game closed: Install -> start -> teleport) | (game running with the link: plan -> live install -> reload -> teleport), the restart
## offer, the first-arrival landing hand-off and the ground probe. The state (`_ctx`, `_stop`, `_last_kind`, the dialogs, the landing) stays on
## BuildPlay (suites and the log pane read it there); this class only runs the flow.

var bp: BuildPlay
var _ctx: Dictionary:
	get: return bp._ctx
	set(v): bp._ctx = v
var _stop: Dictionary:
	get: return bp._stop
	set(v): bp._stop = v
var _last_kind: String:
	get: return bp._last_kind
	set(v): bp._last_kind = v
var runner: BuildRunner:
	get: return bp.runner
var log_pane: BuildLog:
	get: return bp.log_pane
var _ground_seq := 0  # ask_link_ground: an answer for an older (or cancelled) request is dropped


func _init(p_bp: BuildPlay) -> void:
	bp = p_bp


# ---------------------------------------------------------------- ground / status / teleport jobs

## PG: the python side of the ground probe (our island's heightmap, else the vanilla LOD 9 patch / heightfield). Its answer is merged with
## the game's own (asked over the link first, `ask_link_ground`) by PlayFlow.choose_ground into _ctx["ground"] (m above sea, -1 unknown).
func ground_job(t: Dictionary, after: Callable = Callable()) -> Dictionary:
	var pos: Vector2 = t["pos"]
	return PlayFlow.probe_job("ground height under " + str(t["what"]), "tools/editor/new_project.py",
		["ground", bp.project_path(), str(pos.x), str(pos.y)], func(job: Dictionary) -> Variant:
			settle_ground(t, PlayFlow.parse_ground_answer(job["lines"]))
			return after.call(job) if after.is_valid() else null)


## Final ground of the target from the link answer (if any) and the python answer; logged; stored in _ctx["ground"] / ["ground_src"].
func settle_ground(t: Dictionary, py: Dictionary) -> void:
	var offline := offline_ground(bp.doc, t["pos"])
	var g := PlayFlow.choose_ground(_ctx.get("link_ground", {}), py, -1.0 if is_nan(offline) else offline)
	_ctx["ground"] = g["m"]
	_ctx["ground_src"] = g["src"]
	if g["m"] < 0.0:
		log_pane.append_line("ground: unknown at the target: the player is placed 200 m up with gravity off", true)
	else:
		log_pane.append_line("ground: %.1f m above sea (%s)" % [g["m"], g["src"]], false)


## With the game link up: asks the game for the terrain height at the target (`ground X Z`: the collision ray, else its coarse heightfield)
## and calls `then` when the answer (or a timeout) is in; without the link `then` runs at once. The answer lands in _ctx["link_ground"].
func ask_link_ground(t: Dictionary, then: Callable) -> void:
	_ctx["link_ground"] = {}
	if not bp.link_connected():
		then.call()
		return
	var pos: Vector2 = t["pos"]
	bp._ground_pending = true
	_ground_seq += 1
	var seq := _ground_seq
	bp.game_link().request("ground %.2f %.2f" % [pos.x, pos.y], func(r: Dictionary) -> void:
		if seq != _ground_seq:
			return  # cancelled (or superseded) while the game was answering: the flow must not go on
		bp._ground_pending = false
		_ctx["link_ground"] = PlayFlow.ground_from_link(r)
		then.call(), BuildPlay.LINK_GROUND_TIMEOUT_MS)


## Cancel while the game is asked for the ground height: drops the pending answer so the flow stops there.
func cancel_ground() -> void:
	if not bp._ground_pending:
		return
	_ground_seq += 1
	bp._ground_pending = false
	log_pane.set_banner("Cancelled: %s" % log_pane._job_text, "")


func status_job(after: Callable) -> Dictionary:
	return PlayFlow.probe_job("is the game running?", "tools/game.py", ["status"], func(job: Dictionary) -> Variant:
		return after.call(BuildRunner.parse_game_status("\n".join(job["lines"]), int(job["exit"]))["running"]))


func tp_args() -> Array:
	var t: Dictionary = _ctx["target"]
	return BuildRunner.tp_args(t["pos"], float(_ctx.get("ground", -1.0)), float(t["heading"]))


func need_installed() -> bool:
	return DirAccess.dir_exists_absolute(PlayFlow.installed_dir(bp.project_name()))


# ---------------------------------------------------------------- Install

func on_install() -> void:
	if bp._busy() or bp._no_project() or bp.menu_ctl.guard_conflict(on_install):
		return
	var bd := bp.build_dir()
	if not FileAccess.file_exists(bd.path_join("manifest.json")):
		log_pane.set_banner("Install refused: no finished build in %s (Build first)" % bd, "warn")
		return
	_last_kind = "install"
	_ctx = {}
	_stop = {}
	log_pane.begin("Install %s" % bp.project_name())
	runner.start([status_job(func(running: bool) -> Variant:
		if running:
			_stop = {"kind": "fail", "msg": "Install refused: the game is running. Close it, or use ▶ Play (updates the running game live) or Restart game."}
			return {"stop": "fail"}
		return {"insert": [BuildRunner.py_job("install " + bp.project_name(), "tools/editor/build.py", ["install", bd])]})])


# ---------------------------------------------------------------- Play

## The ground height the editor knows without the game: the vanilla world's coarse heightfield, NAN for a project with a world of its own (the
## vanilla field says nothing about Europe; the builder's `ground` answer covers that case).
static func offline_ground(doc: Document, pos: Vector2) -> float:
	return VanillaLand.height(pos) if WorldBounds.of_doc(doc).is_vanilla() else NAN


## Is the map view's centre inside the project's world (the vanilla square, or the project's own window: Europe is 65 km and starts at -27648 / -39936)?
static func view_centre_in_world(doc: Document, centre: Vector2) -> bool:
	return WorldBounds.of_doc(doc).rect.has_point(centre)


## Where Play puts the player: {pos: Vector2 (world x, z), heading: float, what: String}.
func play_target() -> Dictionary:
	var doc: Document = bp.doc
	var map: MapView = bp.map
	var sel: String = map.selected
	if sel != "" and doc.has_entity(sel):
		var t := PlayFlow.target_of(doc, sel, map.center)
		if t.is_empty() and doc.get_entity(sel).kind == "region":  # a region without border points: the island's default border
			var b := map.polygon_layer.default_border_world(map, sel)
			if not b.is_empty():
				t = {"pos": PlayFlow.polygon_centroid(b), "heading": 0.0, "what": "the centre of the selected region " + doc.display_name(sel)}
		if not t.is_empty():
			return t
	var layers := doc.ids_of_kind("layer")
	if layers.is_empty():
		return {}
	if map.size.x > 0.0 and view_centre_in_world(doc, map.center):  # nothing selected: "play from here" = the map view's centre
		return {"pos": map.center, "heading": 0.0, "what": "the middle of the map view (X %.0f Z %.0f)" % [map.center.x, map.center.y]}
	var l: Entity = doc.get_entity(layers[0])
	var cells: Array = l.props.get("terrain", {}).get("cells", [1, 1])
	var o := doc.world_pos(layers[0])
	return {"pos": o + Vector2(2048.0 * float(cells[0]), 2048.0 * float(cells[1])), "heading": 0.0, "what": "the middle of layer " + str(l.props.get("name", ""))}


## ▶ Play: Save -> Build -> (game closed: Install -> start -> teleport) | (game running with the link: plan -> live install -> reload -> teleport).
func on_play() -> void:
	if bp._busy() or bp._no_project() or bp.menu_ctl.guard_conflict(on_play):
		return
	var t := play_target()
	if t.is_empty():
		bp._say("Play: the project has no layer to teleport to", Messages.WARNING)
		return
	if not bp._save_if_dirty():
		return
	if bp.preflight != null and not bp.preflight.passes("Play"):  # R3-b: saved; a fresh check; errors stop here (the popover)
		return
	_last_kind = "play"
	_ctx = {"target": t, "ground": -1.0}
	_stop = {}
	log_pane.begin("Play: %s (%s)" % [bp.project_name(), t["what"]])
	bp.put_notes()
	bp._say("Play: teleporting to %s" % t["what"])
	bp._link_on()
	ask_link_ground(t, func() -> void: runner.start([ground_job(t), bp._build_job()]))


## Called when the build passed in a Play flow: decides live / cold / restart.
func branch_after_build() -> Variant:
	var bd := bp.build_dir()
	if bp.link_connected():
		branch_note("The game is running with the live link: updating it live, no restart")
		return live_branch()
	return {"insert": [status_job(func(running: bool) -> Variant:
		if running:
			if bp.link_connected():
				branch_note("The game is running with the live link: updating it live, no restart")
				return live_branch()
			branch_note("The game is running without the live link: waiting for it to come up")
			_stop = {"kind": "wait_link", "msg": ""}  # the game runs; its link may only just have been switched on
			return {"stop": "wait_link"}
		branch_note("The game is not running (checked %s): installing the build and starting it" % Time.get_time_string_from_system())
		log_pane.set_banner("The game was not running: installing the build and starting it", "run")
		_ctx["mode"] = "cold"
		return {"insert": PlayFlow.cold_jobs(bd, tp_args(), str(_ctx["target"]["what"]))})]}


## Why Play goes the way it goes: the status bar and the log say so (a flow that quietly picked a branch looked like a bug).
func branch_note(msg: String) -> void:
	bp._say(msg)
	log_pane.append_line("play: " + msg, false)


func live_branch() -> Variant:
	var bd := bp.build_dir()
	_ctx["mode"] = "live"
	if not need_installed():
		_stop = {"kind": "restart", "msg": "First install of %s: the game needs a restart to load it." % bp.project_name()}
		return {"stop": "restart"}
	var job := PlayFlow.plan_job(PlayFlow.installed_dir(bp.project_name()), bd, bp.map)
	job["after"] = after_plan
	return {"insert": [job]}


func after_plan(_job: Dictionary) -> Variant:
	var bd := bp.build_dir()
	var plan := PlayFlow.read_plan(PlayFlow.plan_path(bd))
	if plan.is_empty():
		_stop = {"kind": "fail", "msg": "The sync plan could not be read (%s)" % PlayFlow.plan_path(bd)}
		return {"stop": "fail"}
	_ctx["plan"] = plan
	_ctx["later"] = PlayFlow.later_message(plan)
	var msg := PlayFlow.restart_message(plan) if _last_kind != "settle" else ""  # LT-5: a settle never restarts (the next Play does)
	if msg != "" and PlayFlow.restart_choice(bp.prefs_path) == "always":
		_stop = {"kind": "restart", "msg": msg}
		return {"stop": "restart"}
	# a restart-needed file does not hold back the rest: install --live writes every file (the restart ones apply at the next start),
	# the reloads bring the live-able part in now and the restart is offered after the teleport ("Not now" used to apply nothing)
	_ctx["restart_msg"] = msg
	if msg != "":
		branch_note("Part of this build needs a restart; applying the live part now, the restart is offered afterwards")
	var jobs := PlayFlow.live_jobs(bd, plan)
	if jobs.is_empty():
		log_pane.append_line("plan: nothing changed since the last install", false)
	return {"insert": jobs}


## Play without building: start the game if needed (or use the link), teleport.
func on_play_only() -> void:
	if bp._busy() or bp._no_project():
		return
	var t := play_target()
	if t.is_empty():
		bp._say("Play: the project has no layer to teleport to", Messages.WARNING)
		return
	_last_kind = "play_only"
	_ctx = {"target": t, "ground": -1.0}
	_stop = {}
	log_pane.begin("Play without building: %s (%s)" % [bp.project_name(), t["what"]])
	bp._say("Play without building: the game is not rebuilt; teleporting to %s" % t["what"])
	bp._link_on()
	if bp.doc.dirty:
		log_pane.append_line("note: unsaved changes are not in the game (use ▶ Play)", false)
	var tail := func(running: bool) -> Variant:
		var jobs: Array = []
		if not running:
			jobs.append(BuildRunner.py_job("start the game", "tools/game.py", ["start"]))
		jobs.append(BuildRunner.py_job("teleport to " + str(t["what"]), "tools/game.py", ["tp"] + tp_args()))
		return {"insert": jobs}
	if bp.link_connected():
		_stop = {"kind": "link_tp", "msg": ""}
		ask_link_ground(t, func() -> void: runner.start([ground_job(t, func(_j: Dictionary) -> Variant: return {"stop": "link_tp"})]))
		return
	ask_link_ground(t, func() -> void: runner.start([ground_job(t, func(_j: Dictionary) -> Variant: return {"insert": [status_job(tail)]})]))


## Stop the game, install the last build the normal way, start, teleport (after a plan that needs a restart, or from the menu).
func restart_game(why: String = "") -> void:
	if bp._busy() or bp._no_project() or bp.menu_ctl.guard_conflict(restart_game):
		return
	var bd := bp.build_dir()
	if not FileAccess.file_exists(bd.path_join("manifest.json")):
		bp._say("Restart refused: no finished build in %s (Build first)" % bd, Messages.WARNING, {"action": {"label": "Build", "action": "build.build_only"}})
		return
	var t := play_target()
	if t.is_empty():
		return
	_last_kind = "restart"
	_ctx = {"target": t, "ground": -1.0}
	_stop = {}
	log_pane.begin("Restart game: %s (%s)" % [bp.project_name(), t["what"]])
	log_pane.set_banner("Restarting the game (%s) to %s" % [why if why != "" else "you asked for it", t["what"]], "run")
	bp._say("Restart game: installs the last build (no new build); teleporting to %s" % t["what"])
	bp._link_on()
	ask_link_ground(t, func() -> void: runner.start([ground_job(t, func(_j: Dictionary) -> Variant:
		return {"insert": PlayFlow.restart_jobs(bd, tp_args(), str(t["what"]))})]))


## Waits (without blocking) for the link of a running game that has just been switched on; then continues live or offers the restart.
func begin_wait_link() -> void:
	log_pane.set_banner("The game is running; waiting for its live link to come up (switched on in jc3mod.ini)...", "run")
	_ctx["wait_until"] = Time.get_ticks_msec() + BuildPlay.LINK_WAIT_MS
	bp._wait_timer.start()


func poll_link_wait() -> void:
	if bp.link_connected():
		bp._wait_timer.stop()
		var r = live_branch()
		if r is Dictionary and r.has("insert") and not runner.running:
			runner.start(r["insert"])
		elif r is Dictionary and r.get("stop", "") == "restart":
			offer_restart(str(_stop["msg"]))
		return
	if Time.get_ticks_msec() > int(_ctx.get("wait_until", 0)):
		bp._wait_timer.stop()
		offer_restart("The game is running without the live link (it was started before the link was switched on).")


## The sync needs the game restarted (`msg` = the one-line reason). Never silently: the banner and the status bar say why, and by default a
## dialog asks (Restart / Not now, with "remember my choice": Play ▾ > Forget my restart choice undoes it). A remembered "always"
## restarts at once, said in the log and the status bar; a remembered "never" only leaves the Restart button.
func offer_restart(msg: String) -> void:
	bp.sync_tracker.set_restart(msg)  # the chip says it until a restart brings the build in
	log_pane.show_action("Restart game", "Stop the game, install the build, start the game and teleport")  # (first: the result toast offers it)
	log_pane.set_banner(msg + " Press Restart game to restart it with this build.", "warn", msg)
	match PlayFlow.restart_choice(bp.prefs_path):
		"always":
			log_pane.append_line("Restart needed: %s Restarting the game now (your saved choice; Play ▾ > Forget my restart choice)." % msg, false)
			bp._say("Restart needed: %s Restarting the game (your saved choice)." % msg)
			restart_game.call_deferred(msg)
		"never":
			pass
		_:
			_show_restart_dialog(msg)


func _show_restart_dialog(msg: String) -> void:
	if bp._restart_dialog == null:
		var d := ConfirmationDialog.new()
		bp._restart_dialog = d
		d.title = "Restart needed"
		d.ok_button_text = "Restart"
		d.cancel_button_text = "Not now"
		var v := VBoxContainer.new()
		d.add_child(v)
		var l := Label.new()
		l.name = "text"
		l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		l.custom_minimum_size.x = 460
		v.add_child(l)
		bp._restart_remember = CheckBox.new()
		bp._restart_remember.text = "Remember my choice (Play > Forget my restart choice undoes it)"
		v.add_child(bp._restart_remember)
		d.confirmed.connect(func() -> void:
			if bp._restart_remember.button_pressed:
				PlayFlow.set_restart_choice("always", bp.prefs_path)
			restart_game("the live sync needs it"))
		d.canceled.connect(func() -> void:
			if bp._restart_remember.button_pressed:
				PlayFlow.set_restart_choice("never", bp.prefs_path))
		bp.main.add_child(d)
	(bp._restart_dialog.find_child("text", true, false) as Label).text = "Restart needed: %s\n\nRestart the game now? It is stopped, the build installed, started again and you are teleported back." % msg
	bp._restart_remember.button_pressed = false
	bp._restart_dialog.popup_centered()


## ■ Stop: asks the running game to quit and kills it if it does not (tools/game.py stop).
func stop_game() -> void:
	if bp._busy():
		return
	_last_kind = "stop"
	_ctx = {}
	_stop = {}
	log_pane.begin("Stop the game")
	bp._say("Stopping the game...")
	runner.start([BuildRunner.py_job("stop the game", "tools/game.py", ["stop"])])


# ---------------------------------------------------------------- results

func on_chain_finished(jobs: Array, ok: bool) -> void:
	if jobs.is_empty():
		return
	var last: Dictionary = jobs[jobs.size() - 1]
	if last.get("canceled", false):
		log_pane.set_banner("Cancelled: %s" % last["title"], "")
		return
	match runner.stopped:
		"restart":
			offer_restart(str(_stop.get("msg", "")))
			return
		"wait_link":
			begin_wait_link()
			return
		"fail":
			if str(_stop.get("msg", "")) != "":
				log_pane.set_banner(str(_stop["msg"]), "fail")
			return  # (a failed build / check already set its banner)
		"link_tp":
			var t: Dictionary = _ctx["target"]
			play_via_link(bp.game_link(), t, float(_ctx.get("ground", -1.0)), "Playing: teleported over the live link")
			return
	if not ok:
		if last["title"].begins_with("build "):
			bp._finish_build(last, true)
			return
		var tail: Array = []
		var ls: PackedStringArray = last["lines"]
		for i in range(maxi(ls.size() - 6, 0), ls.size()):
			if ls[i].strip_edges() != "":
				tail.append(ls[i])
		log_pane.set_banner("FAILED: %s (exit %d)" % [last["title"], last["exit"]], "fail")
		log_pane.show_checks([], tail)
		return
	if _last_kind == "uninstall":
		log_pane.set_banner("Removed %s from the game" % ", ".join(_ctx.get("names", [])), "ok")
		var nxt := bp._after_chain
		bp._after_chain = Callable()
		if nxt.is_valid():
			nxt.call()
		return
	if _last_kind in ["play", "install", "restart"]:
		bp.sync_tracker.synced()  # the game has (or will start with) the build
		var ov = bp.map.get("game_overlay") if bp.map != null else null
		if ov != null and ov.spawner != null:
			ov.spawner.after_sync()  # LS: the real objects are in: their live previews go
		if ov != null and ov.terrain != null:
			ov.terrain.after_sync()  # LT-4: the files hold the sculpt now: the live baseline moves
	match _last_kind:
		"build":
			bp._finish_build(_ctx.get("build_job", last), true)
		"install":
			log_pane.set_banner("Install OK: restart the game (or F9 / F10 reload) to see it", "ok")
		"new", "copy", "convert":
			bp.request_open(str(_ctx["new_path"]))
		"package", "duplicate":
			bp.menu_ctl.job_finished(_last_kind)
		"play":
			if _ctx.get("mode", "") == "live":
				var plan: Dictionary = _ctx.get("plan", {})
				var n := int((plan.get("summary", {}) as Dictionary).get("commands", 0))
				var later := str(_ctx.get("later", ""))
				play_via_link(bp.game_link(), _ctx["target"], float(_ctx.get("ground", -1.0)),
					"Playing: updated the running game live (%d link commands) and teleported" % n + (". " + later if later != "" else ""))
			else:
				log_pane.set_banner("Playing: installed, game started, teleported to %s" % _ctx["target"]["what"], "ok")
		"stop":
			var said := " ".join(last["lines"]).strip_edges()
			var msg := "The game was not running" if said.contains("not running") else "Game stopped"
			log_pane.set_banner(msg, "ok")
		"play_only", "restart":
			log_pane.set_banner("Playing: the game is running, teleported to %s" % _ctx["target"]["what"], "ok")
		_:
			log_pane.set_banner("Done", "ok")


## Teleport over the link: `tp load` like `game.py tp --mode load`, but Rico is held (gravity off, 40 m up) until the game's terrain
## collision at the spot exists (a freshly streamed area has none for 10+ s and he fell through it), then placed on the ray height
## (PlayLanding). An unknown ground (outside every heightmap) floats him 200 m up with gravity off as before: nothing to land on.
func play_via_link(link: GameLink, t: Dictionary, ground: float, done_msg: String) -> void:
	if link == null or link.state != GameLink.CONNECTED:
		log_pane.set_banner("Synced, but the live link is gone: use Play without building to teleport", "warn")
		_offer_pending_restart()
		return
	if ground < 0.0:
		_link_step(link, GameLink.tp_lines(t["pos"], ground, t["heading"]), 0, done_msg)
		return
	log_pane.set_banner("Playing: teleporting; Rico waits in the air until the terrain collision there has loaded (Cancel to stop waiting)", "run")
	GameOverlay.release_dragged_camera(link)  # UF-5
	bp.landing.finished.connect(_on_landed.bind(done_msg), CONNECT_ONE_SHOT)
	bp.landing.start(link, t["pos"], 1024.0 + ground, float(t["heading"]), "load", [], NAN, not _editor_mode_on(), BuildPlay.LAND_UP_M)


func _on_landed(res: Dictionary, done_msg: String) -> void:
	if res.get("ok", false):
		log_pane.set_banner(done_msg, "ok")
	else:
		var why := str(res.get("error", "landing failed"))
		log_pane.append_line(why, true)
		log_pane.set_banner("Playing: " + why, "warn")
	_offer_pending_restart()


## After a live Play whose plan also had restart-needed files: the live part is in the game, the restart is offered for the rest.
func _offer_pending_restart() -> void:
	var msg := str(_ctx.get("restart_msg", ""))
	if msg == "":
		return
	_ctx.erase("restart_msg")
	log_pane.append_line("play: the live changes are in the game; " + msg, false)
	offer_restart("The live changes are in the game. " + msg)


## Editor mode (gravity off, invisible, god) is on in the game bar: the landing then keeps gravity off.
func _editor_mode_on() -> bool:
	var ov = bp.map.get("game_overlay") if bp.map != null else null
	return ov != null and ov.follow != null and (ov.follow.editor_mode or (ov.ld != null and ov.ld.on))


func _link_step(link: GameLink, lines: Array, i: int, done_msg: String) -> void:
	if i >= lines.size():
		log_pane.set_banner(done_msg, "ok")
		_offer_pending_restart()
		return
	log_pane.append_line("link> " + str(lines[i]), false)
	var done := func(r: Dictionary) -> void:
		var ok: bool = r.get("ok", false)
		log_pane.append_line(JSON.stringify(r), not ok)
		if ok:
			_link_step(link, lines, i + 1, done_msg)
		else:
			log_pane.set_banner("FAILED: %s (%s)" % [lines[i], str(r.get("error", "?"))], "fail")
	link.request(str(lines[i]), done, 10000)
