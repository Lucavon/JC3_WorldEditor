extends VBoxContainer
## UI-4: the `stamp_library` widget of the Stamp tool's "Stamp" set (docs/work-plans/ui-redesign.md §5.3; InspectorWidgets contract:
## `_init(def)`, `signal edited(value)`, `set_value(v)`): a category combo and a search box, the stamps as previews, and Import...,
## New from map, Delete. The value is the picked stamp's id. The def carries what it works with: `library` (StampLibrary), `draw_shape`
## (Callable: start drawing a shape on the map), `post` (Callable(level, text): a message), `changed_signal` (Signal: the library
## changed; the arg is the id to pick). An .svg / image dropped onto the window while the widget shows is imported.

signal edited(value)

var def: Dictionary
var library: StampLibrary
var list: ItemList
var search: LineEdit
var category: OptionButton
var _shown: Array = []  # StampAsset per row
var _value := ""
var _dialog: FileDialog


func _init(p_def: Dictionary) -> void:
	def = p_def
	library = def.get("library")
	name = "stamp_library"
	add_theme_constant_override("separation", 4)
	var row := HBoxContainer.new()
	add_child(row)
	category = OptionButton.new()
	category.tooltip_text = "Show one group of stamps"
	category.fit_to_longest_item = false
	category.custom_minimum_size.x = 80
	category.item_selected.connect(func(_i: int) -> void: fill())
	row.add_child(category)
	search = LineEdit.new()
	search.placeholder_text = "Search stamps"
	search.clear_button_enabled = true
	search.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	search.custom_minimum_size.x = 60
	search.text_changed.connect(func(_t: String) -> void: fill())
	row.add_child(search)
	list = ItemList.new()
	list.icon_mode = ItemList.ICON_MODE_TOP
	list.max_columns = 0
	list.fixed_icon_size = Vector2i(56, 56)
	list.fixed_column_width = 74
	list.same_column_width = true
	list.custom_minimum_size = Vector2(150, 180)
	list.max_text_lines = 2
	list.item_selected.connect(func(i: int) -> void:
		if i >= 0 and i < _shown.size():
			_value = (_shown[i] as StampAsset).id
			edited.emit(_value))
	add_child(list)
	var btns := HFlowContainer.new()
	add_child(btns)
	btns.add_child(_button("Import...", "add", "Add an SVG or an image (png, jpg, webp) as a stamp; you can also drop the file onto the editor window", _on_import))
	btns.add_child(_button("New from map", "tool_draw", "Draw a shape on the map: click its corners, Enter closes it; it is kept as a stamp", func() -> void:
		var cb: Callable = def.get("draw_shape", Callable())
		if cb.is_valid():
			cb.call()))
	btns.add_child(_button("Delete", "delete", "Delete the selected stamp (only your own)", _on_delete))
	var sig = def.get("changed_signal")
	if sig is Signal:
		(sig as Signal).connect(func(select_id: String) -> void:
			fill_categories()
			fill()
			if select_id != "":
				_value = select_id
				fill()
				edited.emit(select_id))
	fill_categories()
	fill()


func _ready() -> void:
	get_window().files_dropped.connect(_on_files_dropped)


func _button(text: String, icon: String, tip: String, cb: Callable) -> Button:
	var b := Button.new()
	b.text = text
	b.icon = EditorIcons.icon(icon, EditorIcons.SIZE_SMALL)
	b.theme_type_variation = "FlatButton"
	b.tooltip_text = tip
	b.pressed.connect(cb)
	return b


func set_value(v) -> void:
	_value = str(v) if v != null else ""
	for i in _shown.size():
		if (_shown[i] as StampAsset).id == _value:
			list.select(i)
			return
	list.deselect_all()


func fill_categories() -> void:
	if library == null:
		return
	var cur := category.get_item_text(category.selected) if category.item_count > 0 else "All"
	category.clear()
	category.add_item("All")
	for c: String in library.categories():
		category.add_item(c)
	for i in category.item_count:
		if category.get_item_text(i) == cur:
			category.selected = i


func fill() -> void:
	list.clear()
	_shown.clear()
	if library == null:
		return
	var cat := category.get_item_text(category.selected) if category.item_count > 0 else "All"
	var q := search.text.strip_edges().to_lower()
	for a: StampAsset in library.assets:
		if cat != "All" and a.category != cat:
			continue
		if q != "" and not (q in a.name.to_lower() or q in a.category.to_lower() or a.tags.any(func(t) -> bool: return q in str(t).to_lower())):
			continue
		var i := list.add_item(a.name, library.thumb(a))
		list.set_item_tooltip(i, "%s · %s · %d × %d m%s" % [a.name, a.category, a.size_m.x, a.size_m.y, "" if a.builtin else " · yours"])
		_shown.append(a)
		if a.id == _value:
			list.select(i)


## The ids of the stamps listed now (tests).
func shown_ids() -> Array:
	return _shown.map(func(a: StampAsset) -> String: return a.id)


func _post(level: int, text: String) -> void:
	var cb: Callable = def.get("post", Callable())
	if cb.is_valid():
		cb.call(level, text)


func _on_import() -> void:
	if _dialog == null:
		_dialog = FileDialog.new()
		_dialog.file_mode = FileDialog.FILE_MODE_OPEN_FILES
		_dialog.access = FileDialog.ACCESS_FILESYSTEM
		_dialog.title = "Import stamps"
		_dialog.filters = PackedStringArray(["*.svg, *.png, *.jpg, *.jpeg, *.webp, *.bmp ; Stamp pictures"])
		_dialog.files_selected.connect(_on_files_dropped)
		add_child(_dialog)
	_dialog.popup_centered_ratio(0.6)


func _on_files_dropped(files: PackedStringArray) -> void:
	if not is_visible_in_tree() or library == null:
		return
	var last := ""
	for f in files:
		var err: Array = []
		var a: StampAsset = library.import_file(f, "", "My stamps", false, "", err)
		if a == null:
			_post(Messages.WARNING, "%s: %s" % [f.get_file(), err[0] if not err.is_empty() else "not imported"])
		else:
			last = a.id
			_post(Messages.INFO, "Imported %s (%s)" % [a.name, "shape" if a.kind() == StampAsset.Kind.SILHOUETTE else "greyscale"])
	fill_categories()
	fill()
	if last != "":
		_value = last
		fill()
		edited.emit(last)


func _on_delete() -> void:
	var sel := list.get_selected_items()
	if sel.is_empty():
		_post(Messages.WARNING, "Select one of your stamps in the list first")
		return
	var a: StampAsset = _shown[sel[0]]
	if a.builtin:
		_post(Messages.WARNING, "The built-in stamps stay; only your own can be deleted")
		return
	library.delete(a)
	_value = ""
	fill_categories()
	fill()
	edited.emit("")
