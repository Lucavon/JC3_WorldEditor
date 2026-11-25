class_name PackageDialog
extends ConfirmationDialog
## File > Export map package... (docs/map-packages.md, handbook 17): the project is built, then tools/editor/package.py writes one .zip that
## other players install by copying its dropzone folder into the game (its README.txt says how, and whether they need the mod DLL).
## Fields: name, author, description, where to save, and the other mods of the game profile the map is built on (e.g. blank_world).
## Author and folder are remembered per user. The pure helpers (errors, args, other_mods, result_text) are static for the tests.

signal export_requested(opts: Dictionary)  ## {name, author, description, path, with: Array[String]}

const CFG := "user://package.cfg"
const PROFILE := "editor"  ## the profile the editor installs into (build.py install's default)
const LIVE_MOD := "jc3mod_live"  ## the editor's live files: never part of a map
const NAME_RX := "^[A-Za-z0-9][A-Za-z0-9_.\\- ]{0,63}$"  ## the mod merger's mod names: the file name is the mod's name for players who merge

var cfg_path := CFG
var profiles_dir := ""  ## special-mods/profiles (tests point it elsewhere); "" = the game's
var project := ""
var name_edit: LineEdit
var author_edit: LineEdit
var desc_edit: LineEdit
var path_edit: LineEdit
var browse: Button
var with_box: VBoxContainer
var with_checks: Dictionary = {}  ## mod -> CheckBox
var _file: FileDialog


func _init() -> void:
	title = "Export map package"
	ok_button_text = "Build and export"
	var v := VBoxContainer.new()
	v.add_theme_constant_override("separation", 6)
	add_child(v)
	var help := Label.new()
	help.text = "Builds the project and saves it as one .zip. Other players copy its dropzone folder into their game; the readme inside says how."
	help.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	help.custom_minimum_size.x = 480
	help.add_theme_color_override("font_color", EditorTheme.color("dim"))
	v.add_child(help)
	var g := GridContainer.new()
	g.columns = 2
	g.add_theme_constant_override("h_separation", 10)
	v.add_child(g)
	name_edit = _row(g, "Name", "Shown to players in the readme")
	author_edit = _row(g, "Author", "Optional: your name or handle, shown in the readme")
	desc_edit = _row(g, "Description", "Optional: one line about the map")
	var pl := Label.new()
	pl.text = "Save as"
	g.add_child(pl)
	var ph := HBoxContainer.new()
	ph.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	path_edit = LineEdit.new()
	path_edit.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	path_edit.tooltip_text = "Where the .zip goes. Its file name is also the map's name for players who combine maps with the mod merger"
	path_edit.text_changed.connect(func(t: String) -> void: path_edit.tooltip_text = t)
	ph.add_child(path_edit)
	browse = Button.new()
	browse.text = "Browse..."
	browse.tooltip_text = "Pick the folder and file name"
	browse.pressed.connect(_browse)
	ph.add_child(browse)
	g.add_child(ph)
	for e: LineEdit in [name_edit, author_edit, desc_edit, path_edit]:
		e.text_changed.connect(func(_t: String) -> void: refresh())
	with_box = VBoxContainer.new()
	v.add_child(with_box)
	confirmed.connect(_on_confirmed)


func _row(g: GridContainer, label: String, tip: String) -> LineEdit:
	var l := Label.new()
	l.text = label
	g.add_child(l)
	var e := LineEdit.new()
	e.custom_minimum_size.x = 380
	e.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	e.tooltip_text = tip
	g.add_child(e)
	return e


## Opens the dialog for `p_project` (its name: the default package name and file name).
func open(p_project: String) -> void:
	project = p_project
	var cf := ConfigFile.new()
	cf.load(cfg_path)
	name_edit.text = project
	author_edit.text = str(cf.get_value("package", "author", ""))
	desc_edit.text = ""
	var folder := str(cf.get_value("package", "folder", OS.get_system_dir(OS.SYSTEM_DIR_DOCUMENTS).path_join("JC3 map packages")))
	_set_path(folder.path_join(project + ".zip"))
	_fill_with(other_mods(_profile_file(), project))
	refresh()
	popup_centered()


## A long path shows its end (the file name), the whole path is in the tooltip.
func _set_path(p: String) -> void:
	path_edit.text = p
	path_edit.caret_column = p.length()
	path_edit.tooltip_text = p


func _profile_file() -> String:
	var d := profiles_dir if profiles_dir != "" else Paths.game_dir().path_join("special-mods").path_join("profiles")
	return d.path_join(PROFILE + ".json")


func _fill_with(mods: Array) -> void:
	for c in with_box.get_children():
		c.queue_free()
	with_checks.clear()
	if mods.is_empty():
		return
	var l := Label.new()
	l.text = "Also include other mods of your game the map is built on:"
	with_box.add_child(l)
	for m: String in mods:
		var cb := CheckBox.new()
		cb.text = m
		cb.tooltip_text = "Bake %s's files into the package too (for example a world that removes the original islands)" % m
		with_box.add_child(cb)
		with_checks[m] = cb
	var h := Label.new()
	h.text = "Leave them off unless the map needs them: players get their files as part of yours."
	h.add_theme_color_override("font_color", EditorTheme.color("dim"))
	h.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	h.custom_minimum_size.x = 480
	with_box.add_child(h)


