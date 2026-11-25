class_name ErrorLayer
extends MapLayer
## B2: build errors and warnings as numbered pins on the map (red = error, amber = warning). The issues are the builder's `@issue` lines
## (C1, tools/editor/steps/context.py `issue`), set by BuildPlay after each build. A pin sits at the issue's own position, else at the entity it
## names; it is drawn up and to the left of that spot so the entity's marker stays clickable. A click on a pin (Select tool, MapLayer
## `hit` / `describe`: no document change) selects and frames the entity, or centres the map on the position when no entity is named;
## the Problems tab lists the same issues with the same numbers (source "build", BuildPlay.build_problems).

const ERROR_COLOR := Color(1.0, 0.3, 0.27)
const WARN_COLOR := Color(1.0, 0.72, 0.2)
const RADIUS := 9.0
const OFFSET := Vector2(-13.0, -17.0)  ## pin centre relative to the spot, screen px (up-left: entity name labels sit to the right)
const PIN_ZOOM_M := 60.0  ## a position-only pin centres the map at least this many metres wide

var ctx: EditorContext
var issues: Array = []  ## [{n, severity, step, entity, msg, pos: Vector2 | null}], n = 1.. in build order


func _init(p_ctx: EditorContext = null) -> void:
	id = "errors"
	z = 80  # over the game markers, under the labels
	ctx = p_ctx


## Replaces the pins with `list` (BuildRunner.parse_issue dictionaries); numbers are assigned in order, duplicates (same text and spot) dropped.
func set_issues(list: Array) -> void:
	issues = []
	var seen := {}
	for d: Dictionary in list:
		var key := "%s|%s|%s|%s" % [d.get("severity", ""), d.get("msg", ""), d.get("entity", ""), str(d.get("pos"))]
		if seen.has(key):
			continue
		seen[key] = true
		var c := d.duplicate()
		c["n"] = issues.size() + 1
		issues.append(c)


func clear() -> void:
	issues = []


## Where the issue is on the map (world X/Z): its own position, else the entity it names (a curve: its middle point); null = not on the map.
static func pin_world(doc: Document, d: Dictionary) -> Variant:
	if d.get("pos") is Vector2:
		return d["pos"]
	var eid := str(d.get("entity", ""))
	if eid != "" and doc.has_entity(eid):
		var pts := Curves.world_points(doc, eid)
		if not pts.is_empty():
			return pts[pts.size() / 2]
		if doc.has_pos(eid):
			return doc.world_pos(eid)
	return null


func pin_screen(map: MapView, d: Dictionary) -> Variant:
	var w = pin_world(map.doc, d)
	return null if w == null else map.world_to_screen(w) + OFFSET


func counts() -> Dictionary:
	var e := 0
	for d: Dictionary in issues:
		if d["severity"] == "error":
			e += 1
	return {"errors": e, "warnings": issues.size() - e}


func draw(map: MapView) -> void:
	var font := ThemeDB.fallback_font
	for d: Dictionary in issues:
		var p = pin_screen(map, d)
		if p == null or not Rect2(Vector2.ZERO, map.size).grow(RADIUS).has_point(p):
			continue
		var col := ERROR_COLOR if d["severity"] == "error" else WARN_COLOR
		var w = pin_world(map.doc, d)
		map.draw_line(map.world_to_screen(w), p, col, 1.5)
		map.draw_circle(p, RADIUS + 1.5, Color(0, 0, 0, 0.75))
		map.draw_circle(p, RADIUS, col)
		var t := str(d["n"])
		var sz := font.get_string_size(t, HORIZONTAL_ALIGNMENT_LEFT, -1, 12)
		map.draw_string(font, p + Vector2(-sz.x / 2.0, 4.5), t, HORIZONTAL_ALIGNMENT_LEFT, -1, 12, Color(0.1, 0.05, 0.05))


## The issue whose pin is at the screen point (the topmost = the last drawn), {} = none.
func issue_at(map: MapView, screen: Vector2) -> Dictionary:
	for i in range(issues.size() - 1, -1, -1):
		var p = pin_screen(map, issues[i])
		if p != null and p.distance_to(screen) <= RADIUS + 3.0:
			return issues[i]
	return {}


func hit(map: MapView, screen: Vector2) -> String:
	var d := issue_at(map, screen)
	return "" if d.is_empty() else "problem %d" % int(d["n"])


func describe(map: MapView, screen: Vector2) -> String:
	var d := issue_at(map, screen)
	return "" if d.is_empty() else activate_issue(map, int(d["n"]))


## Select + frame the issue's entity, else centre the map on its position (a view change only). Returns the text for the status bar.
func activate_issue(map: MapView, n: int) -> String:
	for d: Dictionary in issues:
		if int(d["n"]) != n:
			continue
		var eid := str(d.get("entity", ""))
		var text := "%s %d (%s): %s" % ["Error" if d["severity"] == "error" else "Warning", n, d.get("step", ""), d["msg"]]
		if eid != "" and map.doc.has_entity(eid):
			map.selection.set_single(eid)
			map.frame_selection()
		else:
			var w = pin_world(map.doc, d)
			if w != null:
				map.focus_rect(Rect2(w - Vector2.ONE * PIN_ZOOM_M * 0.5, Vector2.ONE * PIN_ZOOM_M))
		if ctx != null and ctx.messages != null:
			ctx.messages.post(Messages.INFO, text)
		map.queue_redraw()
		return text
	return ""
