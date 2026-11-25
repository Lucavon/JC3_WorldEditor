class_name ToolPanel
extends VBoxContainer
## UI-3: the generic Tool panel (docs/work-plans/ui-redesign.md §5.4). It renders a MapTool's declaration and knows nothing about any tool:
## a header (icon, title, the tool's status() as subtitle, a ⋯ menu with Reset settings, the tool's actions and its handbook page), the
## one help line with a collapsed "About this tool", then one collapsible section per SetRef: a PropertyPanel bound to the set with the
## ref's overrides, labelled "tool setting" (ToolProps: no undo) or "island data · undo" (a document source). Section states are
## remembered per set id. It rebuilds when the tool says its sets changed and re-reads the subtitle on status_changed. UI-4: the tool's
## panel_actions() are a row of buttons under the sections (each greyed with its action's reason).

var ctx: EditorContext
var tool: MapTool
var settings: ToolSettings  ## where section states are remembered (may be null: all open)
var header_icon: TextureRect
var title_label: Label
var status_label: Label
var more: MenuButton
var help_label: Label
var about_toggle: Button
var about_label: Label
var sections_box: VBoxContainer
var panels: Array = []  ## [PropertyPanel] in section order (tests)
var action_row: HFlowContainer  ## UI-4: the tool's panel_actions() as buttons
var _action_buttons: Array = []  # [[Button, action id]]
var _menu_actions: Array = []  # ⋯ menu item index -> action id ("" = reset / handbook)


func setup(p_ctx: EditorContext, p_settings: ToolSettings = null) -> void:
	ctx = p_ctx
	settings = p_settings
	name = "ToolPanel"
	add_theme_constant_override("separation", 6)
	var head := HBoxContainer.new()
	add_child(head)
	header_icon = TextureRect.new()
	header_icon.stretch_mode = TextureRect.STRETCH_KEEP_CENTERED
	head.add_child(header_icon)
	title_label = Label.new()
	title_label.theme_type_variation = "TitleLabel"
	head.add_child(title_label)
	status_label = Label.new()
	status_label.theme_type_variation = "DimLabel"
	status_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	status_label.clip_text = true
	status_label.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	head.add_child(status_label)
	more = MenuButton.new()
	more.icon = EditorIcons.icon("more", EditorIcons.SIZE_SMALL)
	more.flat = true
	more.tooltip_text = "Reset settings, tool actions, handbook"
	more.about_to_popup.connect(_fill_more)
	more.get_popup().id_pressed.connect(_on_more)
	head.add_child(more)
	var help_row := HBoxContainer.new()
	add_child(help_row)
	help_label = Label.new()
	help_label.theme_type_variation = "DimLabel"
	help_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	help_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	help_label.custom_minimum_size.x = 120
	help_row.add_child(help_label)
	about_toggle = Button.new()
	about_toggle.theme_type_variation = "FlatButton"
	about_toggle.icon = EditorIcons.icon("help", EditorIcons.SIZE_SMALL)
	about_toggle.toggle_mode = true
	about_toggle.tooltip_text = "About this tool"
	about_toggle.toggled.connect(func(on: bool) -> void: about_label.visible = on)
	help_row.add_child(about_toggle)
	about_label = Label.new()
	about_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	about_label.custom_minimum_size.x = 120
	about_label.add_theme_font_size_override("font_size", EditorTheme.FONT_SMALL)
	about_label.visible = false
	add_child(about_label)
	sections_box = VBoxContainer.new()
	sections_box.add_theme_constant_override("separation", 4)
	add_child(sections_box)
	action_row = HFlowContainer.new()
	action_row.name = "actions"
	add_child(action_row)
	var t := Timer.new()  # the buttons re-read their actions' availability (a ghost placed, a selection made)
	t.wait_time = 0.3
	t.autostart = true
	t.timeout.connect(_refresh_actions)
	add_child(t)


## Shows `t`'s declaration (null = empty). Rebinding the same tool rebuilds the sections.
func bind_tool(t: MapTool) -> void:
	if tool != null and is_instance_valid(tool):
		if tool.sets_changed.is_connected(rebuild):
			tool.sets_changed.disconnect(rebuild)
		if tool.status_changed.is_connected(refresh_status):
			tool.status_changed.disconnect(refresh_status)
	tool = t
	if tool != null:
		tool.sets_changed.connect(rebuild)
		tool.status_changed.connect(refresh_status)
	rebuild()


func rebuild() -> void:
	for c in sections_box.get_children():
		sections_box.remove_child(c)
		c.queue_free()
	panels = []
	if tool == null:
		title_label.text = ""
		help_label.text = ""
		status_label.text = ""
		_build_actions()
		return
	header_icon.texture = EditorIcons.icon(tool.icon()) if EditorIcons.has(tool.icon()) else null
	title_label.text = tool.title()
	help_label.text = tool.help()
	help_label.visible = tool.help() != ""
	about_label.text = tool.about()
	about_toggle.visible = tool.about() != ""
	about_label.visible = about_toggle.visible and about_toggle.button_pressed
	refresh_status()
	for ref: Dictionary in tool.property_sets():
		_add_section(ref)
	_build_actions()


