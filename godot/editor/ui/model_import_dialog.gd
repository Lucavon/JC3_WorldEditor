class_name ModelImportDialog
extends ConfirmationDialog
## S3D-X: File > Import model... Pick a Blender export (.glb / .gltf / .obj); the dialog shows the mesh in 3D, its size in metres, triangles, materials and textures,
## and what the importer will do about them (own texture / flat colour / vanilla rock per material); Import stores it as a project model
## (<project>/models/<name>/, ModelImport / tools/editor/import_mesh.py). It then shows in the model browser under "Project models" (Add > Prop / Static model)
## and is placed like any vanilla model. Reading the file runs off the main thread. Not an undo step: the model files are the project's own data (Remove in
## the browser deletes them); placing the model is undoable like any placement.

signal imported(record: Dictionary)

var ctx: EditorContext
var project_dir := Callable()  ## () -> the project folder ("" = none saved yet)
var file := ""
var info: Dictionary = {}
var file_button: Button
var file_label: Label
var name_edit: LineEdit
var up_pick: OptionButton
var unit_pick: OptionButton
var pivot_pick: OptionButton
var sink_spin: SpinBox
var scale_spin: SpinBox
var tris_spin: SpinBox
var collision_pick: OptionButton
var target_pick: OptionButton  ## 0 = a model to place, 1 = stamped into the terrain (the sculpt volume)
var x_spin: SpinBox
var z_spin: SpinBox
var yaw_spin: SpinBox
var op_pick: OptionButton
var _model_rows: Array = []  ## rows that only a model has (detail, collision)
var _terrain_rows: Array = []  ## rows that only the terrain target has (where, direction)
var table: Tree
var headline: Label
var notes_box: VBoxContainer
var status: Label
var preview: ModelPreview
var _picker: FileDialog
var _thread: Thread
var _again := false
var _busy := false
var _async := true  ## false in headless suites: plan_now() answers at once
var _glb := ""


func setup(p_ctx: EditorContext, p_project_dir: Callable) -> void:
	ctx = p_ctx
	project_dir = p_project_dir
	name = "model_import"
	title = "Import model"
	ok_button_text = "Import"
	min_size = EditorTheme.dialog_px(Vector2i(900, 560), get_tree().root if is_inside_tree() else null)  # (in the tree already: screen pixels)
	wrap_controls = true
	var cols := HBoxContainer.new()
	cols.name = "Columns"
	cols.add_theme_constant_override("separation", 20)
	add_child(cols)
	var left := VBoxContainer.new()
	left.name = "Settings"
	left.custom_minimum_size.x = 400
	cols.add_child(left)
	var right := VBoxContainer.new()
	right.name = "Model"
	right.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	cols.add_child(right)
	_build_left(left)
	_build_right(right)
	_picker = FileDialog.new()
	_picker.file_mode = FileDialog.FILE_MODE_OPEN_FILE
	_picker.access = FileDialog.ACCESS_FILESYSTEM
	_picker.title = "Choose a model exported from Blender (.glb is best)"
	_picker.filters = PackedStringArray(["*.glb, *.gltf, *.obj ; 3D models (glTF, OBJ)"])
	_picker.size = Vector2i(760, 480)
	_picker.file_selected.connect(choose_file)
	add_child(_picker)
	confirmed.connect(_on_confirmed)
	_apply_target()
	canceled.connect(_stop_thread)
	visibility_changed.connect(func() -> void:
		if not visible:
			_stop_thread())
	_check()


func _label(text: String, variation := "") -> Label:
	var l := Label.new()
	l.text = text
	if variation != "":
		l.theme_type_variation = variation
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.custom_minimum_size.x = 360
	return l


func _row(parent: Control, text: String, control: Control, tip: String) -> void:
	var r := HBoxContainer.new()
	var l := Label.new()
	l.text = text
	l.custom_minimum_size.x = 130
	l.tooltip_text = tip
	r.add_child(l)
	control.tooltip_text = tip
	control.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	r.add_child(control)
	parent.add_child(r)


