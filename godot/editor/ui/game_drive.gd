class_name GameDrive
extends Node
## DV (docs/work-plans/editor-push-2026-10-22.md DV): "Drive here" on the game bar. A drivable car (the game's own spawn system, DLL
## `spawn at X Y Z HEADING TAGS`, tags TAGS: a civilian car) appears on the selection: on a road / rail / path at the point
## you clicked (else its middle), heading along it; on anything else at its position, facing its yaw. Rico is moved next to
## it (`tp ... instant`, or `load` when far), Editor mode and Follow are switched off (gravity, visible, the game's camera),
## then, once the world there is ready and Rico stands there, the car is spawned. The user clicks into the game and gets in.
## First arrival: PlayLanding holds Rico (gravity off, 40 m up) until the game's terrain collision at the spot exists (`ground` ray),
## places him and the car on the ray height, and only then does the car spawn (a freshly streamed area has no collision for 10+ s).

signal message(text: String)

const TAGS := "vehicle,ground,car,civilian,unarmed,unarmored"
const SIDE_M := 4.0  ## Rico stands this far to the car's left
const UP_M := 0.8  ## the car is dropped from this high above the ground (it settles)
const FAR_M := 400.0  ## farther than this from Rico: `tp load` (a loading screen), else `tp instant`
const WAIT_MS := 120000  ## the spawn waits at most this long for the landing (PlayLanding.TIMEOUT_MS) + the world / Rico
const NEAR_M := 30.0  ## Rico counts as there within this (horizontal)

var ctx: EditorContext
var ground_y := Callable()  ## (Vector2 world X/Z) -> absolute ground y or NAN (GameFollow.ground_y); else the game is asked
var pending: Dictionary = {}  ## the spawn waiting for the landing + world: {line ("" until landed), at: Vector2, until: msec} ({} = none)
var sent: Array = []  ## lines sent (tests)
var landing: PlayLanding


func setup(p_ctx: EditorContext) -> void:
	ctx = p_ctx
	landing = PlayLanding.new()
	add_child(landing)
	landing.message.connect(func(t: String) -> void: message.emit(t))
	landing.finished.connect(_on_landed)


## Heading (the harness `tp` convention: 0 = north = -Z, 90 = east) of a map direction (X/Z).
static func heading_of(dir: Vector2) -> float:
	return snappedf(fposmod(rad_to_deg(atan2(dir.x, -dir.y)), 360.0), 0.1)


## Where the car goes for an entity: {pos: Vector2 (world X/Z), y: float (world height or NAN = ask the ground), heading,
## what: text}. A curve: the point of it nearest `near_w` (where it was clicked), heading along it. {} = nothing to drive on.
static func target_of(doc: Document, id: String, near_w: Vector2) -> Dictionary:
	if not doc.has_entity(id):
		return {}
	if Curves.is_curve(doc, id):
		var c := AlongCurve.curve_of(doc, id)
		var path := Array(c["pts"])
		var hs: Array = c["heights"].duplicate()
		if c["closed"] and path.size() >= 3:
			path.append(path[0])
			if not hs.is_empty():
				hs.append(hs[0])
		var best := {}
		var bd := INF
		for i in range(path.size() - 1):
			var a: Vector2 = path[i]
			var b: Vector2 = path[i + 1]
			if a == b:
				continue
			var q := Geometry2D.get_closest_point_to_segment(near_w, a, b)
			var d := q.distance_to(near_w)
			if d < bd:
				bd = d
				var t := q.distance_to(a) / a.distance_to(b)
				var y := lerpf(float(hs[i]), float(hs[i + 1]), t) if hs.size() == path.size() else NAN
				best = {"pos": q, "y": y, "heading": heading_of(b - a), "what": "on %s" % doc.display_name(id)}
		return best
	if not doc.has_pos(id):
		return {}
	var xf: Array = doc.world_xf(id)
	return {"pos": xf[0], "y": NAN, "heading": snappedf(fposmod(90.0 - float(xf[1]), 360.0), 0.1), "what": "at %s" % doc.display_name(id)}


