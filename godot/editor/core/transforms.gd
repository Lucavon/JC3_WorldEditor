class_name Transforms
extends RefCounted
## The math of the entity hierarchy, out of the Document (which keeps thin wrappers with the old names): world poses of an entity from its parent
## chain, and the inverse (the local values that keep a world pose). No state; every function takes the Document it reads.
## Conventions (jc3proj.Frame): world.pos = parent.pos + R(parent.yaw) * pos, R(a)(x, z) = (x cos a + z sin a, -x sin a + z cos a); yaw about +Y, tilt
## (pitch) and roll after it; rotations are row matrices (rows = the entity's local X, Y, Z axes in world) = Rx(roll) Rz(pitch) Ry(yaw).


## Position-like value (Vector2 / Vector3 / [x, z] / [x, y, z]) to a Vector2 of X/Z.
static func xz(p) -> Vector2:
	if p is Vector2:
		return p
	if p is Vector3:
		return Vector2(p.x, p.z)
	if p is Array:
		if p.size() == 3:
			return Vector2(p[0], p[2])
		if p.size() == 2:
			return Vector2(p[0], p[1])
	return Vector2.ZERO


static func local_pos(e: Entity) -> Vector2:
	return xz(e.props.get("pos", e.props.get("origin")))


static func local_pos3(e: Entity) -> Vector3:
	var p = e.props.get("pos", e.props.get("origin"))
	if p is Vector3:
		return p
	if p is Vector2:
		return Vector3(p.x, 0, p.y)
	if p is Array and p.size() == 3:
		return Vector3(p[0], p[1], p[2])
	if p is Array and p.size() == 2:
		return Vector3(p[0], 0, p[1])
	return Vector3.ZERO


## Turns a X/Z vector by a yaw in degrees.
static func rot(v: Vector2, deg: float) -> Vector2:
	var a := deg_to_rad(deg)
	return Vector2(v.x * cos(a) + v.y * sin(a), -v.x * sin(a) + v.y * cos(a))


## Row-vector rotation of yaw, pitch, roll (jc3proj.rot_matrix): Rx(roll) Rz(pitch) Ry(yaw).
static func rot3(yaw: float, pitch: float, roll: float) -> Array:
	var y := deg_to_rad(yaw)
	var p := deg_to_rad(pitch)
	var r := deg_to_rad(roll)
	var ry := [Vector3(cos(y), 0, -sin(y)), Vector3(0, 1, 0), Vector3(sin(y), 0, cos(y))]
	var rz := [Vector3(cos(p), sin(p), 0), Vector3(-sin(p), cos(p), 0), Vector3(0, 0, 1)]
	var rx := [Vector3(1, 0, 0), Vector3(0, cos(r), sin(r)), Vector3(0, -sin(r), cos(r))]
	return mul3(mul3(rx, rz), ry)


static func mul3(a: Array, b: Array) -> Array:
	var out: Array = []
	for row: Vector3 in a:
		out.append(row.x * b[0] + row.y * b[1] + row.z * b[2])
	return out


static func identity() -> Array:
	return [Vector3(1, 0, 0), Vector3(0, 1, 0), Vector3(0, 0, 1)]


## Does the entity or any ancestor carry a tilt / roll?
static func tilted_chain(doc: Document, id: String) -> bool:
	var e: Entity = doc.entities.get(id)
	while e != null:
		if float(e.props.get("tilt", 0.0)) != 0.0 or float(e.props.get("roll", 0.0)) != 0.0:
			return true
		e = doc.entities.get(e.parent)
	return false


## [world X/Z (Vector2), world yaw in degrees]. Layers sit at their origin with yaw 0. A tilted chain is followed in 3-D (world_xf3); the yaw
## returned is then the heading of the local +X axis.
static func world_xf(doc: Document, id: String) -> Array:
	if tilted_chain(doc, id):
		var w: Array = world_xf3(doc, id)
		var r: Array = w[1]
		return [Vector2(w[0].x, w[0].z), rad_to_deg(atan2(-r[0].z, r[0].x))]
	var e: Entity = doc.entities.get(id)
	if e == null:
		return [Vector2.ZERO, 0.0]
	var p: Array = world_xf(doc, e.parent) if e.parent != "" else [Vector2.ZERO, 0.0]
	var yaw := float(e.props.get("yaw", 0.0))
	return [p[0] + rot(local_pos(e), p[1]), p[1] + yaw]


