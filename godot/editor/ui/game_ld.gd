class_name GameLd
extends Node
## LD-b level design mode, editor side (contract: docs/work-plans/level-design-mode.md §3; DLL side: LD-a).
## - Level design: `ld on hud=0 spawns=0 trains=0 time=0 weather=0 flycam=1 physics=0` (+ `flycam speed M`) / `ld off`; capabilities live
##   `ld set CAP 0|1`. Caps and fly speed are editor settings (user://level_design.cfg) and may be changed before the mode is on.
##   The game's own state (`ld` key of the pose events, GameLink.ld) is adopted unless we sent a change a moment ago.
##   After a reconnect / world load the state is sent again (like Editor mode). Starting LD ends Editor mode (LD includes it).
## - The game camera on the map is dragged: `cam goto X Y Z` (the height above the ground kept) at most every DRAG_INTERVAL_MS,
##   the final one on release. A middle double click on the map: `cam goto X Y Z YAW -30` at ground + 30 m.
##   The camera is not a project entity: nothing here touches the Selection or the undo history.
## - S3 cursor ("Mark clicks in the game", on by default): while Level design is on, a plain left click on empty map (no entity /
##   handle hit, no drag) sends `marker X Y Z` (ground height, or the water surface when the ground is below it); a click on an
##   entity selects it and marks its position. Alt + left click marks too (also with Level design off). The switch off sends
##   `marker off` and nothing marks any more.
## - Water floor: the camera from a drag / double click is never below water level (sea 1024, or the top of a water box there) + 2 m. Only these: the
##   fly camera may dive (UF-4), and a drag that starts under water comes up. The DLL floors each `cam goto` too, once, at its X/Z (it knows vanilla's lakes).
## The map input goes through GameOverlay.map_input -> map_input() here (MapView calls it before pan / tools).

signal changed  ## on / caps / speed / cursor changed (the UI refreshes)
signal land_message(text: String)  ## status text of Rico's landing (the overlay shows it)
signal taking_camera  ## the editor takes the game camera (Follow should let go)
signal refused(text: String)  ## #4: the game refused `ld on`; text says why (the overlay posts it as a warning)

const CAPS := ["hud", "spawns", "trains", "time", "weather", "flycam", "physics"]
const DEFAULT_CAPS := {"hud": false, "spawns": false, "trains": false, "time": false, "weather": false, "flycam": true, "physics": false}
const DEFAULT_SPEED := 40.0  ## m/s base fly speed
const SPEED_MIN := 1.0  ## the bar's range; typing goes on to what the DLL takes
const SPEED_MAX := 500.0
const SPEED_DEF := {"min": SPEED_MIN, "max": SPEED_MAX, "hard_min": 0.1, "hard_max": 5000.0, "unit": "m/s", "limit": "the game takes 0.1 to 5000 m/s"}
const SEA := 1024.0
const CAM_HIT_PX := 10.0
const DRAG_INTERVAL_MS := 50  ## <= 20 Hz
const GOTO_UP_M := 30.0
const GOTO_PITCH := -30.0
const ADOPT_HOLD_MS := 2000  ## after we sent a state, the game's older pose events do not override it
const GROUND_CELL := 32.0
const WATER_MARGIN := 2.0  ## the game camera stays at least this far above the water
const RICO_LOAD_M := 400.0  ## Rico farther than this from a double-click spot is moved with a loading screen (`tp ... load`)
const CLICK_PX := 4.0  ## a press that moves less is a click

var link: GameLink
var landing: PlayLanding  ## B-1: Rico's landing at a double-clicked spot (Level design off)
var follow: GameFollow  ## ground heights (project heightmap / cached game answers)
var on := false
var caps: Dictionary = DEFAULT_CAPS.duplicate()
var fly_speed := DEFAULT_SPEED
var cursor_on := true  ## "Mark clicks in the game"
var cursor_pos := Vector3.ZERO  ## world X, absolute Y, Z of the S3 marker
var has_cursor := false
var cfg_path := ""  ## "" = not persisted (headless runs); the overlay sets user://level_design.cfg in the real editor

var dragging := false
var drag_world := Vector2.ZERO  ## where the dragged camera dot is drawn
var last_drag_line := ""

var _grab := Vector2.ZERO  ## world offset between the press and the camera position
var _above := NAN  ## camera height above the ground at the press (NAN = unknown: absolute height kept)
var _abs_y := 0.0
var _dirty := false
var _last_send := -1000000
var _sent_ms := -1000000
var _ground: Dictionary = {}  # Vector2i cell -> absolute y answered by the game
var _asked: Dictionary = {}
var _click := {}  ## the left press that may become a marker: {pos, id}