func refresh() -> void:
	var why := name_error(name_edit.text)
	if why == "":
		why = path_error(path_edit.text)
	DialogReason.set_ok(self, why, why.begins_with("Type"))


## The options as they stand: {name, author, description, path, with}.
func options() -> Dictionary:
	var w: Array[String] = []
	for m: String in with_checks:
		if (with_checks[m] as CheckBox).button_pressed:
			w.append(m)
	return {"name": name_edit.text.strip_edges(), "author": author_edit.text.strip_edges(), "description": desc_edit.text.strip_edges(),
		"path": path_edit.text.strip_edges(), "with": w}


func _on_confirmed() -> void:
	var o := options()
	var cf := ConfigFile.new()
	cf.load(cfg_path)
	cf.set_value("package", "author", o["author"])
	cf.set_value("package", "folder", str(o["path"]).get_base_dir())
	cf.save(cfg_path)
	export_requested.emit(o)


func _browse() -> void:
	if _file == null:
		_file = FileDialog.new()
		_file.file_mode = FileDialog.FILE_MODE_SAVE_FILE
		_file.access = FileDialog.ACCESS_FILESYSTEM
		_file.filters = PackedStringArray(["*.zip ; Map package"])
		_file.title = "Save the map package as"
		_file.file_selected.connect(func(p: String) -> void:
			_set_path(p if p.get_extension().to_lower() == "zip" else p + ".zip")
			refresh())
		add_child(_file)
	_file.current_path = path_edit.text
	_file.popup_centered_ratio(0.6)


# ---------------------------------------------------------------- pure helpers

static func name_error(n: String) -> String:
	if n.strip_edges() == "":
		return "Type a name for the map"
	if n.strip_edges().length() > 80:
		return "The name is longer than 80 characters"
	return ""


static func path_error(p: String) -> String:
	p = p.strip_edges()
	if p == "":
		return "Type where to save the .zip, or Browse..."
	if not p.is_absolute_path():
		return "Give the whole path (with the drive), or Browse..."
	if p.get_extension().to_lower() != "zip":
		return "The file name must end in .zip"
	if not RegEx.create_from_string(NAME_RX).search(p.get_file().get_basename()):
		return "Use letters, digits, spaces, _ . - in the file name (up to 64, starting with a letter or digit): players who merge maps use it as the map's name"
	return ""


## The other mods of a profile file (special-mods/profiles/<name>.json) that a map could need: not the project itself, not the live files.
static func other_mods(profile_json: String, p_project: String) -> Array:
	if not FileAccess.file_exists(profile_json):
		return []
	var d: Variant = JSON.parse_string(FileAccess.get_file_as_string(profile_json))
	if not d is Dictionary or not (d as Dictionary).get("mods") is Array:
		return []
	return (d["mods"] as Array).filter(func(m: Variant) -> bool: return m is String and m != p_project and m != LIVE_MOD)


## package.py's arguments for a build folder and the dialog's options; the result goes to json_path.
static func args(build_dir: String, o: Dictionary, json_path: String) -> Array:
	var a := ["export", build_dir, "--out", str(o["path"]), "--name", str(o["name"]), "--json", json_path]
	if str(o.get("author", "")) != "":
		a.append_array(["--author", str(o["author"])])
	if str(o.get("description", "")) != "":
		a.append_array(["--description", str(o["description"])])
	for m: String in o.get("with", []):
		a.append_array(["--with", m])
	return a


## The result toast: where it went, how big, and what players need beyond the launch options.
static func result_text(res: Dictionary) -> String:
	var mb := float(res.get("zip_bytes", 0)) / 1e6
	var t := "Map package saved: %s (%.0f MB)." % [str(res.get("zip", "")).get_file(), mb]
	var req: Dictionary = res.get("requires", {})
	match str(req.get("dll", "no")):
		"required":
			t += " Players need the mod DLL: it is a bigger world."
		"recommended":
			var dlcs: Array = (res.get("dlc", []) as Array).map(func(d: Dictionary) -> String: return str(d["dlc"]))
			t += " Runs without the mod DLL; owners of %s see it fully with it." % ", ".join(dlcs)
		_:
			var arcs: Array = (res.get("dlc", []) as Array).filter(func(d: Dictionary) -> bool: return str(d.get("archive", "")) != "").map(
				func(d: Dictionary) -> String: return str(d["dlc"]))
			t += " Players need no mod DLL." if arcs.is_empty() else " Players need no mod DLL; owners of %s also copy its dlc_win64 folder." % ", ".join(arcs)
	var w: Array = res.get("warnings", [])
	if not w.is_empty():
		t += " %d warning%s in the Output." % [w.size(), "" if w.size() == 1 else "s"]
	return t
