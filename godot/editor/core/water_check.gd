class_name WaterCheck
extends RefCounted
## WB (docs/work-plans/editor-push-2026-10-22.md §2.5d/g): a water box's footprint and the build's ground warnings, live in the editor.
## A `water_box` is one axis-aligned CWaterBox in the game: its top (pos y, world height, sea level 1024) is the surface, `size`
## the surface's width (x) and depth (z) and `depth` how far down the box reaches. The engine ignores rotation, so the editor allows
## yaw 0 / 90 / 180 / 270 (90 / 270 swap the sides). The checks are the builder's (tools/re/terrain_gen_water.py ground_warnings):
## the rim ground (65 points a side) below the surface = the water ends in mid-air there (warned above 2 %), the ground above the
## surface over the whole box (17 x 17 points) = a buried box, the ground below the box bottom = water the game does not see.
## Where a box joined to it (touching, at the same level) goes on, the water does not end: that part of the rim is fine.
## `ground` is a Callable(Vector2 world X/Z) -> float world height (NAN = unknown: GroundProbe.height). `ground_many`, when given, is
## a Callable(PackedVector2Array) -> PackedFloat64Array with the same heights for many points at once (GroundProbe.heights): a
## lake's 549 points far apart cost one open file on a heightmap too big to load, instead of a page read each.

const RIM_SAMPLES := 65
const GRID := 17
const RIM_LOW_SHARE := 0.02
const SAME_LEVEL := 0.05  ## m: two surfaces this close are one (terrain_gen_water.SAME_LEVEL)
const JOIN := 0.5  ## m: boxes this close touch (terrain_gen_water.JOIN)
const LEVEL_ABOVE_GROUND := 0.5  ## "set the water level here": the ground there + this


## The surface's world rectangle (X/Z): centred on the box's world position, its sides swapped at a world yaw of 90 / 270.
static func rect(doc: Document, id: String) -> Rect2:
	var e: Entity = doc.get_entity(id)
	var s = e.props.get("size", [100, 100]) if e != null else [100, 100]
	var sz: Vector2 = Vector2(float(s[0]), float(s[1])) if (s is Array and s.size() >= 2) else (s if s is Vector2 else Vector2(100, 100))
	if swapped(doc, id):
		sz = Vector2(sz.y, sz.x)
	return Rect2(doc.world_pos(id) - sz / 2.0, sz)


## Do its sides swap (a world yaw of 90 / 270)?
static func swapped(doc: Document, id: String) -> bool:
	return posmod(roundi(doc.world_xf(id)[1] / 90.0), 2) == 1


## Every water box: id -> [its rect, its surface height].
static func surfaces(doc: Document) -> Dictionary:
	var out := {}
	for id: String in doc.ids_of_kind("water_box"):
		if doc.has_pos(id):
			out[id] = [rect(doc, id), surface(doc, id)]
	return out


## Are two of `surfaces` one lake: touching, at the same level?
static func joined(a: Array, b: Array) -> bool:
	return absf(float(a[1]) - float(b[1])) <= SAME_LEVEL and (a[0] as Rect2).grow(JOIN).intersects(b[0])


## The rects of the boxes joined to box `id`.
static func near(all: Dictionary, id: String) -> Array:
	var out: Array = []
	for o: String in all:
		if o != id and joined(all[id], all[o]):
			out.append(all[o][0])
	return out


## World height of the water surface (pos y through the parents).
static func surface(doc: Document, id: String) -> float:
	return (doc.world_xf3(id)[0] as Vector3).y


static func depth(doc: Document, id: String) -> float:
	var e: Entity = doc.get_entity(id)
	return float(e.props.get("depth", 20.0)) if e != null else 20.0


## The rim's sample points (world X/Z), side by side as the builder takes them (z0 edge, z1 edge, x0 edge, x1 edge).
static func rim_points(r: Rect2) -> PackedVector2Array:
	var out := PackedVector2Array()
	for side in 4:
		for i in RIM_SAMPLES:
			var t := float(i) / (RIM_SAMPLES - 1)
			match side:
				0: out.append(Vector2(r.position.x + r.size.x * t, r.position.y))
				1: out.append(Vector2(r.position.x + r.size.x * t, r.end.y))
				2: out.append(Vector2(r.position.x, r.position.y + r.size.y * t))
				3: out.append(Vector2(r.end.x, r.position.y + r.size.y * t))
	return out


