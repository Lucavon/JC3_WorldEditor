class_name NewEarthDialog
extends ConfirmationDialog
## File > New Earth project... (W5 item 4, docs/work-plans/europe-map.md W5): a project made from the generated Earth. Step one is the WINDOW: the whole world (not
## generated yet: greyed with the reason), Europe (the whole 65 km window: creating is quick, building it takes hours), or a custom area: a block of Europe's cells
## put on the map by click or drag, or on a place found by name ("London"). The project keeps the window's world, so File > Import Earth data fits it. The
## dialog only chooses; BuildPlay runs tools/editor/new_earth.py as a job (progress card) and opens the project when it is made.

signal create_requested(path: String, project_name: String, window_id: String, cells_spec: String)

const EUROPE := "europe65"
const WORLD_REASON := "The whole world is not generated yet: it needs the world elevation download and its own build (docs/work-plans/world-map.md)."
const BIG_CELLS := 16  ## above this many cells the dialog says the build takes long
const MAX_CELLS_SIDE := 8

var projects_dir := ""
var name_edit: LineEdit
var path_label: Label
var world_btn: Button
var europe_btn: Button
var custom_btn: Button
var picker: EarthWindowPicker
var w_cells: SpinBox
var h_cells: SpinBox
var place_edit: LineEdit
var place_msg: Label
var summary: Label
var msg_label: Label
var places: EarthPlaces
var window_id := "custom"  ## "world" | "europe65" | "custom"
var _syncing := false


func _init() -> void:
	title = "New Earth project"
	ok_button_text = "Create"
	min_size = Vector2i(860, 500)
	wrap_controls = true  # the window grows to its content when the interface scale makes the content larger than the planned size
	var cols := HBoxContainer.new()
	cols.add_theme_constant_override("separation", 16)
	add_child(cols)
	var left := VBoxContainer.new()
	left.name = "Window"
	left.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	cols.add_child(left)
	var head := Label.new()
	head.text = "Window"
	head.theme_type_variation = "SectionHeader"
	left.add_child(head)
	var seg := HBoxContainer.new()
	var grp := ButtonGroup.new()
	for spec: Array in [["world", "World"], ["europe", "Europe"], ["custom", "Custom area"]]:
		var b := Button.new()
		b.toggle_mode = true
		b.button_group = grp
		b.text = spec[1]
		b.name = "window_" + str(spec[0])
		b.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		seg.add_child(b)
	world_btn = seg.get_child(0)
	europe_btn = seg.get_child(1)
	custom_btn = seg.get_child(2)
	world_btn.pressed.connect(func() -> void: _choose("world"))
	europe_btn.pressed.connect(func() -> void: _choose(EUROPE))
	custom_btn.pressed.connect(func() -> void: _choose("custom"))
	left.add_child(seg)
	var prow := HBoxContainer.new()
	place_edit = LineEdit.new()
	place_edit.name = "place"
	place_edit.placeholder_text = "Put the area on a place: London, Paris, France..."
	place_edit.tooltip_text = "A city, country or region of the Earth data, in any of its languages. Enter puts the area on the first match."
	place_edit.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	place_edit.clear_button_enabled = true
	place_edit.text_submitted.connect(_on_place)
	prow.add_child(place_edit)
	left.add_child(prow)
	place_msg = _label("", "SmallLabel")
	left.add_child(place_msg)
	picker = EarthWindowPicker.new()
	picker.name = "picker"
	picker.size_flags_vertical = Control.SIZE_EXPAND_FILL
	picker.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	picker.tooltip_text = "Click = an area of the chosen size around that cell, drag = draw the area. The grid is Europe's 16 x 16 cells of 4 km on the 65 km world."
	picker.selection_changed.connect(_on_picked)
	left.add_child(picker)
	var right := VBoxContainer.new()
	right.name = "Fields"
	right.custom_minimum_size.x = 400
	cols.add_child(right)
	var nl := Label.new()
	nl.text = "Name"
	right.add_child(nl)
	name_edit = LineEdit.new()
	name_edit.placeholder_text = "my_europe (a-z, 0-9 and _; it also names the game files)"
	name_edit.text_changed.connect(func(_t: String) -> void: _update())
	right.add_child(name_edit)
	register_text_enter(name_edit)
	path_label = _label("", "SmallLabel")
	path_label.autowrap_mode = TextServer.AUTOWRAP_ARBITRARY
	right.add_child(path_label)
	var sz := HBoxContainer.new()
	var sl := Label.new()
	sl.text = "Area"
	sz.add_child(sl)
	w_cells = _spin()
	sz.add_child(w_cells)
	var x := Label.new()
	x.text = "×"
	sz.add_child(x)
	h_cells = _spin()
	sz.add_child(h_cells)
	var cl := Label.new()
	cl.text = "cells of 4 km"
	sz.add_child(cl)
	right.add_child(sz)
	summary = _label("")
	right.add_child(summary)
	msg_label = DialogReason.label_of(self)  # UF-2: beside the buttons, not in the column
	confirmed.connect(_on_confirmed)


func _label(text: String, variation := "") -> Label:
	var l := Label.new()
	l.text = text
	if variation != "":
		l.theme_type_variation = variation
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.custom_minimum_size.x = 360
	return l


func _spin() -> SpinBox:
	var s := SpinBox.new()
	s.min_value = 1
	s.max_value = MAX_CELLS_SIDE
	s.step = 1
	s.value = 2
	s.tooltip_text = "Cells along this side (1 to %d). An area of 2 x 2 cells is 8 x 8 km." % MAX_CELLS_SIDE
	s.value_changed.connect(func(_v: float) -> void:
		if not _syncing:
			picker.set_block(picker.cell, Vector2i(int(w_cells.value), int(h_cells.value)))
			_update())
	return s


