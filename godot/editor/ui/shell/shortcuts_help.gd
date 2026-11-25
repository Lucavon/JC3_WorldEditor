class_name ShortcutsHelp
extends AcceptDialog
## Help > Shortcuts: every row of the Shortcuts table grouped by context. Generated, never hand-written.

var tree: Tree


func _init() -> void:
	title = "Keyboard and mouse shortcuts"
	ok_button_text = "Close"
	min_size = Vector2i(560, 480)
	tree = Tree.new()
	tree.columns = 2
	tree.column_titles_visible = true
	tree.set_column_title(0, "What")
	tree.set_column_title(1, "Keys")
	tree.set_column_expand(0, true)
	tree.set_column_expand(1, false)
	tree.set_column_custom_minimum_width(1, 210)
	tree.hide_root = true
	tree.size_flags_vertical = Control.SIZE_EXPAND_FILL
	tree.custom_minimum_size = Vector2(540, 420)
	add_child(tree)


## Fills the list from the table and opens the window.
func show_for(shortcuts: Shortcuts) -> void:
	fill(shortcuts)
	popup_centered()


func fill(shortcuts: Shortcuts) -> void:
	tree.clear()
	var root := tree.create_item()
	for c: String in shortcuts.contexts():
		var head := tree.create_item(root)
		head.set_text(0, Shortcuts.CONTEXT_TITLES.get(c, c))
		head.set_custom_color(0, EditorTheme.color("accent"))
		head.set_selectable(0, false)
		head.set_selectable(1, false)
		for r: Dictionary in shortcuts.rows_of(c):
			var it := tree.create_item(head)
			it.set_text(0, r["label"])
			it.set_text(1, shortcuts.key_text(r["id"]) if not (r["keys"] as Array).is_empty() else "-")
			it.set_tooltip_text(0, r["id"])
		head.set_collapsed(false)


## Rows listed (action rows, not the context headings).
func row_count() -> int:
	var n := 0
	var root := tree.get_root()
	if root == null:
		return 0
	for head in root.get_children():
		n += head.get_child_count()
	return n
