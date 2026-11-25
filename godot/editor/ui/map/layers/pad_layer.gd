class_name PadLayer
extends MapLayer
## PAD (docs/work-plans/editor-push-2026-10-22.md §2.5b): pads on the map. Each `pad` entity (a flat rectangle without a building: car park, yard) is
## drawn as its rectangle turned by its heading, tinted by its surface (asphalt grey, gravel tan, dirt brown), with the blend
## band as a faint outline round it; the selected pad is labelled with its size and surface. Clicking the outline selects it.
## `install()` is the terrain features' hook (BrushPanel.install).

const LINE := Color(1.0, 0.8, 0.45, 0.95)
const BLEND := Color(1.0, 0.8, 0.45, 0.3)
const FILL := {"asphalt": Color(0.55, 0.57, 0.62, 0.45), "gravel": Color(0.78, 0.7, 0.5, 0.45), "dirt": Color(0.6, 0.42, 0.28, 0.45)}
const PICK_PX := 6.0


func _init() -> void:
	id = "pads"
	z = 31  # with the water boxes, under the entity markers


func toggle_label() -> String:
	return "Pads"


static func install(ctx: EditorContext) -> PadLayer:
	var l := PadLayer.new()
	if ctx.tools != null and ctx.tools.map != null:
		(ctx.tools.map as MapView).add_layer(l)
	return l


## The pad's outline: its world points in order, turned by the pad's world heading (the builder's convention: the length runs along
## the heading, 0 = +X). A rectangle = its four corners; ST-6 shapes (rounded, ellipse, hexagon) are polygons of the same outline the
## builder levels (tools/re/terrain_sites.py shape_outside). `grow` = metres added to the half sides (the blend ring).
static func corners(doc: Document, id_: String, grow: float = 0.0) -> PackedVector2Array:
	var e: Entity = doc.get_entity(id_)
	var s = e.props.get("size", [30, 20]) if e != null else [30, 20]
	var half := Vector2(float(s[0]), float(s[1])) / 2.0 + Vector2(grow, grow)
	var c := doc.world_pos(id_)
	var yaw: float = doc.world_xf(id_)[1]
	var out := PackedVector2Array()
	for q: Vector2 in outline(str(e.props.get("shape", "rect")) if e != null else "rect", half, float(e.props.get("corner", 0.25)) if e != null else 0.25):
		out.append(c + Document.rot(q, yaw))
	return out


## The outline of a pad shape in the pad's own frame (x along the length) for half sides `half`.
static func outline(shape: String, half: Vector2, corner := 0.25) -> PackedVector2Array:
	var out := PackedVector2Array()
	match shape:
		"ellipse":
			for i in 48:
				var t := TAU * i / 48.0
				out.append(Vector2(cos(t) * half.x, sin(t) * half.y))
		"hexagon":
			for i in 6:
				var t := TAU * i / 6.0
				out.append(Vector2(cos(t) * half.x, sin(t) * half.y))
		"rounded":
			var r := clampf(corner, 0.0, 1.0) * minf(half.x, half.y)
			for k in 4:  # corners in order: (+,+) (-,+) (-,-) (+,-) as arcs of 8 points
				var cx := half.x - r if k in [0, 3] else -half.x + r
				var cy := half.y - r if k in [0, 1] else -half.y + r
				for j in 9:
					var t := (k * 90.0 + j * 90.0 / 8.0 - 0.0) * PI / 180.0
					out.append(Vector2(cx + cos(t) * r, cy + sin(t) * r))
		_:
			for q: Vector2 in [Vector2(-half.x, -half.y), Vector2(half.x, -half.y), Vector2(half.x, half.y), Vector2(-half.x, half.y)]:
				out.append(q)
	return out


static func surface_of(doc: Document, id_: String) -> String:
	var e: Entity = doc.get_entity(id_)
	return str(e.props.get("surface", "asphalt")) if e != null else "asphalt"


func pads(map: MapView) -> Array:
	return map.doc.ids_of_kind("pad").filter(func(i: String) -> bool: return map.doc.has_pos(i))


func _screen(map: MapView, world: PackedVector2Array) -> PackedVector2Array:
	var out := PackedVector2Array()
	for p: Vector2 in world:
		out.append(map.world_to_screen(p))
	return out


func draw(map: MapView) -> void:
	for id_: String in pads(map):
		var e: Entity = map.doc.get_entity(id_)
		var quad := _screen(map, corners(map.doc, id_))
		var view := Rect2(Vector2.ZERO, map.size).grow(60)
		var bb := Rect2(quad[0], Vector2.ZERO)
		for p: Vector2 in quad:
			bb = bb.expand(p)
		if not view.intersects(bb):
			continue
		var picked := map.selection.ids.has(id_) if map.selection != null else false
		var surface := surface_of(map.doc, id_)
		map.draw_colored_polygon(quad, FILL.get(surface, FILL["dirt"]))
		var ring := _screen(map, corners(map.doc, id_, float(e.props.get("blend", 10.0))))
		ring.append(ring[0])
		map.draw_polyline(ring, BLEND, 1.0)
		var closed := quad.duplicate()
		closed.append(quad[0])
		map.draw_polyline(closed, LINE, 2.5 if picked else 1.5)
		if picked:
			var s = e.props.get("size", [30, 20])
			var top := Vector2(0, 1e9)
			for p: Vector2 in quad:
				if p.y < top.y:
					top = p
			map.label_layer.queue(map, "%s: %s %.0f × %.0f m" % [map.doc.display_name(id_), surface, float(s[0]), float(s[1])],
				top + Vector2(0, -10), 180, Color(1, 0.9, 0.7), 12, "centre")


## The pad whose outline is under the point (the inside stays free: a car park must not hide what stands on it).
func pick(map: MapView, screen: Vector2) -> String:
	for id_: String in pads(map):
		var quad := _screen(map, corners(map.doc, id_))
		for i in quad.size():
			var a := quad[i]
			var b := quad[(i + 1) % quad.size()]
			if Geometry2D.get_closest_point_to_segment(screen, a, b).distance_to(screen) <= PICK_PX:
				return id_
	return ""
