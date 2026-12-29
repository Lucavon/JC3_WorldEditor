class_name Sculpt3dStore
extends RefCounted
## S3D-E: the 3D sculpt of one island layer, as the project holds it (docs/sculpt3d.md, docs/editor-project-format.md "sculpt3d"):
## `layers/<layer dir>/sculpt3d/strokes.jsonl` = the deterministic op log, one JSON record per line, WORLD metres (the kernel's schema,
## tools/native/crates/sculpt3d), in the order they happened; `bricks.bin` = the kernel's snapshot CACHE of the log (never edited here:
## whenever the log changes, saving deletes it, the build / the game replays the log). The editor keeps the ACTIVE log only: an undone
## stroke lives in its undo step (Sculpt3dEdit), not in the file.
## The editor reads only these keys of a record: `n` (int, unique in the log; a record without one, as the kernel's own `stroke_json` writes it, is
## numbered when the file loads), `bbox` [x0, z0, x1, z1] (world m, the touched area; else taken from the dabs and `r`), `tool` (string) and `dabs`; it adds `ed` {path: [[x, z]...] (<= 64 points), r: radius} to a stroke so the map can outline a tunnel as a tunnel, not as its bounding
## box (the kernel ignores unknown keys). Everything else is the kernel's and stays untouched. "Clear in a region" removes the strokes that touch it
## (Sculpt3dClear): the log only ever holds strokes, so any replay of it (the build, the game) needs no special record.
## The Document owns the stores (`doc.sculpt3d`, key = island layer id); `of()` finds or makes one (loading the folder), `save_all()` is
## the loader's hook. Tests: tests/run_s3e_tests.gd.

const SUB := "sculpt3d"
const LOG_FILE := "strokes.jsonl"
const BRICKS_FILE := "bricks.bin"
const JOURNAL_FILE := "strokes.journal"  ## changes since the last save, one line each: `+<record line>` / `-<n>`; a crash leaves it, the next open replays it
const RAW := "_raw"  ## a record's own line as the game / the file wrote it: it is what is saved and sent (the numbers are never re-printed: bit-exact)
const CELL := 16.0  ## m: the map's region grid (outline + hatching are drawn per cell)
const MAX_PATH_POINTS := 64
const ADDS := 1  ## cell class bits (what the stroke did there): material added, material removed, the surface only reshaped
const DIGS := 2
const SHAPES := 4
const ADD_TOOLS := ["add", "extrude", "inflate", "fill"]
const DIG_TOOLS := ["dig", "carve", "tunnel", "deflate", "crease"]
const MAX_CELLS := 400000  ## a project this big draws its bounding boxes only (the cell set stays small)

## The log changed (a stroke, an undo, a clear): the world rect that is different, for redraws and the Live feed.
signal changed(rect: Rect2)
## A record was appended. silent = the game already has it (it came from there): the service sends nothing.
signal appended(rec: Dictionary, silent: bool)
## The newest record was taken back (undo).
signal popped(rec: Dictionary)
## Records were removed from / put back into the middle of the log (Clear in region and its undo): the game's volume must be rebuilt from the log.
signal reshaped

var layer := ""  ## the island layer id
var dir := ""  ## absolute `.../sculpt3d` folder ("" = nothing on disk yet)
var records: Array = []  ## the active log, oldest first
var recovered := 0  ## journal lines replayed when the folder was loaded (a session that did not end cleanly)
var journal_error := ""  ## why the journal could not be written (the sculpt is then only as safe as the last save)
var bad_lines := 0  ## lines of the file that were not JSON objects (skipped on load, dropped by the next save)
var _unsaved := false
var _cells = null  ## Dictionary Vector2i -> true, or null = recompute
var _edges = null  ## PackedVector2Array (pairs), or null = recompute


# --- registry on the document ----------------------------------------------------------------

