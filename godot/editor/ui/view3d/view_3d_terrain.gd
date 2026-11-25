class_name View3DTerrain
extends Node3D
## S3D-V: the 3D view's ground. Tiles (TerrainLod keys) are meshed on ONE worker thread from the viewer's own height fields (one paged
## HeightField per island layer, opened on the same .npy the map reads: HeightField.path_of_layer; never the map's cached instances,
## which the main thread uses). The main thread decides what is wanted (camera moved, ground changed), adds at most ADD_PER_FRAME
## finished meshes a frame and shows TerrainLod.drawable(): a coarser tile stays until all its finer children are ready, so the view
## never has holes while it refines. Meshes are capped at MAX_TILES (least recently wanted go first): a number, not a GPU probe.
## The ground shown is the last build's (or the pre-build export); 2-D sculpt strokes show after the next build.

const MAX_TILES := 512  ## resident tile meshes (65 x 65 vertices + skirts, ~150 KB each)
const ADD_PER_FRAME := 4
const PAGES := 2048  ## each viewer field's page cap (32 MB)
const PAGE_SPACING_MAX := 8.0  ## m: tiles this fine read whole pages; coarser ones read scattered samples (HeightField.heights)
const REPLAN_M := 32.0  ## the camera moves this far (or turns the view distance) before the wanted set is worked out again

var view_dist := 12000.0
var root := Rect2()
var material: StandardMaterial3D

var _tiles: Dictionary = {}  ## key -> {mi: MeshInstance3D, used: int (frame it was last wanted), y: Vector2 (min / max)}
var _wanted: Dictionary = {}
var _leaves: Array[Vector3i] = []
var _sources: Array = []  ## [{rect: Rect2, path: String, origin, extent, stamp}] (main thread's description)
var _last_cam := Vector3(INF, INF, INF)
var _frame := 0
var _gen := 0  ## bumped when the ground changes: results of an older generation are dropped
var _dirty_show := true

# worker
var _thread: Thread
var _mutex := Mutex.new()
var _sem := Semaphore.new()
var _quit := false
var _queue: Array = []  ## [{key, rect, gen}] next first (worker pops the front)
var _done: Array = []  ## [{key, arrays, y, gen}]
var _w_fields: Array = []  ## worker-owned: [{rect, hf}]
var _w_sources_gen := -1
var _busy := false
var _holes: Dictionary = {}  ## 32 m chunk columns the 3-D sculpt surface replaces (View3DSculpt)
var built_count := 0  ## tiles meshed since the start (tests, the bar)
var last_build_ms := 0.0


func _init() -> void:
	name = "terrain"
	material = StandardMaterial3D.new()
	material.vertex_color_use_as_albedo = true
	material.roughness = 1.0
	material.cull_mode = BaseMaterial3D.CULL_DISABLED  # skirts and steep folds are seen from both sides


func _exit_tree() -> void:
	stop()


func stop() -> void:
	if _thread != null and _thread.is_started():
		_mutex.lock()
		_quit = true
		_mutex.unlock()
		_sem.post()
		_thread.wait_to_finish()
	_thread = null


## The island layers' ground files (main thread). Returns true when they changed (all tiles are dropped then).
func set_sources(list: Array, world_root: Rect2) -> bool:
	var same := root == world_root and list.size() == _sources.size()
	if same:
		for i in list.size():
			var a: Dictionary = list[i]
			var b: Dictionary = _sources[i]
			if a["path"] != b["path"] or a["rect"] != b["rect"] or a["stamp"] != b["stamp"]:
				same = false
				break
	if same:
		return false
	_sources = list.duplicate(true)
	root = world_root
	clear_tiles()
	_mutex.lock()
	_gen += 1
	_queue.clear()
	_mutex.unlock()
	_last_cam = Vector3(INF, INF, INF)
	return true


func has_sources() -> bool:
	return not _sources.is_empty()


func clear_tiles() -> void:
	for k in _tiles:
		(_tiles[k]["mi"] as Node).queue_free()
	_tiles.clear()
	_dirty_show = true


## True when the rect overlaps an island layer (else: open sea, no tile).
func has_data(r: Rect2) -> bool:
	for s: Dictionary in _sources:
		if (s["rect"] as Rect2).intersects(r):
			return true
	return false


## The 32 m chunk columns where the 3-D sculpt surface replaces the ground ({Vector2i(cx, cz): true}): the tiles over a changed column
## are made again without those quads.
func set_holes(h: Dictionary) -> void:
	var changed := {}
	for c in h:
		if not _holes.has(c):
			changed[c] = true
	for c in _holes:
		if not h.has(c):
			changed[c] = true
	if changed.is_empty():
		return
	_holes = h.duplicate()
	var c32 := TerrainTileMesh.HOLE_CHUNK
	for k in _tiles.keys():
		var r := TerrainLod.rect_of(root, k)
		if r.size.x / TerrainLod.QUADS > c32:
			continue
		for c: Vector2i in changed:
			if r.intersects(Rect2(Vector2(c) * c32, Vector2(c32, c32))):
				(_tiles[k]["mi"] as Node).queue_free()
				_tiles.erase(k)
				break
	_last_cam = Vector3(INF, INF, INF)
	_dirty_show = true


