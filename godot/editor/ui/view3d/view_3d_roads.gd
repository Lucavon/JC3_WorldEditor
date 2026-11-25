class_name View3DRoads
extends Node3D
## S3D-V: roads and rails of the project as ribbons in the 3D view: the curve's points (Curves.world_points) cut into pieces of at
## most PIECE_M, its width (RoadPreview.width_of; rails RAIL_WIDTH), LIFT m over the ground. A road that follows the ground
## (Curves.follows_ground) takes the ground's heights (GroundProbe, one batch per road); else its points' own heights. One mesh per
## curve, rebuilt only when that entity changes. The selection is drawn in the accent colour.

const KINDS := ["road", "rail"]
const PIECE_M := 8.0
const LIFT := 0.35
const RAIL_WIDTH := 3.0

var doc: Document
var ground: Callable  ## (PackedVector2Array) -> PackedFloat64Array world heights (NAN = unknown)
var road_colour := GroundColours.ROAD
var rail_colour := GroundColours.RAIL
var select_colour := EditorTheme.color("accent")
var _meshes: Dictionary = {}  ## id -> MeshInstance3D
var _selected: Dictionary = {}
var _mat: Dictionary = {}


func _init() -> void:
	name = "roads"


func setup(p_doc: Document, p_ground: Callable) -> void:
	doc = p_doc
	ground = p_ground


func is_curve_kind(id: String) -> bool:
	var e: Entity = doc.get_entity(id)
	return e != null and e.kind in KINDS


func rebuild_all() -> void:
	for id in _meshes.keys():
		drop(id)
	for k: String in KINDS:
		for id: String in doc.ids_of_kind(k):
			rebuild(id)


func drop(id: String) -> void:
	if _meshes.has(id):
		(_meshes[id] as Node).queue_free()
		_meshes.erase(id)


func rebuild(id: String) -> void:
	drop(id)
	if not is_curve_kind(id) or not Curves.is_curve(doc, id):
		return
	var e: Entity = doc.get_entity(id)
	var w := RAIL_WIDTH if e.kind == "rail" else RoadPreview.width_of(doc, id)
	var line := centre_line(doc, id, ground)
	if line.size() < 2:
		return
	var mi := MeshInstance3D.new()
	mi.mesh = ribbon(line, w)
	mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	mi.set_meta("entity", id)
	add_child(mi)
	_meshes[id] = mi
	_paint(id)


## World 3-D centre line (pieces <= PIECE_M) of a curve: its own heights, or the ground's when it follows the ground.
static func centre_line(p_doc: Document, id: String, p_ground: Callable) -> PackedVector3Array:
	var pts2 := Curves.world_points(p_doc, id)
	var e: Entity = p_doc.get_entity(id)
	var raw: Array = e.props.get("points", [])
	var base_y: float = (p_doc.world_xf3(id)[0] as Vector3).y
	var follow := Curves.follows_ground(p_doc, id)
	var xz := PackedVector2Array()
	var ys := PackedFloat64Array()
	for i in pts2.size() - 1:
		var a := pts2[i]
		var b := pts2[i + 1]
		var ya := base_y + _y_of(raw[i])
		var yb := base_y + _y_of(raw[i + 1])
		var n := maxi(1, ceili(a.distance_to(b) / PIECE_M))
		for j in n:
			var t := float(j) / n
			xz.append(a.lerp(b, t))
			ys.append(lerpf(ya, yb, t))
	xz.append(pts2[pts2.size() - 1])
	ys.append(base_y + _y_of(raw[raw.size() - 1]))
	var g := PackedFloat64Array()
	if follow and p_ground.is_valid():
		g = p_ground.call(xz)
	var out := PackedVector3Array()
	for i in xz.size():
		var y := ys[i]
		if follow:
			y = g[i] if g.size() == xz.size() and not is_nan(g[i]) else GroundColours.SEA
		out.append(Vector3(xz[i].x, y + LIFT, xz[i].y))
	return out


static func _y_of(pt) -> float:
	if pt is Vector3:
		return pt.y
	if pt is Array and pt.size() >= 3:
		return float(pt[1])
	return 0.0


## A flat strip of `width` along the line (vertices left / right of each point, mitred by the mean direction).
static func ribbon(line: PackedVector3Array, width: float) -> ArrayMesh:
	var pos := PackedVector3Array()
	var nrm := PackedVector3Array()
	var idx := PackedInt32Array()
	var h := width * 0.5
	for i in line.size():
		var a := line[maxi(i - 1, 0)]
		var b := line[mini(i + 1, line.size() - 1)]
		var d := Vector3(b.x - a.x, 0, b.z - a.z).normalized()
		var side := Vector3(-d.z, 0, d.x) * h
		pos.append(line[i] - side)
		pos.append(line[i] + side)
		nrm.append(Vector3.UP)
		nrm.append(Vector3.UP)
		if i > 0:
			var k := (i - 1) * 2
			idx.append_array([k, k + 2, k + 1, k + 1, k + 2, k + 3])  # clockwise from above: Godot's front face
	var arrays := []
	arrays.resize(Mesh.ARRAY_MAX)
	arrays[Mesh.ARRAY_VERTEX] = pos
	arrays[Mesh.ARRAY_NORMAL] = nrm
	arrays[Mesh.ARRAY_INDEX] = idx
	var m := ArrayMesh.new()
	m.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, arrays)
	return m


func set_selected(ids: Array) -> void:
	var old := _selected.keys()
	_selected.clear()
	for id: String in ids:
		_selected[id] = true
	for id: String in old + ids:
		_paint(id)


func _paint(id: String) -> void:
	if not _meshes.has(id):
		return
	var e: Entity = doc.get_entity(id)
	var c := select_colour if _selected.has(id) else (rail_colour if e != null and e.kind == "rail" else road_colour)
	var key := c.to_html()
	if not _mat.has(key):
		var m := StandardMaterial3D.new()
		m.albedo_color = c
		m.roughness = 0.9
		m.cull_mode = BaseMaterial3D.CULL_DISABLED
		_mat[key] = m
	(_meshes[id] as MeshInstance3D).material_override = _mat[key]


func ids() -> Array:
	return _meshes.keys()


## The road nearest to a ray within its half width (for the pick): {id, t} or {}.
func pick(origin: Vector3, dir: Vector3, max_t: float) -> Dictionary:
	var best := {}
	for id: String in _meshes:
		var mi: MeshInstance3D = _meshes[id]
		var aabb := mi.get_aabb().grow(2.0)
		var hit = aabb.intersects_ray(origin, dir)
		if hit == null:
			continue
		var tris := (mi.mesh as ArrayMesh).get_faces()
		for i in range(0, tris.size(), 3):
			var p = Geometry3D.ray_intersects_triangle(origin, dir, tris[i], tris[i + 1], tris[i + 2])
			if p != null:
				var t := origin.distance_to(p)
				if t < max_t and (best.is_empty() or t < float(best["t"])):
					best = {"id": id, "t": t}
	return best
