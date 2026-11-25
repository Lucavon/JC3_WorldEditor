class_name AlongCurve
extends RefCounted
## AC (docs/work-plans/editor-push-2026-10-22.md §2.5e): props placed along a curve (road, rail, river, sea lane, patrol path, air spline) as the
## map draws it (its points joined by straight lines), and "Align to curve" for props already placed. Pure: positions and
## commands, no UI. One call = ONE undo step: a new group named after the curve with the props in it (moved, copied, deleted
## as one), in the curve's layer.
##
## Options ({} = the defaults below): spacing (m) or count (> 0: that many, spread over the usable length; 0 = fill at
## `spacing`), side "centre" | "left" | "right" | "both" (left / right of the direction the points run), offset (m from the
## line), facing "along" | "across" (towards the line; on the line: to its left) | "random", start / end inset (m),
## ground (true: they stand on the ground; false: at the curve's own heights), seed (random facing). Props keep their full vanilla
## prefab at any count (a barrel: debris, damage controllers, timers; 302 barrels were the g-barrels test, objects_place ships
## the tune files an explosion needs).

const DEFAULTS := {"spacing": 10.0, "count": 0, "side": "both", "offset": 4.0, "facing": "along", "start": 0.0, "end": 0.0,
	"ground": true, "seed": 1}
const BULK_MIN := 24  ## from this many props or lights the group gets its own streamed location, split into GRID cells (like S1's scatter)
const GRID := 256.0   ## [m] location_grid of a bulk group: cells keep each streamed set small, like vanilla's 512 m locations (tb_race: 302 barrels pass in 12 cells)
const MAX_ITEMS := 1000  ## a guard: a long road at 1 m is not a click away from 50 000 props
const ALIGN_MAX_M := 60.0  ## Align to curve: only curves this close to a prop count


## Points along a polyline: [{pos: Vector2, dir: Vector2 (unit, the way the points run), y: float (curve height or NAN)}].
## heights: one per point (or empty). closed: the last point joins the first.
static func samples(pts: PackedVector2Array, heights: Array, closed: bool, opts: Dictionary) -> Array:
	var o := DEFAULTS.merged(opts, true)
	var path := Array(pts)
	var hs := heights.duplicate()
	if closed and path.size() >= 3:
		path.append(path[0])
		if not hs.is_empty():
			hs.append(hs[0])
	if path.size() < 2:
		return []
	var cum: Array = [0.0]
	for i in range(1, path.size()):
		cum.append(float(cum[-1]) + (path[i] as Vector2).distance_to(path[i - 1]))
	var total: float = cum[-1]
	var a := clampf(float(o["start"]), 0.0, total)
	var b := clampf(total - float(o["end"]), a, total)
	var usable := b - a
	var ds: Array = []
	var loop := closed and is_equal_approx(usable, total)  # a whole loop: its end is its start, nothing goes there twice
	var count := mini(int(o["count"]), MAX_ITEMS)
	if count == 1:
		ds = [a + usable * 0.5]
	elif count > 1:
		for i in count:
			ds.append(a + usable * i / float(count if loop else count - 1))
	else:
		var step := maxf(0.5, float(o["spacing"]))
		var n := mini(int(floor(usable / step + 1e-6)) + 1, MAX_ITEMS)
		if loop and n > 1 and (n - 1) * step >= usable - 1e-6:
			n -= 1
		for i in n:
			ds.append(a + step * i)
	var out: Array = []
	var seg := 0
	for d: float in ds:
		while seg < path.size() - 2 and float(cum[seg + 1]) < d:
			seg += 1
		var p0: Vector2 = path[seg]
		var p1: Vector2 = path[seg + 1]
		var len := float(cum[seg + 1]) - float(cum[seg])
		var t := 0.0 if len <= 0.0 else clampf((d - float(cum[seg])) / len, 0.0, 1.0)
		var y := NAN
		if hs.size() == path.size():
			y = lerpf(float(hs[seg]), float(hs[seg + 1]), t)
		out.append({"pos": p0.lerp(p1, t), "dir": (p1 - p0).normalized() if len > 0.0 else Vector2.RIGHT, "y": y})
	return out


