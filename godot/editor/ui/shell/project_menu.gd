class_name ProjectMenu
extends RefCounted
## B2: the Project menu of the editor (split out of BuildPlay): New / Open / Recent / Save as copy, the start screen and the
## "two islands on the same spot" conflict dialog. BuildPlay creates it (`setup`) and keeps thin delegates for the names the rest of the
## editor and the suites call; the dialogs are children of the main control, jobs go through BuildPlay's runner and log pane.

var bp: BuildPlay
var new_dialog: NewProjectDialog
var earth_dialog: EarthImportDialog  ## W5: File > Import Earth data...
var model_dialog: ModelImportDialog  ## S3D-X: File > Import model...
var new_earth_dialog: NewEarthDialog  ## W5: File > New Earth project...
var open_dialog: FileDialog
var button: MenuButton
var _recent_popup: PopupMenu
var _confirm: ConfirmationDialog
var _confirm_action := Callable()
var copy_dialog: CopyProjectDialog  ## File > Save as copy..., Duplicate in the project list
var package_dialog: PackageDialog  ## File > Export map package... (docs/map-packages.md)
var format_dialog: ConfirmationDialog  ## UP-5: a project of an older format (convert it) or one a newer editor converted (open its earlier copy)
var _format_action := Callable()
var _conflict_dialog: ConfirmationDialog
var _conflict_next := Callable()
var _conflict_names: Array = []
var _conflict_ok := {}  ## project name -> true once the user chose "keep both"
var list: ProjectList  ## PL: the page with every project (File > Projects...), also what a start without a project shows


