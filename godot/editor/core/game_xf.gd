class_name GameXf
extends RefCounted
## GZ: the maths and the commands of an in-game gizmo edit (GameSelection owns the state). Pure functions of a Document, no link:
##   game matrix W (what the gizmo made) -> the editor's absolute pose  E1 = W · G0⁻¹ · E0   (G0 / E0 = the game matrix and the editor's
##   absolute pose of the object when they last matched: the same rigid delta LiveObjects applies the other way round)
##   -> the entity's LOCAL pos / yaw / tilt / roll = the inverse of Document.world_xf3 through the parent chain (Document.local_pose),
##   after taking the ground off the height for ground-relative kinds (LiveObjects.pose_now adds it).
## `scale` is a schema field of prop and static (kinds/prop.json, static.json): stored as the entity property `scale` (float, or [x, y, z] when the
## axes differ); the builder writes a scaled model copy with scaled collision for it (gz-scale-build, objects_place.scale_vec).

const ANGLE_EPS := 0.01  ## degrees: a smaller change is not written
const POS_EPS := 0.0005  ## metres
const SCALE_EPS := 0.0005
const NO_ROTATION_KINDS := ["edit"]  ## a vanilla object edit moves by offset only


## E1 (editor absolute pose) from the game matrix `w`, the pair (g0, e0) that matched before, scale removed from all three.
static func editor_pose(w: Transform3D, g0: Transform3D, e0: Transform3D) -> Transform3D:
	return unscaled(w) * unscaled(g0).affine_inverse() * unscaled(e0)


static func unscaled(t: Transform3D) -> Transform3D:
	return Transform3D(t.basis.orthonormalized(), t.origin)


## The scale a game item asks for: item["scale"] (float or [x, y, z]) or, failing that, null (the gizmo did not scale).
static func scale_of(item: Dictionary):
	var s = item.get("scale")
	if s is Array and s.size() >= 3:
		return Vector3(float(s[0]), float(s[1]), float(s[2]))
	if s is float or s is int:
		return Vector3.ONE * float(s)
	return null


## True when the entity's height is ground-relative (LiveObjects.pose_now adds the ground to it).
static func ground_relative(e: Entity) -> bool:
	return not (e.kind == "edit" or e.kind in LiveObjects.WORLD_Y_KINDS or e.props.get("ground", true) == false)


## {pos: Vector3, yaw, tilt, roll} (local, degrees) that put entity `id` at the absolute pose `e1`. ground = NAN when unknown.
static func local_of(doc: Document, id: String, e1: Transform3D, ground: float) -> Dictionary:
	var e: Entity = doc.get_entity(id)
	var wpos := e1.origin
	if ground_relative(e) and not is_nan(ground):
		wpos.y -= ground
	var b := e1.basis.orthonormalized()
	return doc.local_pose(e.parent, wpos, [b.x, b.y, b.z])


## A `pos` value in the representation of `cur` (Vector3 / Vector2 / [x, y, z] / [x, z]) holding p, millimetres.
static func pos_like(cur, p: Vector3):
	if cur is Vector3:
		return p
	if cur is Vector2:
		return Vector2(p.x, p.z)
	var a := snappedf(p.x, 0.001)
	var b := snappedf(p.y, 0.001)
	var c := snappedf(p.z, 0.001)
	if cur is Array and cur.size() == 2:
		return [a, c]
	return [a, b, c]


static func _v3(a) -> Vector3:
	if a is Vector3:
		return a
	if a is Vector2:
		return Vector3(a.x, 0.0, a.y)
	if a is Array and a.size() >= 3:
		return Vector3(float(a[0]), float(a[1]), float(a[2]))
	if a is Array and a.size() == 2:
		return Vector3(float(a[0]), 0.0, float(a[1]))
	return Vector3.ZERO


## The commands that put entity `id` at `local` ({pos, yaw, tilt, roll} as local_of returns it) with `scale` (null = leave alone, else an
## absolute Vector3; the property is written only when it differs from the stored one, which defaults to 1). Moves go through MoveRules.
static func commands(doc: Document, id: String, local: Dictionary, scale = null) -> Array:
	var e: Entity = doc.get_entity(id)
	var cmds: Array = []
	var cur = e.props.get("pos", e.props.get("origin"))
	var has_y: bool = not (cur is Vector2) and not (cur is Array and cur.size() == 2)
	var np: Vector3 = local["pos"]
	var op := _v3(cur)
	if absf(np.x - op.x) > POS_EPS or absf(np.z - op.z) > POS_EPS or (has_y and absf(np.y - op.y) > POS_EPS):
		cmds.append_array(MoveRules.commands_for(doc, id, pos_like(cur, np), false))
	if not (e.kind in NO_ROTATION_KINDS):
		for k: String in ["yaw", "tilt", "roll"]:
			var nv := wrapf(float(local[k]), -180.0, 180.0) if k != "tilt" else float(local[k])
			var ov := float(e.props.get(k, 0.0))
			if absf(angle_diff(nv, ov)) > ANGLE_EPS:
				cmds.append(Commands.SetProperty.new(id, k, snappedf(nv, 0.01), false))
	if scale is Vector3:
		var d: Vector3 = (scale as Vector3 - scale_prop(e)).abs()
		if maxf(d.x, maxf(d.y, d.z)) > SCALE_EPS:
			cmds.append(Commands.SetProperty.new(id, "scale", scale_value(scale), false))
	return cmds


static func angle_diff(a: float, b: float) -> float:
	return wrapf(a - b, -180.0, 180.0)


## The stored scale as a Vector3 (1 when absent).
static func scale_prop(e: Entity) -> Vector3:
	var s = e.props.get("scale")
	if s is Array and s.size() >= 3:
		return Vector3(float(s[0]), float(s[1]), float(s[2]))
	if s is float or s is int:
		return Vector3.ONE * float(s)
	return Vector3.ONE


## float when uniform, else [x, y, z] (millimetres).
static func scale_value(s: Vector3):
	if absf(s.x - s.y) < SCALE_EPS and absf(s.y - s.z) < SCALE_EPS:
		return snappedf(s.x, 0.001)
	return [snappedf(s.x, 0.001), snappedf(s.y, 0.001), snappedf(s.z, 0.001)]


## The undo label of an edit: "Move chair" / "Rotate 3 objects" / "Scale chair".
static func label_for(doc: Document, mode: String, ids: Array) -> String:
	var verb := {"rotate": "Rotate", "scale": "Scale"}.get(mode, "Move") as String
	return "%s %s" % [verb, doc.display_name(ids[0]) if ids.size() == 1 else "%d objects" % ids.size()]
