class_name EditObjectSection
extends VBoxContainer
## Edit entities (M5): the target object as the editor's world holds it (ObjectInfo): vanilla | other mods | after this edit. The first
## section provider (InspectorSections): it used to be built inside the property window.

var doc: Document
var target := ""
var profile := "editor"
var button: Button
var status: Label
var grid: GridContainer
var info: Dictionary = {}


static func build(_panel: Control, p_doc: Document, p_id: String) -> Control:
	var s := EditObjectSection.new()
	s.setup(p_doc, p_id)
	return s


func setup(p_doc: Document, p_id: String) -> void:
	doc = p_doc
	target = p_id
	var head := HBoxContainer.new()
	var hl := Label.new()
	hl.text = "Target object"
	hl.add_theme_font_size_override("font_size", 13)
	hl.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	head.add_child(hl)
	button = Button.new()
	button.text = "Load"
	button.tooltip_text = "Read the object from the merge view (build/merge_view/<profile>: python tools/editor/build.py view <project> " + \
		"updates it; without one, vanilla's files) next to vanilla's values: tools/modmerge.py object <target> --view"
	button.pressed.connect(func() -> void: load_object(true))
	head.add_child(button)
	add_child(head)
	status = Label.new()
	status.add_theme_font_size_override("font_size", 12)
	status.text = "not loaded"
	add_child(status)
	grid = GridContainer.new()
	grid.columns = 4
	grid.add_theme_constant_override("h_separation", 12)
	add_child(grid)
	doc.bus.entity_changed.connect(_on_changed)


## Fetches the target object (python; ~1 s) and shows it.
func load_object(force: bool = false) -> void:
	var e := doc.get_entity(target)
	if e == null:
		return
	show_object(ObjectInfo.fetch(str(e.props.get("target", "")), profile, force))


## Shows already fetched object info (tests pass it directly) and keeps it for refresh().
func show_object(p_info: Dictionary) -> void:
	info = p_info
	_render()


## "this edit" follows the edit's props.
func refresh() -> void:
	if not info.is_empty():
		_render()


func _render() -> void:
	for c in grid.get_children():
		grid.remove_child(c)
		c.queue_free()
	if info.is_empty():
		return
	if info.has("error"):
		status.text = "not found: " + str(info["error"])
		return
	status.text = "%s %s in %s%s" % [info.get("class", "?"), info.get("name", ""), info.get("path", ""),
		"" if info.get("in_vanilla", false) else "  (not in vanilla: another mod's object)"]
	for h in ["property", "vanilla", "other mods", "this edit"]:
		var l := Label.new()
		l.text = h
		l.add_theme_font_size_override("font_size", 12)
		grid.add_child(l)
	var e := doc.get_entity(target)
	for r: Dictionary in ObjectInfo.rows(info, e.props if e else {}):
		for k in ["prop", "vanilla", "base", "ours"]:
			var l := Label.new()
			l.text = str(r[k])
			l.add_theme_font_size_override("font_size", 12)
			if r["changed"]:
				l.add_theme_color_override("font_color", EditorTheme.color("warn"))
			grid.add_child(l)


func _on_changed(id: String, props: Array) -> void:
	if id == target and "target" in props:
		info = {}  # another object: load again
		status.text = "not loaded"
		_render()
