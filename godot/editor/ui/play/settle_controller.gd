class_name SettleController
extends RefCounted
## LT-5 auto-settle (docs/research/LT_live_terrain.md §7 "LT-5"): LiveTerrain.settle_due -> on_settle(): save, `--sync-nav` build (BuildPlay
## ._build_job), then PlayController.live_branch (plan, live install, reload: only the changed terrain patches re-stream, changed navmesh tiles
## `navreload`), quietly: the log pane is not opened, the status bar and the Live terrain chip say what happens, never a restart prompt.
## Refused (false) while another chain runs, without a running game with the link, without an installed copy of the project or on a frozen
## project: LiveTerrain asks again after the next quiet window. The chain's end comes back through PlayController.on_chain_finished.

## The road check's words for "the build would stop on it" (the builder's own rules: FLAT, WIDTH ...): LiveTerrain.settle_wait.
const ROADS_FIRST := "fix the road problems first (Problems)"
## R3: an edit made while the settle built is not in its files: it is not "Settled", and a restart now would lose that edit.
const SETTLED_BEHIND := "Settled, except what you edited while it built: that is not in the files yet, the next settle brings it. Do not restart yet."

## S3D-R pass 8: a patch the kernel refused for the quad budget keeps its previous file; the build says so with an @issue (Problems, a pin at the strokes).
const REFUSED_MARK := "holds too much detail"
const SETTLED_REFUSED := "Settled, except %d patch%s with too much 3D sculpt detail: %s keep%s the previous file%s (Problems and the map pin say where: smooth or optimize the area, or spread the strokes)"

var bp: BuildPlay
var _build: Dictionary = {}  ## decision #4: this settle's build job while its chain runs ({} otherwise): cancellable until it has finished
var _superseded := false  ## decision #4: on_stale cancelled the build (an edit made it out of date): finished() restarts, it does not fail


func _init(p_bp: BuildPlay) -> void:
	bp = p_bp


func on_settle() -> bool:
	if bp.runner.running or bp._ground_pending or bp.landing.active() or not bp.link_connected() or bp.doc.frozen:
		return false
	if bp.project_path() == "" or not bp.doc.meta.has("project") or not bp.play_ctl.need_installed():
		return false
	var lt = live_terrain()
	if lt != null:
		lt.begin_settle()
	if not bp._save_if_dirty():
		if lt != null:
			lt.end_settle(false, "the project could not be saved")
		return false
	bp._last_kind = "settle"
	bp._ctx = {"mode": "live"}
	bp._stop = {}
	bp.log_pane.begin("Settle live edits: %s" % bp.project_name(), true)  # UI-2: a quiet job: the status bar mirror only, a card if it fails
	bp._say("Settling the live edits: saved, building the changed terrain in the background (an edit now restarts it)")
	_build = bp._build_job()
	_superseded = false
	bp.runner.start([_build])
	return true


## decision #4 (rl8-settle.md §11): the document changed while this settle runs, so its build is out of date. While the build runs (or its `before`
## hook: the road worker's release) it is cancelled at once: BuildRunner.cancel kills that build's own process tree, nothing else. The chain then ends,
## the held edit goes live, and the settle runs again after the normal quiet window (the edit restarted the window: one contract for every settle,
## and a drag that goes on does not start and kill a build per step). Not once the build has finished: the install branch (plan, live install,
## reload) takes about a second, and stopping it half way would leave the game's files mixed; edits made then go out right after it, as before.
func on_stale() -> void:
	if _build.is_empty() or _superseded or not bp.runner.running or int(_build.get("exit", -1)) != -1:
		return
	_superseded = true
	SessionLog.trace("terrain", "settle: an edit made its build out of date: cancelled, it runs again after the quiet window")
	bp.runner.cancel.call_deferred()  # (not inside the edit's own signal: taskkill waits for the tree)


## Wired by ui/main.gd. The auto-settle does not start a build that must fail: the road check's error rows (the builder's own rules) are in the validator, and
## LiveTerrain.settle_wait follows them (an event, `changed`: no polling). Play and Build still build and show the problem; the settle starts by itself once the
## rows are gone.
func watch(validator: Validator) -> void:
	if validator != null:
		validator.changed.connect(refresh_gate)
	var lt = live_terrain()
	if lt != null and not lt.settle_stale.is_connected(on_stale):  # decision #4: an edit while a settle builds cancels that build
		lt.settle_stale.connect(on_stale)
	refresh_gate()