func _pick(items: Array, tip: String, reread := false) -> OptionButton:
	var o := OptionButton.new()
	for it: Array in items:
		o.add_item(str(it[1]) if it.size() > 1 and it[1] is String else str(it[0]))
	o.tooltip_text = tip
	o.item_selected.connect(func(_i: int) -> void:
		if reread:
			request_plan()  # the axis / unit changes what the file means: read it again
		else:
			_settings_changed())
	return o


func _spin(lo: float, hi: float, step: float, value: float, suffix: String, arrow := 0.0) -> SpinBox:
	var s := SpinBox.new()
	s.min_value = lo
	s.max_value = hi
	s.step = step
	if arrow > 0.0:
		s.custom_arrow_step = arrow
	s.value = value
	s.suffix = suffix
	s.allow_greater = true  # numbers can always be typed past the range (docs/ui-guidelines.md 4a)
	s.value_changed.connect(func(_v: float) -> void: _settings_changed())
	return s


func _build_left(box: VBoxContainer) -> void:
	box.add_child(_label("Brings a mesh from Blender (or any 3D program) into this project as a model you can place like the game's own. "
		+ "In Blender: File > Export > glTF 2.0, format glTF Binary, Apply Modifiers on, Compression off.", "DimLabel"))
	file_button = Button.new()
	file_button.name = "choose"
	file_button.text = "Choose file..."
	file_button.tooltip_text = ".glb / .gltf (recommended) or .obj with its .mtl and textures next to it"
	file_button.pressed.connect(func() -> void: _picker.popup_centered())
	box.add_child(file_button)
	file_label = _label("", "SmallLabel")
	box.add_child(file_label)
	name_edit = LineEdit.new()
	name_edit.name = "name"
	name_edit.placeholder_text = "lower-case letters, digits, _"
	name_edit.text_changed.connect(func(_t: String) -> void: _check())
	_row(box, "Name", name_edit, "The model's name in the project and the model browser. Importing the same name again replaces that model")
	up_pick = _pick([["y", "Y is up (glTF from Blender)"], ["z", "Z is up (OBJ from Blender)"]], "Which axis points up in the file. Blender's glTF export already turns it to Y up; an OBJ keeps Blender's Z up by default", true)
	_row(box, "Up axis", up_pick, up_pick.tooltip_text)
	unit_pick = _pick(ModelImport.UNITS, "What one unit of the file is. Blender's default is metres", true)
	_row(box, "File unit", unit_pick, unit_pick.tooltip_text)
	scale_spin = _spin(0.001, 1000.0, 0.001, 1.0, " x", 0.1)
	scale_spin.name = "scale"
	_row(box, "Extra scale", scale_spin, "Makes the model bigger or smaller on top of the unit (the model's size in metres is shown on the right)")
	pivot_pick = _pick(ModelImport.PIVOTS, "Where the model's origin sits: the point that stands on the spot you click")
	pivot_pick.select(1)
	_row(box, "Origin", pivot_pick, pivot_pick.tooltip_text)
	sink_spin = _spin(0.0, 50.0, 0.05, 0.0, " m")
	sink_spin.name = "sink"
	_row(box, "Sink", sink_spin, "Lowers the model into the ground (rocks look better a little buried: 0.1 - 0.3 m)")
	tris_spin = _spin(100.0, 500000.0, 1.0, float(ModelImport.DEFAULT_TRIS), " triangles", 1000.0)
	tris_spin.name = "tris"
	_row(box, "Detail (nearest)", tris_spin, "The nearest level of detail keeps at most this many triangles (more is reduced); three more levels are made for distance")
	collision_pick = _pick(ModelImport.COLLISIONS, "How solid the model is: pieces that fit the shape, one hull, or nothing")
	_row(box, "Collision", collision_pick, collision_pick.tooltip_text)
	_model_rows = [tris_spin.get_parent(), collision_pick.get_parent()]
	target_pick = _pick([["model", "A model (place it like any model)"], ["terrain", "Terrain (stamped into the sculpt volume)"]],
		"A model stands on the ground as an object. Terrain turns the mesh into real ground (caves, arches, boulders as terrain, with the terrain's own materials and textures): it needs a 3D sculpt layer")
	_row(box, "Becomes", target_pick, target_pick.tooltip_text)
	box.move_child(target_pick.get_parent(), 3)
	x_spin = _spin(-1000000.0, 1000000.0, 0.5, 0.0, " m")
	x_spin.name = "x"
	x_spin.allow_lesser = true
	_row(box, "World X", x_spin, "Where the model's origin goes: world X (east). The map's coordinates readout shows it")
	z_spin = _spin(-1000000.0, 1000000.0, 0.5, 0.0, " m")
	z_spin.name = "z"
	z_spin.allow_lesser = true
	_row(box, "World Z", z_spin, "World Z (south). North is minus Z")
	yaw_spin = _spin(-360.0, 360.0, 1.0, 0.0, " deg")
	yaw_spin.name = "yaw"
	_row(box, "Heading", yaw_spin, "Turns the model about the vertical axis (0 = its front to the north, 90 = east)")
	op_pick = _pick([["add", "Add rock"], ["sub", "Dig a hole"]], "Add makes the mesh solid ground; dig carves its shape out of the ground (a cave, a pit)")
	_row(box, "Mode", op_pick, op_pick.tooltip_text)
	_terrain_rows = [x_spin.get_parent(), z_spin.get_parent(), yaw_spin.get_parent(), op_pick.get_parent()]
	status = _label("", "SmallLabel")
	status.name = "Status"
	box.add_child(status)


