class_name HeightmapDialog
extends ConfirmationDialog
## Gap 2 of build/reports/stamp-gap-research.md (docs/brush-design.md §3.2), Tools > Import heightmap... and Tools > Bake sculpt into heightmap...: the island's heightmap without an
## outside tool. IMPORT: pick an image (8 / 16 bit grey PNG or TIFF: black = low, white = high, north at the top) or a .npy (metres above sea); it is resampled to the layer's grid
## and written as a NEW file, and `terrain.heightmap` points at it. BAKE: the sculpt strokes are added to the heightmap in a new file, `terrain.heightmap` points at it and the sculpt is
## reset, all in ONE undo step (Undo gives the old file and the strokes back). Only layers up to 8 cells a side (the height brush's own guard). The work is tools/editor/heightmap_tools.py.

var ctx: EditorContext
var panel: Node  ## the BrushPanel (island_layer(), channel("height"))
var path_edit: LineEdit
var low_spin: SpinBox
var high_spin: SpinBox
var north_check: CheckBox
var note: Label
var browse: FileDialog
var job := "import"  ## "import" | "bake"


func setup(p_ctx: EditorContext, p_panel: Node) -> void:
	ctx = p_ctx
	panel = p_panel
	name = "heightmap_dialog"
	min_size = EditorTheme.dialog_px(Vector2i(560, 280), get_tree().root if is_inside_tree() else null)  # (in the tree already: screen pixels)
	var v := VBoxContainer.new()
	add_child(v)
	note = Label.new()
	note.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	note.custom_minimum_size.x = 520
	v.add_child(note)
	var row := HBoxContainer.new()
	row.name = "file_row"
	path_edit = LineEdit.new()
	path_edit.name = "path"
	path_edit.placeholder_text = "An image (.png, .tif) or a .npy heightmap"
	path_edit.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	path_edit.text_changed.connect(func(_t: String) -> void: _update())
	row.add_child(path_edit)
	var b := Button.new()
	b.text = "Browse..."
	b.pressed.connect(func() -> void: browse.popup_centered(EditorTheme.dialog_px(Vector2i(760, 480), get_tree().root)))
	row.add_child(b)
	v.add_child(row)
	var r2 := HBoxContainer.new()
	r2.name = "range_row"
	var l := Label.new()
	l.text = "Black is"
	r2.add_child(l)
	low_spin = _spin(-200.0)
	r2.add_child(low_spin)
	var l2 := Label.new()
	l2.text = "m, white is"
	r2.add_child(l2)
	high_spin = _spin(800.0)
	r2.add_child(high_spin)
	var l3 := Label.new()
	l3.text = "m above sea"
	r2.add_child(l3)
	v.add_child(r2)
	north_check = CheckBox.new()
	north_check.name = "north_up"
	north_check.text = "North is at the top of the image"
	north_check.button_pressed = true
	north_check.tooltip_text = "How an image viewer shows a map. Off: the bottom of the image is north (the file's own row order)."
	v.add_child(north_check)
	browse = FileDialog.new()
	browse.file_mode = FileDialog.FILE_MODE_OPEN_FILE
	browse.access = FileDialog.ACCESS_FILESYSTEM
	browse.filters = PackedStringArray(["*.png, *.tif, *.tiff, *.npy ; Heightmaps"])
	browse.file_selected.connect(func(f: String) -> void:
		path_edit.text = f
		_update())
	add_child(browse)
	confirmed.connect(_on_confirmed)


func _spin(value: float) -> SpinBox:
	var s := SpinBox.new()
	s.min_value = -2000.0
	s.max_value = 9000.0
	s.step = 1.0
	s.value = value
	s.custom_minimum_size.x = 90
	NumberGuard.spin(s, -2000.0, 9000.0)
	return s


func project_dir() -> String:
	return str(ctx.project.get("dir", "")) if ctx.project != null else ""


