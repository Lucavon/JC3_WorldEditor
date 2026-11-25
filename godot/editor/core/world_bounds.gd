class_name WorldBounds
extends RefCounted
## The world rectangle a project builds for: project.json `world` {size, origin} (docs/editor-project-format.md; the DLL feature
## `world_size`), else the vanilla 32,768 m square from (-16384, -16384). The map's fit, pan limit, canvas and grid follow it, so a
## 65 km project (Europe: origin (-27648, -39936)) is as usable as the island. X / Z in metres, -Z = north.

const VANILLA_MIN := -16384.0
const VANILLA_SIZE := 32768.0
const CELL := 4096.0  ## one game cell (LOD 12 patch)

var rect := Rect2(Vector2(VANILLA_MIN, VANILLA_MIN), Vector2(VANILLA_SIZE, VANILLA_SIZE))  ## the world, in world X / Z


static func vanilla() -> WorldBounds:
	return WorldBounds.new()


## The bounds of a document's project; vanilla for a stub, or a `world` that is missing or unusable (not a whole number of cells).
static func of_doc(doc: Document) -> WorldBounds:
	var w := WorldBounds.new()
	if doc == null:
		return w
	var spec = (doc.meta.get("project", {}) as Dictionary).get("world")
	if not (spec is Dictionary):
		return w
	var size := float(spec.get("size", VANILLA_SIZE))
	var o = spec.get("origin", [VANILLA_MIN, VANILLA_MIN])
	if not (o is Array) or (o as Array).size() < 2 or not is_finite(size) or size < CELL or not is_zero_approx(fposmod(size, CELL)):
		return w
	w.rect = Rect2(Vector2(float(o[0]), float(o[1])), Vector2(size, size))
	return w


func is_vanilla() -> bool:
	return rect.is_equal_approx(Rect2(Vector2(VANILLA_MIN, VANILLA_MIN), Vector2(VANILLA_SIZE, VANILLA_SIZE)))


## Whole game cells along X and Z (8 x 8 for vanilla, 16 x 16 for Europe).
func cells() -> Vector2i:
	return Vector2i(roundi(rect.size.x / CELL), roundi(rect.size.y / CELL))


## Where a layer's origin may be: the south-west corner of its first cell up to the last one (a 1 x 1 island); whole cells apart.
func origin_range() -> Rect2:
	return Rect2(rect.position, rect.size - Vector2(CELL, CELL))
