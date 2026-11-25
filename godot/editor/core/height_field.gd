class_name HeightField
extends RefCounted
## Ground heights for placement (E3): the baked heightmap of the project's last build (`<build out>/work/heightmap/heightmap.npy`,
## or `<out>/layers/<layer dir>/work/...` for a project with several island layers; float32, metres above sea level, row 0 at
## the layer's far +Z edge, column 0 at its origin X; pads and road corridors are already baked in). Before the first build:
## `<build out>/editor/<layer id>_ground.npy` (heightsrc.py export: heightmap or base shape + sculpt, no pads / roads). With
## neither every height is unknown (NAN) and placement falls back to sea level.
##
## Size: a file up to WHOLE_MAX_BYTES is read whole (one island cell is 17 MB). A bigger one (Europe: 16 x 16 cells = 4.3 GB) is never
## loaded: the field keeps the file's path and header and reads PAGE x PAGE blocks (16 KiB) when a height is asked for, keeping the
## last MAX_PAGES of them (64 MB). So opening a 65 km project costs a header read and RAM follows what the map and the checks touch.
## heights() answers many scattered points (a lake's 549 checks) without pages: it reads just the four samples of each point.

const SEA := 1024.0  # world y of sea level
const WHOLE_MAX_BYTES := 32 * 1048576  ## a heightmap above this is read in pages
const PAGE := 64  ## samples per page side (128 m at 2 m): a first touch is 64 row reads
const MAX_PAGES := 4096  ## resident pages (4096 x 16 KiB = 64 MB)
const RECHECK_MS := 1000  ## a paged field looks at its file's stamp at most this often

var origin := Vector2.ZERO  # world X/Z of the layer origin
var extent := Vector2(4096, 4096)  # m covered from the origin (+X, +Z)
var rows := 0
var cols := 0
var data := PackedFloat32Array()  ## the whole array (empty for a paged field: use height())

var max_pages := MAX_PAGES  ## resident pages of a paged field (a test lowers it)
var _path := ""  ## a paged field: the .npy it reads (else "")
var _offset := 0  ## byte offset of its first sample
var _stamp := ""  ## modified time + length when the header was read: a rebuilt file drops the pages
var _checked := -RECHECK_MS  ## msec of the last look at the file's stamp (_rebuilt looks at most once a second)
var _pages: Dictionary = {}  # page key -> PackedFloat32Array (PAGE², row stride PAGE; an empty one = unreadable); oldest first
var _reads := 0  ## pages read from the file (tests, the driver's numbers)

static var _cache: Dictionary = {}  # npy path -> HeightField (null when unreadable)
static var whole_max_bytes := WHOLE_MAX_BYTES  ## what for_layer reads whole (a test lowers it to take a small file through the paged path)
static var generation := 0  ## counts the times the ground may have changed under the cache (cleared, or a build replaced the file): checks made on it are stale


## The field of a layer, or null without a build. `build_dir` = the project's build directory (manifest.json's folder).
static func for_layer(doc: Document, layer: String, build_dir: String) -> HeightField:
	var e: Entity = doc.get_entity(layer)
	var p := path_of_layer(doc, layer, build_dir)
	if e != null and p != "":
		if not _cache.has(p):
			_cache[p] = open_npy(p)
		var hf: HeightField = _cache[p]
		if hf != null and hf.is_paged() and hf._rebuilt():  # a new build replaced the file: read its header again, drop the old pages
			hf = open_npy(p)
			_cache[p] = hf
			generation += 1
		if hf == null:
			return null
		hf.origin = Document.xz(e.props.get("origin", [0, 0]))
		hf.extent = Placement.layer_cells(doc, layer) * Placement.CELL
		return hf
	return null


## The .npy a layer's ground is read from ("" = none yet): the last build's baked heightmap, else the pre-build export. S3D-V: the 3D view
## opens its own paged field on the same file (its worker thread must not share this cache).
static func path_of_layer(doc: Document, layer: String, build_dir: String) -> String:
	if doc.get_entity(layer) == null or build_dir == "":
		return ""
	var dir := str(doc.meta.get("layer_dirs", {}).get(layer, ""))
	var paths: Array = [build_dir.path_join("layers").path_join(dir).path_join("work/heightmap/heightmap.npy"),
		build_dir.path_join("work/heightmap/heightmap.npy")]
	if dir == "":
		paths.pop_front()
	# before the first build: the island's ground from its heightmap or base shape + sculpt (heightsrc.py export, run by the
	# map backdrop), so curves and placed things get real heights on a fresh island (BUGFIX-A)
	paths.append(build_dir.path_join("editor").path_join(layer + "_ground.npy"))
	for p: String in paths:
		if FileAccess.file_exists(p):
			return p
	return ""


