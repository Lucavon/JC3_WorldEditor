class_name LicensesDialog
extends AcceptDialog
## Help > Licences: the list of Licenses.entries() on the left (grouped), the chosen text on the right. Read-only; nothing here is
## hand-written text: a release's index, the engine's own answers.

var list: ItemList
var text: TextEdit
var _entries: Array = []


func _init() -> void:
	title = "Licences"
	ok_button_text = "Close"
	min_size = Vector2i(900, 580)
	var split := HSplitContainer.new()
	split.size_flags_vertical = Control.SIZE_EXPAND_FILL
	list = ItemList.new()
	list.custom_minimum_size = Vector2(300, 500)
	list.item_selected.connect(_on_selected)
	split.add_child(list)
	text = TextEdit.new()
	text.editable = false
	text.wrap_mode = TextEdit.LINE_WRAPPING_BOUNDARY
	text.custom_minimum_size = Vector2(560, 500)
	text.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	split.add_child(text)
	add_child(split)


## Fills the list and opens the window. `workspace` "" = this editor's own.
func show_for(workspace: String = "") -> void:
	fill(workspace)
	popup_centered()


func fill(workspace: String = "") -> void:
	list.clear()
	_entries = Licenses.entries(workspace)
	var group := ""
	var first := -1
	for i in _entries.size():
		var e: Dictionary = _entries[i]
		if e["group"] != group:
			group = e["group"]
			var head := list.add_item(group, null, false)
			list.set_item_disabled(head, true)
			list.set_item_custom_fg_color(head, EditorTheme.color("accent"))
		var at := list.add_item("   " + str(e["title"]))
		list.set_item_metadata(at, i)
		if first < 0:
			first = at
	if first >= 0:
		list.select(first)
		_on_selected(first)


## Entries listed (the group headings are not counted).
func entry_count() -> int:
	return _entries.size()


## Shows the entry with this title; false when there is none (tests, and a link from elsewhere).
func show_title(title_: String) -> bool:
	for at in list.item_count:
		var md: Variant = list.get_item_metadata(at)
		if md != null and str(_entries[int(md)]["title"]) == title_:
			list.select(at)
			_on_selected(at)
			return true
	return false


func _on_selected(at: int) -> void:
	var md: Variant = list.get_item_metadata(at)
	if md == null:
		return
	text.text = Licenses.text_of(_entries[int(md)])
	text.scroll_vertical = 0
