class_name ProjectSettingsDialog
extends AcceptDialog
## File > Project settings... (plan §4.2): the project's own settings rendered from the schema like the Inspector: the project.json
## section (ProjectSource: name, read-only flag, build folder, game world index, detail preset) and one section per layer (its
## EntitySource: an island's cells, origin, heights, vegetation preset ...; the same rows the Inspector shows when the layer is
## selected). Every edit is one undo step (project scope for project.json, the layer's scope for a layer) and is saved with the project.

const SIZE := Vector2i(640, 600)

var ctx: EditorContext
var project_panel: PropertyPanel
var layer_panels: Dictionary = {}  ## layer id -> PropertyPanel
var _box: VBoxContainer


func setup(p_ctx: EditorContext) -> void:
	ctx = p_ctx
	name = "project_settings"
	title = "Project settings"
	ok_button_text = "Close"
	min_size = EditorTheme.dialog_px(Vector2i(480, 360), get_tree().root if is_inside_tree() else null)  # (in the tree already: screen pixels)
	var scroll := ScrollContainer.new()
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	scroll.custom_minimum_size = Vector2(SIZE.x - 32, SIZE.y - 96)
	add_child(scroll)
	_box = VBoxContainer.new()
	_box.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	scroll.add_child(_box)
	ctx.doc.bus.project_changed.connect(func(_k: String) -> void:
		if project_panel != null and is_instance_valid(project_panel):
			project_panel.refresh())


## Rebuilds the sections (the layers may have changed since the last time) and shows the dialog.
func open() -> void:
	for c in _box.get_children():
		_box.remove_child(c)
		c.queue_free()
	layer_panels.clear()
	_section("Project", "project.json: saved with the project (Ctrl+Z undoes a change here too)")
	project_panel = PropertyPanel.new()
	project_panel.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_box.add_child(project_panel)
	project_panel.setup(ctx.doc, ProjectSource.new(ctx.doc))
	for id: String in ctx.doc.ids_of_kind("layer"):
		var src := EntitySource.new(ctx.doc, id)
		_section(src.title(), "the layer's settings (also in the Inspector when the layer is selected)")
		var p := PropertyPanel.new()
		p.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		_box.add_child(p)
		p.setup(ctx.doc, src)
		layer_panels[id] = p
	popup_centered(EditorTheme.dialog_px(SIZE, get_tree().root if is_inside_tree() else null))


func _section(text: String, note: String) -> void:
	var h := Label.new()
	h.text = text
	h.theme_type_variation = "SectionHeader"
	_box.add_child(h)
	var n := Label.new()
	n.text = note
	n.theme_type_variation = "DimLabel"
	n.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	n.custom_minimum_size.x = SIZE.x - 64
	_box.add_child(n)