## The store of island layer `layer`, made on first use and loaded from the project's folder when there is one. project_dir = the open
## project's folder (ctx.project.dir); "" = an unsaved project.
static func of(doc: Document, p_layer: String, project_dir: String) -> Sculpt3dStore:
	if doc.sculpt3d.has(p_layer):
		return doc.sculpt3d[p_layer]
	var ldir := str(doc.meta.get("layer_dirs", {}).get(p_layer, ""))
	var st := Sculpt3dStore.new()
	st.layer = p_layer
	if project_dir != "" and ldir != "":
		st.dir = project_dir.path_join("layers").path_join(ldir).path_join(SUB)
		st.load_dir()
	doc.sculpt3d[p_layer] = st
	return st


## Every island layer that has a sculpt3d folder on disk gets its store (a project opened: the map layer, the Inspector and the live
## feed see them without a stroke being made first). Returns how many stores the document holds.
static func load_all(doc: Document, project_dir: String) -> int:
	if project_dir != "":
		for lid: String in doc.ids_of_kind("layer"):
			var ldir := str(doc.meta.get("layer_dirs", {}).get(lid, ""))
			var sub := project_dir.path_join("layers").path_join(ldir).path_join(SUB)
			if ldir != "" and (FileAccess.file_exists(sub.path_join(LOG_FILE)) or FileAccess.file_exists(sub.path_join(JOURNAL_FILE))):
				Sculpt3dStore.of(doc, lid, project_dir)
	return doc.sculpt3d.size()


## Saves every store of the document into the project at `project_path` (the loader calls this from save_project).
static func save_all(doc: Document, project_path: String) -> Error:
	for lid: String in doc.sculpt3d:
		var ldir := str(doc.meta.get("layer_dirs", {}).get(lid, ""))
		if ldir == "" or not doc.has_entity(lid):
			continue
		var err: Error = (doc.sculpt3d[lid] as Sculpt3dStore).save(project_path.path_join("layers").path_join(ldir).path_join(SUB))
		if err != OK:
			return err
	return OK


## The records of every store, in layer order (the one volume the game holds), as one array.
static func all_records(doc: Document) -> Array:
	var out: Array = []
	for lid: String in doc.ids_of_kind("layer"):
		if doc.sculpt3d.has(lid):
			out.append_array((doc.sculpt3d[lid] as Sculpt3dStore).records)
	return out


## Next free stroke number over every store (`n` is unique across the volume the game holds).
static func next_n(doc: Document) -> int:
	var n := 0
	for st: Sculpt3dStore in doc.sculpt3d.values():
		for r: Dictionary in st.records:
			n = maxi(n, n_of(r))
	return n + 1


# --- records ---------------------------------------------------------------------------------

static func n_of(rec: Dictionary) -> int:
	return int(rec.get("n", 0))


## The world rect a record touched (empty Rect2 when it has none).
static func rect_of(rec: Dictionary) -> Rect2:
	var b = rec.get("bbox")
	if b is Array and (b as Array).size() >= 4:
		var x0 := minf(float(b[0]), float(b[2]))
		var z0 := minf(float(b[1]), float(b[3]))
		return Rect2(x0, z0, absf(float(b[2]) - float(b[0])), absf(float(b[3]) - float(b[1])))
	var pts := dab_path(rec)
	if pts.is_empty():
		return Rect2()
	var box := Rect2(Vector2(float(pts[0][0]), float(pts[0][1])), Vector2.ZERO)
	for q: Array in pts:
		box = box.expand(Vector2(float(q[0]), float(q[1])))
	return box.grow(float(rec.get("r", 0.0)))


## The X / Z of a record's dabs ([px, py, pz, ...] each) as [[x, z], ...], decimated (empty = the record has no dabs).
static func dab_path(rec: Dictionary) -> Array:
	var out: Array = []
	var dabs = rec.get("dabs")
	if dabs is Array:
		for d in dabs:
			if d is Array and (d as Array).size() >= 3:
				out.append([float(d[0]), float(d[2])])
	return decimate(out)


## A record as the editor stores it: `n` an int (the link parses every number as a float), `ed` kept as given.
static func normalised(rec: Dictionary) -> Dictionary:
	var r := rec.duplicate(true)
	if r.has("n"):
		r["n"] = int(r["n"])
	return r


## One line of strokes.jsonl.
static func line_of(rec: Dictionary) -> String:
	var raw = rec.get(RAW, "")
	if raw is String and raw != "":
		return raw
	var plain := rec.duplicate()
	plain.erase(RAW)
	return JsonOut.flat(plain)


