class_name StampLibrary
extends RefCounted
## The stamp library (docs/research/ST_shape_stamps.md §4): built-in stamps shipped with the editor (`res://stamps/`), the project's own
## (`<project>/stamps/`) and the user's (`user://stamps/`, "My library"). Every stamp is a `<id>.stamp.json` + its source file next to it.
## Importing copies an SVG or image into the project (or user) folder and writes the json; 16-bit PNGs go through
## `tools/editor/stamps.py convert` (Godot's loader reads them as 8 bit) and become a float field (`.npy`).

const BUILTIN_DIR := "res://stamps"
const USER_DIR := "user://stamps"
const EXT := ".stamp.json"
const SVG_EXTS := ["svg"]
const IMAGE_EXTS := ["png", "jpg", "jpeg", "webp", "bmp", "tga"]

var project_dir := ""
var assets: Array = []  # StampAsset
var _thumbs: Dictionary = {}  # id -> ImageTexture


func _init(p_project_dir := "") -> void:
	project_dir = p_project_dir
	reload()


func reload() -> void:
	assets.clear()
	var seen := {}
	for src: Array in [[project_dir.path_join("stamps") if project_dir != "" else "", false, "Project"], [USER_DIR, false, "My library"],
			[BUILTIN_DIR, true, ""]]:
		var d: String = src[0]
		if d == "" or not DirAccess.dir_exists_absolute(d):
			continue
		var names := DirAccess.get_files_at(d)
		names.sort()
		for f: String in names:
			if not f.ends_with(EXT):
				continue
			var a := StampAsset.from_file(d.path_join(f), src[1])
			if a == null or seen.has(a.id):
				continue
			seen[a.id] = true
			assets.append(a)
	assets.sort_custom(func(x: StampAsset, y: StampAsset) -> bool:
		return x.category < y.category or (x.category == y.category and x.name.naturalnocasecmp_to(y.name) < 0))


func find(id: String) -> StampAsset:
	for a: StampAsset in assets:
		if a.id == id:
			return a
	return null


func categories() -> Array:
	var out: Array = []
	for a: StampAsset in assets:
		if not out.has(a.category):
			out.append(a.category)
	return out


## The picker thumbnail of a stamp (made on first use, cached in memory).
func thumb(a: StampAsset) -> ImageTexture:
	if not _thumbs.has(a.id):
		_thumbs[a.id] = ImageTexture.create_from_image(StampField.thumbnail(a, 64))
	return _thumbs[a.id]


## The folder new stamps are saved to ("" = nowhere: no project open and `to_user` false).
func save_dir(to_user: bool) -> String:
	if to_user or project_dir == "":
		return USER_DIR
	return project_dir.path_join("stamps")


## Imports `path` (SVG or image) as a new stamp. Returns the asset, or null with `err` (an Array of 1 string) filled in.
## `interpret`: "" = auto (a mostly black-and-white / alpha picture is a shape, else a relief).
func import_file(path: String, p_name := "", category := "My stamps", to_user := false, interpret := "", err: Array = []) -> StampAsset:
	var ext := path.get_extension().to_lower()
	var dst := save_dir(to_user)
	DirAccess.make_dir_recursive_absolute(dst)
	var id := _unique_id(p_name if p_name != "" else path.get_file().get_basename())
	var a := StampAsset.new()
	a.id = id
	a.name = p_name if p_name != "" else path.get_file().get_basename().replace("_", " ").capitalize()
	a.category = category
	a.dir = dst
	if ext in SVG_EXTS:
		var txt := FileAccess.get_file_as_string(path)
		var img := Image.new()
		if txt == "" or img.load_svg_from_string(txt, 1.0) != OK:
			err.append("This SVG could not be read.")
			return null
		var f := FileAccess.open(dst.path_join(id + ".svg"), FileAccess.WRITE)
		f.store_string(txt)
		f.close()
		a.source = {"type": "svg", "file": id + ".svg"}
		a.size_m = _fit(Vector2(img.get_width(), img.get_height()), 100.0)
	elif ext in IMAGE_EXTS:
		var depth := _png_depth(path) if ext == "png" else 8
		if depth > 8 or ext == "png" and _png_color_type(path) == 3:
			var res := _convert_with_python(path, dst, id)
			if res.is_empty():
				err.append("The image could not be converted (is Python available? see the log).")
				return null
			a.source = res["source"]
			a.size_m = _fit(Vector2(res["w"], res["h"]), 100.0)
		else:
			var img := Image.load_from_file(path)
			if img == null:
				err.append("This image could not be read.")
				return null
			var out := dst.path_join(id + "." + (ext if ext != "jpeg" else "jpg"))
			DirAccess.copy_absolute(path, out)
			a.source = {"type": "png", "file": out.get_file()}
			a.size_m = _fit(Vector2(img.get_width(), img.get_height()), 100.0)
	else:
		err.append("Stamps can be .svg or image files (png, jpg, webp, bmp).")
		return null
	a._loaded = false
	a.interpret = interpret if interpret != "" else _detect(a)
	a.defaults = _defaults_for(a)
	var jf := FileAccess.open(dst.path_join(id + EXT), FileAccess.WRITE)
	jf.store_string(JSON.stringify(a.to_dict(), "  "))
	jf.close()
	reload()
	return find(id)


