class_name NewProjectDialog
extends ConfirmationDialog
## U1: the New project dialog without engine jargon (UI-12: "New island", two columns that fit 1280 x 720 without scrolling: the
## world map on the left, the name / vegetation / base shape on the right). A name (the real absolute path updates while you type), the island's place picked on
## the world map (click = centre, drag = rectangle), its size in km (rounded up to whole 4 km cells and shown as such), a vegetation
## preset, and a warning (never a block) when the area overlaps vanilla land. SH1b: a **Shape** tab picks the island's base shape
## (ShapeSection: presets with thumbnails, sliders, New seed, live preview); `shape()` is read on Create. BuildPlay creates the
## project from `create_requested`.

signal create_requested(path: String, project_name: String, cell: Vector2i, cells: Vector2i, veg: String)

const MIN_SIZE := Vector2i(900, 560)  ## at 100 % (EditorTheme.dialog_px)
const CELL_KM := 4.0

var projects_dir := ""
var name_edit: LineEdit
var path_label: Label
var picker: WorldPicker
var w_km: SpinBox
var h_km: SpinBox
var size_label: Label
var veg_pick: OptionButton
var warn_label: Label
var msg_label: Label
var shape_section: ShapeSection
var _syncing := false


func _init() -> void:
	title = "New island"
	ok_button_text = "Create"
	min_size = MIN_SIZE  # UI-12: two columns that fit a 1280 x 720 window without scrolling
	wrap_controls = false  # the dialog keeps the size given to popup(); long wrapped labels must not grow it
	var cols := HBoxContainer.new()
	cols.name = "Columns"
	cols.add_theme_constant_override("separation", 16)
	add_child(cols)
	# left: where the island goes and how big (the world map)
	var v := VBoxContainer.new()
	v.name = "Place"
	v.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	cols.add_child(v)
	var h := HBoxContainer.new()
	v.add_child(h)
	var sl := Label.new()
	sl.text = "Size"
	h.add_child(sl)
	w_km = _spin(4.0)
	h.add_child(w_km)
	var x := Label.new()
	x.text = "×"
	h.add_child(x)
	h_km = _spin(4.0)
	h.add_child(h_km)
	var km := Label.new()
	km.text = "km (east-west × north-south)"
	h.add_child(km)
	size_label = Label.new()
	size_label.theme_type_variation = "SmallLabel"
	size_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	size_label.custom_minimum_size.x = 300
	v.add_child(size_label)
	picker = WorldPicker.new()
	picker.custom_minimum_size = Vector2(400, 260)
	picker.size_flags_vertical = Control.SIZE_EXPAND_FILL
	picker.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	picker.tooltip_text = "Click = centre the island there, drag = draw its area. Wheel zooms, right / middle drag pans."
	picker.selection_changed.connect(_on_picked)
	v.add_child(picker)
	var mh := Label.new()
	mh.text = "Click the map to place the island, drag to draw its area."
	mh.theme_type_variation = "DimLabel"
	mh.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	mh.custom_minimum_size.x = 300
	v.add_child(mh)
	warn_label = Label.new()  # a warn row: overlapping vanilla land or another island (never a block)
	warn_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	warn_label.custom_minimum_size.x = 300
	warn_label.add_theme_color_override("font_color", EditorTheme.color("warn"))
	v.add_child(warn_label)
	# right: name, vegetation, the base shape
	var r := VBoxContainer.new()
	r.name = "Fields"
	r.custom_minimum_size.x = 440
	cols.add_child(r)
	var l := Label.new()
	l.text = "Name"
	r.add_child(l)
	name_edit = LineEdit.new()
	name_edit.placeholder_text = "my_island (a-z, 0-9 and _; it also names the game files)"
	name_edit.text_changed.connect(func(_t: String) -> void: _update())
	r.add_child(name_edit)
	register_text_enter(name_edit)  # BR2: Enter in the name box = Create (when the name is valid)
	path_label = Label.new()
	path_label.theme_type_variation = "SmallLabel"
	path_label.add_theme_color_override("font_color", EditorTheme.color("dim"))
	path_label.autowrap_mode = TextServer.AUTOWRAP_ARBITRARY
	path_label.custom_minimum_size.x = 300
	r.add_child(path_label)
	msg_label = DialogReason.label_of(self)  # UF-2: beside the buttons, not in the column
	var vr := HBoxContainer.new()
	r.add_child(vr)
	var vl := Label.new()
	vl.text = "Grows by itself"
	vr.add_child(vl)
	veg_pick = OptionButton.new()
	var veg_def := Schemas.prop_def("layer", "vegetation.preset")  # the same words as in the island's properties
	for o: Dictionary in veg_def.get("options", [{"value": "normal", "label": "normal"}]):
		veg_pick.add_item(str(o["label"]))
		veg_pick.set_item_metadata(veg_pick.item_count - 1, o["value"])
		if o["value"] == veg_def.get("default", "normal"):
			veg_pick.select(veg_pick.item_count - 1)
	veg_pick.tooltip_text = "How much grows on the island without you painting it. What you paint always grows. You can change it later in the island's properties."
	veg_pick.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	vr.add_child(veg_pick)
	shape_section = ShapeSection.new()
	shape_section.name = "Shape"
	shape_section.compact()
	shape_section.error_changed.connect(_update)
	r.add_child(shape_section)
	confirmed.connect(_on_confirmed)
	picker.set_selection(Vector2i(1, 6), Vector2i(1, 1))


