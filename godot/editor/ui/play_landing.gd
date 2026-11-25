class_name PlayLanding
extends Node
## First-arrival landing for Play and Drive here (progress-log 2026-10-22 evening, docs/harness.md "Landing"). A load-mode `tp` returns
## 1-2 s after the command, before the freshly streamed area has terrain collision; a player placed at "ground + 1 m" then falls through
## it (the atoll needed > 10 s). So the y we know (the build's heightmap, the game's coarse heightfield) is only an estimate:
##   1. `gravity off`, `tp X (estimate + HOLD_UP_M) Z MODE HEADING`: Rico hangs in the air above the spot,
##   2. once the pose shows him there, `ground X Z [...]` is polled every POLL_MS until it answers `src: "ray"` (the real collision;
##      "ghf" = the coarse global heightfield, i.e. no collision yet) for all points, twice in a row within AGREE_M (the collision
##      patch has settled),
##   3. `tp X (max(ray, sea, hint) + UP_M) Z instant HEADING`, then `gravity game` (unless the caller keeps gravity off: Editor mode),
##   4. VERIFY_MS later Rico must stand at that height; below it he is placed again (MAX_TRIES).
## After TIMEOUT_MS without a ray he stays held with gravity off and `finished` says so (the caller logs it). poll(now) is the whole
## state machine (called from _process; tests call it with their own clock).

signal message(text: String)
signal finished(result: Dictionary)  ## {ok, ground, y, ys: [per extra point], waited, error, held}

const HOLD_UP_M := 40.0  ## held this far above the estimate: collision popping in never buries him (coarse heights are tens of m off)
const UP_M := 1.0  ## placed this far above the ray hit
const POLL_MS := 500
const TIMEOUT_MS := 90000
const AGREE_M := 0.5
const VERIFY_MS := 2500
const NEAR_M := 30.0  ## the pose must show him within this (horizontal) of the spot before the ray counts
const SEA_Y := 1024.0
const MAX_TRIES := 3

var link: GameLink
var sent: Array = []  ## lines sent (tests)
var job: Dictionary = {}  ## the landing under way ({} = idle)
var _serial := 0


func active() -> bool:
	return not job.is_empty()


## world: the spot (X/Z); est_y: world height of the ground there (estimate; hold height = est_y + HOLD_UP_M); extra: more X/Z points whose
## ground is wanted too (the Drive here car), their surface heights come back in result["ys"]; hint_y: a known height that may be above the
## terrain (a road on a bridge), NAN = none; release: give gravity back at the end (false = the caller keeps it off, Editor mode).
func start(p_link: GameLink, world: Vector2, est_y: float, heading: float, mode: String, extra: Array = [], hint_y: float = NAN,
		release: bool = true, up_m: float = UP_M) -> void:
	if not job.is_empty():
		_finish({"ok": false, "error": "landing: replaced by a newer one"}, false)
	link = p_link
	_serial += 1
	var pts: Array = [world]
	pts.append_array(extra)
	job = {"id": _serial, "pos": world, "points": pts, "heading": heading, "mode": mode, "hint": hint_y, "release": release, "up": up_m,
		"hold_y": est_y + HOLD_UP_M, "phase": "start", "t0": link.now_ms(), "until": link.now_ms() + TIMEOUT_MS,
		"next": 0, "busy": false, "prev": [], "hit": [], "tries": 0, "verify_at": 0, "surface": 0.0}
	message.emit("Landing: holding Rico %d m up until the terrain collision at %.0f, %.0f has loaded" % [int(HOLD_UP_M), world.x, world.y])
	_send("gravity off", func(r: Dictionary) -> void:
		if int(job.get("id", 0)) != _serial:
			return
		if not r.get("ok", false):
			_finish({"ok": false, "error": "landing: gravity off failed (%s)" % str(r.get("error", "?"))}, false)
			return
		_send("tp %.2f %.2f %.2f %s %.1f" % [world.x, job["hold_y"], world.y, mode, heading], func(r2: Dictionary) -> void:
			if int(job.get("id", 0)) != _serial:
				return
			if not r2.get("ok", false):
				_finish({"ok": false, "error": "landing: tp failed (%s)" % str(r2.get("error", "?"))}, false)
				return
			job["phase"] = "arrive"))


func cancel() -> void:
	if not job.is_empty():
		_finish({"ok": false, "held": job["phase"] != "verify",
			"error": "landing: cancelled; Rico stays where he is (held in the air with gravity off until the next Play, or `gravity game`)"}, false)


func _process(_dt: float) -> void:
	if not job.is_empty():
		poll(link.now_ms())