## Drive here: Rico next to the spot, then (once the world is there) the car. False + a message when it cannot.
func drive(id: String, near_w: Vector2) -> bool:
	var link := ctx.link
	if link == null or not link.is_connected_to_game():
		message.emit("Drive here needs the game: start it with ▶ Play (the editor link on)")
		return false
	var t := target_of(ctx.doc, id, near_w)
	if t.is_empty():
		message.emit("Drive here: select a road (click it where the car should stand) or an object")
		return false
	var w: Vector2 = t["pos"]
	var y := float(t["y"])
	if is_nan(y) and ground_y.is_valid():
		y = float(ground_y.call(w))
	if is_nan(y):
		link.request("ground %.2f %.2f" % [w.x, w.y], func(r: Dictionary) -> void:
			var pts = r.get("points")
			var gy: float = float(pts[0].get("y", HeightField.SEA)) if r.get("ok", false) and pts is Array and not pts.is_empty() else HeightField.SEA
			_go(t, w, gy))
		return true
	_go(t, w, y)
	return true


func _go(t: Dictionary, w: Vector2, y: float) -> void:
	var h := float(t["heading"])
	var fwd := Vector2(sin(deg_to_rad(h)), -cos(deg_to_rad(h)))
	var rico := w + AlongCurve.left_of(fwd) * SIDE_M
	var far := not ctx.link.has_player or Vector2(ctx.link.player.x, ctx.link.player.z).distance_to(rico) > FAR_M
	pending = {}
	landing.cancel()  # a drive still landing is given up (its finish must not clear the new one)
	pending = {"line": "", "at": rico, "until": ctx.link.now_ms() + WAIT_MS, "what": str(t["what"]), "w": w, "heading": h}
	# Rico faces the car; y is only an estimate of the ground (a road's own height is also a floor: a bridge deck)
	landing.start(ctx.link, rico, y, fposmod(h + 90.0, 360.0), "load" if far else "instant", [w], float(t["y"]))
	message.emit("Drive here: moving Rico %s%s; the car follows once the terrain there is solid" % [t["what"], " (loading the area…)" if far else ""])


## The landing is over: the car's spawn line gets the ray height at its spot (Rico stands on his), or the drive is given up.
func _on_landed(res: Dictionary) -> void:
	if pending.is_empty():
		return
	if not res.get("ok", false):  # PlayLanding already said why
		pending = {}
		return
	var w: Vector2 = pending["w"]
	var ys: Array = res["ys"]
	pending["line"] = "spawn at %.2f %.2f %.2f %.1f %s" % [w.x, float(ys[1]) + UP_M, w.y, float(pending["heading"]), TAGS]


func _process(_dt: float) -> void:
	if not pending.is_empty():
		poll(ctx.link.now_ms() if ctx != null and ctx.link != null else Time.get_ticks_msec())


## Sends the waiting spawn once the world is ready and Rico stands at the spot (or gives up after WAIT_MS). True = sent.
func poll(now: int) -> bool:
	var link := ctx.link
	if pending.is_empty() or link == null:
		return false
	if not link.is_connected_to_game() or now > int(pending["until"]):
		pending = {}
		landing.cancel()
		message.emit("Drive here: the game did not get there in time; try again")
		return false
	if str(pending["line"]) == "":
		return false  # still landing
	var there := link.has_player and Vector2(link.player.x, link.player.z).distance_to(pending["at"]) <= NEAR_M
	if not (link.world_ready and there):
		return false
	_send(str(pending["line"]))
	message.emit("A car is waiting %s: click into the game and get in" % pending["what"])
	pending = {}
	return true


func _send(line: String) -> void:
	sent.append(line)
	ctx.link.fire(line)
