class_name PrefabSaveDialog
extends ConfirmationDialog
## "Save selection as prefab": a name, where it is kept (this project, or My library for every project) and a category. OK stays grey with
## its reason until there is a name (DialogReason). The values stay for the next time.

var name_edit: LineEdit
var where: OptionButton
var category: LineEdit
var _count := 0


func _init() -> void:
	title = "Save selection as prefab"
	ok_button_text = "Save"
	var g := GridContainer.new()
	g.columns = 2
	add_child(g)
	name_edit = _row(g, "Name", "What it is called in the Assets, e.g. Farm house with lamps")
	name_edit.text_changed.connect(func(_t: String) -> void: refresh())
	var l := Label.new()
	l.text = "Keep in"
	g.add_child(l)
	where = OptionButton.new()
	where.add_item("This project")
	where.add_item("My library (every project)")
	where.tooltip_text = "This project: it travels with the project. My library: you can place it in any project on this PC."
	g.add_child(where)
	category = _row(g, "Group", "Prefabs are listed by group in the Assets")
	category.text = "My prefabs"
	DialogReason.set_ok(self, "Type a name", true)


func _row(g: GridContainer, text: String, tip: String) -> LineEdit:
	var l := Label.new()
	l.text = text
	g.add_child(l)
	var e := LineEdit.new()
	e.custom_minimum_size.x = 260
	e.tooltip_text = tip
	e.select_all_on_focus = true
	g.add_child(e)
	return e


## Opens for `count` selected things (the title says how many).
func open_for(p_count: int, suggestion: String = "") -> void:
	_count = p_count
	title = "Save %d selected as a prefab" % p_count if p_count != 1 else "Save the selection as a prefab"
	if suggestion != "" and name_edit.text == "":
		name_edit.text = suggestion
	refresh()
	popup_centered()
	name_edit.grab_focus()
	name_edit.select_all()


func refresh() -> void:
	DialogReason.set_ok(self, "" if name_edit.text.strip_edges() != "" else "Type a name", name_edit.text.strip_edges() == "")


func to_user() -> bool:
	return where.selected == 1


func prefab_name() -> String:
	return name_edit.text.strip_edges()


func prefab_category() -> String:
	return category.text.strip_edges() if category.text.strip_edges() != "" else "My prefabs"