static func clear_cache() -> void:
	_cache.clear()
	generation += 1


## The header of a 2-D little-endian float32 .npy (numpy format 1.0 / 2.0, C order): {rows, cols, offset}, or {} when it is not one.
static func _header(f: FileAccess) -> Dictionary:
	var magic := f.get_buffer(6)
	if magic.size() < 6 or magic[0] != 0x93 or magic.slice(1).get_string_from_ascii() != "NUMPY":
		return {}
	var major := f.get_8()
	f.get_8()
	var hlen := f.get_16() if major == 1 else f.get_32()
	var header := f.get_buffer(hlen).get_string_from_ascii()
	if header.find("'<f4'") < 0 or header.find("'fortran_order': False") < 0:
		return {}
	var m := RegEx.create_from_string("'shape':\\s*\\((\\d+),\\s*(\\d+)\\)").search(header)
	if m == null:
		return {}
	return {"rows": int(m.get_string(1)), "cols": int(m.get_string(2)), "offset": int(f.get_position())}


## A 2-D little-endian float32 .npy (numpy format 1.0 / 2.0, C order) read whole into `data`, else null. For small files and for
## the callers that need the array (sculpt tiles, stamps, shape previews); a layer's ground goes through open_npy.
static func load_npy(path: String) -> HeightField:
	var f := FileAccess.open(path, FileAccess.READ)
	if f == null:
		return null
	var h := _header(f)
	if h.is_empty():
		return null
	var hf := HeightField.new()
	hf.rows = int(h["rows"])
	hf.cols = int(h["cols"])
	hf.data = f.get_buffer(hf.rows * hf.cols * 4).to_float32_array()
	if hf.data.size() != hf.rows * hf.cols or hf.rows < 2 or hf.cols < 2:
		return null
	return hf


## The field of a layer's .npy: whole when it is small, else paged (nothing but the header is read now). Null when unreadable.
static func open_npy(path: String, whole_max: int = -1) -> HeightField:
	var f := FileAccess.open(path, FileAccess.READ)
	if f == null:
		return null
	var h := _header(f)
	f.close()
	if h.is_empty() or int(h["rows"]) < 2 or int(h["cols"]) < 2:
		return null
	if int(h["rows"]) * int(h["cols"]) * 4 <= (whole_max if whole_max >= 0 else whole_max_bytes):
		return load_npy(path)
	var hf := HeightField.new()
	hf.rows = int(h["rows"])
	hf.cols = int(h["cols"])
	hf._path = path
	hf._offset = int(h["offset"])
	hf._stamp = _stamp_of(path)
	return hf


static func _stamp_of(path: String) -> String:
	var f := FileAccess.open(path, FileAccess.READ)
	var n := f.get_length() if f != null else -1
	return "%d/%d" % [FileAccess.get_modified_time(path), n]


## True when the file is not the one the header was read from (checked at most once a second).
func _rebuilt() -> bool:
	var now := Time.get_ticks_msec()
	if now - _checked < RECHECK_MS:
		return false
	_checked = now
	return _stamp_of(_path) != _stamp


func is_paged() -> bool:
	return _path != ""


## Bytes of heights held now: the whole array, or the resident pages.
func resident_bytes() -> int:
	return _pages.size() * PAGE * PAGE * 4 if _path != "" else data.size() * 4