## Yaw (degrees, project convention: +90 turns +X to -Z) that points the local +X axis along a map direction.
static func yaw_of(dir: Vector2) -> float:
	return snappedf(fposmod(rad_to_deg(atan2(-dir.y, dir.x)), 360.0), 0.01)


## The left-hand normal of a direction seen from above (-Z = north): heading north, left is west.
static func left_of(dir: Vector2) -> Vector2:
	return Vector2(dir.y, -dir.x)


## Where the props go: [{pos: Vector2, yaw: float, y: float}], from samples() and the options.
static func placements(smp: Array, opts: Dictionary) -> Array:
	var o := DEFAULTS.merged(opts, true)
	var sides: Array = {"left": [1.0], "right": [-1.0], "both": [1.0, -1.0]}.get(str(o["side"]), [0.0])
	var off := float(o["offset"])
	var rng := RandomNumberGenerator.new()
	rng.seed = int(o["seed"])
	var out: Array = []
	for s: Dictionary in smp:
		var along := yaw_of(s["dir"])
		for side: float in sides:
			var yaw := along
			match str(o["facing"]):
				"across":  # towards the line (+X points at it); on the line: to its left
					yaw = fposmod(along - 90.0 if side > 0.0 else along + 90.0, 360.0) if side != 0.0 else fposmod(along + 90.0, 360.0)
				"random":
					yaw = snappedf(rng.randf_range(0.0, 360.0), 0.1)
			out.append({"pos": (s["pos"] as Vector2) + left_of(s["dir"]) * off * side if side != 0.0 else s["pos"], "yaw": yaw,
				"y": s["y"]})
	return out


## The curve's world X/Z points, its heights (world y per point, or []), and whether it is a loop.
static func curve_of(doc: Document, id: String) -> Dictionary:
	var e: Entity = doc.get_entity(id)
	var pts := Curves.world_points(doc, id)
	var hs: Array = []
	var base := float(doc.world_xf3(id)[0].y) if doc.has_pos(id) else 0.0
	for pt in e.props.get("points", []):
		if pt is Array and pt.size() == 3:
			hs.append(float(pt[1]) + base)
		elif pt is Vector3:
			hs.append(pt.y + base)
	if hs.size() != pts.size():
		hs = []
	return {"pts": pts, "heights": hs, "closed": Curves.is_closed(doc, id)}


## ONE undo step: a group named after the curve (in its layer, at the props' centre) with a `kind` entity (preset: the
## model, as the palette gives it) at every placement. Returns {group, ids, count} ({} = nothing to place).
static func place(doc: Document, curve_id: String, kind: String, preset: Dictionary, opts: Dictionary) -> Dictionary:
	if not doc.has_entity(curve_id) or not Curves.is_curve(doc, curve_id):
		return {}
	var o := DEFAULTS.merged(opts, true)
	var c := curve_of(doc, curve_id)
	var pl := placements(samples(c["pts"], c["heights"], c["closed"], o), o)
	if pl.is_empty():
		return {}
	var layer := doc.layer_of(curve_id)
	var centre := Vector2.ZERO
	for p: Dictionary in pl:
		centre += p["pos"]
	centre /= pl.size()
	var curve_name := str(doc.get_prop(curve_id, "name"))
	var gprops := Placement.new_props(doc, "group", layer, Placement.local_pos(doc, "group", layer, centre, NAN),
		{"name": Placement.unique_name(doc, layer, Placement.ident("along_" + curve_name))})
	var gid := doc.new_id()
	var cmds: Array = [Commands.AddEntity.new("group", layer, gprops, gid)]
	var gw: Vector2 = doc.world_xf(layer)[0] + Document.rot(Vector2(float(gprops["pos"][0]), float(gprops["pos"][2])), float(doc.world_xf(layer)[1]))
	var gyaw := float(doc.world_xf(layer)[1])
	var used := {}
	for e2: Entity in doc.entities.values():
		if e2.kind != "layer" and doc.layer_of(e2.id) == layer:
			used[str(e2.props.get("name", ""))] = true
	var base := Placement.name_base(kind, preset)
	var ids: Array = []
	var n := 1
	var bulk := pl.size() >= BULK_MIN and (kind == "prop" or kind == "light")
	for p: Dictionary in pl:
		var l := Document.rot((p["pos"] as Vector2) - gw, -gyaw)
		var ground := bool(o["ground"]) or is_nan(float(p["y"]))
		var props := Placement.new_props(doc, kind, layer, Vector3(l.x, 0.0 if ground else float(p["y"]), l.y), preset)
		while used.has("%s_%d" % [base, n]):
			n += 1
		props["name"] = "%s_%d" % [base, n]
		used[props["name"]] = true
		props["yaw"] = snappedf(fposmod(float(p["yaw"]) - gyaw, 360.0), 0.01)
		if bulk and not props.has("location"):
			props["location"] = Placement.ident(str(gprops["name"]))
			props["location_grid"] = GRID
		if props.has("ground") or not ground:
			props["ground"] = ground
		var id := doc.new_id()
		while ids.has(id):
			id = doc.new_id()
		ids.append(id)
		cmds.append(Commands.AddEntity.new(kind, gid, props, id))
	doc.execute(Commands.Batch.new(cmds, "Add %d %s along %s" % [ids.size(), base, curve_name], doc.scope_of(layer)))
	return {"group": gid, "ids": ids, "count": ids.size()}