func _build_right(box: VBoxContainer) -> void:
	preview = ModelPreview.new()
	preview.name = "preview"
	preview.set_view_height(260)
	box.add_child(preview)
	headline = _label("Choose a file to see what it holds.")
	headline.name = "Headline"
	box.add_child(headline)
	table = Tree.new()
	table.name = "Materials"
	table.columns = 4
	table.column_titles_visible = true
	table.hide_root = true
	table.select_mode = Tree.SELECT_ROW
	table.custom_minimum_size = Vector2(440, 110)
	table.size_flags_vertical = Control.SIZE_EXPAND_FILL
	for i in 4:
		table.set_column_title(i, ["Material", "Triangles", "Texture", "Becomes"][i])
		table.set_column_expand(i, i == 0 or i == 3)
		table.set_column_custom_minimum_width(i, 0 if i in [0, 3] else 90)
	table.item_edited.connect(func() -> void: _settings_changed())
	box.add_child(table)
	notes_box = VBoxContainer.new()
	notes_box.name = "Notes"
	box.add_child(notes_box)


# --- opening ----------------------------------------------------------------------------------------

## Shows the dialog. `path`: a file to read at once ("" = start with the file chooser). False (and why) when the project cannot take a model.
func open(path := "") -> bool:
	var why := unavailable(ctx.doc, str(project_dir.call()))
	if why != "":
		ctx.messages.post(Messages.WARNING, why)
		return false
	_reset()
	var layer := EarthImport.target_layer(ctx.doc)
	if layer != "":  # the terrain target starts at the island layer's middle (a LOD 12 cell is 4096 m)
		var o := ctx.doc.world_pos(layer)
		x_spin.value = o.x + 256.0
		z_spin.value = o.y + 256.0
	if is_inside_tree():
		var root := get_tree().root
		popup_centered(EditorTheme.dialog_px(Vector2i(clampi(root.size.x - 80, 900, 1100), clampi(root.size.y - 80, 560, 700)), root))
	if path != "":
		choose_file(path)
	elif is_inside_tree():
		_picker.popup_centered()
	return true


## "" when a model can be imported now, else why not.
static func unavailable(doc: Document, dir: String) -> String:
	if doc != null and doc.frozen:
		return "This project is read-only (frozen): save a copy to import into."
	if dir == "":
		return "Save the project first: the model is stored in the project's folder."
	return ""


func _reset() -> void:
	file = ""
	info = {}
	file_label.text = ""
	name_edit.text = ""
	headline.text = "Choose a file to see what it holds."
	table.clear()
	preview.clear()
	_clear(notes_box)
	status.text = ""
	_check()


