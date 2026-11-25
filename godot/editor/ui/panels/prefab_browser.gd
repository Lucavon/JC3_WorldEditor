class_name PrefabBrowser
extends VBoxContainer
## The Prefabs page of the Assets (S3D-F): the prefabs of this project, My library and the built-in ones as plan thumbnails, with a group
## filter and a search. Picking one starts the Place tool with it (signal `chosen`); the buttons run the prefab actions (Save selection as prefab,
## Import, Export, Delete). Empty state: says how to make one.

signal chosen(item: Dictionary)

var svc: PrefabService
var ctx: EditorContext
var list: ItemList
var search: LineEdit
var category: OptionButton
var empty_note: Label
var info: Label
var _shown: Array = []
var _buttons: Dictionary = {}


func setup(p_ctx: EditorContext, p_svc: PrefabService) -> void:
	ctx = p_ctx
	svc = p_svc
	name = "prefab_browser"
	add_theme_constant_override("separation", 4)
	var row := HBoxContainer.new()
	add_child(row)
	category = OptionButton.new()
	category.tooltip_text = "Show one group of prefabs"
	category.fit_to_longest_item = false
	category.custom_minimum_size.x = 90
	category.item_selected.connect(func(_i: int) -> void: fill())
	row.add_child(category)
	search = LineEdit.new()
	search.placeholder_text = "Search prefabs"
	search.clear_button_enabled = true
	search.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	search.text_changed.connect(func(_t: String) -> void: fill())
	row.add_child(search)
	list = ItemList.new()
	list.icon_mode = ItemList.ICON_MODE_TOP
	list.max_columns = 0
	list.fixed_icon_size = Vector2i(56, 56)
	list.fixed_column_width = 94
	list.same_column_width = true
	list.max_text_lines = 1
	list.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	list.size_flags_vertical = Control.SIZE_EXPAND_FILL
	list.custom_minimum_size = Vector2(150, 160)
	list.item_selected.connect(_on_selected)
	list.item_activated.connect(_on_selected)
	add_child(list)
	empty_note = Label.new()
	empty_note.theme_type_variation = "DimLabel"
	empty_note.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	empty_note.text = "No prefabs yet. Select what you placed (a house with its lamps and signs) and choose Edit > Save selection as prefab, or Import a prefab file."
	add_child(empty_note)
	info = Label.new()
	info.theme_type_variation = "DimLabel"
	info.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	add_child(info)
	var btns := HFlowContainer.new()
	add_child(btns)
	_buttons["save"] = _button(btns, "Save selection...", "add", "edit.save_prefab")
	_buttons["import"] = _button(btns, "Import...", "folder", "file.import_prefab")
	_buttons["export"] = _button(btns, "Export...", "save", "file.export_prefab")
	_buttons["delete"] = _button(btns, "Delete", "delete", "edit.delete_prefab")
	svc.changed.connect(refresh)
	ctx.selection.changed.connect(func(_p: String, _i: Array) -> void: _update_buttons())
	list.item_selected.connect(func(_i: int) -> void: _update_buttons())
	refresh()


func _button(parent: Control, text: String, icon: String, action: String) -> Button:
	var b := Button.new()
	b.text = text
	b.icon = EditorIcons.icon(icon, EditorIcons.SIZE_SMALL)
	b.name = action
	b.pressed.connect(func() -> void: ctx.actions.run(action))
	parent.add_child(b)
	return b


func refresh() -> void:
	var keep := category.get_item_text(category.selected) if category.item_count > 0 and category.selected >= 0 else ""
	category.clear()
	category.add_item("All")
	for c: String in svc.lib.categories():
		category.add_item(c)
	for i in category.item_count:
		if category.get_item_text(i) == keep:
			category.select(i)
	fill()


func fill() -> void:
	list.clear()
	_shown = []
	var cat := category.get_item_text(category.selected) if category.selected > 0 else ""
	var q := search.text.strip_edges().to_lower()
	for it: Dictionary in svc.lib.shown():
		if cat != "" and it["category"] != cat:
			continue
		if q != "" and not (str(it["name"]).to_lower().contains(q) or str(it["id"]).contains(q) or str(it["category"]).to_lower().contains(q)):
			continue
		_shown.append(it)
		var i := list.add_item(str(it["name"]), svc.lib.thumb(it))
		list.set_item_tooltip(i, tooltip_of(it))
	empty_note.visible = svc.lib.shown().is_empty()
	list.visible = not empty_note.visible
	_update_buttons()


static func tooltip_of(it: Dictionary) -> String:
	var size: Array = it.get("size_m", [0, 0])
	return "%s (version %d)\n%s · %d parts · about %d × %d m%s\nIn: %s" % [it["name"], int(it["version"]), it["category"], int(it["entries"]),
		roundi(float(size[0])), roundi(float(size[1])), ("\nBy " + str(it["author"])) if str(it["author"]) != "" else "", it["source"]]


func selected_item() -> Dictionary:
	var sel := list.get_selected_items()
	return _shown[sel[0]] if not sel.is_empty() and sel[0] < _shown.size() else {}


func _on_selected(i: int) -> void:
	if i >= 0 and i < _shown.size():
		chosen.emit(_shown[i])


func _update_buttons() -> void:
	var it := selected_item()
	info.text = "" if it.is_empty() else "%s: %s" % [it["name"], "click the map to place a copy, Esc stops"]
	for k: String in ["save", "import", "export", "delete"]:
		var act: String = {"save": "edit.save_prefab", "import": "file.import_prefab", "export": "file.export_prefab", "delete": "edit.delete_prefab"}[k]
		var av: Dictionary = ctx.actions.available(act)
		DialogReason.set_greyed(_buttons[k], "" if av["ok"] else str(av["reason"]))