## The nearest point of any curve within ALIGN_MAX_M of world X/Z w: {curve, pos: Vector2, dir: Vector2, dist} ({} = none).
static func nearest_curve(doc: Document, w: Vector2, max_m: float = ALIGN_MAX_M) -> Dictionary:
	var best := {}
	var bd := max_m
	for id: String in doc.entities:
		if not Curves.is_curve(doc, id):
			continue
		var pts := Curves.world_points(doc, id)
		var path := Array(pts)
		if Curves.is_closed(doc, id) and path.size() >= 3:
			path.append(path[0])
		for i in range(path.size() - 1):
			var q := Geometry2D.get_closest_point_to_segment(w, path[i], path[i + 1])
			var d := q.distance_to(w)
			if d < bd and (path[i + 1] as Vector2) != (path[i] as Vector2):
				bd = d
				best = {"curve": id, "pos": q, "dir": ((path[i + 1] as Vector2) - (path[i] as Vector2)).normalized(), "dist": d}
	return best


## Align to curve: each selected positioned entity (not curves, layers) turns to face along (or across) its nearest curve;
## with `offset` >= 0 it also moves to that distance beside the line, on the side it already is. ONE undo step (moves go
## through MoveRules). Returns how many changed.
static func align(doc: Document, ids: Array, facing: String = "along", offset: float = -1.0) -> int:
	var cmds: Array = []
	var scope := ""
	var n := 0
	for id: String in ids:
		if not doc.has_entity(id) or not doc.has_pos(id) or Curves.is_curve(doc, id) or doc.get_entity(id).kind == "layer":
			continue
		var w := doc.world_pos(id)
		var nc := nearest_curve(doc, w)
		if nc.is_empty():
			continue
		var side := signf(left_of(nc["dir"]).dot(w - (nc["pos"] as Vector2)))
		var along := yaw_of(nc["dir"])
		var yaw := along
		if facing == "across":
			yaw = fposmod(along - 90.0 if side >= 0.0 else along + 90.0, 360.0)
		var pyaw := float(doc.world_xf(doc.get_entity(id).parent)[1]) if doc.get_entity(id).parent != "" else 0.0
		cmds.append(Commands.SetProperty.new(id, "yaw", snappedf(fposmod(yaw - pyaw, 360.0), 0.01), false))
		if offset >= 0.0:
			var to: Vector2 = (nc["pos"] as Vector2) + left_of(nc["dir"]) * offset * (side if side != 0.0 else 1.0)
			cmds.append_array(MoveRules.commands_for(doc, id, doc.local_from_world(id, to), false))
		scope = doc.scope_of(id) if scope == "" else scope
		n += 1
	if n > 0:
		doc.execute(Commands.Batch.new(cmds, "Align %d to curve" % n, scope))
	return n