func refresh_gate() -> void:
	var lt = live_terrain()
	if lt != null:
		lt.set_settle_wait(road_wait(bp.ctx.validator if bp.ctx != null else null))


## "" = nothing in the way, else the words: an error row of the road check that is fresh (a stale row is being rechecked: it neither blocks nor is believed).
static func road_wait(v: Validator) -> String:
	if v == null:
		return ""
	for p: Dictionary in v.problems():
		if str(p["check"]) == "roads" and str(p["severity"]) == "error" and not bool(p["stale"]):
			return ROADS_FIRST
	return ""


func live_terrain():
	var ov = bp.map.get("game_overlay") if bp.map != null else null
	return ov.terrain if ov != null and ov.get("terrain") != null else null


func finished(jobs: Array, ok: bool) -> void:
	var lt = live_terrain()
	_build = {}
	if _superseded:  # decision #4: cancelled for a newer edit: restarted, not failed (no warning card)
		_superseded = false
		if lt != null:
			lt.end_settle(false, "", true)
		var words: String = LiveTerrain.SETTLE_RESTARTED % (LiveTerrain.SETTLE_IDLE_MS / 1000)
		bp.log_pane.set_banner(words, "ok")
		bp._say(words)
		return
	if ok:
		bp.sync_tracker.synced()
		var ov = bp.map.get("game_overlay") if bp.map != null else null
		if ov != null and ov.spawner != null:
			ov.spawner.after_sync()
	var last: Dictionary = jobs[jobs.size() - 1] if not jobs.is_empty() else {}
	var cause := ""  # why a failed settle failed, when it is not "the build stopped"
	if not ok:
		if str(last.get("before_error", "")) != "":  # RL-5c: the build never started: the road worker could not let go of its files
			cause = str(last["before_error"])
		elif bool(last.get("canceled", false)):
			cause = "you cancelled it"
	if lt != null:
		lt.end_settle(ok, cause)  # a failed settle stays failed until the document changes (no retry loop)
	var behind: bool = ok and lt != null and lt.settle_pending  # (a held edit was re-sent / marked by the settle's end: it is pending again)
	var msg := "Settled: the live edits are in the game's files (far terrain, baked trees / plants; kept after a restart)"
	if behind:
		msg = SETTLED_BEHIND
	var held := refused_patches(bp._issues)
	if ok and not behind and not held.is_empty():
		var many := held.size() > 1
		msg = SETTLED_REFUSED % [held.size(), "es" if many else "", ", ".join(held), "" if many else "s", "s" if many else ""]
	if not ok:
		msg = lt.settle_status() if lt != null else "Settle stopped at %s: the live edits stay live; ▶ Play shows the problem" % str(last.get("title", "?"))
	bp.log_pane.set_banner(msg, "ok" if ok else "warn")
	if not ok and lt != null and bp.ctx != null and bp.ctx.messages != null:  # the settle is quiet: its failure must still reach the user, once (the status bar keeps saying it)
		bp.ctx.messages.post(Messages.WARNING, msg, {"show": "output"})
	if ok and bp.ctx != null and bp.ctx.messages != null:  # RL-5 fixes (P1): a settle ends as a result the user sees (status bar), not only a quiet banner
		if not held.is_empty() and not behind:
			bp.ctx.messages.post(Messages.WARNING, msg, {"show": "output"})
		else:
			bp.ctx.messages.post(Messages.INFO if behind else Messages.SUCCESS, SETTLED_BEHIND if behind else "Settled: the live edits are in the game's files and kept after a restart")


## The patch names ("09_11_44") the build's @issue rows say it kept at their previous file (the kernel refused them for the quad budget).
static func refused_patches(issues: Array) -> Array:
	var out: Array = []
	var re := RegEx.create_from_string("patch (\\d+_\\d+_\\d+) " + REFUSED_MARK)
	for d: Dictionary in issues:
		var m := re.search(str(d.get("msg", "")))
		if m != null and not out.has(m.get_string(1)):
			out.append(m.get_string(1))
	return out