func holes_in(r: Rect2) -> Dictionary:
	var out := {}
	if _holes.is_empty() or r.size.x / TerrainLod.QUADS > TerrainTileMesh.HOLE_CHUNK:
		return out
	var c32 := TerrainTileMesh.HOLE_CHUNK
	for c: Vector2i in _holes:
		if r.intersects(Rect2(Vector2(c) * c32, Vector2(c32, c32))):
			out[c] = true
	return out


## The main thread's per-frame step. `cam` = the eye (world).
func update(cam: Vector3) -> void:
	_frame += 1
	if _sources.is_empty():
		return
	if _thread == null:
		_thread = Thread.new()
		_thread.start(_work)
	if cam.distance_to(_last_cam) > REPLAN_M:
		_last_cam = cam
		_plan(cam)
	_take_results()
	if _dirty_show:
		_dirty_show = false
		var shown := {}
		for k in TerrainLod.drawable(root, _wanted, func(key: Vector3i) -> bool: return _tiles.has(key)):
			shown[k] = true
		for k in _tiles:
			(_tiles[k]["mi"] as MeshInstance3D).visible = shown.has(k)


func _plan(cam: Vector3) -> void:
	_leaves = TerrainLod.select(root, cam, view_dist, has_data, _ground_near(cam))
	_wanted = TerrainLod.with_ancestors(_leaves, TerrainLod.levels_of(root))
	var need: Array = []
	for k: Vector3i in _wanted:
		if _tiles.has(k):
			_tiles[k]["used"] = _frame
		else:
			need.append(k)
	need.sort_custom(func(a: Vector3i, b: Vector3i) -> bool:
		if a.z != b.z:
			return a.z > b.z  # coarse first: the fallbacks arrive at once
		return TerrainLod.distance(TerrainLod.rect_of(root, a), cam) < TerrainLod.distance(TerrainLod.rect_of(root, b), cam))
	_mutex.lock()
	_queue.clear()
	for k: Vector3i in need:
		var kr := TerrainLod.rect_of(root, k)
		_queue.append({"key": k, "rect": kr, "gen": _gen, "holes": holes_in(kr)})
	var srcs := _sources.duplicate(true)
	_mutex.unlock()
	_send_sources(srcs)
	_sem.post()
	_evict()
	_dirty_show = true


var _pending_sources: Array = []
var _pending_sources_gen := -2


func _send_sources(srcs: Array) -> void:
	_mutex.lock()
	_pending_sources = srcs
	_pending_sources_gen = _gen
	_mutex.unlock()


## A typical ground height near the camera (from the built tile under it), for the LOD distance.
func _ground_near(cam: Vector3) -> float:
	var best := GroundColours.SEA
	var best_side := INF
	for k: Vector3i in _tiles:
		var r := TerrainLod.rect_of(root, k)
		if r.has_point(Vector2(cam.x, cam.z)) and r.size.x < best_side:
			best_side = r.size.x
			var y: Vector2 = _tiles[k]["y"]
			best = (y.x + y.y) * 0.5
	return best


func _take_results() -> void:
	_mutex.lock()
	var take := _done.slice(0, ADD_PER_FRAME)
	_done = _done.slice(ADD_PER_FRAME)
	var gen := _gen
	_mutex.unlock()
	for r: Dictionary in take:
		if int(r["gen"]) != gen or not _wanted.has(r["key"]) or _tiles.has(r["key"]):
			continue
		var mesh := ArrayMesh.new()
		mesh.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, r["arrays"])
		mesh.surface_set_material(0, material)
		var mi := MeshInstance3D.new()
		mi.mesh = mesh
		mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		mi.visible = false
		add_child(mi)
		_tiles[r["key"]] = {"mi": mi, "used": _frame, "y": r["y"]}
		_dirty_show = true


func _evict() -> void:
	if _tiles.size() <= MAX_TILES:
		return
	var old: Array = []
	for k in _tiles:
		if not _wanted.has(k):
			old.append(k)
	old.sort_custom(func(a, b) -> bool: return int(_tiles[a]["used"]) < int(_tiles[b]["used"]))
	var n := _tiles.size() - MAX_TILES
	for i in mini(n, old.size()):
		(_tiles[old[i]]["mi"] as Node).queue_free()
		_tiles.erase(old[i])