## The text of member `key` (an object) of a JSON object line, exactly as written ("" = none). The game's stroke event carries the record as `"rec":{...}`; this is the record's own line.
static func raw_member(line: String, key: String) -> String:
	var at := line.find("\"%s\":" % key)
	if at < 0:
		return ""
	var i := line.find("{", at)
	if i < 0:
		return ""
	var depth := 0
	var in_str := false
	var j := i
	var n := line.length()
	while j < n:
		var c := line.unicode_at(j)
		if in_str:
			if c == 92:  # backslash: the next character is part of the string
				j += 1
			elif c == 34:
				in_str = false
		elif c == 34:
			in_str = true
		elif c == 123:
			depth += 1
		elif c == 125:
			depth -= 1
			if depth == 0:
				return line.substr(i, j - i + 1)
		j += 1
	return ""


## A record parsed from its own line, the line kept (RAW). null = not a JSON object.
static func parse_line(line: String):
	var t := line.strip_edges()
	var got := JsonIn.try_parse(t)
	if got[0] and got[1] is Dictionary:
		var rec: Dictionary = got[1]
		rec[RAW] = t
		return rec
	return null


## The text of a log (tests, the temp files the service sends).
static func text_of(recs: Array) -> String:
	var parts := PackedStringArray()
	for r: Dictionary in recs:
		parts.append(line_of(r))
	return "\n".join(parts) + ("\n" if not parts.is_empty() else "")


# --- reading ---------------------------------------------------------------------------------

func load_dir() -> void:
	records.clear()
	bad_lines = 0
	var p := dir.path_join(LOG_FILE)
	if dir != "" and FileAccess.file_exists(p):
		for line: String in FileAccess.get_file_as_string(p).split("\n", false):
			var rec = parse_line(line)
			if rec != null:
				records.append(rec)
			else:
				bad_lines += 1
	var top := 0
	for r: Dictionary in records:
		top = maxi(top, int(r.get("n", 0)))
	for r: Dictionary in records:
		if not r.has("n"):  # (a line the kernel wrote: the game numbers a stroke when it loads it, the editor numbers it the same way: after the numbered ones, in order)
			top += 1
			r["n"] = top
	_unsaved = false
	recovered = _replay_journal() if dir != "" else 0
	if recovered > 0:
		_unsaved = true
	_invalidate()


## The journal of a session that did not end cleanly, replayed over the log. Returns how many lines took effect. A torn last line is skipped.
func _replay_journal() -> int:
	var jp := dir.path_join(JOURNAL_FILE)
	if not FileAccess.file_exists(jp):
		return 0
	var done := 0
	for line: String in FileAccess.get_file_as_string(jp).split("\n", false):
		if line.length() < 2:
			continue
		var body := line.substr(1)
		if line[0] == "+":
			var rec = parse_line(body)
			if rec == null or not rec.has("n"):
				continue
			_remove_n(n_of(rec))
			records.append(rec)
			done += 1
		elif line[0] == "-" and body.is_valid_int():
			if _remove_n(int(body)):
				done += 1
	records.sort_custom(func(a: Dictionary, b: Dictionary) -> bool: return n_of(a) < n_of(b))
	return done


func _remove_n(n: int) -> bool:
	for k in range(records.size() - 1, -1, -1):
		if n_of(records[k]) == n:
			records.remove_at(k)
			return true
	return false


## Appends one line to the journal (flushed: an editor crash loses at most the line in flight). No folder yet (an unsaved project) = no journal.
func _journal(text: String) -> void:
	if dir == "":
		return
	var jp := dir.path_join(JOURNAL_FILE)
	DirAccess.make_dir_recursive_absolute(dir)
	var f := FileAccess.open(jp, FileAccess.READ_WRITE if FileAccess.file_exists(jp) else FileAccess.WRITE)
	if f == null:
		journal_error = "the journal %s cannot be written (%s)" % [jp, error_string(FileAccess.get_open_error())]
		return
	f.seek_end()
	var size := f.get_position()
	if size > 0:  # a torn last line of a crashed session (no newline): the new line must not glue onto it
		f.seek(size - 1)
		var last := f.get_8()
		f.seek_end()
		if last != 10:
			f.store_string("\n")
	f.store_string(text + "\n")
	f.flush()
	f.close()
	journal_error = ""