## Ground height in metres above sea level at a world X/Z (bilinear), NAN outside the field.
func height(w: Vector2) -> float:
	var l := w - origin
	if l.x < 0 or l.y < 0 or l.x > extent.x or l.y > extent.y:
		return NAN
	var c := l.x / extent.x * (cols - 1)
	var r := (extent.y - l.y) / extent.y * (rows - 1)
	var c0 := mini(int(c), cols - 2)
	var r0 := mini(int(r), rows - 2)
	var fc := c - c0
	var fr := r - r0
	var a: float
	var b: float
	var d: float
	var e: float
	if _path == "":
		var i := r0 * cols + c0
		a = data[i]
		b = data[i + 1]
		d = data[i + cols]
		e = data[i + cols + 1]
	else:
		var pr := r0 / PAGE
		var pc := c0 / PAGE
		var lr := r0 - pr * PAGE
		var lc := c0 - pc * PAGE
		if lr < PAGE - 1 and lc < PAGE - 1:  # the four samples share a page (127 of 128 positions)
			var pg := _page(pr, pc)
			if pg.is_empty():
				return NAN
			var k := lr * PAGE + lc
			a = pg[k]
			b = pg[k + 1]
			d = pg[k + PAGE]
			e = pg[k + PAGE + 1]
		else:
			a = _sample(r0, c0)
			b = _sample(r0, c0 + 1)
			d = _sample(r0 + 1, c0)
			e = _sample(r0 + 1, c0 + 1)
			if is_nan(a + b + d + e):
				return NAN
	return lerpf(lerpf(a, b, fc), lerpf(d, e, fc), fr)


## Ground heights at many world X / Z points (NAN outside the field): the numbers height() gives one by one. A paged field reads, for
## each point not already in a resident page, only its four samples (two short reads through one open file), not a page: a lake's rim
## and grid points are far apart, and a page per point would read 16 KiB to use 16 bytes.
func heights(pts: PackedVector2Array) -> PackedFloat64Array:
	var out := PackedFloat64Array()
	out.resize(pts.size())
	var f: FileAccess = null
	for i in pts.size():
		if _path == "":
			out[i] = height(pts[i])
			continue
		var l := pts[i] - origin
		if l.x < 0 or l.y < 0 or l.x > extent.x or l.y > extent.y:
			out[i] = NAN
			continue
		var c := l.x / extent.x * (cols - 1)
		var r := (extent.y - l.y) / extent.y * (rows - 1)
		var c0 := mini(int(c), cols - 2)
		var r0 := mini(int(r), rows - 2)
		var pr := r0 / PAGE
		var pc := c0 / PAGE
		if _pages.has(pr * 65536 + pc) and r0 - pr * PAGE < PAGE - 1 and c0 - pc * PAGE < PAGE - 1:
			out[i] = height(pts[i])  # a resident page answers
			continue
		if f == null:
			f = FileAccess.open(_path, FileAccess.READ)
			if f == null:
				out[i] = NAN
				continue
		f.seek(_offset + (r0 * cols + c0) * 4)
		var top := f.get_buffer(8)
		f.seek(_offset + ((r0 + 1) * cols + c0) * 4)
		var bot := f.get_buffer(8)
		if top.size() < 8 or bot.size() < 8:
			out[i] = NAN
			continue
		var fc := c - c0
		out[i] = lerpf(lerpf(top.decode_float(0), top.decode_float(4), fc), lerpf(bot.decode_float(0), bot.decode_float(4), fc), r - r0)
	return out


func _sample(r: int, c: int) -> float:
	var pg := _page(r / PAGE, c / PAGE)
	return NAN if pg.is_empty() else pg[(r % PAGE) * PAGE + c % PAGE]


## The page (pr, pc) from the cache (made the newest), or read from the file; the oldest ones go past MAX_PAGES.
func _page(pr: int, pc: int) -> PackedFloat32Array:
	var key := pr * 65536 + pc
	if _pages.has(key):
		var pg: PackedFloat32Array = _pages[key]
		_pages.erase(key)  # re-inserted last: the dictionary's order is the use order
		_pages[key] = pg
		return pg
	var out := _read_page(pr, pc)
	if out.is_empty():
		return out  # unreadable (the file went away): not kept, asked again next time
	if _pages.size() >= max_pages:
		_pages.erase(_pages.keys()[0])
	_pages[key] = out
	return out


func _read_page(pr: int, pc: int) -> PackedFloat32Array:
	var f := FileAccess.open(_path, FileAccess.READ)
	if f == null:
		return PackedFloat32Array()
	_reads += 1
	var r0 := pr * PAGE
	var c0 := pc * PAGE
	var n := mini(PAGE, rows - r0)
	var w := mini(PAGE, cols - c0)
	var buf := PackedByteArray()
	for i in n:
		f.seek(_offset + ((r0 + i) * cols + c0) * 4)
		buf.append_array(f.get_buffer(w * 4))
		if w < PAGE:
			buf.resize(buf.size() + (PAGE - w) * 4)
	buf.resize(PAGE * PAGE * 4)  # a page at the bottom edge: the missing rows stay 0 (never read: r0 + 1 < rows)
	return buf.to_float32_array()
