class_name PrefabPackDialog
extends ConfirmationDialog
## "Export prefab library": pick the prefabs, give the pack a name, a version and an author. The result is ONE file (.jc3prefabs) with the prefabs
## and the models / textures they use; a friend imports it with File > Import prefab... (tools/editor/prefab.py "pack"). OK stays grey with its
## reason until there is a name and at least one prefab (DialogReason). Name, version and author stay for the next export of this session.

var name_edit: LineEdit
var version_spin: SpinBox
var author_edit: LineEdit
var notes_edit: LineEdit
var list: ItemList
var _items: Array = []  ## the library rows the list shows, same order


func _init() -> void:
	title = "Export prefab library"
	ok_button_text = "Choose file..."
	var box := VBoxContainer.new()
	add_child(box)
	var g := GridContainer.new()
	g.columns = 2
	box.add_child(g)
	name_edit = _row(g, "Pack name", "What the pack is called when someone imports it, e.g. Farm set")
	name_edit.text_changed.connect(func(_t: String) -> void: refresh())
	var vl := Label.new()
	vl.text = "Version"
	g.add_child(vl)
	version_spin = SpinBox.new()
	version_spin.min_value = 1
	version_spin.max_value = 9999
	version_spin.step = 1
	version_spin.value = 1
	version_spin.tooltip_text = "Raise it when you ship a changed pack: whoever imports it sees which version they have and gets the newer prefabs"
	g.add_child(version_spin)
	author_edit = _row(g, "Author", "Shown to whoever imports the pack (optional)")
	notes_edit = _row(g, "Notes", "A line about what is in it (optional)")
	var pl := Label.new()
	pl.text = "Prefabs in the pack (the models and textures they use come along)"
	box.add_child(pl)
	list = ItemList.new()
	list.select_mode = ItemList.SELECT_MULTI
	list.custom_minimum_size = Vector2(420, 180)
	list.item_selected.connect(func(_i: int) -> void: refresh())
	list.multi_selected.connect(func(_i: int, _s: bool) -> void: refresh())
	box.add_child(list)
	DialogReason.set_ok(self, "Type a pack name", true)


func _row(g: GridContainer, text: String, tip: String) -> LineEdit:
	var l := Label.new()
	l.text = text
	g.add_child(l)
	var e := LineEdit.new()
	e.custom_minimum_size.x = 300
	e.tooltip_text = tip
	e.select_all_on_focus = true
	g.add_child(e)
	return e


## Opens with the given library rows (PrefabLibrary.shown() minus the built-in ones), all of them picked.
func open_for(items: Array) -> void:
	_items = items
	list.clear()
	for it: Dictionary in items:
		var n_files: int = (it.get("own_models", []) as Array).size() + (it.get("own_files", []) as Array).size()
		list.add_item("%s  (v%d%s)" % [it["name"], int(it["version"]), (", %d models / files" % n_files) if n_files > 0 else ""])
		list.select(list.item_count - 1, false)
	refresh()
	popup_centered()
	name_edit.grab_focus()


func refresh() -> void:
	var reason := ""
	if name_edit.text.strip_edges() == "":
		reason = "Type a pack name"
	elif list.get_selected_items().is_empty():
		reason = "Pick at least one prefab"
	DialogReason.set_ok(self, reason, reason != "")


func picked() -> Array:
	var out: Array = []
	for i: int in list.get_selected_items():
		out.append(_items[i])
	return out


func pack() -> Dictionary:
	return {"name": name_edit.text.strip_edges(), "version": int(version_spin.value), "author": author_edit.text.strip_edges(), "notes": notes_edit.text.strip_edges()}