## [world position (Vector3), world rotation rows] with the full rotation (jc3proj.Frame.child).
static func world_xf3(doc: Document, id: String) -> Array:
	var e: Entity = doc.entities.get(id)
	if e == null:
		return [Vector3.ZERO, identity()]
	var p: Array = world_xf3(doc, e.parent) if e.parent != "" else [Vector3.ZERO, identity()]
	var l := local_pos3(e)
	var pr: Array = p[1]
	var r := mul3(rot3(float(e.props.get("yaw", 0.0)), float(e.props.get("tilt", 0.0)), float(e.props.get("roll", 0.0))), pr)
	return [p[0] + l.x * pr[0] + l.y * pr[1] + l.z * pr[2], r]


## The local pos / yaw / tilt / roll an entity under `parent` ("" = the world) needs to keep a world pose (position `wpos`, rotation rows `wrows`
## as world_xf3 returns them). {pos: Vector3, yaw, tilt, roll} in degrees. Used by SetParent: reparenting must not move anything.
## The Euler read-back is SINGULAR at tilt +-90 degrees (the local +X axis points straight up / down: yaw and roll are then not independent): there
## yaw is taken from near-zero components by atan2 and may flip by 180 degrees or absorb the roll. The pose (position and rotation matrix) is
## still the same up to rounding; only the way it is split into yaw / tilt / roll is arbitrary. The schema limits tilt to +-90 and nothing in the
## editor sets exactly 90, so this stays a documented edge, not a case.
static func local_pose(doc: Document, parent: String, wpos: Vector3, wrows: Array) -> Dictionary:
	var p: Array = world_xf3(doc, parent) if parent != "" and doc.entities.has(parent) else [Vector3.ZERO, identity()]
	var pr: Array = p[1]
	var d: Vector3 = wpos - (p[0] as Vector3)
	var l := Vector3(d.dot(pr[0]), d.dot(pr[1]), d.dot(pr[2]))
	var prt := [Vector3(pr[0].x, pr[1].x, pr[2].x), Vector3(pr[0].y, pr[1].y, pr[2].y), Vector3(pr[0].z, pr[1].z, pr[2].z)]
	var m := mul3(wrows, prt)  # local rotation: world rows times the parent's inverse (its transpose)
	return {"pos": l, "yaw": rad_to_deg(atan2(-m[0].z, m[0].x)), "tilt": rad_to_deg(asin(clampf(m[0].y, -1.0, 1.0))),
		"roll": rad_to_deg(atan2(-m[2].y, m[1].y))}


## Local pos value (same representation as the current one) that puts the entity at a world X/Z.
static func local_from_world(doc: Document, id: String, world: Vector2):
	var e: Entity = doc.entities[id]
	var l := world
	var cur = e.props.get("pos")
	if e.parent != "" and tilted_chain(doc, e.parent):
		# tilted parent: keep the local y, solve the local x/z that land on the world X/Z
		var p: Array = world_xf3(doc, e.parent)
		var pr: Array = p[1]
		var ly: float = cur.y if cur is Vector3 else (float(cur[1]) if cur is Array and cur.size() == 3 else 0.0)
		var d: Vector2 = world - Vector2(p[0].x, p[0].z) - Vector2(pr[1].x, pr[1].z) * ly
		var a := Vector2(pr[0].x, pr[0].z)
		var c := Vector2(pr[2].x, pr[2].z)
		var det := a.x * c.y - c.x * a.y
		if absf(det) > 1e-9:
			l = Vector2((d.x * c.y - c.x * d.y) / det, (a.x * d.y - d.x * a.y) / det)
	elif e.parent != "":
		var p: Array = world_xf(doc, e.parent)
		l = rot(world - p[0], -p[1])
	if cur is Vector3:
		return Vector3(l.x, cur.y, l.y)
	if cur is Vector2:
		return l
	l = Vector2(snappedf(l.x, 0.01), snappedf(l.y, 0.01))
	if cur is Array and cur.size() == 3:
		return [l.x, cur[1], l.y]
	return [l.x, l.y]
