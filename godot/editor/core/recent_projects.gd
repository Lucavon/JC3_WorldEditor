class_name RecentProjects
extends RefCounted
## The "recently opened projects" list (user://recent_projects.json). Plain data helpers; BuildPlay (Project > Recent) and the loader use them.
## Editors started with their own session name (`--session=NAME` after `--`, or the JC3_EDITOR_SESSION environment variable) keep their own list
## (recent_projects_NAME.json): several editors on one PC (testers, side by side) no longer reopen each other's last project (P1).

const FILE := "user://recent_projects.json"
const MAX := 8

static var session_override := ""  ## tests set it; empty = the command line / environment decide


## The session's name: letters, digits, "-" and "_" only ("" = the shared list).
static func session() -> String:
	var name_ := session_override
	if name_ == "":
		for a: String in OS.get_cmdline_user_args():
			if a.begins_with("--session="):
				name_ = a.trim_prefix("--session=")
	if name_ == "":
		name_ = OS.get_environment("JC3_EDITOR_SESSION")
	var out := ""
	for c in name_:
		if c.is_valid_identifier() or c == "-" or (c >= "0" and c <= "9"):
			out += c
	return out


## The list file of this session.
static func file() -> String:
	var s := session()
	return FILE if s == "" else "user://recent_projects_%s.json" % s


static func _resolve(path: String) -> String:
	return path if path != "" else file()


## Project folders that still exist, newest first.
static func load_list(path: String = "") -> Array:
	path = _resolve(path)
	if not FileAccess.file_exists(path):
		return []
	var v = JSON.parse_string(FileAccess.get_file_as_string(path))
	var out: Array = []
	if v is Array:
		for p in v:
			if p is String and FileAccess.file_exists(String(p).path_join("project.json")):
				out.append(p)
	return out


## Puts path first, drops duplicates (case-insensitive: Windows) and keeps MAX entries.
static func push(list: Array, path: String) -> Array:
	var out: Array = [path]
	for p in list:
		if str(p).to_lower() != path.to_lower() and out.size() < MAX:
			out.append(p)
	return out


static func save(list: Array, path: String = "") -> void:
	var f := FileAccess.open(_resolve(path), FileAccess.WRITE)
	if f:
		f.store_string(JSON.stringify(list))


## UI-12: the start screen's picture of a project: the map as it was last saved (save_thumb), else the first island layer's
## heightmap.png; scaled to fit `size`. null = none (a new project has neither until it is saved once).
static func thumbnail(path: String, size: Vector2i) -> Image:
	var img: Image = null
	var relief := false
	if FileAccess.file_exists(thumb_file(path)):
		img = Image.load_from_file(ProjectSettings.globalize_path(thumb_file(path)))
	if img == null:
		var layers := path.path_join("layers")
		for d: String in (DirAccess.get_directories_at(layers) if DirAccess.dir_exists_absolute(layers) else PackedStringArray()):
			var hm := layers.path_join(d).path_join("heightmap.png")
			if FileAccess.file_exists(hm):
				img = Image.load_from_file(hm)
				relief = true
				break
	if img == null or img.is_empty():
		return null
	img.convert(Image.FORMAT_RGBA8)
	var k := maxf(float(size.x) / img.get_width(), float(size.y) / img.get_height())
	img.resize(maxi(1, roundi(img.get_width() * k)), maxi(1, roundi(img.get_height() * k)), Image.INTERPOLATE_BILINEAR)
	if relief:
		_tint(img)
	return img


## A grey heightmap as a small map: sea blue at the bottom of its range, then green, brown and white with height.
static func _tint(img: Image) -> void:
	var stops: Array = [[0.0, Color("1d4a6e")], [0.04, Color("2f7fa8")], [0.06, Color("c9b98a")], [0.12, Color("5f8f4e")],
		[0.45, Color("7a6a4f")], [0.8, Color("d8d8d8")], [1.0, Color("ffffff")]]
	for y in img.get_height():
		for x in img.get_width():
			var v := img.get_pixel(x, y).r
			var c: Color = stops[0][1]
			for i in range(1, stops.size()):
				if v <= float(stops[i][0]):
					var a: Array = stops[i - 1]
					c = (a[1] as Color).lerp(stops[i][1], (v - float(a[0])) / maxf(0.0001, float(stops[i][0]) - float(a[0])))
					break
			img.set_pixel(x, y, c)


static func thumb_file(path: String) -> String:
	return "user://recent_thumbs/%s.png" % path.to_lower().md5_text()


## Keeps `img` (the map, captured when the project is saved) as the project's start screen picture.
static func save_thumb(path: String, img: Image) -> void:
	if img == null or img.is_empty():
		return
	DirAccess.make_dir_recursive_absolute("user://recent_thumbs")
	var t := img.duplicate() as Image
	var k := minf(1.0, 360.0 / t.get_width())
	t.resize(maxi(1, roundi(t.get_width() * k)), maxi(1, roundi(t.get_height() * k)), Image.INTERPOLATE_BILINEAR)
	t.save_png(thumb_file(path))
