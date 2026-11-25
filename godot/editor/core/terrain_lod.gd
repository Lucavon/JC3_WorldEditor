class_name TerrainLod
extends RefCounted
## S3D-V: which terrain tiles the 3D view draws for a camera (a quadtree over the world square). Pure, static, tested directly
## (tests/run_s3dv_tests.gd). A tile key is Vector3i(ix, iz, level): level 0 = the finest tiles (FINEST m), each level up doubles
## the side; (ix, iz) counts tiles of that level from the root's minimum corner. A tile is split while the camera is nearer than
## SPLIT x its side (3-D distance to the tile's box at ground height), so the vertex spacing on screen stays about the same.
## Tiles farther than the view distance are dropped; `has_data(rect)` drops tiles over no island layer (the sea plane shows there).

const FINEST := 128.0  ## m: the smallest tile (64 quads of 2 m: the baked heightmap's own spacing)
const QUADS := 64  ## quads per tile side, every level
const SPLIT := 2.2  ## split while distance < SPLIT * side


## The root square: the world's minimum corner, side = FINEST * 2^levels >= the world's longer side.
static func root_of(world: Rect2) -> Rect2:
	var side := FINEST
	while side < maxf(world.size.x, world.size.y):
		side *= 2.0
	return Rect2(world.position, Vector2(side, side))


static func levels_of(root: Rect2) -> int:
	return roundi(log(root.size.x / FINEST) / log(2.0))


static func side_of(level: int) -> float:
	return FINEST * pow(2.0, level)


static func rect_of(root: Rect2, key: Vector3i) -> Rect2:
	var s := side_of(key.z)
	return Rect2(root.position + Vector2(key.x, key.y) * s, Vector2(s, s))


static func parent_of(key: Vector3i) -> Vector3i:
	return Vector3i(key.x >> 1, key.y >> 1, key.z + 1)


static func children_of(key: Vector3i) -> Array[Vector3i]:
	var out: Array[Vector3i] = []
	for dz in 2:
		for dx in 2:
			out.append(Vector3i(key.x * 2 + dx, key.y * 2 + dz, key.z - 1))
	return out


## Distance from the camera to a tile's box (y from ground_lo to ground_hi, world heights).
static func distance(r: Rect2, cam: Vector3, ground_lo: float = 1024.0, ground_hi: float = 1024.0) -> float:
	var dx := maxf(0.0, maxf(r.position.x - cam.x, cam.x - r.end.x))
	var dz := maxf(0.0, maxf(r.position.y - cam.z, cam.z - r.end.y))
	var dy := maxf(0.0, maxf(ground_lo - cam.y, cam.y - ground_hi))
	return sqrt(dx * dx + dy * dy + dz * dz)


## The leaves to draw: an Array of keys covering every tile within `view_dist` that has data, finest near the camera.
## `ground_y` = a typical ground height (world y) for the distance test; `max_tiles` stops splitting when reached (a safety net).
static func select(root: Rect2, cam: Vector3, view_dist: float, has_data: Callable = Callable(), ground_y: float = 1024.0,
		max_tiles: int = 2048) -> Array[Vector3i]:
	var out: Array[Vector3i] = []
	var top := levels_of(root)
	var stack: Array[Vector3i] = [Vector3i(0, 0, top)]
	while not stack.is_empty():
		var k: Vector3i = stack.pop_back()
		var r := rect_of(root, k)
		var d := distance(r, cam, ground_y, ground_y)
		if d > view_dist:
			continue
		if has_data.is_valid() and not bool(has_data.call(r)):
			continue
		if k.z > 0 and d < SPLIT * r.size.x and out.size() + stack.size() + 4 <= max_tiles:
			stack.append_array(children_of(k))
		else:
			out.append(k)
	return out


## Every key the leaves need, ancestors included (fallbacks while a finer tile is not built yet).
static func with_ancestors(leaves: Array[Vector3i], top: int) -> Dictionary:
	var all: Dictionary = {}
	for k in leaves:
		var a := k
		while not all.has(a):
			all[a] = true
			if a.z >= top:
				break
			a = parent_of(a)
	return all


## What to draw now: walk down from the root; a node whose wanted children are all drawable (built, or themselves split into
## drawable children) is replaced by them, else the node itself is drawn when built. `wanted` = with_ancestors(leaves); `built(key)`
## says whether a mesh is ready. A wanted area with nothing built at any level stays empty (only at the start).
static func drawable(root: Rect2, wanted: Dictionary, built: Callable) -> Array[Vector3i]:
	var out: Array[Vector3i] = []
	var top := levels_of(root)
	_draw_node(Vector3i(0, 0, top), wanted, built, out)
	return out


static func _covered(k: Vector3i, wanted: Dictionary, built: Callable) -> bool:
	var kids := _wanted_children(k, wanted)
	if kids.is_empty():
		return bool(built.call(k))
	for c in kids:
		if not _covered(c, wanted, built):
			return bool(built.call(k))
	return true


static func _wanted_children(k: Vector3i, wanted: Dictionary) -> Array[Vector3i]:
	var out: Array[Vector3i] = []
	if k.z == 0:
		return out
	for c in children_of(k):
		if wanted.has(c):
			out.append(c)
	return out


static func _draw_node(k: Vector3i, wanted: Dictionary, built: Callable, out: Array[Vector3i]) -> void:
	if not wanted.has(k):
		return
	var kids := _wanted_children(k, wanted)
	var split := not kids.is_empty()
	for c in kids:
		if not _covered(c, wanted, built):
			split = false
			break
	if split:
		for c in kids:
			_draw_node(c, wanted, built, out)
	elif bool(built.call(k)):
		out.append(k)
	else:
		for c in kids:
			_draw_node(c, wanted, built, out)
