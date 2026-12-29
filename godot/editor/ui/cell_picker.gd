class_name CellPicker
extends ConfirmationDialog
## CP (docs/work-plans/editor-push-2026-10-22.md §2.5g #10): move an island on the world map. The island layer's `origin` row (schema widget
## `cell_picker`) gets a **Map…** button (PropEditor hunk); it opens this dialog: the New-project dialog's world map
## (WorldPicker) with the islands already there (installed mods and other projects, hatched; this project's own place is not
## counted as taken) and the island's area at its size. Click a cell = the island's new south-west cell; OK = one edit of
## `origin` (one undo step, as typing it). Overlapping another island is refused with its name.

signal picked(origin: Vector2)

static var ctx: EditorContext  ## set by the terrain features' install (BrushPanel.install); EditorTeardown calls clear() (no object in a static var at exit)

var picker: WorldPicker
var layer := ""
var _label: Label


## Lets go of the context (EditorTeardown).
static func clear() -> void:
	ctx = null


## The Map… button of the origin row's widget (ui/cell_picker_widget.gd; `editor` = that widget: it emits the new value).
static func button(editor) -> Button:
	var b := Button.new()
	b.text = "Map…"
	b.tooltip_text = "Pick the island's place on the world map (whole 4 km cells; islands already there are shown)."
	b.pressed.connect(func() -> void: open_for(editor))
	return b


## Opens the dialog for the selected island layer; OK emits the new origin through the row in its own representation.
static func open_for(editor) -> CellPicker:
	if ctx == null or ctx.selection == null:
		return null
	var lid: String = str(ctx.selection.primary)
	var e: Entity = ctx.doc.get_entity(lid)
	if e == null or e.kind != "layer":
		return null
	var d := CellPicker.new()
	d.setup(ctx.doc, lid, str(ctx.project.get("dir", "")))
	(editor as Node).get_tree().root.add_child(d)
	d.picked.connect(func(o: Vector2) -> void:
		editor._emit(o))  # the row's widget (cell_picker_widget.gd) keeps the model's representation
	var root := (editor as Node).get_tree().root
	d.popup_centered(EditorTheme.dialog_px(NewProjectDialog.fit_size(root.size), root))
	return d


func setup(doc: Document, p_layer: String, project_dir: String) -> void:
	layer = p_layer
	title = "Move the island"
	ok_button_text = "Move here"
	min_size = Vector2i(560, 420)
	var v := VBoxContainer.new()
	add_child(v)
	var l := Label.new()
	l.text = "Click the cell for the island's south-west corner (it keeps its size). Wheel = zoom, right drag = pan."
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.custom_minimum_size.x = 500
	v.add_child(l)
	picker = WorldPicker.new()
	picker.fixed_cells = true
	picker.size_flags_vertical = Control.SIZE_EXPAND_FILL
	picker.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	picker.custom_minimum_size = Vector2(480, 320)
	v.add_child(picker)
	_label = Label.new()
	_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_label.custom_minimum_size.x = 500
	v.add_child(_label)
	var e: Entity = doc.get_entity(layer)
	var o := Document.xz(e.props.get("origin", [0, 0]))
	var n := Placement.layer_cells(doc, layer)
	var own := project_dir.get_file().get_basename()
	if project_dir != "":
		var pj = JSON.parse_string(FileAccess.get_file_as_string(project_dir.path_join("project.json")))
		if pj is Dictionary:
			own = str(pj.get("name", own))
	picker.occupied = WorldPicker.load_occupied(BuildRunner.workspace().path_join(".."), project_dir.get_base_dir() if project_dir != "" else "", own)
	picker.set_selection(cell_of(o), Vector2i(int(n.x), int(n.y)))
	picker.selection_changed.connect(func(_d: bool) -> void: _update())
	confirmed.connect(func() -> void:
		if picker.overlaps(picker.cell, picker.cells).is_empty():
			picked.emit(picker.origin()))
	_update()


## The cell (0..7) whose south-west corner is world X/Z o.
static func cell_of(o: Vector2) -> Vector2i:
	return Vector2i(roundi((o.x - WorldPicker.WORLD_MIN) / WorldPicker.CELL), roundi((o.y - WorldPicker.WORLD_MIN) / WorldPicker.CELL))


func _update() -> void:
	var others := picker.overlaps(picker.cell, picker.cells)
	picker.warn = not others.is_empty()
	var o := picker.origin()
	_label.text = ("Overlaps %s: pick free cells." % ", ".join(others)) if not others.is_empty() else (
		"New origin X %.0f  Z %.0f. Everything on the island moves with it; Play rebuilds it there." % [o.x, o.y])
	DialogReason.set_ok(self, ("Overlaps %s: pick free cells." % ", ".join(others)) if not others.is_empty() else "")
	picker.queue_redraw()