func _spin(value: float) -> SpinBox:
	var s := SpinBox.new()
	s.min_value = 1.0
	s.max_value = WorldPicker.MAX_CELLS * CELL_KM
	s.step = 0.5
	s.value = value
	s.value_changed.connect(_on_km)
	return s


func open(p_projects_dir: String) -> void:
	projects_dir = p_projects_dir
	picker.occupied = WorldPicker.load_occupied(BuildRunner.workspace().path_join(".."), projects_dir)  # SH1b
	name_edit.text = ""
	var free := first_free_cell(picker, picker.cells)  # open on free cells, not on top of an island
	if free.x >= 0:
		picker.set_selection(free, picker.cells)
	_update()
	var root := get_tree().root if is_inside_tree() else null
	min_size = EditorTheme.dialog_px(MIN_SIZE, root)
	popup_centered(EditorTheme.dialog_px(fit_size(root.size if root != null else Vector2i(1920, 1080)), root))  # SH1b / BR2
	name_edit.grab_focus()


# --- pure helpers ---------------------------------------------------------------------------------

## The first cell (row by row, from the current one) where `n` cells overlap no installed island or project and, when the vanilla
## map is known, hold no vanilla land (the dialog's own warning level, 0.05 km2); else the first island-free one; (-1, -1) when none.
static func first_free_cell(p: WorldPicker, n: Vector2i) -> Vector2i:
	var fallback := Vector2i(-1, -1)
	var cand: Array[Vector2i] = [p.cell]
	for y in range(0, WorldPicker.GRID - n.y + 1):
		for x in range(0, WorldPicker.GRID - n.x + 1):
			cand.append(Vector2i(x, y))
	for c in cand:
		if not p.overlaps(c, n).is_empty():
			continue
		if fallback.x < 0:
			fallback = c
		var ov := VanillaLand.overlap(WorldPicker.WORLD_MIN + VanillaLand.CELL * c.x, WorldPicker.WORLD_MIN + VanillaLand.CELL * c.y, n.x, n.y)
		if not ov["known"] or float(ov["land_km2"]) < 0.05:
			return c
	return fallback


## The dialog's size in a window of `win` px: the window minus a margin, at most 1200 x 760, never below min_size (UI-12: the
## content fits 1240 x 680, so a 1280 x 720 window shows it all without scrolling).
static func fit_size(win: Vector2i) -> Vector2i:
	return Vector2i(clampi(win.x - 40, MIN_SIZE.x, 1200), clampi(win.y - 40, MIN_SIZE.y, 760))


