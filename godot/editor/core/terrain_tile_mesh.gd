class_name TerrainTileMesh
extends RefCounted
## S3D-V: one terrain tile of the 3D view as mesh arrays (pure; built on the view's worker thread, tested in tests/run_s3dv_tests.gd).
## Input: (QUADS + 3)^2 world heights in row-major order, z rows from the tile's minimum z, with a one-sample border ring around the
## tile (normals across a tile edge then match the neighbour's); NAN = no ground there (drawn as sea bed, NO_DATA_DEPTH under sea).
## Output: Mesh.ARRAY_MAX arrays: positions (world metres), normals, vertex colours (GroundColours), indices; plus a SKIRT along the
## four edges (hangs down by the tile's spacing x SKIRT_STEPS) that hides the cracks between tiles of different LOD.

const NO_DATA_DEPTH := 40.0
const SKIRT_STEPS := 3.0
const HOLE_CHUNK := 32.0  ## m: the sculpt kernel's chunk columns


## The sample points (world X/Z) of a tile: (n + 3)^2, the ring included.
static func sample_points(r: Rect2, n: int) -> PackedVector2Array:
	var step := r.size.x / n
	var out := PackedVector2Array()
	out.resize((n + 3) * (n + 3))
	var i := 0
	for zi in n + 3:
		for xi in n + 3:
			out[i] = r.position + Vector2(xi - 1, zi - 1) * step
			i += 1
	return out


## `zone_at` (optional): Callable(Vector2) -> String, the climate zone at a point (sampled per vertex). `holes` (optional): 32 m chunk
## columns {Vector2i(cx, cz): true} (x from cx * 32) where the 3-D sculpt surface replaces the ground: their quads are left out (tiles
## whose spacing is at most HOLE_CHUNK; coarser tiles are far away and keep the ground).
static func build(r: Rect2, n: int, heights: PackedFloat32Array, zone_at: Callable = Callable(), holes: Dictionary = {}) -> Array:
	var w := n + 3
	var step := r.size.x / n
	var hs := heights.duplicate()
	for i in hs.size():
		if is_nan(hs[i]):
			hs[i] = GroundColours.SEA - NO_DATA_DEPTH
	var vcount := (n + 1) * (n + 1)
	var pos := PackedVector3Array()
	var nrm := PackedVector3Array()
	var col := PackedColorArray()
	pos.resize(vcount + 4 * (n + 1))
	nrm.resize(pos.size())
	col.resize(pos.size())
	var v := 0
	for zi in n + 1:
		for xi in n + 1:
			var s := (zi + 1) * w + (xi + 1)
			var y := hs[s]
			var dx := hs[s + 1] - hs[s - 1]
			var dz := hs[s + w] - hs[s - w]
			var nn := Vector3(-dx, 2.0 * step, -dz).normalized()
			var p := Vector3(r.position.x + xi * step, y, r.position.y + zi * step)
			pos[v] = p
			nrm[v] = nn
			col[v] = GroundColours.colour(y, nn.y, str(zone_at.call(Vector2(p.x, p.z))) if zone_at.is_valid() else "")
			v += 1
	var idx := PackedInt32Array()
	idx.resize(n * n * 6 + 4 * n * 6)
	var k := 0
	var cut := not holes.is_empty() and step <= HOLE_CHUNK
	for zi in n:
		for xi in n:
			if cut and holes.has(Vector2i(floori((r.position.x + (xi + 0.5) * step) / HOLE_CHUNK),
					floori((r.position.y + (zi + 0.5) * step) / HOLE_CHUNK))):
				continue
			var a := zi * (n + 1) + xi
			var b := a + 1
			var c := a + (n + 1)
			var d := c + 1
			# clockwise seen from above (+Y): Godot's front face; split along the diagonal that follows the ground better
			if absf(pos[a].y - pos[d].y) < absf(pos[b].y - pos[c].y):
				idx[k] = a; idx[k + 1] = b; idx[k + 2] = d
				idx[k + 3] = a; idx[k + 4] = d; idx[k + 5] = c
			else:
				idx[k] = a; idx[k + 1] = b; idx[k + 2] = c
				idx[k + 3] = b; idx[k + 4] = d; idx[k + 5] = c
			k += 6
	# skirts: edge vertex i and its copy dropped by `drop`, one quad per edge segment (both windings would cost double: the skirt
	# faces outwards, which is the side seen through a crack)
	var drop := step * SKIRT_STEPS
	var edges := [[0, 1, false], [n * (n + 1), 1, true], [0, n + 1, true], [n, n + 1, false]]  # [first, stride, flip]
	for e: Array in edges:
		var first: int = e[0]
		var stride: int = e[1]
		var base := v
		for i in n + 1:
			var src := first + i * stride
			pos[v] = pos[src] - Vector3(0, drop, 0)
			nrm[v] = nrm[src]
			col[v] = col[src].darkened(0.15)
			v += 1
		for i in n:
			var t0 := first + i * stride
			var t1 := t0 + stride
			var b0 := base + i
			var b1 := b0 + 1
			if bool(e[2]):
				idx[k] = t0; idx[k + 1] = t1; idx[k + 2] = b0
				idx[k + 3] = t1; idx[k + 4] = b1; idx[k + 5] = b0
			else:
				idx[k] = t0; idx[k + 1] = b0; idx[k + 2] = t1
				idx[k + 3] = t1; idx[k + 4] = b0; idx[k + 5] = b1
			k += 6
	idx.resize(k)
	var arrays := []
	arrays.resize(Mesh.ARRAY_MAX)
	arrays[Mesh.ARRAY_VERTEX] = pos
	arrays[Mesh.ARRAY_NORMAL] = nrm
	arrays[Mesh.ARRAY_COLOR] = col
	arrays[Mesh.ARRAY_INDEX] = idx
	return arrays


## min / max height of the tile's own samples (no ring): for the LOD distance and the pick.
static func y_range(heights: PackedFloat32Array, n: int) -> Vector2:
	var w := n + 3
	var lo := INF
	var hi := -INF
	for zi in range(1, n + 2):
		for xi in range(1, n + 2):
			var y := heights[zi * w + xi]
			if is_nan(y):
				y = GroundColours.SEA - NO_DATA_DEPTH
			lo = minf(lo, y)
			hi = maxf(hi, y)
	return Vector2(lo, hi)