func setup(p_link: GameLink, p_follow: GameFollow) -> void:
	link = p_link
	follow = p_follow
	link.link_state.connect(func(s: String) -> void: if s == GameLink.CONNECTED: _resend())
	link.world_ready_changed.connect(func(r: bool) -> void: if r: _resend())
	link.pose_changed.connect(func(_c: Dictionary, _p: Vector3) -> void: _adopt())


func _process(_delta: float) -> void:
	flush(link.now_ms() if link != null else Time.get_ticks_msec())


func connected() -> bool:
	return link != null and link.state == GameLink.CONNECTED


# --- level design state ------------------------------------------------------------------------

## `ld on` with every capability named (the DLL's defaults would also do; naming them keeps editor and game in step). A cap the
## running DLL does not report (an older DLL: no `physics`) is left out: it refuses names it does not know.
func on_line() -> String:
	var parts := PackedStringArray(["ld on"])
	for c: String in CAPS:
		if game_knows(c):
			parts.append("%s=%d" % [c, 1 if caps[c] else 0])
	return " ".join(parts)


## True unless the game's reported caps are known and lack this one.
func game_knows(cap: String) -> bool:
	var gc = link.ld.get("caps") if link != null else null
	return not (gc is Dictionary) or (gc as Dictionary).is_empty() or (gc as Dictionary).has(cap)


## #4: why Level design cannot go on in the running game ("" = it can, or not known yet). The game reports it (`enabled` in its ld state, `level_design.enabled` in its gates):
## its jc3mod.ini is only a kill switch, so this is one quiet line and the editor writes no ini for it.
func refused_reason() -> String:
	if link != null and ((link.ld.has("enabled") and not bool(link.ld["enabled"])) or link.gate_off("level_design.enabled")):
		return "Level design is switched off in the game itself (its jc3mod.ini)"
	return ""


func speed_line() -> String:
	return "flycam speed %.1f" % fly_speed


func set_on(v: bool) -> void:
	if v == on:
		return
	on = v
	if v and follow != null and follow.editor_mode:
		follow.set_editor_mode(false)  # LD includes it: no double owner of gravity / invisibility
	if v:
		taking_camera.emit()
	_send_state()
	changed.emit()


func set_cap(cap: String, v: bool) -> void:
	if not caps.has(cap) or bool(caps[cap]) == v:
		return
	caps[cap] = v
	_save()
	if on and connected() and game_knows(cap):
		_sent_ms = link.now_ms()
		link.fire("ld set %s %d" % [cap, 1 if v else 0])
	changed.emit()


func set_speed(v: float) -> void:
	v = NumberLimits.clamp_hard(SPEED_DEF, v)
	if is_equal_approx(v, fly_speed):
		return
	fly_speed = v
	_save()
	if on and connected():
		_sent_ms = link.now_ms()
		link.fire(speed_line())
	changed.emit()


func _send_state() -> void:
	if not connected():
		return
	_sent_ms = link.now_ms()
	if on:
		link.request(on_line(), _on_ld_reply)
		link.fire(speed_line())
	else:
		link.fire("ld off")


## #4: the game refused `ld on` (e.g. [level_design] enabled=0): the button goes back off and the user is told why.
func _on_ld_reply(r: Dictionary) -> void:
	if r.get("ok", false) or str(r.get("error", "")) == "offline" or not on:
		return
	on = false
	changed.emit()
	refused.emit("Level design did not start: %s" % str(r.get("error", "the game refused it")))


## After a (re)connect or a world load: what the game forgot is sent again.
func _resend() -> void:
	if not connected():
		return
	if on:
		_send_state()
	if cursor_on and has_cursor:
		_send_marker()


## The game's own `ld` (pose events) when it differs, unless we changed something a moment ago.
func _adopt() -> void:
	if link.ld.is_empty() or link.now_ms() - _sent_ms < ADOPT_HOLD_MS:
		return
	var changed_ := false
	var g_on := bool(link.ld.get("on", on))
	if g_on != on:
		on = g_on
		changed_ = true
	var gc = link.ld.get("caps")
	if gc is Dictionary:
		for c: String in CAPS:
			if gc.has(c) and bool(gc[c]) != bool(caps[c]):
				caps[c] = bool(gc[c])
				changed_ = true
	var fc = link.ld.get("flycam")
	if fc is Dictionary and fc.has("speed") and not is_equal_approx(float(fc["speed"]), fly_speed):
		fly_speed = NumberLimits.clamp_hard(SPEED_DEF, float(fc["speed"]))
		changed_ = true
	if changed_:
		changed.emit()


# --- settings ----------------------------------------------------------------------------------