## Work left (tests, the bar): queued tiles + results not added yet + the one being built.
func pending() -> int:
	_mutex.lock()
	var n := _queue.size() + _done.size() + (1 if _busy else 0)
	_mutex.unlock()
	return n


## Heights held by the viewer's own fields (their resident pages, or whole small arrays): the 65 km check.
func resident_bytes() -> int:
	_mutex.lock()
	var n := 0
	for f: Dictionary in _w_fields:
		n += (f["hf"] as HeightField).resident_bytes()
	_mutex.unlock()
	return n


func tile_count() -> int:
	return _tiles.size()


func shown_count() -> int:
	var n := 0
	for k in _tiles:
		if (_tiles[k]["mi"] as MeshInstance3D).visible:
			n += 1
	return n


## Min / max ground height known under a world X/Z (from the finest tile there), or Vector2(NAN, NAN).
func y_range_at(w: Vector2) -> Vector2:
	var out := Vector2(NAN, NAN)
	var side := INF
	for k: Vector3i in _tiles:
		var r := TerrainLod.rect_of(root, k)
		if r.has_point(w) and r.size.x < side:
			side = r.size.x
			out = _tiles[k]["y"]
	return out


# --- worker thread ------------------------------------------------------------------------------------

func _work() -> void:
	while true:
		_sem.wait()
		while true:
			_mutex.lock()
			if _quit:
				_mutex.unlock()
				return
			if _pending_sources_gen != _w_sources_gen:
				_w_sources_gen = _pending_sources_gen
				var srcs := _pending_sources
				_mutex.unlock()
				_open_fields(srcs)
				_mutex.lock()
			if _queue.is_empty():
				_busy = false
				_mutex.unlock()
				break
			var job: Dictionary = _queue.pop_front()
			_busy = true
			_mutex.unlock()
			var t0 := Time.get_ticks_usec()
			var res := build_tile(job["rect"], _w_fields, job.get("holes", {}))
			_mutex.lock()
			_busy = false
			built_count += 1
			last_build_ms = (Time.get_ticks_usec() - t0) / 1000.0
			_done.append({"key": job["key"], "arrays": res["arrays"], "y": res["y"], "gen": job["gen"]})
			_mutex.unlock()


func _open_fields(srcs: Array) -> void:
	var list: Array = []
	for s: Dictionary in srcs:
		var hf := HeightField.open_npy(s["path"])
		if hf == null:
			continue
		hf.max_pages = PAGES
		hf.origin = s["origin"]
		hf.extent = s["extent"]
		list.append({"rect": s["rect"], "hf": hf})
	_mutex.lock()
	_w_fields = list
	_mutex.unlock()


## One tile's mesh arrays and its height range from fields [{rect, hf}] (heights in metres above sea; world y = + 1024). Static so
## a test can call it without a thread.
static func build_tile(r: Rect2, fields: Array, holes: Dictionary = {}) -> Dictionary:
	var n := TerrainLod.QUADS
	var pts := TerrainTileMesh.sample_points(r, n)
	var hs := PackedFloat32Array()
	hs.resize(pts.size())
	hs.fill(NAN)
	var step := r.size.x / n
	for f: Dictionary in fields:
		if not (f["rect"] as Rect2).grow(step * 2.0).intersects(r):
			continue
		var hf: HeightField = f["hf"]
		if step <= PAGE_SPACING_MAX or not hf.is_paged():
			for i in pts.size():
				if is_nan(hs[i]):
					var h := hf.height(pts[i])
					if not is_nan(h):
						hs[i] = h + GroundColours.SEA
		else:
			var many := hf.heights(pts)
			for i in pts.size():
				if is_nan(hs[i]) and not is_nan(many[i]):
					hs[i] = many[i] + GroundColours.SEA
	# past a layer's edge: its edge height carried on (the sea bed outside the square), not a wall down to NO_DATA_DEPTH
	for f: Dictionary in fields:
		var fr: Rect2 = f["rect"]
		if not fr.grow(step * 2.0).intersects(r):
			continue
		var hf: HeightField = f["hf"]
		var lo := fr.position + Vector2(0.01, 0.01)
		var hi := fr.end - Vector2(0.01, 0.01)
		var miss := PackedInt32Array()
		var at := PackedVector2Array()
		for i in pts.size():
			if is_nan(hs[i]):
				miss.append(i)
				at.append(pts[i].clamp(lo, hi))
		if miss.is_empty():
			break
		var got := hf.heights(at)
		for j in miss.size():
			if not is_nan(got[j]):
				hs[miss[j]] = minf(got[j], -2.0) + GroundColours.SEA  # never land outside the layer
	return {"arrays": TerrainTileMesh.build(r, n, hs, Callable(), holes), "y": TerrainTileMesh.y_range(hs, n)}
