class_name VanillaIndex
extends RefCounted
## VX: the vanilla world's editable objects (props, lights, effects, decals, sounds, AO volumes, static buildings) near the
## view, without loading 2 M objects. Reads the 512 m tiles of tools/editor/vanilla_index.py (build/cache/vanilla_index/:
## manifest.json + <tx>_<tz>.bin, column-major, format in the script's docstring); making them is the builder's job
## (command() = the BuildRunner job, ~3 s, a no-op when up to date). Tiles load lazily on worker threads, least recently used
## ones are dropped (MAX_TILES / MAX_RECORDS). Queries answer from the loaded tiles and request the missing ones; poll() (main
## thread, e.g. from the map layer's draw) takes in finished loads and emits tiles_loaded.
## A record: {pos: Vector3 world, category, class, location (index file), target ("<loc>:<oid48 hex>" or "<loc>:mdicnl|mdicfl:<i>",
## the `edit` entity's target), model (.lod path or ""), model_hash, twin (near-detail twin of a far shell), src, oid, tile, i}.

signal tiles_loaded(names: Array)

const MAX_TILES := 96
const MAX_RECORDS := 1500000
const SRC_BLO := 0
const SRC_MDICNL := 1
const SRC_MDICFL := 2
const FLAG_TWIN := 1

var dir := ""  # the index folder (default_dir() when empty)
var tile_m := 512.0
var world_min := -16384.0
var categories: Array = []  # [{id, label, default}] in draw order
var classes: Array = []  # [{id, name, category}]
var locations: Array = []  # [{file, key, source}]
var models: Dictionary = {}  # "%08x" -> .lod path
var counts: Dictionary = {}  # tile name -> records (tiles that exist)
var total := 0
var error := ""

var _cat_of_class := PackedInt32Array()  # class id -> categories index
var _header := 32
var _tiles: Dictionary = {}  # name -> {x, z, y, cls, loc, oid, model, bits: Packed*Array, xz: PackedVector2Array, n, used}
var _loading: Dictionary = {}  # name -> WorkerThreadPool task id
var _loaded: Array = []  # [name, tile dict or null] from the workers
var _failed: Dictionary = {}  # tile names whose file did not load: not requested again until load_manifest / clear_tiles
var _loc_index: Dictionary = {}  # location file (lower case) -> locations index
var _mutex := Mutex.new()
var _clock := 0
var _records := 0
var _shut := false  # shutdown() ran: no new worker tasks


static func workspace() -> String:
	return ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()


static func default_dir() -> String:
	return workspace().path_join("build/cache/vanilla_index")


## The builder command that makes / refreshes the index (for a BuildRunner job): python + args.
static func command(out_dir: String = "") -> PackedStringArray:
	var a := PackedStringArray([workspace().path_join("tools/editor/vanilla_index.py"), "tiles", "--json"])
	if out_dir != "":
		a.append_array(["--out", out_dir])
	return a


func _init(index_dir: String = "") -> void:
	dir = index_dir


func _notification(what: int) -> void:
	if what == NOTIFICATION_PREDELETE:  # too late at engine exit (the pool may be gone): owners call shutdown() first, then
		for id: int in _loading.values():  # nothing is left here (no method calls on self in PREDELETE)
			WorkerThreadPool.wait_for_task_completion(id)


## Waits for every tile load still running on the WorkerThreadPool and starts no new one (request() then only reports). Call it
## before the engine quits (the shell's tree_exiting, a test's teardown): waiting in PREDELETE after the pool shut down crashed
## Godot at exit. Safe to call twice; loaded tiles stay usable.
func shutdown() -> void:
	_shut = true
	for id: int in _loading.values():
		WorkerThreadPool.wait_for_task_completion(id)
	_loading.clear()
	_mutex.lock()
	_loaded.clear()
	_mutex.unlock()


func is_shut_down() -> bool:
	return _shut


func _dir() -> String:
	return dir if dir != "" else default_dir()


