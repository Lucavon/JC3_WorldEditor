class_name ProblemLayer
extends MapLayer
## R3-b (plan §R3.1 "Map", guidelines §4a): the validator's problems on the map. Every entity with a problem gets a small badge of its
## worst severity (map content: on the entity's marker, or in the middle of an area / curve); an entity with an ERROR draws its border /
## line dashed in `error` (warnings are not dashed). Background rows that are being rechecked are drawn faded. Clicking a badge selects
## its entity (pick). A problem of a place without an entity (`pos`: a wall too steep for the terrain mesh, from the builder's
## pre-check) gets the same badge on that spot (not clickable: its Problems row centres the map there). Numbered pins of build issues
## that have only a position stay in the error layer.

const BADGE_R := 9.0
const DASH := 10.0
const BADGE_OFFSET := Vector2(16, -16)  ## up-right of the entity's point: its name label sits on the point

var validator: Validator


func _init(p_validator: Validator = null) -> void:
	id = "problems"
	z = 48  # over the entity markers and the road check, under the selection handles
	validator = p_validator


func toggle_label() -> String:
	return "Problem badges"


## Where an entity's badge goes: the middle of its points (area / curve kinds), else its position.
static func anchor(doc: Document, id_: String) -> Vector2:
	var pts := Curves.world_points(doc, id_)
	if pts.size() >= 2:
		var c := Vector2.ZERO
		for p in pts:
			c += p
		return c / pts.size()
	return doc.world_pos(id_)


## {entity id: {severity, stale}} of every entity with a problem.
func marked(doc: Document) -> Dictionary:
	var out := {}
	if validator == null:
		return out
	for p: Dictionary in validator.problems():
		var e := str(p["entity"])
		if e == "" or not doc.has_entity(e) or doc.get_entity(e).kind == "layer" or not doc.has_pos(e):
			continue
		var cur: Dictionary = out.get(e, {"severity": "", "stale": true})
		if int(Validator.RANK.get(p["severity"], 0)) > int(Validator.RANK.get(cur["severity"], 0)):
			cur["severity"] = p["severity"]
		cur["stale"] = bool(cur["stale"]) and bool(p["stale"])
		out[e] = cur
	return out


## [{pos: Vector2, severity, stale}] of the problems that name a place and no entity.
func places() -> Array:
	var out: Array = []
	if validator == null:
		return out
	for p: Dictionary in validator.problems():
		if str(p["entity"]) == "" and p["pos"] is Vector2:
			out.append({"pos": p["pos"], "severity": p["severity"], "stale": bool(p["stale"])})
	return out


func _badge(map: MapView, at: Vector2, sev: String, a: float) -> void:
	map.draw_circle(at, BADGE_R + 1.5, EditorTheme.color("bg", a))
	map.draw_circle(at, BADGE_R, EditorTheme.color(EditorTheme.severity_token(sev), a))
	var tex := EditorIcons.icon(ProblemMarks.sev_icon(sev), int(BADGE_R * 1.4), EditorTheme.color("bg"))
	map.draw_texture_rect(tex, Rect2(at - Vector2.ONE * BADGE_R * 0.7, Vector2.ONE * BADGE_R * 1.4), false, Color(1, 1, 1, a))  # map colour


func draw(map: MapView) -> void:
	var doc := map.doc
	var view := Rect2(Vector2.ZERO, map.size).grow(BADGE_R * 2.0)
	for pl: Dictionary in places():
		var spot := map.world_to_screen(pl["pos"])
		if view.has_point(spot):
			_badge(map, spot, pl["severity"], 0.45 if pl["stale"] else 1.0)
	var all := marked(doc)
	for e: String in all:
		var sev: String = all[e]["severity"]
		var a := 0.45 if all[e]["stale"] else 1.0
		var col := EditorTheme.color(EditorTheme.severity_token(sev), a)
		if sev == "error":
			var pts := Curves.world_points(doc, e)
			if pts.size() >= 2:
				var sp := PackedVector2Array()
				for p in pts:
					sp.append(map.world_to_screen(p))
				if Curves.is_closed(doc, e):
					sp.append(sp[0])
				for i in sp.size() - 1:
					map.draw_dashed_line(sp[i], sp[i + 1], col, 3.0, DASH)
		var at := map.world_to_screen(anchor(doc, e)) + BADGE_OFFSET
		if not view.has_point(at):
			continue
		_badge(map, at, sev, a)


func pick(map: MapView, screen: Vector2) -> String:
	for e: String in marked(map.doc):
		if (map.world_to_screen(anchor(map.doc, e)) + BADGE_OFFSET).distance_to(screen) <= BADGE_R + 2.0:
			return e
	return ""