func _build_actions() -> void:
	for c in action_row.get_children():
		action_row.remove_child(c)
		c.queue_free()
	_action_buttons = []
	if tool == null or ctx == null or ctx.actions == null:
		action_row.visible = false
		return
	for a: String in tool.panel_actions():
		var b := Button.new()
		b.text = ctx.actions.label(a)
		if EditorIcons.has(ctx.actions.icon(a)):
			b.icon = EditorIcons.icon(ctx.actions.icon(a), EditorIcons.SIZE_SMALL)
		b.set_meta("action", a)
		b.pressed.connect(func() -> void: ctx.actions.run(a))
		action_row.add_child(b)
		_action_buttons.append([b, a])
	action_row.visible = not _action_buttons.is_empty()
	_refresh_actions()


func _refresh_actions() -> void:
	for ba: Array in _action_buttons:
		var b: Button = ba[0]
		if is_instance_valid(b):
			b.disabled = not ctx.actions.available(ba[1])["ok"]
			b.tooltip_text = ctx.actions.tooltip(ba[1])


func refresh_status() -> void:
	if tool != null:
		var st := tool.status()
		status_label.text = ("· " + st) if st != "" else ""
		status_label.tooltip_text = st


func _add_section(ref: Dictionary) -> void:
	var src: PropertySource = ref.get("set")
	if src == null:
		return
	var sid: String = (src as ToolProps).id if src is ToolProps else "data." + src.title()
	var open := settings.section_open(sid, not bool(ref.get("collapsed", false))) if settings != null else not bool(ref.get("collapsed", false))
	var head := HBoxContainer.new()
	sections_box.add_child(head)
	var tb := Button.new()
	tb.theme_type_variation = "SectionHeader"
	tb.toggle_mode = true
	tb.button_pressed = open
	tb.alignment = HORIZONTAL_ALIGNMENT_LEFT
	tb.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	tb.icon = EditorIcons.icon("arrow_down" if open else "arrow_right", EditorIcons.SIZE_SMALL)
	tb.text = str(ref.get("title", src.title()))
	head.add_child(tb)
	var kind := Label.new()
	kind.theme_type_variation = "SmallLabel"
	kind.text = "tool setting" if not src.is_document() else "island data · undo"
	kind.tooltip_text = "Kept for you, not in the project; no undo" if not src.is_document() else "Part of the island: changes are undo steps"
	head.add_child(kind)
	var pp := PropertyPanel.new()
	pp.setup(ctx.doc if src.is_document() else null, src, {"hide": ref.get("hide", []), "labels": ref.get("labels", {})})
	pp.visible = open
	pp.pick_requested.connect(func(s: PropertySource, n: String) -> void:
		if tool != null:
			tool.begin_pick(s, n))
	sections_box.add_child(pp)
	panels.append(pp)
	tb.toggled.connect(func(on: bool) -> void:
		pp.visible = on
		tb.icon = EditorIcons.icon("arrow_down" if on else "arrow_right", EditorIcons.SIZE_SMALL)
		if settings != null:
			settings.set_section_open(sid, on))


func _fill_more() -> void:
	var pm := more.get_popup()
	pm.clear()
	_menu_actions = []
	pm.add_item("Reset settings")
	_menu_actions.append("")
	pm.set_item_tooltip(0, "Back to the default values of this tool's settings")
	if tool != null:
		var acts := tool.actions()
		if not acts.is_empty():
			pm.add_separator()
			_menu_actions.append("")
		for a: String in acts:
			pm.add_item(ctx.actions.label(a) if ctx != null and ctx.actions != null else a)
			var i := pm.item_count - 1
			_menu_actions.append(a)
			if ctx != null and ctx.actions != null:
				var av := ctx.actions.available(a)
				pm.set_item_disabled(i, not av["ok"])
				pm.set_item_tooltip(i, ctx.actions.tooltip(a))
		if tool.help_page() != "":
			pm.add_separator()
			_menu_actions.append("")
			pm.add_item("Handbook: " + tool.title())
			_menu_actions.append("help.handbook")


func _on_more(id: int) -> void:
	var i := more.get_popup().get_item_index(id)
	if i == 0:
		reset_settings()
	elif i > 0 and i < _menu_actions.size() and _menu_actions[i] != "" and ctx != null and ctx.actions != null:
		ctx.actions.run(_menu_actions[i])


## ⋯ > Reset settings: every tool-setting set of the tool back to its defaults (island data is not touched).
func reset_settings() -> void:
	if tool == null:
		return
	for ref: Dictionary in tool.property_sets():
		if ref.get("set") is ToolProps:
			(ref["set"] as ToolProps).reset()