## Reads manifest.json. False (error says why) when the index was not made yet or is unreadable.
func load_manifest() -> bool:
	var p := _dir().path_join("manifest.json")
	if not FileAccess.file_exists(p):
		error = "no vanilla index yet (%s)" % p
		return false
	var m = JSON.parse_string(FileAccess.get_file_as_string(p))
	if not (m is Dictionary) or str(m.get("format", "")) != "jc3-vanilla-index":
		error = "unreadable vanilla index manifest"
		return false
	tile_m = float(m.get("tile_m", 512.0))
	world_min = float(m.get("world_min", -16384.0))
	_header = int(m.get("header_bytes", 32))
	categories = m.get("categories", [])
	classes = m.get("classes", [])
	locations = m.get("locations", [])
	models = m.get("models", {})
	counts = m.get("tiles", {})
	total = int(m.get("total", 0))
	_cat_of_class.resize(classes.size())
	var cat_ix := {}
	for i in categories.size():
		cat_ix[str(categories[i]["id"])] = i
	for c: Dictionary in classes:
		_cat_of_class[int(c["id"])] = int(cat_ix.get(str(c["category"]), 0))
	_loc_index.clear()
	for i in locations.size():
		_loc_index[str(locations[i]["file"]).to_lower()] = i
	clear_tiles()
	error = ""
	return true


func is_ready() -> bool:
	return not classes.is_empty()


## Category ids shown by default (manifest `default`), as a set for the cats filters below.
func default_categories() -> Dictionary:
	var out := {}
	for c: Dictionary in categories:
		if bool(c.get("default", false)):
			out[str(c["id"])] = true
	return out


# --- tiles -------------------------------------------------------------------------------------

## Tile (tx, tz) of a world X/Z point (not clamped; every indexed object lies inside the 32 km map today).
func tile_of(w: Vector2) -> Vector2i:
	return Vector2i(floori((w.x - world_min) / tile_m), floori((w.y - world_min) / tile_m))


static func tile_name(t: Vector2i) -> String:
	return "%d_%d" % [t.x, t.y]


func tile_rect(t: Vector2i) -> Rect2:
	return Rect2(world_min + t.x * tile_m, world_min + t.y * tile_m, tile_m, tile_m)


## Names of the existing tiles a world rect touches (tiles without objects have no file and are skipped).
func tiles_in(r: Rect2) -> Array:
	var out: Array = []
	var a := tile_of(r.position)
	var b := tile_of(r.end)
	for tx in range(a.x, b.x + 1):
		for tz in range(a.y, b.y + 1):
			var n := tile_name(Vector2i(tx, tz))
			if counts.has(n):
				out.append(n)
	return out


func is_loaded(name: String) -> bool:
	return _tiles.has(name)


func pending() -> int:
	return _loading.size()


## Tiles whose file failed to load (skipped until load_manifest() / clear_tiles()).
func failed_count() -> int:
	return _failed.size()


func loaded_count() -> int:
	return _tiles.size()


## Starts loading the tiles of a rect that are neither loaded nor loading; true when all of them are loaded already.
func request(r: Rect2) -> bool:
	var all := true
	for n: String in tiles_in(r):
		if _tiles.has(n):
			_tiles[n]["used"] = _tick()
			continue
		if _failed.has(n):
			continue
		all = false
		if not _loading.has(n) and not _shut:
			_loading[n] = WorkerThreadPool.add_task(_load_worker.bind(n, _dir().path_join(n + ".bin")))
	return all


## Takes in the tiles the workers finished (main thread). Returns their names (also emitted as tiles_loaded).
func poll() -> Array:
	_mutex.lock()
	var done := _loaded
	_loaded = []
	_mutex.unlock()
	var names: Array = []
	for kv: Array in done:
		var id = _loading.get(kv[0])
		if id != null:
			WorkerThreadPool.wait_for_task_completion(id)
			_loading.erase(kv[0])
		if kv[1] == null:
			_failed[kv[0]] = true
			continue
		var t: Dictionary = kv[1]
		t["used"] = _tick()
		_tiles[kv[0]] = t
		_records += int(t["n"])
		names.append(kv[0])
	if not names.is_empty():
		_evict(names)
		tiles_loaded.emit(names)
	return names


## Loads one tile on the calling thread (tests, a single nearest() click); true when it is loaded afterwards.
func load_now(name: String) -> bool:
	if _tiles.has(name):
		return true
	if not counts.has(name) or _failed.has(name):
		return false
	var t := read_tile(_dir().path_join(name + ".bin"), _header)
	if t.is_empty():
		_failed[name] = true
		return false
	t["used"] = _tick()
	_tiles[name] = t
	_records += int(t["n"])
	_evict([name])
	return true