func setup(p_bp: BuildPlay) -> void:
	bp = p_bp
	var main: Control = bp.main
	var shell: Shell = bp.ctx.shell
	var m: ShellMenus = shell.menus
	button = m.button("File")
	button.tooltip_text = "Save, new / open a project (a *.jc3proj folder)"
	shell.bind_action("file.new", show_new, {"label": "New island...", "tooltip": "Make a new island project: where, how big, its base shape",
		"keywords": ["island", "create", "project", "new project"]})
	shell.bind_action("file.start_screen", toggle_list, {"label": "Projects...", "icon": "folder",
		"tooltip": "All your projects with a picture of each: open, export, duplicate or delete them, and take them out of the game",
		"checked": func() -> bool: return shell.page() == ProjectList.PAGE,
		"keywords": ["project list", "start screen", "welcome", "recent", "manage", "islands", "library", "overview"]})
	shell.bind_action("file.open", show_open, {"label": "Open project...", "tooltip": "Open a *.jc3proj project folder"})
	shell.bind_action("file.save_copy", show_copy, {"label": "Save as copy...", "tooltip": "Save the project under a new name and work on the copy"})
	shell.bind_action("file.export_package", show_package, {"label": "Export map package...",
		"tooltip": "Build the project and save it as one .zip that other players install through the game's dropzone folder",
		"keywords": ["share", "send", "package", "zip", "export", "publish", "release", "dropzone", "mod", "other players", "friends"],
		"available": func() -> String:
			if bp.project_path() == "" or not bp.doc.meta.has("project"):
				return "Open or create a project first"
			return "Wait for the running command to finish" if bp.chain_running() else ""})
	shell.bind_action("file.import_earth", func() -> void: earth_dialog.open(), {"label": "Import Earth data...",
		"tooltip": "Fill the project with the generated Earth regions, countries and cities. Shows what changes first; only imported things are replaced",
		"keywords": ["earth", "europe", "regions", "countries", "provinces", "cities", "capitals", "london", "paris", "import", "re-import"],
		"available": func() -> String: return EarthImportDialog.unavailable(bp.doc)})
	shell.bind_action("file.import_model", func() -> void: model_dialog.open(), {"label": "Import model...",
		"tooltip": "Bring a mesh from Blender (.glb, .gltf or .obj) into the project as a model: shows it, its size and textures, then adds it to the model browser under Project models",
		"keywords": ["blender", "glb", "gltf", "obj", "mesh", "3d model", "import", "rock", "sculpt", "texture", "fbx"],
		"available": func() -> String: return ModelImportDialog.unavailable(bp.doc, bp.project_path())})
	shell.bind_action("file.new_earth", func() -> void: new_earth_dialog.open(BuildPlay.projects_dir()), {"label": "New Earth project...",
		"tooltip": "Make a project from the generated Earth: pick a window (World, Europe or a custom area on the map), then Import Earth data fills it",
		"keywords": ["earth", "europe", "world", "window", "real", "map", "custom area", "project"]})
	shell.add_action_item("File", "New island...", "file.new")
	shell.add_action_item("File", "New Earth project...", "file.new_earth")
	shell.add_action_item("File", "Projects...", "file.start_screen")
	shell.add_action_item("File", "Open project...", "file.open")
	_recent_popup = PopupMenu.new()
	_recent_popup.name = "recent"
	_recent_popup.id_pressed.connect(func(i: int) -> void: request_open(str(_recent_popup.get_item_metadata(i))))
	m.add_submenu("File", "Recent", _recent_popup)
	shell.add_action_item("File", "Save as copy...", "file.save_copy")
	shell.add_action_item("File", "Export map package...", "file.export_package")
	m.add_separator("File")
	shell.add_action_item("File", "Import Earth data...", "file.import_earth")
	shell.add_action_item("File", "Import model...", "file.import_model")
	shell.add_action_item("File", "Project settings...", "file.project_settings")  # bound by main (ProjectSettingsDialog)
	m.add_separator("File")
	shell.add_action_item("File", "Quit", "file.quit")
	button.get_popup().about_to_popup.connect(_fill_recent)
	new_dialog = NewProjectDialog.new()
	new_dialog.create_requested.connect(_create_requested)
	main.add_child(new_dialog)
	new_earth_dialog = NewEarthDialog.new()
	new_earth_dialog.create_requested.connect(_create_earth_requested)
	main.add_child(new_earth_dialog)
	earth_dialog = EarthImportDialog.new()
	main.add_child(earth_dialog)
	earth_dialog.setup(bp.ctx, bp.project_path)
	model_dialog = ModelImportDialog.new()
	main.add_child(model_dialog)
	model_dialog.setup(bp.ctx, bp.project_path)
	open_dialog = FileDialog.new()
	open_dialog.file_mode = FileDialog.FILE_MODE_OPEN_DIR
	open_dialog.access = FileDialog.ACCESS_FILESYSTEM
	open_dialog.title = "Open a project folder (*.jc3proj)"
	open_dialog.current_dir = BuildPlay.projects_dir()
	open_dialog.size = Vector2i(760, 480)
	open_dialog.dir_selected.connect(request_open)
	main.add_child(open_dialog)
	_confirm = ConfirmationDialog.new()
	_confirm.confirmed.connect(func() -> void: _confirm_action.call())
	main.add_child(_confirm)
	format_dialog = ConfirmationDialog.new()
	format_dialog.confirmed.connect(func() -> void: _format_action.call())
	main.add_child(format_dialog)
	copy_dialog = CopyProjectDialog.new()
	copy_dialog.copy_requested.connect(_copy_requested)
	main.add_child(copy_dialog)
	package_dialog = PackageDialog.new()
	package_dialog.export_requested.connect(_export_package)
	main.add_child(package_dialog)
	_conflict_dialog = ConfirmationDialog.new()
	_conflict_dialog.title = "Two islands on the same spot"
	_conflict_dialog.add_button("Keep both", false, "keep")
	_conflict_dialog.confirmed.connect(_conflict_uninstall)
	_conflict_dialog.custom_action.connect(func(_a: StringName) -> void:
		_conflict_dialog.hide()
		_conflict_ok[bp.project_name()] = true
		_conflict_next.call())
	main.add_child(_conflict_dialog)
	list = ProjectList.new()
	list.setup(bp)