## Whole 4 km cells for a size in km (rounded up, at least one, at most the picker's limit).
static func cells_for_km(km: float) -> int:
	return clampi(ceili(km / CELL_KM - 0.0001), 1, WorldPicker.MAX_CELLS)


## The project folder for a name: the real absolute path with the platform's separators. An empty name shows the folder only.
static func path_text(dir: String, project_name: String) -> String:
	var p := dir.path_join(project_name + ".jc3proj") if project_name != "" else dir.path_join("")
	return p.replace("/", "\\") if OS.get_name() == "Windows" else p


## "" when the name is usable, else why not.
static func name_error(project_name: String, dir: String) -> String:
	if project_name == "":
		return "Type a name."
	if not RegEx.create_from_string("^[a-z][a-z0-9_]*$").search(project_name):
		return "The name must start with a letter and use only a-z, 0-9 and _ (got '%s')." % project_name
	if FileAccess.file_exists(dir.path_join(project_name + ".jc3proj").path_join("project.json")):
		return "A project with this name already exists."
	return ""


## "2 × 2 cells = 8 × 8 km" for the shown size.
static func size_text(cells: Vector2i) -> String:
	return "%d × %d cells of 4096 m = %s × %s km" % [cells.x, cells.y, _km(cells.x), _km(cells.y)]


static func _km(n: int) -> String:
	return str(int(n * CELL_KM))


# --- behaviour ------------------------------------------------------------------------------------

func _on_km(_v: float) -> void:
	if _syncing:
		return
	picker.set_cells_keep_centre(Vector2i(cells_for_km(w_km.value), cells_for_km(h_km.value)))
	_update()


func _on_picked(from_drag: bool) -> void:
	if from_drag:
		_syncing = true
		w_km.value = picker.cells.x * CELL_KM
		h_km.value = picker.cells.y * CELL_KM
		_syncing = false
	_update()


## The base shape to create the island with (terrain.shape).
func shape() -> Dictionary:
	return shape_section.spec()


func veg_value() -> String:
	return veg_pick.get_selected_metadata()


## Refreshes the path, the cell summary, the overlap warning and the Create button.
func _update() -> void:
	var nm := name_edit.text.strip_edges()
	path_label.text = path_text(projects_dir, nm) if projects_dir != "" else ""
	var cells := picker.cells
	shape_section.set_cells(cells)
	var o := picker.origin()
	var extra := ""
	if cells.x * cells.y > 4:
		extra = "  (a big island: building takes several minutes)"
	size_label.text = "%s, from X %.0f Z %.0f%s" % [size_text(cells), o.x, o.y, extra]
	var ov := VanillaLand.overlap(o.x, o.y, cells.x, cells.y)
	var others := picker.overlaps(picker.cell, cells)
	warn_label.text = VanillaLand.warning(ov)
	if not others.is_empty():  # SH1b: islands already there (a warning, never a block)
		warn_label.text = ("This area overlaps %s: two islands on the same cells show only one of them in the game. Move it to free "
			+ "cells (the outlined islands on the map) unless you mean to replace it.%s") % [", ".join(others),
			("\n" + warn_label.text) if warn_label.text != "" else ""]
	picker.warn = (ov["known"] and float(ov["land_km2"]) >= 0.05) or not others.is_empty()
	picker.queue_redraw()
	var err := name_error(nm, projects_dir) if projects_dir != "" else ""
	var bad := shape_section.error_text()  # a value the shape cannot use: Create would only fail
	if bad != "":
		DialogReason.set_ok(self, bad)
		return
	DialogReason.set_ok(self, "" if err == "" else ("Type a name for the project." if nm == "" else err), nm == "")


func _on_confirmed() -> void:
	var nm := name_edit.text.strip_edges()
	if name_error(nm, projects_dir) != "" or shape_section.error_text() != "":
		return
	create_requested.emit(projects_dir.path_join(nm + ".jc3proj"), nm, picker.cell, picker.cells, veg_value() if veg_value() != "normal" else "")