## {rect, surface, low_share (rim below the surface, 0..1), lowest (lowest rim ground, world y), low_points (rim points below the
## surface), buried (the ground above the surface everywhere), below_bottom (the bed under the box bottom somewhere), known
## (any ground height at all), warnings: [String] (the builder's wording)}.
## `joined_rects`: near() when the caller has it already.
static func check(doc: Document, id: String, ground: Callable, ground_many: Callable = Callable(), joined_rects: Variant = null) -> Dictionary:
	var r := rect(doc, id)
	var beside: Array = joined_rects if joined_rects is Array else near(surfaces(doc), id)
	var y := surface(doc, id)
	var d := depth(doc, id)
	var out := {"rect": r, "surface": y, "low_share": 0.0, "lowest": NAN, "low_points": PackedVector2Array(), "buried": false,
		"below_bottom": false, "known": false, "warnings": [], "rules": []}
	var n := 0
	var low := 0
	var low_pts := PackedVector2Array()  # (a packed array is a value: filled here, stored once)
	var rim := rim_points(r)
	var rim_g: PackedFloat64Array = ground_many.call(rim) if ground_many.is_valid() else PackedFloat64Array()
	for k in rim.size():
		var p := rim[k]
		var g := float(rim_g[k]) if ground_many.is_valid() else float(ground.call(p))
		if is_nan(g):
			continue
		n += 1
		if _goes_on(p, r, beside):
			continue
		if g < y:
			low += 1
			low_pts.append(p)
		out["lowest"] = g if is_nan(out["lowest"]) else minf(out["lowest"], g)
	var inside := 0
	var above := 0
	var grid := PackedVector2Array()
	for j in GRID:
		for i in GRID:
			grid.append(r.position + r.size * Vector2(float(i) / (GRID - 1), float(j) / (GRID - 1)))
	var grid_g: PackedFloat64Array = ground_many.call(grid) if ground_many.is_valid() else PackedFloat64Array()
	for k in grid.size():
		var g := float(grid_g[k]) if ground_many.is_valid() else float(ground.call(grid[k]))
		if is_nan(g):
			continue
		inside += 1
		above += int(g >= y)
		if g < y - d:
			out["below_bottom"] = true
	out["low_points"] = low_pts
	out["known"] = n + inside > 0
	if n > 0:
		out["low_share"] = float(low) / n
	out["buried"] = inside > 0 and above == inside
	var name := doc.display_name(id)
	var sea := HeightField.SEA
	if out["low_share"] > RIM_LOW_SHARE:
		out["rules"].append("water_box.rim_low")
		out["warnings"].append("%s: %d %% of its rim ground is below the water surface %.1f m (lowest %.1f m): the water ends in mid-air there; dig the basin wider or lower the surface"
			% [name, roundi(100.0 * out["low_share"]), y - sea, float(out["lowest"]) - sea])
	if out["buried"]:
		out["rules"].append("water_box.buried")
		out["warnings"].append("%s: the ground is above the water surface everywhere in the box (nothing to see; a buried box still makes everything inside it count as under water below %.1f m)"
			% [name, y - sea])
	if out["below_bottom"]:
		out["rules"].append("water_box.bed_below_bottom")
		out["warnings"].append("%s: the lake bed drops below the box bottom (%.1f m): deeper water there is not water to the game" % [name, y - d - sea])
	return out


## Does the water go on in a joined box just outside this rim point?
static func _goes_on(p: Vector2, r: Rect2, beside: Array) -> bool:
	if beside.is_empty():
		return false
	var out := Vector2(-JOIN if p.x <= r.position.x else (JOIN if p.x >= r.end.x else 0.0), 0.0)
	var up := Vector2(0.0, -JOIN if p.y <= r.position.y else (JOIN if p.y >= r.end.y else 0.0))
	for b: Rect2 in beside:
		var g := b.grow(0.01)
		if (out != Vector2.ZERO and g.has_point(p + out)) or (up != Vector2.ZERO and g.has_point(p + up)):
			return true
	return false


## The pos that puts the surface at world height y at the same X/Z, in the entity's own representation of pos (its parent frame: only
## the height changes by the difference).
static func at_level(doc: Document, id: String, y: float):
	var p = doc.get_entity(id).props.get("pos", [0, 0, 0])
	var dy := y - surface(doc, id)
	if p is Vector3:
		return Vector3(p.x, snappedf(p.y + dy, 0.01), p.z)
	return [p[0], snappedf(float(p[1]) + dy, 0.01), p[2]]