func clear_tiles() -> void:
	for id: int in _loading.values():
		WorkerThreadPool.wait_for_task_completion(id)
	_loading.clear()
	_mutex.lock()
	_loaded.clear()
	_mutex.unlock()
	_tiles.clear()
	_failed.clear()
	_records = 0


## Raw columns of a loaded tile for fast drawing ({} when not loaded): x, z, y (PackedFloat32Array), cls, loc, model, bits
## (PackedInt32Array), oid (PackedInt64Array), xz (PackedVector2Array), n.
func tile_columns(name: String) -> Dictionary:
	var t = _tiles.get(name)
	if t == null:
		return {}
	t["used"] = _tick()
	return t


## Categories index (into `categories`) of a class id.
func category_index(cls: int) -> int:
	return _cat_of_class[cls] if cls >= 0 and cls < _cat_of_class.size() else 0


## Parses one tile file: {} when missing or malformed. Static so workers run it without touching the instance.
static func read_tile(path: String, header: int = 32) -> Dictionary:
	var f := FileAccess.open(path, FileAccess.READ)
	if f == null:
		return {}
	var d := f.get_buffer(f.get_length())
	if d.size() < header or d.slice(0, 4).get_string_from_ascii() != "VXT1":
		return {}
	var n := d.decode_u32(4)
	if d.size() != header + n * 36:
		return {}
	var p := header
	var t := {"n": n, "tx": d.decode_s32(8), "tz": d.decode_s32(12)}
	for col: Array in [["x", 4], ["z", 4], ["y", 4], ["cls", 4], ["loc", 4], ["oid", 8], ["model", 4], ["bits", 4]]:
		var b := d.slice(p, p + n * int(col[1]))
		match str(col[0]):
			"x", "z", "y":
				t[col[0]] = b.to_float32_array()
			"oid":
				t[col[0]] = b.to_int64_array()
			_:
				t[col[0]] = b.to_int32_array()
		p += n * int(col[1])
	var xz := PackedVector2Array()
	xz.resize(n)
	var xs: PackedFloat32Array = t["x"]
	var zs: PackedFloat32Array = t["z"]
	for i in n:
		xz[i] = Vector2(xs[i], zs[i])
	t["xz"] = xz
	return t


func _load_worker(name: String, path: String) -> void:
	var t := read_tile(path, _header)
	_mutex.lock()
	_loaded.append([name, null if t.is_empty() else t])
	_mutex.unlock()


func _tick() -> int:
	_clock += 1
	return _clock


func _evict(keep: Array) -> void:
	if _tiles.size() <= MAX_TILES and _records <= MAX_RECORDS:
		return
	var keys := _tiles.keys()
	keys.sort_custom(func(a, b): return int(_tiles[a]["used"]) < int(_tiles[b]["used"]))
	for k: String in keys:
		if _tiles.size() <= MAX_TILES and _records <= MAX_RECORDS:
			break
		if k in keep:
			continue
		_records -= int(_tiles[k]["n"])
		_tiles.erase(k)


# --- queries -----------------------------------------------------------------------------------

## Records of the loaded tiles inside a world rect (X/Z), at most `limit`; cats = {category id: true} (empty = all). Requests
## the rect's missing tiles, so a later call (after poll()) answers more.
func objects_in(r: Rect2, cats: Dictionary = {}, limit: int = 20000) -> Array:
	request(r)
	var out: Array = []
	var allow := _cat_mask(cats)
	for n: String in tiles_in(r):
		var t = _tiles.get(n)
		if t == null:
			continue
		var xz: PackedVector2Array = t["xz"]
		var cls: PackedInt32Array = t["cls"]
		for i in int(t["n"]):
			if allow[_cat_of_class[cls[i]]] and r.has_point(xz[i]):
				out.append(_record(n, t, i))
				if out.size() >= limit:
					return out
	return out


## The record nearest to world X/Z within max_m (horizontal), or {} (also when its tiles are not loaded yet: they are
## requested; load = true loads them on this thread first).
func nearest(w: Vector2, max_m: float, cats: Dictionary = {}, load: bool = false) -> Dictionary:
	var r := Rect2(w - Vector2(max_m, max_m), Vector2(max_m, max_m) * 2.0)
	if load:
		for n: String in tiles_in(r):
			load_now(n)
	else:
		request(r)
	var allow := _cat_mask(cats)
	var best := max_m * max_m
	var hit := {}
	for n: String in tiles_in(r):
		var t = _tiles.get(n)
		if t == null:
			continue
		var xz: PackedVector2Array = t["xz"]
		var cls: PackedInt32Array = t["cls"]
		for i in int(t["n"]):
			var d2 := xz[i].distance_squared_to(w)
			if d2 <= best and allow[_cat_of_class[cls[i]]]:
				best = d2
				hit = {"tile": n, "i": i}
	return _record(hit["tile"], _tiles[hit["tile"]], hit["i"]) if not hit.is_empty() else {}