func _clear(box: Control) -> void:
	for c in box.get_children():
		box.remove_child(c)
		c.queue_free()


func choose_file(path: String) -> void:
	file = path
	file_label.text = path
	if name_edit.text == "" or ModelImport.valid_name(name_edit.text):
		var nm := ModelImport.default_name(path)
		if name_edit.text == "" or name_edit.text == _auto_name:
			name_edit.text = nm
		_auto_name = nm
	if path.get_extension().to_lower() == "obj":
		up_pick.select(1)  # Blender's OBJ export keeps Z up
	elif path.get_extension().to_lower() in ["glb", "gltf"]:
		up_pick.select(0)
	request_plan()


var _auto_name := ""


func up_value() -> String:
	return "z" if up_pick.selected == 1 else "y"


func unit_value() -> float:
	return float(ModelImport.UNITS[maxi(unit_pick.selected, 0)][1])


# --- reading the file --------------------------------------------------------------------------------

## Reads the file again (axis / unit changed). One read at a time; a change while reading queues one more.
func request_plan() -> void:
	if file == "":
		return
	if _busy:
		_again = true
		return
	_busy = true
	status.text = "Reading the file ..."
	_check()
	_glb = ProjectSettings.globalize_path("user://model_import_preview.glb")
	var f := file
	var up := up_value()
	var unit := unit_value()
	if not _async or not is_inside_tree():
		_plan_done(ModelImport.plan(f, up, unit, _glb), f)
		return
	_thread = Thread.new()
	_thread.start(func() -> void:
		var r := ModelImport.plan(f, up, unit, _glb)
		_plan_done.call_deferred(r, f))


func _plan_done(r: Dictionary, f: String) -> void:
	if _thread != null:
		_thread.wait_to_finish()
		_thread = null
	_busy = false
	if _again:
		_again = false
		request_plan()
		return
	if f != file:
		return
	info = r
	_show_info()
	_check()


func _stop_thread() -> void:
	_again = false
	if _thread != null:
		_thread.wait_to_finish()
		_thread = null
	_busy = false


func _show_info() -> void:
	_clear(notes_box)
	table.clear()
	if info.has("error"):
		headline.text = ""
		status.text = str(info["error"])
		preview.clear()
		return
	var sz: Array = info.get("size", [0, 0, 0])
	headline.text = "%d triangles, %.2f x %.2f x %.2f m (width x height x depth)" % [int(info.get("tris", 0)), float(sz[0]), float(sz[1]), float(sz[2])]
	status.text = ""
	if FileAccess.file_exists(_glb):
		preview.show_glb(_glb, file.get_file())
	var root := table.create_item()
	for m: Dictionary in info.get("materials", []):
		var it := table.create_item(root)
		it.set_text(0, str(m.get("name", "")))
		it.set_text(1, str(int(m.get("tris", 0))))
		var tex := ""
		if m.get("texture") != null:
			var ts: Variant = m.get("texture_size")
			tex = "%s%s" % [str(m["texture"]), " %dx%d" % [int(ts[0]), int(ts[1])] if ts is Array and (ts as Array).size() == 2 else ""]
		else:
			var c: Array = m.get("base_colour", [0.8, 0.8, 0.8, 1])
			tex = "colour %.2f %.2f %.2f" % [float(c[0]), float(c[1]), float(c[2])]
		var extras := PackedStringArray()
		if m.get("normal_texture", false):
			extras.append("normal map")
		if float(m.get("metallic", 0.0)) > 0.0:
			extras.append("metal")
		if m.get("emissive", false):
			extras.append("glow")
		if not extras.is_empty():
			tex += " + " + ", ".join(extras)
		it.set_text(2, tex)
		it.set_text_overrun_behavior(2, TextServer.OVERRUN_TRIM_ELLIPSIS)
		it.set_tooltip_text(2, tex)
		it.set_cell_mode(3, TreeItem.CELL_MODE_RANGE)
		it.set_editable(3, true)
		it.set_metadata(0, str(m.get("name", "")))
		it.set_metadata(1, {"mode": _mode_index(str(m.get("mode", "flat"))), "look": 0})
		_show_choices(it, is_terrain())
	_shown_terrain = is_terrain()
	table.set_column_title(3, "Ground" if _shown_terrain else "Becomes")
	var notes: Array = (info.get("notes", []) as Array).duplicate()
	notes.append_array(info.get("warnings", []))
	for n: String in notes:
		var l := _label(n, "DimLabel")
		notes_box.add_child(l)