# ---------------------------------------------------------------- Open / New / Recent

static func load_recent(file: String = BuildPlay.RECENT_FILE) -> Array:
	return RecentProjects.load_list(file)


static func push_recent(list: Array, path: String) -> Array:
	return RecentProjects.push(list, path)


static func save_recent(list: Array, file: String = BuildPlay.RECENT_FILE) -> void:
	RecentProjects.save(list, file)


func _fill_recent() -> void:
	_recent_popup.clear()
	var list := load_recent()
	for i in list.size():
		_recent_popup.add_item(str(list[i]).get_file(), i)
		_recent_popup.set_item_metadata(i, list[i])
		_recent_popup.set_item_tooltip(i, list[i])
	if list.is_empty():
		_recent_popup.add_item("(none yet)", 0)
		_recent_popup.set_item_disabled(0, true)


## Opens a project folder: checks it, asks about unsaved changes, then reloads the editor scene on it.
func request_open(path: String) -> void:
	path = path.simplify_path()
	if not FileAccess.file_exists(path.path_join("project.json")):
		bp._say("Not a project (no project.json): %s" % path, Messages.WARNING)
		return
	if bp.runner.running:
		bp._say("A command is still running: cancel it first (its card, or the Output)", Messages.WARNING, {"show": "output"})
		return
	var fmt := JC3ProjLoader.format_status(path)
	if not fmt.is_empty():
		offer_format(path, fmt)
		return
	if bp.doc.dirty:
		_confirm.title = "Unsaved changes"
		_confirm.dialog_text = "Discard the unsaved changes of %s and open %s?" % [bp.project_name(), path.get_file()]
		_confirm_action = _switch_to.bind(path)
		_confirm.popup_centered()
		return
	_switch_to(path)


## UP-5: a project this editor cannot open as it is (JC3ProjLoader.format_status). Older: offer to convert it (copies of every changed
## file stay beside it). Converted by a newer editor: offer to open the copies it kept. Made by a newer editor: say to update.
func offer_format(path: String, fmt: Dictionary) -> void:
	var nm := path.get_file().get_basename()
	var mine := JC3ProjLoader.SCHEMA
	match str(fmt.get("state", "")):
		"older":
			format_dialog.title = "Convert the project"
			format_dialog.dialog_text = ("%s was made with an older version of the editor (project format %d; this version uses %d).\n\n"
				+ "Convert it now? A copy of every file the conversion changes is kept beside it, so the older version can still open it.") % [
				nm, int(fmt.get("schema", 0)), mine]
			format_dialog.ok_button_text = "Convert"
			_format_action = _format_job.bind(path, "migrate", "Convert " + nm)
			format_dialog.popup_centered()
		"restorable":
			var by := str(fmt.get("by", ""))
			format_dialog.title = "Project from a newer version"
			format_dialog.dialog_text = ("%s was converted by a newer version of the editor%s on %s (project format %d; this version uses %d).\n\n"
				+ "Open it as it was before that? The files the newer version wrote stay beside them (ending in .schema-%d), but edits made "
				+ "with the newer version are not in the earlier copy.") % [nm, " (" + by + ")" if by != "" else "", str(fmt.get("made", "?")),
				int(fmt.get("schema", 0)), mine, int(fmt.get("schema", 0))]
			format_dialog.ok_button_text = "Open the earlier copy"
			_format_action = _format_job.bind(path, "restore", "Open the earlier copy of " + nm)
			format_dialog.popup_centered()
		"newer":
			bp._say("%s was made with a newer version of the editor (project format %d; this version reads %d): update the editor to open it" % [
				nm, int(fmt.get("schema", 0)), mine], Messages.WARNING)
		_:
			bp._say("Cannot open %s: %s" % [nm, str(fmt.get("why", "unknown project format"))], Messages.WARNING)