## The editor ends cleanly: what was not saved is dropped on purpose, so the next open must not bring it back.
func discard_journal() -> void:
	if dir != "" and FileAccess.file_exists(dir.path_join(JOURNAL_FILE)):
		DirAccess.remove_absolute(dir.path_join(JOURNAL_FILE))


func count() -> int:
	return records.size()


func is_empty() -> bool:
	return records.is_empty()


## True when the log has changes the project folder does not (a save is due).
func unsaved() -> bool:
	return _unsaved


## bricks.bin in the folder: {exists, bytes}; it is a cache of the log as it was when it was written (a changed log deletes it on save).
func bricks_info() -> Dictionary:
	var p := dir.path_join(BRICKS_FILE) if dir != "" else ""
	if p == "" or not FileAccess.file_exists(p):
		return {"exists": false, "bytes": 0}
	var f := FileAccess.open(p, FileAccess.READ)
	var n := 0 if f == null else f.get_length()
	return {"exists": true, "bytes": n}


# --- writing (the commands) ------------------------------------------------------------------

## Adds a record at the end of the log. silent = the game already has it.
func append(rec: Dictionary, silent: bool = false) -> void:
	records.append(rec)
	_unsaved = true
	_journal("+" + line_of(rec))
	_invalidate()
	appended.emit(rec, silent)
	changed.emit(_dirty_rect(rec))


## Takes the record back (undo). It is the newest one in every real use (undo steps are a stack); an older one is removed all the same.
func pop(rec: Dictionary) -> void:
	var i := records.rfind(rec)
	if i < 0:
		for k in range(records.size() - 1, -1, -1):
			if n_of(records[k]) == n_of(rec):
				i = k
				break
	if i < 0:
		return
	records.remove_at(i)
	_unsaved = true
	_journal("-%d" % n_of(rec))
	_invalidate()
	popped.emit(rec)
	changed.emit(_dirty_rect(rec))


## The whole log replaced (a project reload, tests); nothing is sent.
func replace_all(recs: Array) -> void:
	records = recs.duplicate()
	_unsaved = true
	_invalidate()
	changed.emit(Rect2(-1.0e6, -1.0e6, 2.0e6, 2.0e6))


func _dirty_rect(rec: Dictionary) -> Rect2:
	var r := rect_of(rec)
	return r if r.has_area() else Rect2(-1.0e6, -1.0e6, 2.0e6, 2.0e6)


# --- files -----------------------------------------------------------------------------------

## Writes strokes.jsonl into `to` (default: dir) when the log changed (or it is another folder): to a temp file first, then moved over the old one
## (a crash or a full disk leaves the old log whole), then the stale bricks cache and the journal go. The files of an empty log are deleted.
## Another folder (Save as) gets the log whole.
func save(to: String = "") -> Error:
	if to == "":
		to = dir
	if to == "":
		return ERR_UNCONFIGURED
	var other := to.simplify_path() != dir.simplify_path()
	if not _unsaved and not other:
		return OK
	var p := to.path_join(LOG_FILE)
	if records.is_empty():
		for f: String in [LOG_FILE, BRICKS_FILE, JOURNAL_FILE]:
			if FileAccess.file_exists(to.path_join(f)):
				DirAccess.remove_absolute(to.path_join(f))
		if DirAccess.dir_exists_absolute(to) and DirAccess.get_files_at(to).is_empty():
			DirAccess.remove_absolute(to)
	else:
		DirAccess.make_dir_recursive_absolute(to)
		var err := write_atomic(p, text_of(records))
		if err != OK:
			return err
		if FileAccess.file_exists(to.path_join(BRICKS_FILE)):
			DirAccess.remove_absolute(to.path_join(BRICKS_FILE))  # a cache of the OLD log
		if FileAccess.file_exists(to.path_join(JOURNAL_FILE)):
			DirAccess.remove_absolute(to.path_join(JOURNAL_FILE))  # its changes are in the log now
	dir = to
	_unsaved = false
	bad_lines = 0
	recovered = 0
	return OK