static func _mode_index(mode: String) -> int:
	for i in ModelImport.MODES.size():
		if ModelImport.MODES[i][0] == mode:
			return i
	return 1


# --- the settings -----------------------------------------------------------------------------------

func _settings_changed() -> void:
	_apply_target()
	_check()


var _shown_terrain := false


func is_terrain() -> bool:
	return target_pick != null and target_pick.selected == 1


## Shows the rows of the chosen target: a model has detail / collision and per-material choices, terrain has a place and a direction.
func _apply_target() -> void:
	var terrain := is_terrain()
	for r: Control in _model_rows:
		r.visible = not terrain
	for r: Control in _terrain_rows:
		r.visible = terrain
	if terrain != _shown_terrain and table.get_root() != null:        # the table's last column is the model's texture mode or the terrain's ground
		var it := table.get_root().get_first_child()
		while it != null:
			var mt: Dictionary = it.get_metadata(1)
			mt["look" if _shown_terrain else "mode"] = int(it.get_range(3))
			it.set_metadata(1, mt)
			_show_choices(it, terrain)
			it = it.get_next()
		_shown_terrain = terrain
		table.set_column_title(3, "Ground" if terrain else "Becomes")
	table.visible = true


## Fills a material row's last cell with the choices of the shown target and selects the row's remembered one.
func _show_choices(it: TreeItem, terrain: bool) -> void:
	var opts := ""
	var list: Array = ModelImport.LOOKS if terrain else ModelImport.MODES
	for o: Array in list:
		opts += ("," if opts != "" else "") + str(o[1])
	var mt: Dictionary = it.get_metadata(1)
	it.set_text(3, opts)
	it.set_range(3, float(clampi(int(mt.get("look" if terrain else "mode", 0)), 0, list.size() - 1)))


## The settings the importer stores (import_mesh.SETTING_KEYS): only what differs from the defaults.
func settings() -> Dictionary:
	var s := {}
	s["pivot"] = str(ModelImport.PIVOTS[maxi(pivot_pick.selected, 0)][0])
	if sink_spin.value > 0.0:
		s["sink"] = snappedf(sink_spin.value, 0.001)
	if absf(scale_spin.value - 1.0) > 1e-9:
		s["scale"] = snappedf(scale_spin.value, 0.0001)
	if int(tris_spin.value) != ModelImport.DEFAULT_TRIS:
		s["tris"] = int(tris_spin.value)
	s["collision"] = str(ModelImport.COLLISIONS[maxi(collision_pick.selected, 0)][0])
	var mats := {}
	var looks := {}
	var it := table.get_root().get_first_child() if table.get_root() != null else null
	while it != null:
		var mt: Dictionary = it.get_metadata(1) if it.get_metadata(1) is Dictionary else {"mode": 1, "look": 0}
		var mode_i := int(mt.get("mode", 1))
		var look_i := int(mt.get("look", 0))
		if _shown_terrain:
			look_i = int(it.get_range(3))
		else:
			mode_i = int(it.get_range(3))
		var mode := str(ModelImport.MODES[clampi(mode_i, 0, ModelImport.MODES.size() - 1)][0])
		mats[str(it.get_metadata(0))] = {"mode": mode}
		var look := str(ModelImport.LOOKS[clampi(look_i, 0, ModelImport.LOOKS.size() - 1)][0])
		if look_i != 0:
			looks[str(it.get_metadata(0))] = look
		it = it.get_next()
	if not mats.is_empty():
		s["materials"] = mats
	if not looks.is_empty():
		s["terrain_looks"] = looks
	return s