func load_settings() -> void:
	if cfg_path == "":
		return
	var cf := ConfigFile.new()
	if cf.load(cfg_path) != OK:
		return
	for c: String in CAPS:
		caps[c] = bool(cf.get_value("caps", c, DEFAULT_CAPS[c]))
	fly_speed = NumberLimits.clamp_hard(SPEED_DEF, float(cf.get_value("flycam", "speed", DEFAULT_SPEED)))
	cursor_on = bool(cf.get_value("marker", "clicks", true))


func _save() -> void:
	if cfg_path == "":
		return
	var cf := ConfigFile.new()
	for c: String in CAPS:
		cf.set_value("caps", c, caps[c])
	cf.set_value("flycam", "speed", fly_speed)
	cf.set_value("marker", "clicks", cursor_on)
	cf.save(cfg_path)


# --- ground ------------------------------------------------------------------------------------

func _cell(w: Vector2) -> Vector2i:
	return Vector2i(roundi(w.x / GROUND_CELL), roundi(w.y / GROUND_CELL))


## Absolute ground height at a world X/Z that is known now (project heightmap, or an earlier game answer); NAN = unknown.
func ground_known(w: Vector2) -> float:
	if follow != null:
		var g := follow.ground_y(w)
		if not is_nan(g):
			return g
	return float(_ground.get(_cell(w), NAN))


## cb(ground_y) at once when known, else after the game answered `ground X Z` (sea level when it does not).
func with_ground(w: Vector2, cb: Callable) -> void:
	var g := ground_known(w)
	if not is_nan(g):
		cb.call(g)
		return
	link.request("ground %.2f %.2f" % [w.x, w.y], func(r: Dictionary) -> void:
		var pts = r.get("points")
		var y := SEA
		if r.get("ok", false) and pts is Array and not pts.is_empty():
			y = float(pts[0].get("y", SEA))
		_ground[_cell(w)] = y
		cb.call(y))


## Asks for the ground under a dragged point once per cell, so later lines of the drag use it.
func _prime(w: Vector2) -> void:
	var cell := _cell(w)
	if not is_nan(ground_known(w)) or _asked.has(cell):
		return
	_asked[cell] = true
	with_ground(w, func(_y: float) -> void: pass)


## Absolute height of the water at a world X/Z: sea level, or the top of a water box over that spot when it is higher (a lake).
func water_level(w: Vector2) -> float:
	var lvl := SEA
	var doc: Document = follow.doc if follow != null else null
	if doc != null:
		for id: String in doc.ids_of_kind("water_box"):
			if WaterCheck.rect(doc, id).has_point(w):
				lvl = maxf(lvl, WaterCheck.surface(doc, id))
	return lvl


## The camera height floored at the water there + WATER_MARGIN.
func above_water(w: Vector2, y: float) -> float:
	return maxf(y, water_level(w) + WATER_MARGIN)


# --- camera goto ---------------------------------------------------------------------------------

func camera_pos() -> Variant:  ## Vector3 of the game camera, null while unknown
	var cp = link.camera.get("pos") if link != null else null
	if cp is Array and cp.size() == 3:
		return Vector3(float(cp[0]), float(cp[1]), float(cp[2]))
	return null


## Middle double click. Level design on: the camera jumps to ground + 30 m above that spot, same yaw, pitch -30 degrees. Level design off
## (B-1): the camera is not touched, RICO goes there through the Play / Bring Rico landing (gravity off, `tp`, wait for the terrain
## collision, place on the ground). True = taken.
func goto_spot(w: Vector2) -> bool:
	if not connected():
		return false
	if not on:
		_land_rico(w)
		return true
	taking_camera.emit()
	var yaw := float(link.camera.get("yaw", 0.0))
	with_ground(w, func(g: float) -> void:
		link.fire("cam goto %.2f %.2f %.2f %.1f %.1f" % [w.x, above_water(w, g + GOTO_UP_M), w.y, fposmod(yaw, 360.0), GOTO_PITCH]))
	return true


func _land_rico(w: Vector2) -> void:
	if landing == null:
		landing = PlayLanding.new()
		add_child(landing)
		landing.message.connect(func(t: String) -> void: land_message.emit(t))
		landing.finished.connect(func(_r: Dictionary) -> void: GameOverlay.release_dragged_camera(link))  # UF-5: he is here now, the camera goes with him
	var yaw := float(link.camera.get("yaw", 0.0))
	var far := not link.has_player or Vector2(link.player.x, link.player.z).distance_to(w) > RICO_LOAD_M
	with_ground(w, func(g: float) -> void:
		landing.start(link, w, g, fposmod(yaw, 360.0), "load" if far else "instant", [], NAN, not (follow != null and follow.editor_mode)))