## Converts the project (or puts back the earlier copy) in the background, then opens it (PlayController: kind "convert").
func _format_job(path: String, cmd: String, title: String) -> void:
	if bp._busy():
		return
	bp._last_kind = "convert"
	bp._ctx = {"new_path": path}
	bp.log_pane.begin(title)
	bp.runner.start([BuildRunner.py_job(title, "tools/editor/project_migrate.py", [cmd, path])])


func _switch_to(path: String) -> void:
	save_recent(push_recent(load_recent(), path))
	Engine.set_meta(BuildPlay.OPEN_META, path)
	bp.main.get_tree().reload_current_scene()


func show_open() -> void:
	open_dialog.popup_centered()


# New project

func show_new() -> void:
	new_dialog.open(BuildPlay.projects_dir())


## Dialog confirmed: create the project in the background (python new_project.py), then open it.
func _create_requested(path: String, project_name_: String, cell: Vector2i, cells: Vector2i, veg: String) -> void:
	if bp._busy():
		return
	var err := check_new(path, project_name_)
	if err != "":
		bp.log_pane.set_banner("New project failed: " + err, "fail")
		return
	bp._last_kind = "new"
	bp._ctx = {"new_path": path}
	bp.log_pane.begin("New project %s" % project_name_)
	bp.runner.start([BuildRunner.py_job("create " + project_name_, "tools/editor/new_project.py", new_args(path, project_name_, cell, cells, veg,
		new_dialog.shape()))])


## Dialog confirmed (File > New Earth project...): tools/editor/new_earth.py makes the project in the background, then it opens.
func _create_earth_requested(path: String, project_name_: String, window_id: String, cells_spec: String) -> void:
	if bp._busy():
		return
	var err := check_new(path, project_name_)
	if err != "":
		bp.log_pane.set_banner("New project failed: " + err, "fail")
		return
	bp._last_kind = "new"
	bp._ctx = {"new_path": path}
	bp.log_pane.begin("New Earth project %s" % project_name_)
	bp.runner.start([BuildRunner.py_job("create " + project_name_, "tools/editor/new_earth.py", earth_args(project_name_, window_id, cells_spec, path.get_base_dir()))])


## `new_earth.py create` arguments for the dialog's choices (below-normal priority: the editor stays usable while a big window is stitched).
static func earth_args(project_name_: String, window_id: String, cells_spec: String, out_dir: String) -> Array:
	return ["create", project_name_, "--window", window_id, "--cells", cells_spec, "--out", out_dir, "--priority", "below"]


static func check_new(path: String, name: String) -> String:
	if not RegEx.create_from_string("^[a-z][a-z0-9_]*$").search(name):
		return "the name must be a lower-case identifier (a-z, 0-9, _), got '%s'" % name
	if FileAccess.file_exists(path.path_join("project.json")):
		return "%s already exists" % path
	return ""


## `new_project.py new` arguments for the dialog's choices.
static func new_args(path: String, name: String, cell: Vector2i, cells: Vector2i, veg: String = "", shape: Dictionary = {}) -> Array:
	var a: Array = ["new", path, name, "--cell", "%d,%d" % [cell.x, cell.y]]
	if cells != Vector2i(1, 1):
		a.append_array(["--cells", "%d,%d" % [cells.x, cells.y]])
	if veg != "":
		a.append_array(["--veg", veg])
	if not shape.is_empty():  # SH1b: the dialog's base shape (default: new_project.py's hill)
		a.append_array(["--shape", ShapeSection.spec_arg(shape)])
	return a