# --- opening ---------------------------------------------------------------------------------------

func open(p_projects_dir: String) -> void:
	projects_dir = p_projects_dir
	var europe_dir := EarthPlaces.earth_root().path_join(EUROPE)
	var have := europe_cells(EarthPlaces.earth_root())
	world_btn.disabled = true
	world_btn.tooltip_text = WORLD_REASON
	europe_btn.disabled = have == 0
	europe_btn.tooltip_text = "The whole Europe window: 16 x 16 cells, 65 km." if have > 0 else "The Europe cells are not generated (build/earth/%s/cells)." % EUROPE
	DialogReason.set_greyed(custom_btn, "" if have > 0 else "The Europe cells are not generated (build/earth/%s/cells)." % EUROPE)
	picker.load_preview(europe_dir)
	places = EarthPlaces.for_world(picker.world)
	picker.marks = []
	for r: Dictionary in places.rows:
		if r["kind"] == "city":
			picker.marks.append({"name": r["name"], "pos": Vector2(r["x"], r["z"])})
	name_edit.text = ""
	place_edit.text = ""
	place_msg.text = ""
	picker.set_block(Vector2i(4, 9), Vector2i(2, 2))
	_sync_spins()
	custom_btn.button_pressed = have > 0
	_choose("custom" if have > 0 else "world")
	if is_inside_tree():
		popup_centered(EditorTheme.dialog_px(NewProjectDialog.fit_size(get_tree().root.size), get_tree().root))
	name_edit.grab_focus()


## How many cells the generated Europe has (the .npy files of build/earth/europe65/cells); 0 = nothing to make a project from.
static func europe_cells(earth_root: String) -> int:
	var d := DirAccess.open(earth_root.path_join(EUROPE).path_join("cells"))
	if d == null:
		return 0
	var n := 0
	for f: String in d.get_files():
		if f.ends_with(".npy"):
			n += 1
	return n


# --- behaviour -------------------------------------------------------------------------------------

func _choose(id: String) -> void:
	window_id = id
	picker.interactive = id == "custom"
	if id == EUROPE:
		picker.set_block(Vector2i(0, 0), Vector2i(picker.grid, picker.grid))
	elif id == "custom" and picker.cells.x >= picker.grid:
		picker.set_block(Vector2i(4, 9), Vector2i(2, 2))
	w_cells.editable = id == "custom"
	h_cells.editable = id == "custom"
	place_edit.editable = id == "custom"
	_sync_spins()
	_update()


func _sync_spins() -> void:
	_syncing = true
	w_cells.value = picker.cells.x
	h_cells.value = picker.cells.y
	_syncing = false


func _on_picked(from_drag: bool) -> void:
	_sync_spins()
	_update()


## A place typed in: the area moves onto the first match (a city before a country before a region).
func _on_place(text: String) -> void:
	var rows := places.search(text, 1) if places != null else []
	if rows.is_empty():
		place_msg.text = ("No place called '%s' in the Earth data. Try a country (Switzerland, Austria, France, Italy) or a city (London, Paris, Berlin, Rome)." % text) if text.strip_edges() != "" else ""
		return
	var r: Dictionary = rows[0]
	picker.set_world_point(Vector2(r["x"], r["z"]))
	place_msg.text = "%s: %s" % [r["name"], EarthPlaces.describe(r)]


## The window id and cells spec the job gets: ("europe65", "all") or ("europe65", "cx,cz,nx,nz").
func window_spec() -> Dictionary:
	return {"window": EUROPE if window_id != "world" else "world", "cells": "all" if window_id == EUROPE else picker.spec()}


## "2 × 2 cells = 8 × 8 km, from cell x4 z9, a 67 MB heightmap" and what it costs.
static func summary_text(cells: Vector2i, first: Vector2i, whole: bool) -> String:
	var nodes := float(cells.x * 2048 + 1) * float(cells.y * 2048 + 1)
	var mb := nodes * 4.0 / 1048576.0
	var size_txt := "%.0f MB" % mb if mb < 1000.0 else "%.1f GB" % (mb / 1024.0)
	var km := "%d × %d km" % [cells.x * 4, cells.y * 4]
	var s := "%d × %d cells = %s%s. The heightmap takes %s on disk." % [cells.x, cells.y, km, "" if whole else ", from cell x%d z%d" % [first.x, first.y], size_txt]
	if whole:
		s += " Creating the project is quick; building all of Europe takes hours."
	elif cells.x * cells.y > BIG_CELLS:
		s += " A big area: building it takes a long time."
	else:
		s += " A small area builds in minutes."
	return s


func _update() -> void:
	var nm := name_edit.text.strip_edges()
	path_label.text = NewProjectDialog.path_text(projects_dir, nm) if projects_dir != "" else ""
	summary.text = WORLD_REASON if window_id == "world" else summary_text(picker.cells, picker.cell, window_id == EUROPE)
	var err := NewProjectDialog.name_error(nm, projects_dir) if projects_dir != "" else ""
	if window_id == "world":
		DialogReason.set_ok(self, WORLD_REASON)
	else:
		DialogReason.set_ok(self, "" if err == "" else ("Type a name for the project." if nm == "" else err), nm == "")
	picker.queue_redraw()


func _on_confirmed() -> void:
	var nm := name_edit.text.strip_edges()
	if NewProjectDialog.name_error(nm, projects_dir) != "" or window_id == "world":
		return
	var w := window_spec()
	create_requested.emit(projects_dir.path_join(nm + ".jc3proj"), nm, str(w["window"]), str(w["cells"]))