## `text` into `path` through `path`.tmp: written and closed whole, then moved over the old file. The old file is only touched by the move.
static func write_atomic(path: String, text: String) -> Error:
	var tmp := path + ".tmp"
	var f := FileAccess.open(tmp, FileAccess.WRITE)
	if f == null:
		return FileAccess.get_open_error()
	f.store_string(text)
	var werr := f.get_error()
	f.flush()
	f.close()
	if werr != OK:
		DirAccess.remove_absolute(tmp)
		return werr
	var err := DirAccess.rename_absolute(tmp, path)
	if err != OK and FileAccess.file_exists(path):  # a platform whose rename does not replace: the old file steps aside, the new one moves in, the old one goes
		var bak := path + ".old"
		DirAccess.remove_absolute(bak)
		err = DirAccess.rename_absolute(path, bak)
		if err == OK:
			err = DirAccess.rename_absolute(tmp, path)
			if err != OK:
				DirAccess.rename_absolute(bak, path)
			else:
				DirAccess.remove_absolute(bak)
	if err != OK:
		DirAccess.remove_absolute(tmp)
	return err


# --- regions (the map) -----------------------------------------------------------------------

func _invalidate() -> void:
	_cells = null
	_edges = null


## The class bit of a tool name (ADDS / DIGS / SHAPES).
static func class_of(tool_name: String) -> int:
	return ADDS if tool_name in ADD_TOOLS else DIGS if tool_name in DIG_TOOLS else SHAPES


## The grid cells (CELL m) the active log touched: Vector2i -> the class bits of what was done there (ADDS | DIGS | SHAPES). A stroke with `ed.path` marks the cells within its radius along the path; one
## without it (a record the kernel wrote) its bounding box.
func cells() -> Dictionary:
	if _cells != null:
		return _cells
	var out := {}
	for r: Dictionary in records:
		_mark(out, r)
		if out.size() > MAX_CELLS:
			break
	_cells = out
	return out


static func _mark(out: Dictionary, r: Dictionary) -> void:
	var cls := class_of(str(r.get("tool", "")))
	var ed = r.get("ed")
	var path = ed.get("path") if ed is Dictionary else null
	var rad_src = ed.get("r", 2.0) if ed is Dictionary else r.get("r", 2.0)
	if not (path is Array) or (path as Array).is_empty():
		path = dab_path(r)  # (a record the kernel wrote, or one with no editor path: its dabs)
	if path is Array and not (path as Array).is_empty():
		var rad := maxf(float(rad_src), 1.0)
		var prev = null
		for q in path:
			if not (q is Array and (q as Array).size() >= 2):
				continue
			var p := Vector2(float(q[0]), float(q[1]))
			if prev != null:  # sample the segment so a long drag leaves no gaps between its path points
				var steps := maxi(int((p - prev).length() / (CELL * 0.5)), 1)
				for i in range(1, steps):
					_disc(out, prev.lerp(p, float(i) / steps), rad, cls)
			_disc(out, p, rad, cls)
			prev = p
		return
	var b := rect_of(r)
	if b != Rect2():  # (a record with no bbox marks nothing)
		var c0 := Vector2i(floori(b.position.x / CELL), floori(b.position.y / CELL))
		var c1 := Vector2i(floori(b.end.x / CELL), floori(b.end.y / CELL))
		for z in range(c0.y, c1.y + 1):
			for x in range(c0.x, c1.x + 1):
				out[Vector2i(x, z)] = int(out.get(Vector2i(x, z), 0)) | cls


static func _disc(out: Dictionary, p: Vector2, rad: float, cls: int) -> void:
	var c0 := Vector2i(floori((p.x - rad) / CELL), floori((p.y - rad) / CELL))
	var c1 := Vector2i(floori((p.x + rad) / CELL), floori((p.y + rad) / CELL))
	for z in range(c0.y, c1.y + 1):
		for x in range(c0.x, c1.x + 1):
			var ctr := (Vector2(x, z) + Vector2(0.5, 0.5)) * CELL
			if ctr.distance_to(p) <= rad + CELL * 0.71:
				out[Vector2i(x, z)] = int(out.get(Vector2i(x, z), 0)) | cls