## "" when the action can run, else why not (the action's tooltip).
func unavailable(for_bake: bool) -> String:
	if ctx.doc.frozen:
		return "This project is frozen (read-only): work on a copy"
	var layer: String = panel.island_layer()
	if layer == "":
		return "No island layer"
	if project_dir() == "":
		return "Save the project first"
	var cells: Array = (ctx.doc.get_entity(layer).props.get("terrain", {}) as Dictionary).get("cells", [1, 1])
	if maxi(int(cells[0]), int(cells[1])) > 8:
		return "This layer is %d x %d cells: heightmap tools stop at 8 cells a side" % [int(cells[0]), int(cells[1])]
	if for_bake:
		var hc := panel.channel("height") as HeightChannel
		if hc == null or not panel.prepare() or hc.store == null or hc.store.keys().is_empty():
			return "Nothing is sculpted"
		if str((ctx.doc.get_entity(layer).props.get("terrain", {}) as Dictionary).get("heightmap", "")) == "":
			return "The island is made from a base shape: there is no heightmap file to bake into (import one first)"
	return ""


func open_import() -> void:
	job = "import"
	title = "Import heightmap"
	ok_button_text = "Import"
	note.text = "Import a heightmap for the island: an image (black = low, white = high) or a .npy in metres. It is resampled to the island's grid and saved as a new file in the layer folder; the old one is kept. One undo step."
	var layer: String = panel.island_layer()
	var rng = (ctx.doc.get_entity(layer).props.get("terrain", {}) as Dictionary).get("hm_range", [-200, 800]) if layer != "" else [-200, 800]
	low_spin.value = float(rng[0])
	high_spin.value = float(rng[1])
	path_edit.text = ""
	north_check.visible = true
	low_spin.get_parent().visible = true
	_update()
	popup_centered()


func _update() -> void:
	var p := path_edit.text.strip_edges()
	var is_npy := p.to_lower().ends_with(".npy")
	low_spin.get_parent().visible = job == "import" and not is_npy
	north_check.visible = job == "import" and not is_npy
	path_edit.get_parent().visible = job == "import"
	if job == "import" and p == "":
		DialogReason.set_ok(self, "Choose a heightmap file.", true)
	elif job == "import" and not FileAccess.file_exists(p):
		DialogReason.set_ok(self, "That file does not exist.")
	else:
		DialogReason.set_ok(self, "")


## Tools > Bake sculpt into heightmap...: asks first (it also resets the sculpt, one undo step).
func ask_bake() -> void:
	job = "bake"
	title = "Bake sculpt into heightmap"
	ok_button_text = "Bake"
	note.text = "Add every sculpt stroke to the heightmap: a new file is saved in the layer folder (the old one is kept), the island uses it, and the sculpt strokes are cleared. One undo step: Undo brings back the old file and the strokes."
	_update()
	popup_centered()


func _on_confirmed() -> void:
	run()


## Does the chosen job; returns the answer of the tool ({ok, file, ...} or {ok: false, error}). Posts the result.
func run() -> Dictionary:
	var why := unavailable(job == "bake")
	if why != "":
		ctx.messages.post(Messages.WARNING, why)
		return {"ok": false, "error": why}
	var layer: String = panel.island_layer()
	var res: Dictionary
	var extra: Command = null
	if job == "import":
		var p := path_edit.text.strip_edges()
		res = HeightmapJob.import_file(project_dir(), layer, p, low_spin.value, high_spin.value, not north_check.button_pressed)
	else:
		if ctx.doc.dirty and not ctx.actions.run("file.save"):
			pass  # a stub without a save action (suites): the tiles are on disk already
		res = HeightmapJob.bake(project_dir(), layer)
		if bool(res.get("ok", false)) and panel.prepare():
			extra = (panel.channel("height") as HeightChannel).reset_sculpt()
	if not bool(res.get("ok", false)):
		ctx.messages.post(Messages.ERROR, str(res.get("error", "the heightmap tool failed")))
		return res
	HeightmapJob.apply(ctx.doc, layer, str(res["file"]), "Import heightmap" if job == "import" else "Bake sculpt into heightmap", extra)
	ctx.messages.post(Messages.SUCCESS, "%s: the island uses %s now (Undo gives the old heightmap%s back)" % [
		"Heightmap imported" if job == "import" else "Sculpt baked (%d tiles)" % int(res.get("tiles", 0)), str(res["file"]), "" if job == "import" else " and the sculpt"])
	return res
