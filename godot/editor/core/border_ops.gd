class_name BorderOps
extends RefCounted
## R3-c (plan §R3.3): turning and moving a border / line kind (one whose `transform` has no heading: settlement, region, province, the
## curves) rewrites its points, never a stored heading; and a heading stored on one before R3-c is baked into its points (R3-Q4: the
## shape on screen and in the game stays the same). Every function returns the commands of ONE undo step (doc.execute_batch).
## The entity's children keep their world pose: their frame turned with the stored heading, so their position and heading are
## re-expressed when it is baked.

## Kinds whose heading is applied to their points (`stored_yaw: applied`): border / line kinds.
static func is_border_kind(kind: String) -> bool:
	return not Schemas.transform_of(kind).has("yaw") and str(Schemas.kinds().get(kind, {}).get("stored_yaw", "")) == "applied"


static func stored_yaw(e: Entity) -> float:
	var y = e.props.get("yaw", 0.0)
	return float(y) if y is float or y is int else 0.0


## The points of `e` turned by `deg` about its origin (local frame; y kept).
static func turned_points(e: Entity, deg: float) -> Array:
	var out: Array = []
	for p in e.props.get("points", []):
		var q: Array = (p as Array).duplicate()
		var r := Document.rot(Vector2(float(q[0]), float(q[2] if q.size() > 2 else q[1])), deg)
		q[0] = snappedf(r.x, 0.001)
		if q.size() > 2:
			q[2] = snappedf(r.y, 0.001)
		else:
			q[1] = snappedf(r.y, 0.001)
		out.append(q)
	return out


## Bake the stored heading of `id` into its points: heading 0, points turned by it, children re-expressed. [] = nothing to do.
static func bake_cmds(doc: Document, id: String) -> Array:
	var e: Entity = doc.get_entity(id)
	if e == null:
		return []
	var y := stored_yaw(e)
	if absf(y) < 1e-6:
		return []
	var cmds: Array = [Commands.SetProperty.new(id, "yaw", 0, false)]
	if e.props.has("points"):
		cmds.append(Commands.SetProperty.new(id, "points", turned_points(e, y), false))
	for c: String in doc.children_of(id):
		var ce: Entity = doc.get_entity(c)
		var p = ce.props.get("pos")
		if p is Array and (p as Array).size() >= 2:
			var q: Array = (p as Array).duplicate()
			var zi := 2 if q.size() > 2 else 1
			var r := Document.rot(Vector2(float(q[0]), float(q[zi])), y)
			q[0] = snappedf(r.x, 0.001)
			q[zi] = snappedf(r.y, 0.001)
			cmds.append(Commands.SetProperty.new(c, "pos", q, false))
		cmds.append(Commands.SetProperty.new(c, "yaw", snappedf(wrapf(stored_yaw(ce) + y, -180.0, 180.0), 0.001), false))
	return cmds


## Every border / line entity of the document with a stored heading (the R3-Q4 migration).
static func with_stored_heading(doc: Document) -> Array:
	return doc.entities.keys().filter(func(i: String) -> bool:
		var e: Entity = doc.get_entity(i)
		return e.kind != "layer" and is_border_kind(e.kind) and absf(stored_yaw(e)) > 1e-6)


## Turn the border by `deg` about its origin (the points; a stored heading stays as it is).
static func rotate_cmds(doc: Document, id: String, deg: float) -> Array:
	var e: Entity = doc.get_entity(id)
	if e == null or not e.props.has("points") or absf(deg) < 1e-6:
		return []
	return [Commands.SetProperty.new(id, "points", turned_points(e, deg), false)]


## Remove the stored values of transform parts the kind does not show (heading the build ignores, tilt / roll it refuses).
static func reset_hidden_cmds(doc: Document, id: String) -> Array:
	var e: Entity = doc.get_entity(id)
	if e == null:
		return []
	var t := Schemas.transform_of(Schemas.kind_of(e))
	var cmds: Array = []
	for k: String in ["yaw", "tilt", "roll"]:
		if not t.has(k) and e.props.has(k) and not (k == "yaw" and is_border_kind(e.kind)):
			var v = e.props[k]
			if (v is float or v is int) and absf(float(v)) > 1e-6:
				cmds.append(Commands.SetProperty.new(id, k, 0, false))
	return cmds