## Creates a minimal valid project, BLOCKING (headless tests only; the editor uses the background job above).
## Returns "" or the error text.
static func create_project(path: String, name: String, cell_x: int, cell_z: int, cells: Vector2i = Vector2i(1, 1), veg: String = "") -> String:
	var err := check_new(path, name)
	if err != "":
		return err
	var out: Array = []
	var args: Array = [BuildRunner.workspace().path_join("tools/editor/new_project.py")]
	args.append_array(new_args(path, name, Vector2i(cell_x, cell_z), cells, veg))
	var code := OS.execute(BuildRunner.python(), args, out, true)
	if code != 0:
		return str(out[0]).strip_edges() if not out.is_empty() else "python failed (exit %d)" % code
	return ""


# ---------------------------------------------------------------- U1: the same spot twice

## Cells ("12_XX_ZZ") of the project's island layers, from the layer origins and terrain.cells.
func my_cells() -> Array:
	return cells_of(bp.doc)


## The "12_XX_ZZ" cells of a document's island layers, counted from the corner of the project's world as the builder names them (build.py layer_cells):
## 8 x 8 cells from (-16384, -16384) for the vanilla world, 16 x 16 from (-27648, -39936) for Europe.
static func cells_of(doc: Document) -> Array:
	var corner := WorldBounds.of_doc(doc).rect.position
	var out: Array = []
	for lid: String in doc.ids_of_kind("layer"):
		var p: Dictionary = doc.get_entity(lid).props
		var o: Vector2 = doc.world_pos(lid)
		var cs: Array = p["terrain"].get("cells", [1, 1]) if p.get("terrain") is Dictionary else [1, 1]
		var cx := int((o.x - corner.x) / 4096.0)
		var cz := int((o.y - corner.y) / 4096.0)
		for j in int(cs[1]):
			for i in int(cs[0]):
				out.append("12_%02d_%02d" % [cx + i, cz + j])
	return out


## True (and asks) when another mod of the game profile covers cells of this project: two islands on one spot.
func guard_conflict(next: Callable) -> bool:
	if _conflict_ok.get(bp.project_name(), false) or bp.link_connected():
		return false
	var names := PlayFlow.conflicting_mods(bp.project_name(), my_cells())
	if names.is_empty():
		return false
	_conflict_names = names
	_conflict_next = next
	_conflict_dialog.dialog_text = ("%s is installed in the game on the same cells as %s: you would get two islands on one spot.\n\n" \
		+ "Remove %s from the game first? (The project files stay; it only leaves the game's mod profile. The game must be closed.)") % [
		", ".join(names), bp.project_name(), ", ".join(names)]
	_conflict_dialog.ok_button_text = "Remove " + ", ".join(names)
	_conflict_dialog.popup_centered()
	return true


func _conflict_uninstall() -> void:
	remove_from_game(_conflict_names, _conflict_next, "then press Play again")


## Takes mods out of the game (its profile and the files it put into the dropzone; projects and the published copies stay). `then` runs when
## that went well. The game must be closed: `again` = what to do after closing it.
func remove_from_game(names: Array, then: Callable = Callable(), again: String = "then try again") -> void:
	if bp._busy():
		return
	var jobs: Array = [bp._status_job(func(running: bool) -> Variant:
		if running:
			bp._stop = {"kind": "fail", "msg": "Close the game first (it is running), %s." % again}
			return {"stop": "fail"}
		var ins: Array = []
		for n: String in names:
			ins.append(BuildRunner.py_job("uninstall " + n, "tools/editor/build.py", ["uninstall", n]))
		return {"insert": ins})]
	bp._last_kind = "uninstall"
	bp._ctx = {"names": names}
	bp._stop = {}
	bp._after_chain = then
	bp.log_pane.begin("Remove %s from the game" % ", ".join(names))
	bp.runner.start(jobs)


# ---------------------------------------------------------------- U1: Save as copy; PL: the project list

func show_copy() -> void:
	if not bp._busy() and not bp._no_project() and bp._save_if_dirty():
		copy_dialog.open(bp.project_path(), bp.project_name(), BuildPlay.projects_dir(), true)


