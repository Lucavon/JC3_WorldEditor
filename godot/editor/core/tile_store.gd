class_name TileStore
extends RefCounted
## Sparse brush tiles of one channel of one island layer (docs/brush-design.md §2.1, §3.2): 256 x 256 samples at 2 m = one
## 512 m tile, sample (r, c) of tile (i, j) at layer origin + (512 i + 2 c, 512 j + 2 r), **row 0 = Z min** (the builder's
## convention, tools/re/terrain_sculpt.py). F32 tiles (sculpt deltas, m) save as `<i>_<j>.npy`, U8 tiles (paint weights) as
## `<i>_<j>.png`, in `layers/<layer dir>/<sub>/`. Tiles load lazily from that folder on first use; a stroke snapshots each
## tile before its first write (`begin_stroke` / `touch` / `end_stroke` → parts for TileStroke, `cancel_stroke` restores);
## Save writes only the tiles changed since the last save and deletes tiles that are all zero.
## The Document owns the stores (`doc.tiles`, key "<layer id>/<sub>"); `of()` finds or makes one, `save_all()` is the loader's hook.

enum Format { F32, U8 }

const TILE := 256  # samples per tile side
const STEP := 2.0  # m between samples
const TILE_M := 512.0  # m per tile side
const N := TILE * TILE

## A tile's samples changed (world rect, for redraws). Emitted per write; listeners coalesce per frame.
signal changed(rect: Rect2)

var format: Format = Format.F32
var dir := ""  ## absolute folder the tiles load from (and save to unless save() gets another one); "" = nothing on disk yet
var origin := Vector2.ZERO  ## world X/Z of the layer origin (tile (0, 0)'s corner); the channel keeps it current
var tiles: Dictionary = {}  # Vector2i -> PackedFloat32Array | PackedByteArray (loaded or created)
var _missing: Dictionary = {}  # Vector2i -> true: known not to exist (not on disk, or deleted)
var _unsaved: Dictionary = {}  # Vector2i -> true: changed since load / last save (incl. deletions)
var _before = null  # Dictionary Vector2i -> data | null during a stroke, else null

static var _zero_f32 := PackedFloat32Array()
static var _zero_u8 := PackedByteArray()


func _init(p_format: Format = Format.F32, p_dir: String = "") -> void:
	format = p_format
	dir = p_dir
	if _zero_f32.is_empty():
		_zero_f32.resize(N)
		_zero_u8.resize(N)


# --- registry on the document ----------------------------------------------------------------

## The store of `sub` ("sculpt", "paint/<paint layer id>") of island layer `layer`, made on first use. project_dir = the
## open project's folder (ctx.project.dir); "" = an unsaved project (nothing to load).
static func of(doc: Document, layer: String, sub: String, p_format: Format, project_dir: String) -> TileStore:
	var key := layer + "/" + sub
	if doc.tiles.has(key):
		return doc.tiles[key]
	var ldir := str(doc.meta.get("layer_dirs", {}).get(layer, ""))
	var d := "" if project_dir == "" or ldir == "" else project_dir.path_join("layers").path_join(ldir).path_join(sub)
	var st := TileStore.new(p_format, d)
	var e: Entity = doc.get_entity(layer)
	if e != null:
		st.origin = Document.xz(e.props.get("origin", [0, 0]))
	doc.tiles[key] = st
	return st


## Saves every store of the document into the project at `project_path` (the loader calls this from save_project).
static func save_all(doc: Document, project_path: String) -> Error:
	for key: String in doc.tiles:
		var layer := key.get_slice("/", 0)
		var ldir := str(doc.meta.get("layer_dirs", {}).get(layer, ""))
		if ldir == "" or not doc.has_entity(layer):
			continue
		var err: Error = (doc.tiles[key] as TileStore).save(project_path.path_join("layers").path_join(ldir).path_join(key.substr(layer.length() + 1)))
		if err != OK:
			return err
	return OK


# --- coordinates -----------------------------------------------------------------------------

## Global sample index (column, row) nearest to a world point, counted from the origin.
func node_of(w: Vector2) -> Vector2i:
	return Vector2i(roundi((w.x - origin.x) / STEP), roundi((w.y - origin.y) / STEP))


func world_of(n: Vector2i) -> Vector2:
	return origin + Vector2(n) * STEP


static func tile_of_node(n: Vector2i) -> Vector2i:
	return Vector2i(floori(n.x / float(TILE)), floori(n.y / float(TILE)))


func tile_rect(t: Vector2i) -> Rect2:
	return Rect2(origin + Vector2(t) * TILE_M, Vector2(TILE_M, TILE_M))