## The record of a target string ("<loc>:<oid48 hex>" / "<loc>:mdicnl|mdicfl:<i>") among the loaded tiles ({} when not
## loaded or unknown).
func find_loaded(target: String) -> Dictionary:
	var p := parse_target(target)
	return find_id(str(p["loc"]), int(p["src"]), int(p["oid"])) if not p.is_empty() else {}


## The record of (location file, src, oid) among the loaded tiles ({} when not loaded or unknown); oid = objectid48 for
## .blo objects (the DLL's pick reply, parsed as hex), the instance index for statics. Compares packed columns only.
func find_id(loc_file: String, src: int, oid: int) -> Dictionary:
	var li := int(_loc_index.get(loc_file.to_lower(), -1))
	if li < 0:
		return {}
	for n: String in _tiles:
		var t: Dictionary = _tiles[n]
		var oids: PackedInt64Array = t["oid"]
		var i := oids.find(oid)
		while i >= 0:
			if (t["loc"] as PackedInt32Array)[i] == li and ((t["bits"] as PackedInt32Array)[i] & 0xFF) == src:
				return _record(n, t, i)
			i = oids.find(oid, i + 1)
	return {}


## {loc, src, oid} of a target string, {} when it is none of the two forms.
static func parse_target(target: String) -> Dictionary:
	var parts := target.rsplit(":", true, 2)
	if parts.size() == 3 and (parts[1] == "mdicnl" or parts[1] == "mdicfl") and parts[2].is_valid_int():
		return {"loc": parts[0], "src": SRC_MDICNL if parts[1] == "mdicnl" else SRC_MDICFL, "oid": int(parts[2])}
	var c := target.rfind(":")
	if c <= 0 or not target.substr(c + 1).is_valid_hex_number() or target.length() - c - 1 > 12:
		return {}
	return {"loc": target.substr(0, c), "src": SRC_BLO, "oid": target.substr(c + 1).hex_to_int()}


## The merger's target string of row i of a tile.
func target_at(t: Dictionary, i: int) -> String:
	var loc := str(locations[(t["loc"] as PackedInt32Array)[i]]["file"])
	var src := (t["bits"] as PackedInt32Array)[i] & 0xFF
	var oid: int = (t["oid"] as PackedInt64Array)[i]
	return target_string(loc, src, oid)


static func target_string(loc: String, src: int, oid: int) -> String:
	if src == SRC_BLO:
		return "%s:%012x" % [loc, oid]
	return "%s:%s:%d" % [loc, "mdicnl" if src == SRC_MDICNL else "mdicfl", oid]


func _cat_mask(cats: Dictionary) -> Array:
	var allow: Array = []
	for c: Dictionary in categories:
		allow.append(cats.is_empty() or cats.has(str(c["id"])))
	if allow.is_empty():
		allow.append(true)
	return allow


func _record(name: String, t: Dictionary, i: int) -> Dictionary:
	var cls := (t["cls"] as PackedInt32Array)[i]
	var bits := (t["bits"] as PackedInt32Array)[i]
	var mh := "%08x" % ((t["model"] as PackedInt32Array)[i] & 0xFFFFFFFF)
	var c: Dictionary = classes[cls] if cls < classes.size() else {"name": "?", "category": "?"}
	return {"pos": Vector3((t["x"] as PackedFloat32Array)[i], (t["y"] as PackedFloat32Array)[i], (t["z"] as PackedFloat32Array)[i]),
		"category": str(c["category"]), "class": str(c["name"]),
		"location": str(locations[(t["loc"] as PackedInt32Array)[i]]["file"]), "target": target_at(t, i),
		"model": str(models.get(mh, "")), "model_hash": mh, "twin": ((bits >> 8) & FLAG_TWIN) != 0, "src": bits & 0xFF,
		"oid": (t["oid"] as PackedInt64Array)[i], "tile": name, "i": i}