## UF-5: Rico lands under the game camera; the landing's end hands the camera back to him.
func rico_to_camera() -> void:
	var c = camera_pos()
	if c != null and connected():
		_land_rico(Vector2(c.x, c.z))


func _goto_line(w: Vector2) -> String:
	var g := ground_known(w)
	var y := above_water(w, _abs_y if is_nan(g) or is_nan(_above) else g + _above)
	return "cam goto %.2f %.2f %.2f" % [w.x, y, w.y]


## Sends the pending drag position when due (<= 20 Hz); true when a line went out.
func flush(now: int) -> bool:
	if not dragging or not _dirty or not connected() or now - _last_send < DRAG_INTERVAL_MS:
		return false
	_dirty = false
	_last_send = now
	_prime(drag_world)
	last_drag_line = _goto_line(drag_world)
	link.fire(last_drag_line)
	return true


# --- S3 cursor -----------------------------------------------------------------------------------

func set_cursor(v: bool) -> void:
	if v == cursor_on:
		return
	cursor_on = v
	_save()
	if not v:
		has_cursor = false
		if connected():
			link.fire("marker off")
	changed.emit()


func place_cursor(w: Vector2) -> void:
	if not connected():
		return
	with_ground(w, func(g: float) -> void:
		cursor_pos = Vector3(w.x, maxf(g, water_level(w)), w.y)
		has_cursor = true
		_send_marker()
		changed.emit())


func _send_marker() -> void:
	link.fire("marker %.2f %.2f %.2f" % [cursor_pos.x, cursor_pos.y, cursor_pos.z])


# --- map input -------------------------------------------------------------------------------------

## Called by GameOverlay.map_input for every map mouse event; true = consumed (a camera drag, the cursor click).
func map_input(map: Control, event: InputEvent) -> bool:
	if event is InputEventMouseMotion:
		if not dragging:
			return false
		drag_world = map.screen_to_world(event.position) + _grab
		_dirty = true
		map.queue_redraw()
		return true
	if not (event is InputEventMouseButton):
		return false
	if event.button_index == MOUSE_BUTTON_MIDDLE and event.pressed and event.double_click:
		goto_spot(map.screen_to_world(event.position))  # not consumed: the pan still starts and ends as usual
		return false
	if event.button_index != MOUSE_BUTTON_LEFT:
		return false
	if event.pressed:
		if not connected() or not map.tools.is_default():
			return false
		_click = {}
		if cursor_on and event.alt_pressed:
			place_cursor(map.screen_to_world(event.position))
			return true
		var cp = camera_pos()
		if cp != null and map.world_to_screen(Vector2(cp.x, cp.z)).distance_to(event.position) <= CAM_HIT_PX:
			_begin_drag(map, cp, event.position)
			return true
		if cursor_on and on and not event.double_click:  # the select tool handles the press; the release decides (_marker_click)
			_click = {"pos": event.position, "id": map.pick_hit(event.position)["id"]}
		return false
	if dragging:
		_end_drag(map)
		return true
	_marker_click(map, event.position)
	return false


## Release of a plain click (before the select tool sees it): an entity under it is marked at its position, empty map at the
## click; handles, drags (moves, box selects) and layer things mark nothing.
func _marker_click(map: Control, release: Vector2) -> void:
	var c := _click
	_click = {}
	if c.is_empty() or not cursor_on or not on or not connected() or not map.tools.is_default():
		return
	if (c["pos"] as Vector2).distance_to(release) >= CLICK_PX:
		return
	var id: String = c["id"]
	if id != "":
		if map.doc.has_entity(id):
			place_cursor(map.doc.world_pos(id))
	elif map.tools.active.is_empty_click():
		place_cursor(map.screen_to_world(c["pos"]))


func _begin_drag(map: Control, cp: Vector3, screen: Vector2) -> void:
	var w := Vector2(cp.x, cp.z)
	_grab = w - map.screen_to_world(screen)
	var g := ground_known(w)
	_above = cp.y - g if not is_nan(g) else NAN
	_abs_y = cp.y
	dragging = true
	drag_world = w
	_dirty = false
	_last_send = -1000000
	taking_camera.emit()
	map.queue_redraw()


func _end_drag(map: Control) -> void:
	dragging = false
	_dirty = false
	var w := drag_world
	if is_nan(_above) or not is_nan(ground_known(w)):
		_finish_drag(w)
	else:
		with_ground(w, func(_g: float) -> void: _finish_drag(w))  # the answer is cached: _goto_line then keeps the height above it
	map.queue_redraw()


func _finish_drag(w: Vector2) -> void:
	last_drag_line = _goto_line(w)
	link.fire(last_drag_line)
	if not on:  # UF-5: say where the way back is, at the moment it matters
		land_message.emit("The camera stays here. Game camera ▾ brings it back to Rico")
