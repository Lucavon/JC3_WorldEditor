class_name Footprint
extends RefCounted
## Model footprints on the map (U2 + UX review 1d): the x/z bounds of a prop / static / plant model (from its preview meta,
## build/cache/previews/<hash>.json, made by tools/editor/model_previews.py) as a rectangle turned by the entity's world yaw,
## with a tick along the model's local +X (the axis the yaw gizmo turns); the entity's `scale` (x, z) enlarges the rectangle. MapView draws them for placed entities once a
## rectangle is MIN_PX on screen (else the dot stays); PlaceTool draws one under the cursor while placing.
## Buildings are not drawn yet: their selection boxes are in the source location's frame (src_axis) and need that turn.

const KEY_PROP := {"prop": "asset", "static": "asset", "plant": "species"}
const MIN_PX := 8.0  # the rectangle's longer side on screen below which only the dot is drawn
const RETRY_MS := 5000  # a model without preview meta is looked up again after this

static var _rects: Dictionary = {}  # preview key -> Rect2 (x, z bounds in model space) or null
static var _missed: Dictionary = {}  # preview key -> ticks msec of the last miss


## The preview key of an entity ("" = no footprint for its kind / no model).
static func entity_key(e: Entity) -> String:
	if e == null or not KEY_PROP.has(e.kind):
		return ""
	return preset_key(e.kind, e.props)


static func preset_key(kind: String, props: Dictionary) -> String:
	var k: String = KEY_PROP.get(kind, "")
	if k == "":
		return ""
	var v = props.get(k, props.get("asset", ""))
	return ModelCatalog.preview_key(kind, {"v": v}) if v is String and v != "" else ""


## Model-space x/z bounds of a preview key, or null when its meta is missing / has no bounds.
static func model_rect(key: String):
	if key == "":
		return null
	if _rects.has(key):
		return _rects[key]
	if _missed.has(key) and Time.get_ticks_msec() - int(_missed[key]) < RETRY_MS:
		return null
	var bb = ModelCatalog.preview_meta(key).get("bbox")
	if not bb is Array or (bb as Array).size() != 6:
		_missed[key] = Time.get_ticks_msec()
		return null
	var r := Rect2(Vector2(bb[0], bb[2]), Vector2(float(bb[3]) - float(bb[0]), float(bb[5]) - float(bb[2])))
	_rects[key] = r
	_missed.erase(key)
	return r


## Tests: forget cached bounds.
static func clear_cache() -> void:
	_rects.clear()
	_missed.clear()


## World x/z corners (4) of a model at pos with a world yaw, then the facing tick's two points; [] without bounds.
static func world_points(key: String, pos: Vector2, yaw: float, scale := Vector2.ONE) -> PackedVector2Array:
	var r = model_rect(key)
	if r == null:
		return PackedVector2Array()
	var rc: Rect2 = r
	if scale != Vector2.ONE:  # the entity's `scale` (x, z along the model's own axes): the footprint the build cuts and collides with
		rc = Rect2(rc.position * scale, rc.size * scale)
	var out := PackedVector2Array()
	for c: Vector2 in [rc.position, Vector2(rc.end.x, rc.position.y), rc.end, Vector2(rc.position.x, rc.end.y)]:
		out.append(pos + Document.rot(c, yaw))
	var mid := rc.get_center()
	out.append(pos + Document.rot(mid, yaw))
	out.append(pos + Document.rot(Vector2(rc.end.x, mid.y), yaw))
	return out


## Screen points of an entity's footprint ([] = none or too small on screen at this zoom).
static func screen_points(map, id: String) -> PackedVector2Array:
	var key := entity_key(map.doc.get_entity(id))
	if key == "":
		return PackedVector2Array()
	var xf: Array = map.doc.world_xf(id)
	var sc := GameXf.scale_prop(map.doc.get_entity(id))
	return to_screen(map, world_points(key, xf[0], xf[1], Vector2(sc.x, sc.z)))


static func to_screen(map, w: PackedVector2Array) -> PackedVector2Array:
	if w.is_empty():
		return w
	var out := PackedVector2Array()
	for p: Vector2 in w:
		out.append(map.world_to_screen(p))
	if maxf(out[0].distance_to(out[1]), out[1].distance_to(out[2])) < MIN_PX:
		return PackedVector2Array()
	return out


## Draws screen points from screen_points / to_screen: filled rectangle, outline, facing tick.
static func draw(canvas: CanvasItem, pts: PackedVector2Array, col: Color) -> void:
	if pts.size() < 6:
		return
	var quad := pts.slice(0, 4)
	canvas.draw_colored_polygon(quad, Color(col, 0.22))
	quad.append(pts[0])
	canvas.draw_polyline(quad, col, 1.5)
	canvas.draw_line(pts[4], pts[5], col, 2.0)
