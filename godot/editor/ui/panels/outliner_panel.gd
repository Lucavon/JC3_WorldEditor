class_name OutlinerPanel
extends VBoxContainer
## UI-7 (plan §4.8): the Outliner tab of the right dock: a filter box over the entity tree (name or kind; the parents of a match
## stay shown), one icon per kind instead of a "[kind]" tag (the kind is in the row tooltip), and a right-click menu with the same
## actions as the map's (Frame, Properties..., Duplicate, Delete, Group). Ctrl+Shift+O shows it with the filter focused.
## R3-b: problem icons on the rows (EntityTree) and an "only with problems" toggle beside the filter (action view.only_problems).

var ctx: EditorContext
var tree: EntityTree
var filter: LineEdit
var empty: Label  ## "Nothing matches" while the filter hides every row
var menu: PopupMenu
var problems_toggle: Button  ## R3-b: only the rows with a problem


func setup(p_ctx: EditorContext, p_tree: EntityTree) -> void:
	ctx = p_ctx
	tree = p_tree
	name = "Outliner"
	add_theme_constant_override("separation", 4)
	filter = LineEdit.new()
	filter.name = "filter"
	filter.placeholder_text = "Filter by name or kind"
	filter.clear_button_enabled = true
	filter.right_icon = EditorIcons.icon("search", EditorIcons.SIZE_SMALL) if EditorIcons.has("search") else null
	filter.text_changed.connect(apply_filter)
	filter.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	var row := HBoxContainer.new()
	row.add_child(filter)
	problems_toggle = Button.new()
	problems_toggle.name = "only_problems"
	problems_toggle.toggle_mode = true
	problems_toggle.theme_type_variation = "FlatButton"
	problems_toggle.focus_mode = Control.FOCUS_NONE
	problems_toggle.set_meta("action", "view.only_problems")
	problems_toggle.toggled.connect(func(on: bool) -> void: set_problems_only(on))
	row.add_child(problems_toggle)
	add_child(row)
	if ctx.validator != null:
		tree.set_validator(ctx.validator)
	if ctx.shell != null:
		ctx.shell.bind_action("view.only_problems", func() -> void: set_problems_only(not tree.problems_only), {"label": "Only rows with problems",
			"tooltip": "Outliner: show only the entities with a problem (and their parents)", "icon": "sev_warning",
			"checked": func() -> bool: return tree.problems_only, "keywords": ["problems", "errors", "warnings", "filter"]})
		ctx.shell.add_action_item("View", "Only rows with problems", "view.only_problems")
	_style_toggle()
	empty = Label.new()
	empty.theme_type_variation = "DimLabel"
	empty.text = "Nothing matches the filter."
	empty.visible = false
	add_child(empty)
	tree.size_flags_vertical = Control.SIZE_EXPAND_FILL
	tree.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	add_child(tree)
	tree.rebuilt.connect(func() -> void: apply_filter(filter.text))
	tree.context_requested.connect(_on_context)


## Shows only the rows whose name or kind contains `text` (and their parents); "" shows all.
func apply_filter(text: String) -> void:
	var n := tree.set_filter(text)
	empty.visible = (text.strip_edges() != "" or tree.problems_only) and n == 0
	empty.text = "No problems: nothing to show." if tree.problems_only and text.strip_edges() == "" else "Nothing matches the filter."


## R3-b: the Outliner's "only with problems" filter (with the text filter).
func set_problems_only(on: bool) -> void:
	tree.problems_only = on
	if problems_toggle.button_pressed != on:
		problems_toggle.set_pressed_no_signal(on)
	_style_toggle()
	apply_filter(filter.text)
	if ctx != null and ctx.actions != null:
		ctx.actions.notify()


## Toggle icons: dim outline when off, accent when on (guidelines §4c).
func _style_toggle() -> void:
	var on := tree.problems_only
	problems_toggle.icon = EditorIcons.icon("sev_warning", EditorIcons.SIZE_SMALL, EditorTheme.color("accent" if on else "dim"))
	problems_toggle.tooltip_text = ("Showing only the rows with a problem: click to show all" if on else "Show only the rows with a problem")


## Ctrl+Shift+O: the filter, text selected.
func focus() -> void:
	if ctx != null and ctx.shell != null:
		ctx.shell.show_tab("tree")
	filter.grab_focus()
	filter.select_all()


func _on_context(at: Vector2) -> void:
	var shell: Shell = ctx.shell if ctx != null else null
	if shell == null:
		return
	if menu == null:
		menu = PopupMenu.new()
		menu.name = "outliner_menu"
		add_child(menu)
		shell.menus.register_popup("@outliner_context", menu)
		for a: Array in [["view.frame_selection", "Frame selection"], ["edit.properties", "Properties..."], ["edit.duplicate", "Duplicate"],
				["edit.delete", "Delete"]]:
			shell.add_action_item("@outliner_context", a[1], a[0])
		shell.menus.add_separator("@outliner_context")
		shell.add_action_item("@outliner_context", "Group", "edit.group")
		shell.add_action_item("@outliner_context", "Ungroup", "edit.ungroup")
	shell.menus.refresh(menu)
	menu.position = Vector2i(tree.get_screen_transform() * at)
	menu.reset_size()
	menu.popup()