## A silhouette from polygon points (stamp space is derived: the points' bounding box becomes the stamp's natural size) saved as an SVG.
func save_polygon(points: Array, p_name: String, category := "My stamps", to_user := false) -> StampAsset:
	if points.size() < 3:
		return null
	var mn := Vector2(INF, INF)
	var mx := Vector2(-INF, -INF)
	for p: Vector2 in points:
		mn = mn.min(p)
		mx = mx.max(p)
	var sz := (mx - mn).max(Vector2(2, 2))
	var dst := save_dir(to_user)
	DirAccess.make_dir_recursive_absolute(dst)
	var id := _unique_id(p_name)
	var d := PackedStringArray()
	for i in points.size():
		var q: Vector2 = points[i] - mn
		d.append("%s%.2f %.2f" % ["M" if i == 0 else "L", q.x, q.y])
	var svg := '<svg xmlns="http://www.w3.org/2000/svg" width="%.2f" height="%.2f" viewBox="0 0 %.2f %.2f"><path d="%s Z" fill="#fff"/></svg>' % [
		sz.x, sz.y, sz.x, sz.y, " ".join(d)]
	var f := FileAccess.open(dst.path_join(id + ".svg"), FileAccess.WRITE)
	f.store_string(svg)
	f.close()
	var a := StampAsset.new()
	a.id = id
	a.name = p_name
	a.category = category
	a.dir = dst
	a.source = {"type": "svg", "file": id + ".svg"}
	a.size_m = sz
	a.defaults = {"mode": "level", "target": "median", "profile": "smooth", "feather_m": 8.0, "edge": 0.0}
	var jf := FileAccess.open(dst.path_join(id + EXT), FileAccess.WRITE)
	jf.store_string(JSON.stringify(a.to_dict(), "  "))
	jf.close()
	reload()
	return find(id)


## Removes a user / project stamp (json + the source file it owns). Built-ins stay.
func delete(a: StampAsset) -> bool:
	if a.builtin:
		return false
	DirAccess.remove_absolute(a.dir.path_join(a.id + EXT))
	for k in ["file", "alpha_file"]:
		if a.source.has(k):
			DirAccess.remove_absolute(a.dir.path_join(str(a.source[k])))
	_thumbs.erase(a.id)
	reload()
	return true


func _unique_id(base: String) -> String:
	var id := base.to_snake_case().validate_filename().replace(" ", "_")
	if id == "":
		id = "stamp"
	var n := id
	var i := 2
	while find(n) != null or FileAccess.file_exists(save_dir(false).path_join(n + EXT)) or FileAccess.file_exists(USER_DIR.path_join(n + EXT)):
		n = "%s_%d" % [id, i]
		i += 1
	return n


## The natural size: the longer side `long_m` metres, the picture's aspect.
static func _fit(px: Vector2, long_m: float) -> Vector2:
	var m := maxf(px.x, px.y)
	return (px / m * long_m).round() if m > 0.0 else Vector2(long_m, long_m)


## Auto-detect: a picture with (almost) only black / white / transparent pixels is a shape, otherwise a relief.
static func _detect(a: StampAsset) -> String:
	a._load_source()
	if a._sw == 0:
		return "silhouette"
	var n := a._lum.size()
	var step := maxi(1, n / 20000)
	var mid := 0
	var cnt := 0
	var i := 0
	while i < n:
		var v: float = a._lum[i]
		if a._alpha.size() > 0:
			v = a._alpha[i]
		if v > 0.12 and v < 0.88:
			mid += 1
		cnt += 1
		i += step
	# anti-aliased edges give a few mid greys (an outline of ~2 px): more than 8 % means gradients
	return "relief" if float(mid) / maxf(cnt, 1) > 0.08 else "silhouette"


static func _defaults_for(a: StampAsset) -> Dictionary:
	if a.interpret == "relief":
		return {"mode": "add", "profile": "smooth", "feather_m": 0.0, "edge": 0.0, "amount_m": 15.0}
	return {"mode": "level", "target": "median", "profile": "smooth", "feather_m": 8.0, "edge": 0.0, "amount_m": 10.0}


static func _png_depth(path: String) -> int:
	var f := FileAccess.open(path, FileAccess.READ)
	if f == null or f.get_length() < 26:
		return 8
	f.seek(24)
	return f.get_8()


static func _png_color_type(path: String) -> int:
	var f := FileAccess.open(path, FileAccess.READ)
	if f == null or f.get_length() < 26:
		return 2
	f.seek(25)
	return f.get_8()


## `tools/editor/stamps.py convert IN OUTDIR ID --json` -> {source, w, h}; {} on failure.
static func _convert_with_python(path: String, dst: String, id: String) -> Dictionary:
	var script := ProjectSettings.globalize_path("res://").path_join("../../tools/editor/stamps.py").simplify_path()
	var out: Array = []
	var code := OS.execute(Paths.python(), [script, "convert", path, ProjectSettings.globalize_path(dst), id, "--json"], out, true)
	if code != 0 or out.is_empty():
		return {}
	var j = JSON.parse_string(str(out[0]).strip_edges().get_slice("\n", 0))
	return j if j is Dictionary and j.has("source") else {}
