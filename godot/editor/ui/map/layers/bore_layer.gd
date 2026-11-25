class_name BoreLayer
extends MapLayer
## RD-11 / S3D-E: the road tunnels (bores) the build will cut, on the map (View > Map layers > Road tunnels). The data is the road check's own answer
## (tools/editor/road_check.py runs r6_track.bore_curves on the check's ground, the same call the build's heightmap step makes): `RoadCheck.bores`, so a
## road drawn or moved through a hill shows its bore as soon as the check has answered (0.7 s after the last edit), before any build. A bore is a dark
## band along the road (the bore's width, at least MIN_WIDTH_PX) with a light dashed centre line and a portal bar at each end; the length is written at
## its middle when the map is zoomed in. A road set to `tunnels: off` has no bore (the check does not make one). The selected road's bores are drawn
## brighter. While the road check's answer is older than the last edit the bores are faded (as its red marks are). A road the last build refused
## a tunnel for (the build's `@issue` "tunnel refused here: <reason>", entity = the road's name, steps/sculpt3d.tunnel_issues) is drawn red with a cross at
## its middle: `refused_of` reads the error layer's issues (the Problems tab shows the same rows).

const BAND := Color(0.08, 0.1, 0.16, 0.62)
const BAND_SEL := Color(0.14, 0.2, 0.34, 0.78)
const CENTRE := Color(0.78, 0.88, 1.0, 0.95)
const PORTAL := Color(1.0, 0.82, 0.3, 1.0)
const REFUSED := Color(1.0, 0.25, 0.22, 0.95)
const MIN_WIDTH_PX := 6.0
const LABEL_MIN_PX_PER_M := 0.12
const DASH_PX := 9.0

const MARK := "tunnel refused here"  ## the build's words (steps/sculpt3d.py REFUSED_MARK)


func _init() -> void:
	id = "bores"
	z = 44  # over the entity lines and the street lights, under the road check's red marks
	visible = true


func toggle_label() -> String:
	return "Road tunnels"


## Road name -> the build's "tunnel refused here: ..." text, from the error layer's issues of the last build ({} = none).
static func refused_of(map: MapView) -> Dictionary:
	var out := {}
	var el = map.layer("errors")
	for d: Dictionary in el.issues if el != null and el.get("issues") != null else []:
		var msg := str(d.get("msg", ""))
		if msg.begins_with(MARK) and str(d.get("entity", "")) != "":
			out[str(d["entity"])] = msg
	return out


func model_of(map: MapView) -> RoadCheck:
	var rc := map.layer("road_check")
	return rc.model if rc != null and rc.get("model") != null else null


func bores(map: MapView) -> Array:
	var m := model_of(map)
	return m.bores if m != null else []


func draw(map: MapView) -> void:
	var m := model_of(map)
	if m == null or m.bores.is_empty():
		return
	var rc := map.layer("road_check")
	var faded: bool = rc != null and rc.has_method("stale") and rc.stale()
	var a := 0.45 if faded else 1.0
	var sel_names := {}
	for sid: String in map.selection.ids if map.selection != null else []:
		if map.doc.has_entity(sid):
			sel_names[str(map.doc.get_entity(sid).props.get("name", ""))] = true
	var font := ThemeDB.fallback_font
	var refused := refused_of(map)
	for b: Dictionary in m.bores:
		var line: PackedVector2Array = b["line"]
		if line.size() < 2:
			continue
		var pts := PackedVector2Array()
		for w: Vector2 in line:
			pts.append(map.world_to_screen(w))
		var width := maxf(float(b["r"]) * 2.0 * map.scale_px, MIN_WIDTH_PX)
		var bad := refused.has(str(b["road"]))
		var selected := sel_names.has(str(b["road"]))
		map.draw_polyline(pts, Color(REFUSED, 0.35 * a) if bad else Color(BAND_SEL if selected else BAND, BAND.a * a if not selected else BAND_SEL.a * a), width)
		_dashed(map, pts, Color(REFUSED if bad else CENTRE, a))
		for end: int in [0, pts.size() - 1]:  # the portals: a bar across the road where the roof starts
			var dir := (pts[mini(end + 1, pts.size() - 1)] - pts[maxi(end - 1, 0)]).normalized() if end == 0 else (pts[end] - pts[end - 1]).normalized()
			var n := Vector2(-dir.y, dir.x) * (width * 0.6 + 2.0)
			map.draw_line(pts[end] - n, pts[end] + n, Color(REFUSED if bad else PORTAL, a), 2.5)
		var mid := pts[pts.size() / 2]
		if bad:
			map.draw_line(mid + Vector2(-6, -6), mid + Vector2(6, 6), REFUSED, 2.5)
			map.draw_line(mid + Vector2(-6, 6), mid + Vector2(6, -6), REFUSED, 2.5)
		if map.scale_px >= LABEL_MIN_PX_PER_M:
			var t := "tunnel %d m" % roundi(float(b["length"])) + (" · refused" if bad else "")
			map.draw_string_outline(font, mid + Vector2(8, -8), t, HORIZONTAL_ALIGNMENT_LEFT, -1, 11, 3, Color(0, 0, 0, 0.85))
			map.draw_string(font, mid + Vector2(8, -8), t, HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color(REFUSED if bad else Color(0.9, 0.95, 1.0), a))


static func _dashed(map: MapView, pts: PackedVector2Array, col: Color) -> void:
	var on := true
	var left := DASH_PX
	for i in range(pts.size() - 1):
		var a := pts[i]
		var b := pts[i + 1]
		var seg := a.distance_to(b)
		var at := 0.0
		while at < seg:
			var step := minf(left, seg - at)
			if on:
				map.draw_line(a.lerp(b, at / seg), a.lerp(b, (at + step) / seg), col, 1.5)
			at += step
			left -= step
			if left <= 0.001:
				on = not on
				left = DASH_PX if on else DASH_PX * 0.7


## Hover text of a bore under the cursor ("" = none): used by the map's tooltip through RoadCheckLayer's cursor hook is not needed; the Inspector says it too.
func text_at(map: MapView, w: Vector2, tol_m: float) -> String:
	var refused := refused_of(map)
	for b: Dictionary in bores(map):
		var line: PackedVector2Array = b["line"]
		for i in range(line.size() - 1):
			if Geometry2D.get_closest_point_to_segment(w, line[i], line[i + 1]).distance_to(w) <= maxf(tol_m, float(b["r"])):
				var t := "Tunnel on %s: %d m, road %.0f → %.0f m" % [b["road"], roundi(float(b["length"])), float(b["y0"]) - HeightField.SEA, float(b["y1"]) - HeightField.SEA]
				return t + ("\n" + str(refused[b["road"]]) if refused.has(str(b["road"])) else "")
	return ""