static func file_name(t: Vector2i, f: Format) -> String:
	return "%d_%d.%s" % [t.x, t.y, "npy" if f == Format.F32 else "png"]


# --- reading ---------------------------------------------------------------------------------

## The tile's samples (loaded on first use), or null when the tile does not exist (all samples 0).
func get_tile(t: Vector2i):
	if tiles.has(t):
		return tiles[t]
	if _missing.has(t) or t.x < 0 or t.y < 0:
		return null
	var data = _load(t)
	if data == null:
		_missing[t] = true
		return null
	tiles[t] = data
	return data


## One sample (0 where there is no tile).
func sample(n: Vector2i) -> float:
	var t := tile_of_node(n)
	var data = get_tile(t)
	if data == null:
		return 0.0
	var k := (n.y - t.y * TILE) * TILE + (n.x - t.x * TILE)
	return data[k] if format == Format.F32 else float(data[k])


## Keys of the tiles that exist (in memory or on disk), sorted.
func keys() -> Array:
	var out := {}
	for t in tiles:
		out[t] = true
	if dir != "" and DirAccess.dir_exists_absolute(dir):
		var ext := "npy" if format == Format.F32 else "png"
		for f: String in DirAccess.get_files_at(dir):
			var m := RegEx.create_from_string("^(\\d+)_(\\d+)\\." + ext + "$").search(f)
			if m != null:
				var t := Vector2i(int(m.get_string(1)), int(m.get_string(2)))
				if not _missing.has(t):
					out[t] = true
	var ks := out.keys()
	ks.sort_custom(func(a: Vector2i, b: Vector2i) -> bool: return a.y < b.y or (a.y == b.y and a.x < b.x))
	return ks


# --- writing (channels, during a stroke) -----------------------------------------------------

func begin_stroke() -> void:
	_before = {}


func in_stroke() -> bool:
	return _before != null


## The stroke's snapshots so far {tile: samples before its first write | null}; {} outside a stroke (LT-5: a store first seen mid-stroke).
func stroke_before() -> Dictionary:
	return {} if _before == null else (_before as Dictionary)


## The tile's samples for writing: snapshotted before the first write of the stroke, created as zeros when absent. The
## channel modifies the returned array and hands it back with put() (packed arrays are values in GDScript).
func touch(t: Vector2i):
	var data = get_tile(t)
	if _before != null and not (_before as Dictionary).has(t):
		_before[t] = null if data == null else data.duplicate()  # packed arrays are shared references in Godot 4
	if data == null:
		data = _zero_f32.duplicate() if format == Format.F32 else _zero_u8.duplicate()
	return data


func put(t: Vector2i, data, rect: Rect2 = Rect2()) -> void:
	tiles[t] = data
	_missing.erase(t)
	_unsaved[t] = true
	changed.emit(rect if rect.has_area() else tile_rect(t))


## The stroke's parts [[tile, before bytes | null, after bytes | null], ...] (unchanged tiles left out); ends the stroke.
func end_stroke() -> Array:
	var parts: Array = []
	if _before == null:
		return parts
	for t: Vector2i in _before:
		var b = _before[t]
		var a = tiles.get(t)
		if b == null and a != null and is_zero(a):  # touched only (erased where nothing was): as absent as before, no undo step
			tiles.erase(t)
			_missing[t] = true
			continue
		var bb = null if b == null else _bytes(b)
		var ab = null if a == null else _bytes(a)
		if bb != ab:
			parts.append([t, bb, ab])
	_before = null
	return parts


## Esc during a stroke: every touched tile goes back to its snapshot.
func cancel_stroke() -> void:
	if _before == null:
		return
	var snap: Dictionary = _before
	_before = null
	for t: Vector2i in snap:
		set_raw(t, null if snap[t] == null else _bytes(snap[t]))


## Undo/redo: the tile's raw bytes (little-endian float32 or u8 samples), or null = no tile. `changed` tells the area that is another one now: nothing
## when a stroke is committed (its dabs wrote and told it all already).
func set_raw(t: Vector2i, bytes) -> void:
	var had = get_tile(t)
	var now: PackedByteArray = _bytes(_zero_f32 if format == Format.F32 else _zero_u8) if bytes == null else bytes
	var area := _differs(t, _bytes(had) if had != null else _bytes(_zero_f32 if format == Format.F32 else _zero_u8), now)
	if (had == null) == (bytes == null) and not area.has_area():
		return
	if bytes == null:
		tiles.erase(t)
		_missing[t] = true
	else:
		tiles[t] = now.to_float32_array() if format == Format.F32 else now.duplicate()
		_missing.erase(t)
	_unsaved[t] = true
	changed.emit(area if area.has_area() else tile_rect(t))