## The outline of the regions: world segments as pairs of points (every cell edge that has no cell beyond it).
func edges() -> PackedVector2Array:
	if _edges != null:
		return _edges
	var cs := cells()
	var out := PackedVector2Array()
	for c: Vector2i in cs:
		var x0 := c.x * CELL
		var z0 := c.y * CELL
		if not cs.has(c + Vector2i(0, -1)):
			out.append_array([Vector2(x0, z0), Vector2(x0 + CELL, z0)])
		if not cs.has(c + Vector2i(0, 1)):
			out.append_array([Vector2(x0, z0 + CELL), Vector2(x0 + CELL, z0 + CELL)])
		if not cs.has(c + Vector2i(-1, 0)):
			out.append_array([Vector2(x0, z0), Vector2(x0, z0 + CELL)])
		if not cs.has(c + Vector2i(1, 0)):
			out.append_array([Vector2(x0 + CELL, z0), Vector2(x0 + CELL, z0 + CELL)])
	_edges = out
	return out


## Bounding rect of every region (empty Rect2 = none).
func bounds() -> Rect2:
	var cs := cells()
	if cs.is_empty():
		return Rect2()
	var lo := Vector2(INF, INF)
	var hi := Vector2(-INF, -INF)
	for c: Vector2i in cs:
		lo = Vector2(minf(lo.x, c.x), minf(lo.y, c.y))
		hi = Vector2(maxf(hi.x, c.x + 1), maxf(hi.y, c.y + 1))
	return Rect2(lo * CELL, (hi - lo) * CELL)


## Sculpted area in m².
func area_m2() -> float:
	return cells().size() * CELL * CELL


## The records whose own area (the path's cells, else the bounding box) meets `rect`, oldest first.
func touching(rect: Rect2) -> Array:
	return records.filter(func(r: Dictionary) -> bool: return hits(r, rect))


## Does the record's area meet `rect`? (The bounding box is the quick test, the cells of the path the exact one.)
static func hits(rec: Dictionary, rect: Rect2) -> bool:
	if not rect_of(rec).intersects(rect, true):
		return false
	var cs := {}
	_mark(cs, rec)
	for c: Vector2i in cs:
		if rect.intersects(Rect2(Vector2(c) * CELL, Vector2(CELL, CELL))):
			return true
	return false


## Removes the records at these log positions (any order); returns them as [[index, record], ...] ascending, for put_back().
func take_out(indices: Array) -> Array:
	var idx := indices.duplicate()
	idx.sort()
	var out: Array = []
	for i: int in idx:
		out.append([i, records[i]])
	for k in range(idx.size() - 1, -1, -1):
		records.remove_at(idx[k])
	for pr: Array in out:
		_journal("-%d" % n_of(pr[1]))
	_unsaved = true
	_invalidate()
	reshaped.emit()
	changed.emit(Rect2(-1.0e6, -1.0e6, 2.0e6, 2.0e6))
	return out


## Puts records taken out back at their positions (take_out's pairs, ascending).
func put_back(pairs: Array) -> void:
	for p: Array in pairs:
		records.insert(int(p[0]), p[1])
		_journal("+" + line_of(p[1]))
	_unsaved = true
	_invalidate()
	reshaped.emit()
	changed.emit(Rect2(-1.0e6, -1.0e6, 2.0e6, 2.0e6))


## Path points of a stroke for `ed.path`: at most MAX_POINTS of the dab centres [x, z], thinned evenly (first and last kept).
static func decimate(points: Array) -> Array:
	var pts: Array = []
	for q in points:
		if q is Array and (q as Array).size() >= 2:
			pts.append([float(q[0]), float(q[1])])
	if pts.size() <= MAX_PATH_POINTS:
		return pts
	var out: Array = []
	for i in MAX_PATH_POINTS:
		out.append(pts[roundi(float(i) * (pts.size() - 1) / (MAX_PATH_POINTS - 1))])
	return out