func poll(now: int) -> void:
	if job.is_empty():
		return
	if link == null or link.state != GameLink.CONNECTED:
		_finish({"ok": false, "error": "landing: the game link is gone"}, false)
		return
	var phase: String = job["phase"]
	if phase != "verify" and now > int(job["until"]):
		_finish({"ok": false, "held": true, "error": ("landing: the terrain collision at %.0f, %.0f did not load within %d s; Rico is held in the air " +
			"with gravity off. Press Play again to retry, or tell the game `gravity game`") % [job["pos"].x, job["pos"].y, TIMEOUT_MS / 1000]}, false)
		return
	match phase:
		"arrive":
			var p: Vector2 = job["pos"]
			if link.has_player and link.world_ready and Vector2(link.player.x, link.player.z).distance_to(p) <= NEAR_M:
				job["phase"] = "ray"
				job["next"] = now
		"ray":
			if not job["busy"] and now >= int(job["next"]):
				_ask_ray(now)
		"verify":
			if now >= int(job["verify_at"]):
				_verify()


func _ask_ray(_now: int) -> void:
	job["busy"] = true
	var id := int(job["id"])
	var args := PackedStringArray()
	for v: Vector2 in job["points"]:
		args.append("%.2f %.2f" % [v.x, v.y])
	var line := "ground " + " ".join(args)
	sent.append(line)
	var answered := func(r: Dictionary) -> void:
		if int(job.get("id", 0)) != id:
			return
		job["busy"] = false
		job["next"] = link.now_ms() + POLL_MS
		var ys := ray_heights(r, (job["points"] as Array).size())
		var prev: Array = job["prev"]
		if not ys.is_empty() and prev.size() == ys.size() and _agree(prev, ys):
			job["hit"] = ys
			_place()
		else:
			job["prev"] = ys
	link.request(line, answered, 4000)


## The ray heights of a `ground` reply, one per point; [] unless every point answered `src: "ray"`.
static func ray_heights(reply: Dictionary, n: int) -> Array:
	var pts = reply.get("points")
	var ys: Array = []
	if not reply.get("ok", false) or not (pts is Array) or (pts as Array).size() != n:
		return ys
	for p in pts:
		if not (p is Dictionary) or str(p.get("src", "")) != "ray" or not p.has("y"):
			return []
		ys.append(float(p["y"]))
	return ys


static func _agree(a: Array, b: Array) -> bool:
	for i in a.size():
		if absf(float(a[i]) - float(b[i])) > AGREE_M:
			return false
	return true


func _surface(i: int) -> float:
	var s := maxf(float((job["hit"] as Array)[i]), SEA_Y)
	var hint: float = job["hint"]
	return maxf(s, hint) if not is_nan(hint) else s


func _place() -> void:
	job["tries"] = int(job["tries"]) + 1
	var s := _surface(0)
	job["surface"] = s
	var p: Vector2 = job["pos"]
	_send("tp %.2f %.2f %.2f instant %.1f" % [p.x, s + float(job["up"]), p.y, job["heading"]])
	if job["release"]:
		_send("gravity game")
	job["phase"] = "verify"
	job["verify_at"] = link.now_ms() + VERIFY_MS


func _verify() -> void:
	var s: float = job["surface"]
	if link.has_player and link.player.y >= s - 2.0:
		var ys: Array = []
		for i in (job["points"] as Array).size():
			ys.append(_surface(i))
		_finish({"ok": true, "ground": float((job["hit"] as Array)[0]), "y": s, "ys": ys}, true)
		return
	if int(job["tries"]) >= MAX_TRIES:
		_finish({"ok": false, "error": "landing: Rico kept falling through the ground at %.0f, %.0f (y %.1f, ground %.1f)" % [
			job["pos"].x, job["pos"].y, link.player.y, s]}, false)
		return
	message.emit("Landing: Rico is below the ground (y %.1f, ground %.1f): placing him again" % [link.player.y, s])
	if job["release"]:
		_send("gravity off")
	_place()


func _finish(res: Dictionary, ok: bool) -> void:
	var waited := float(link.now_ms() - int(job.get("t0", link.now_ms()))) / 1000.0 if link != null else 0.0
	job = {}
	res["waited"] = waited
	if ok:
		message.emit("Landing: Rico stands on the ground (%.1f m above sea; the terrain collision took %.1f s)" % [float(res["y"]) - SEA_Y, waited])
	else:
		message.emit(str(res.get("error", "landing failed")))
	finished.emit(res)


func _send(line: String, cb: Callable = Callable()) -> void:
	sent.append(line)
	if cb.is_valid():
		link.request(line, cb, 15000)  # a `tp` reply can take a while (game.py allows it 15 s)
	else:
		link.fire(line)