## The world rect round the samples of tile `t` that differ (each reaches one step to its neighbours); no area = none does.
func _differs(t: Vector2i, a: PackedByteArray, b: PackedByteArray) -> Rect2:
	if a == b:
		return Rect2()
	var w := a.size() / TILE  # bytes in a row
	var r0 := -1
	var r1 := -1
	var c0 := w
	var c1 := -1
	for r in TILE:
		var ra := a.slice(r * w, (r + 1) * w)
		var rb := b.slice(r * w, (r + 1) * w)
		if ra == rb:
			continue
		r0 = r if r0 < 0 else r0
		r1 = r
		for c in c0:
			if ra[c] != rb[c]:
				c0 = c
				break
		for c in range(w - 1, c1, -1):
			if ra[c] != rb[c]:
				c1 = c
				break
	var bytes := w / TILE
	var n0 := t * TILE + Vector2i(c0 / bytes, r0) - Vector2i.ONE
	var n1 := t * TILE + Vector2i(c1 / bytes, r1) + Vector2i.ONE
	return Rect2(origin + Vector2(n0) * STEP, Vector2(n1 - n0) * STEP)


func _bytes(data) -> PackedByteArray:
	return (data as PackedFloat32Array).to_byte_array() if format == Format.F32 else (data as PackedByteArray).duplicate()


func is_zero(data) -> bool:
	return data == (_zero_f32 if format == Format.F32 else _zero_u8)


func unsaved() -> Array:
	return _unsaved.keys()


# --- files -----------------------------------------------------------------------------------

## Writes the changed tiles into `to` (default: dir) and deletes the files of absent or all-zero tiles. Saving into another
## folder (Save as) first loads every tile of the old one, then writes them all.
func save(to: String = "") -> Error:
	if to == "":
		to = dir
	if to == "":
		return ERR_UNCONFIGURED
	var todo: Array = _unsaved.keys()
	if to.simplify_path() != dir.simplify_path():
		for t: Vector2i in keys():
			get_tile(t)
		todo = tiles.keys() + _missing.keys()
		dir = to
	for t: Vector2i in todo:
		var p := to.path_join(file_name(t, format))
		var data = tiles.get(t)
		if data == null or is_zero(data):
			if FileAccess.file_exists(p):
				DirAccess.remove_absolute(p)
			tiles.erase(t)
			_missing[t] = true
			continue
		DirAccess.make_dir_recursive_absolute(to)
		var err := _write(p, data)
		if err != OK:
			return err
	_unsaved.clear()
	return OK


func _load(t: Vector2i):
	if dir == "":
		return null
	var p := dir.path_join(file_name(t, format))
	if not FileAccess.file_exists(p):
		return null
	if format == Format.F32:
		var hf := HeightField.load_npy(p)
		if hf == null or hf.rows != TILE or hf.cols != TILE:
			push_error("%s: not a %d x %d float32 .npy, ignored" % [p, TILE, TILE])
			return null
		return hf.data
	var img := Image.load_from_file(p)
	if img == null or img.get_width() != TILE or img.get_height() != TILE:
		push_error("%s: not a %d x %d greyscale PNG, ignored" % [p, TILE, TILE])
		return null
	img.convert(Image.FORMAT_L8)
	return img.get_data()


## Writes one tile's samples to `p` in this store's file format (LT-5: the live paint mirror), without touching the store's own folder.
func write_tile_to(p: String, data) -> Error:
	return _write(p, data)


func _write(p: String, data) -> Error:
	if format == Format.U8:
		return Image.create_from_data(TILE, TILE, false, Image.FORMAT_L8, data).save_png(p)
	var f := FileAccess.open(p, FileAccess.WRITE)
	if f == null:
		return FileAccess.get_open_error()
	f.store_buffer(npy_header_f32(TILE, TILE))
	f.store_buffer((data as PackedFloat32Array).to_byte_array())
	f.close()
	return OK


## numpy format 1.0 header of a little-endian float32 C-order (rows, cols) array (header padded to 64 bytes, as numpy).
static func npy_header_f32(rows: int, cols: int) -> PackedByteArray:
	var h := "{'descr': '<f4', 'fortran_order': False, 'shape': (%d, %d), }" % [rows, cols]
	var total := 10 + h.length() + 1
	h += " ".repeat((64 - total % 64) % 64) + "\n"
	var out := PackedByteArray([0x93])
	out.append_array("NUMPY".to_ascii_buffer())
	out.append_array(PackedByteArray([1, 0, h.length() & 0xff, h.length() >> 8]))
	out.append_array(h.to_ascii_buffer())
	return out