func _check() -> void:
	var nm := name_edit.text
	var why := ""
	if file == "":
		DialogReason.set_ok(self, "Choose a file", true)
		return
	if _busy:
		DialogReason.set_ok(self, "Reading the file ...", true)
		return
	if info.has("error") or info.is_empty():
		why = "The file cannot be read"
	elif not ModelImport.valid_name(nm):
		why = "Name: lower-case letters, digits and _ (up to 40)"
	if why == "" and is_terrain() and EarthImport.target_layer(ctx.doc) == "":
		why = "The project has no island layer to sculpt into"
	DialogReason.set_ok(self, why, false)
	if why == "" and name_taken(nm):
		status.text = "The project already has a model called %s: importing replaces it." % nm
	elif why == "" and not status.text.begins_with("Reading"):
		status.text = ""


func name_taken(nm: String) -> bool:
	for r: Dictionary in ModelImport.records(str(project_dir.call())):
		if str(r.get("name", "")) == nm:
			return true
	return false


# --- importing --------------------------------------------------------------------------------------

func _on_confirmed() -> void:
	do_import()


## Stores the shown file as a project model. Returns the record ({} on failure; the message says why).
func do_import() -> Dictionary:
	if is_terrain():
		return do_import_terrain()
	var dir: String = str(project_dir.call())
	var nm := name_edit.text
	var job := ctx.messages.begin_job("Importing model %s" % nm, {"output": false, "step": "building its preview"})
	var rec := ModelImport.apply(dir, nm, file, up_value(), unit_value(), settings(), name_taken(nm))
	if rec.has("error"):
		ctx.messages.end_job(job, Messages.ERROR, "Import failed: %s" % str(rec["error"]))
		return {}
	ctx.messages.end_job(job, Messages.SUCCESS, "Model %s imported (%d triangles). Add > Prop or Static model, Project models." % [nm, int(rec.get("tris", 0))])
	imported.emit(rec)
	return rec


## The terrain target: the mesh is stored as a project model too (so it can be stamped again or placed as an object), then stamped into the island layer's
## sculpt volume as ONE undo step ("Import terrain: <name>"): an op-log record the game, the builder and the editor's 3D sculpt layer all replay.
func do_import_terrain() -> Dictionary:
	var dir: String = str(project_dir.call())
	var nm := name_edit.text
	var w := Vector2(x_spin.value, z_spin.value)
	var gy := ScatterFeature.ground_at(ctx, w)
	if is_nan(gy):
		ctx.messages.post(Messages.WARNING, "The ground height at that spot is not known yet: build the project once (Build) or pick a spot on an island layer.")
		return {}
	var layer := EarthImport.target_layer(ctx.doc)
	if layer == "":
		ctx.messages.post(Messages.WARNING, "The project has no island layer to sculpt into.")
		return {}
	var job := ctx.messages.begin_job("Importing %s into the terrain" % nm, {"output": false, "step": "reading the mesh"})
	var rec := ModelImport.apply(dir, nm, file, up_value(), unit_value(), settings(), name_taken(nm))
	if rec.has("error"):
		ctx.messages.end_job(job, Messages.ERROR, "Import failed: %s" % str(rec["error"]))
		return {}
	var store := Sculpt3dStore.of(ctx.doc, layer, dir)
	var vs := 0.5
	for r: Dictionary in store.records:
		if float(r.get("vs", 0.0)) > 0.0:
			vs = float(r["vs"])
			break
	var op := "sub" if op_pick.selected == 1 else "add"
	var st := ModelImport.terrain_record(dir, nm, [w.x, gy, w.y], yaw_spin.value, op, vs)
	if st.has("error"):
		ctx.messages.end_job(job, Messages.ERROR, "Import failed: %s" % str(st["error"]))
		return {}
	st["n"] = Sculpt3dStore.next_n(ctx.doc)
	ctx.doc.execute(Sculpt3dEdit.new(store, Sculpt3dStore.normalised(st), "Import terrain: %s" % nm, false))
	ctx.messages.end_job(job, Messages.SUCCESS, "%s stamped into the terrain (%d triangles). Save to keep; Ctrl+Z undoes." % [nm, int(st.get("nt", 0))],
		{"action": {"label": "Undo", "action": "edit.undo"}})
	imported.emit(rec)
	return rec