## PL: a copy of any project, next to the others in the projects folder; the open project stays open.
func duplicate(path: String) -> void:
	if not bp._busy() and (not bp.is_open(path) or bp._save_if_dirty()):
		copy_dialog.open(path, ProjectCatalog.name_of(path), BuildPlay.projects_dir(), false)


func _copy_requested(src: String, dst: String, nm: String, opens: bool) -> void:
	DirAccess.make_dir_recursive_absolute(dst.get_base_dir())
	bp._last_kind = "copy" if opens else "duplicate"
	bp._ctx = {"new_path": dst}
	bp.log_pane.begin(("Save as copy: %s" if opens else "Duplicate as %s") % nm)
	bp.runner.start([BuildRunner.py_job("copy to " + nm, "tools/editor/new_project.py", ["copy", src, dst, nm])])


# ---------------------------------------------------------------- Export map package (docs/map-packages.md)

func show_package() -> void:
	if bp._busy() or bp._no_project():
		return
	package_dialog.open(bp.project_name(), bp.project_path())


## PL: the same for any project, open or not.
func export_project(path: String) -> void:
	if not bp._busy():
		package_dialog.open(ProjectCatalog.name_of(path), path)


## The chain: the same build as Build (F7; an unchanged project rebuilds nothing), then tools/editor/package.py. play_controller's
## on_chain_finished calls job_finished for the result.
func _export_package(o: Dictionary) -> void:
	var path := package_dialog.project_path
	var here := path == "" or bp.is_open(path)
	if bp._busy() or (here and not bp._save_if_dirty()):
		return
	var out := bp.build_dir() if here else ProjectCatalog.build_dir_of(path)
	bp._last_kind = "package"
	bp._ctx = {"package_json": out.path_join("work").path_join("package").path_join("result.json")}
	bp._stop = {}
	DirAccess.make_dir_recursive_absolute(str(bp._ctx["package_json"]).get_base_dir())
	if FileAccess.file_exists(bp._ctx["package_json"]):
		DirAccess.remove_absolute(bp._ctx["package_json"])
	bp.log_pane.begin("Export map package: %s" % o["name"])
	if here:
		bp.put_notes()
	bp.runner.start([bp._build_job() if here else bp._other_build_job(path, package_dialog.project, out),
		BuildRunner.py_job("export " + str(o["name"]), "tools/editor/package.py", PackageDialog.args(out, o, bp._ctx["package_json"]))])


## PlayController: the chain of an export or a duplicate ended well.
func job_finished(kind: String) -> void:
	if kind == "package":
		_package_finished()
		return
	bp.log_pane.set_banner("Made %s" % str(bp._ctx["new_path"]).get_file().get_basename(), "ok")
	list.select_path(str(bp._ctx["new_path"]))


func _package_finished() -> void:
	var p := str(bp._ctx.get("package_json", ""))
	var res: Variant = JSON.parse_string(FileAccess.get_file_as_string(p)) if FileAccess.file_exists(p) else null
	if not res is Dictionary or not res.get("ok", false):
		var why := str(res.get("error", "no result")) if res is Dictionary else "no result"
		bp.log_pane.set_banner("Export FAILED: %s" % why, "fail")
		return
	for w: String in res.get("warnings", []):
		bp.log_pane.append_line("warning: " + w, true)
	var zip := str(res["zip"])
	bp.log_pane.set_banner("Exported %s" % zip.get_file(), "warn" if not (res.get("warnings", []) as Array).is_empty() else "ok",
		PackageDialog.result_text(res), {"label": "Show in folder", "stays": true, "call": func() -> void: OS.shell_show_in_file_manager(zip)})


## PL: the project list: the first thing to see without a project to open, else File > Projects...
func show_start() -> void:
	list.show_page()


func toggle_list() -> void:
	if bp.ctx.shell.page() == ProjectList.PAGE:
		list.close()
	else:
		list.show_page()
