class_name Inspector
extends VBoxContainer
## The docked Inspector (right dock, docs/editor-architecture.md §12.5): click anything and its properties are here at once. It follows the
## Selection's primary entity with one PropertyPanel it rebinds. Header = "Prop · rock_boulder_03" (kind · name; the id is in its tooltip,
## and in Advanced) and a pop-out button that opens the pinned property window (double-click does the same). With several entities
## selected (2+ entities, layers aside) it shows their common rows through a MultiSource (I2). Features add blocks with
## InspectorSections.register(kind, builder). UI-2: problems that name the shown entity (ctx.messages) are a banner at the top (text, pin
## number, Show on map, the fix). R3-b (plan §R3.1): a problem of a shown field is marked at that field (PropertyPanel); the banner at the
## top holds only the rest (no field, a hidden field, runtime problems); a line under the title says "⚠ 2 problems · Type, Region" (the
## link scrolls to the first one) and the dock tab carries the worst severity.

## "Show on map" of a problem banner: the problem (main selects / frames, like a Problems row).
signal locate_requested(problem: Dictionary)

var ctx: EditorContext
var panel: PropertyPanel
var header: Label
var info_slot: HBoxContainer  ## UI-10: holds the detail info icon while an entity is shown
var popout_btn: Button
var note: Label  ## "Nothing selected" / "3 selected: showing the first"
var problem_box: VBoxContainer  ## UI-2: the shown entity's problems
var problem_line: HBoxContainer  ## R3-b: "⚠ 1 problem · Type" under the title
var problem_link: LinkButton
var problem_where: Label
var problem_icon: TextureRect
var tab_id := "inspector"  ## the dock tab whose badge shows the worst severity ("" = none: a pop-up window)
signal problems_shown(severity: String, count: int)
var _scroll: ScrollContainer
var _shown := ""
var _multi_key := ""  ## the ids of the multi-edit being shown ("" = a single entity)
var _open_window := Callable()  ## (id) -> opens the pinned property window


## R3-g: `pinned` = an entity id: this Inspector shows that entity for good (a pop-up window), else it follows the selection.
var pinned := ""


func setup(p_ctx: EditorContext, open_window: Callable, p_pinned: String = "") -> void:
	ctx = p_ctx
	_open_window = open_window
	pinned = p_pinned
	if pinned != "":
		tab_id = ""
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	size_flags_vertical = Control.SIZE_EXPAND_FILL
	var head := HBoxContainer.new()
	add_child(head)
	header = Label.new()
	header.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	header.clip_text = true
	header.add_theme_font_size_override("font_size", 14)
	head.add_child(header)
	info_slot = HBoxContainer.new()  # UI-10: the detail info icon (PropertyPanel.badge_host)
	head.add_child(info_slot)
	popout_btn = Button.new()
	popout_btn.text = "⧉"
	popout_btn.tooltip_text = "Pop out: open these properties in their own window (double-clicking an entity does the same)"
	popout_btn.pressed.connect(func() -> void:
		if _shown != "" and _open_window.is_valid():
			_open_window.call(_shown))
	head.add_child(popout_btn)
	problem_line = HBoxContainer.new()
	problem_line.name = "problem_line"
	problem_line.visible = false
	problem_icon = ProblemMarks.icon_rect("error")
	problem_line.add_child(problem_icon)
	problem_link = LinkButton.new()
	problem_link.name = "problem_link"
	problem_link.underline = LinkButton.UNDERLINE_MODE_ALWAYS
	problem_link.tooltip_text = "Show the first problem"
	problem_link.pressed.connect(scroll_to_first_problem)
	problem_line.add_child(problem_link)
	problem_where = Label.new()
	problem_where.theme_type_variation = "DimLabel"
	problem_where.clip_text = true
	problem_where.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	problem_where.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	problem_line.add_child(problem_where)
	add_child(problem_line)
	problem_box = VBoxContainer.new()
	problem_box.name = "problems"
	problem_box.visible = false
	add_child(problem_box)
	if ctx.messages != null:
		ctx.messages.problems_changed.connect(func(_s: String) -> void:
			if panel != null:
				panel.refresh_problems()
			_show_problems())
	note = Label.new()
	note.add_theme_font_size_override("font_size", 12)
	note.add_theme_color_override("font_color", EditorTheme.color("dim"))
	note.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	add_child(note)
	_scroll = ScrollContainer.new()
	_scroll.size_flags_vertical = Control.SIZE_EXPAND_FILL
	_scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_AUTO  # a wide row scrolls instead of being cut off
	add_child(_scroll)
	panel = PropertyPanel.new()
	panel.validator = ctx.validator
	panel.actions = ctx.actions
	panel.selection = ctx.selection
	panel.problems_placed.connect(_show_problems)
	panel.badge_host = info_slot
	panel.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_scroll.add_child(panel)
	if pinned == "":
		ctx.selection.changed.connect(func(primary: String, ids: Array) -> void: _show(primary, ids))
	ctx.doc.bus.entity_changed.connect(func(id: String, props: Array) -> void:
		if id == _shown and ("name" in props):
			_retitle())
	if pinned != "":
		popout_btn.visible = false  # (already its own window)
		_show(pinned, [pinned])
	else:
		_show(ctx.selection.primary, ctx.selection.ids)


## The entity the Inspector shows ("" = none).
func shown_id() -> String:
	return _shown


## The entities a multi-edit applies to: the selected ones that exist, layers left out (a layer has no rows of the entities in it).
func multi_ids(ids: Array) -> Array:
	return ids.filter(func(i: String) -> bool: return ctx.doc.has_entity(i) and ctx.doc.get_entity(i).kind != "layer")


func is_multi() -> bool:
	return panel.source is MultiSource and panel.visible


## The shown entity's problems: marks at the fields (PropertyPanel), the rest in the banner at the top, the line under the title, the
## tab badge. Runtime problems (ctx.messages.set_problems: game link, the last build) always go to the banner.
func _show_problems() -> void:
	for c in problem_box.get_children():
		problem_box.remove_child(c)
		c.queue_free()
	var single := ctx.messages != null and _multi_key == "" and _shown != ""
	var all: Array = ctx.messages.problems_of(_shown) if single else []
	var banner: Array = panel.unplaced() if single else []
	for p: Dictionary in all:
		if p["source"] != Validator.SOURCE:
			banner.append(p)
	problem_box.visible = not banner.is_empty()
	for p: Dictionary in banner:
		var show := Button.new()
		show.text = "Show on map"
		show.theme_type_variation = "FlatButton"
		show.pressed.connect(func() -> void: locate_requested.emit(p))
		var b := ProblemMarks.block([p], ctx.actions, ctx.selection, [show] if p["source"] != Validator.SOURCE else [])
		if int(p.get("n", 0)) > 0:
			(b.find_child("problem_text", true, false) as Label).text = "Problem %d: %s" % [int(p["n"]), p["text"]]
		problem_box.add_child(b)
	var sev := Validator.worst(all)
	problem_line.visible = not all.is_empty()
	if not all.is_empty():
		problem_icon.texture = ProblemMarks.icon(sev)
		problem_link.text = ProblemMarks.count_text(all.size())
		problem_link.add_theme_color_override("font_color", EditorTheme.color(EditorTheme.severity_token(sev)))
		var where: Array = []
		for p: Dictionary in all:
			var f := str(p.get("field", ""))
			var w := Schemas.label_of(Schemas.prop_def(Schemas.kind_of(ctx.doc.get_entity(_shown)), f)) if f != "" else ""
			if w != "" and not where.has(w):
				where.append(w)
		problem_where.text = (" · " + ", ".join(where)) if not where.is_empty() else ""
	if tab_id != "" and ctx.shell != null and ctx.shell.has_method("set_tab_badge"):
		ctx.shell.set_tab_badge(tab_id, sev, all.size())
	problems_shown.emit(sev, all.size())


static func _first_focusable(c: Control) -> Control:
	if c.focus_mode != Control.FOCUS_NONE and c.is_visible_in_tree():
		return c
	for k in c.get_children():
		if k is Control:
			var f := _first_focusable(k)
			if f != null:
				return f
	return null


## The "1 problem" link: scrolls to the first marked field (else the banner) and focuses it.
func scroll_to_first_problem() -> void:
	for p: Dictionary in ctx.messages.problems_of(_shown) if ctx.messages != null else []:
		var blk := panel.problem_block_of(str(p.get("field", "")))
		if blk != null:
			var row: Control = panel.rows[p["field"]]
			_scroll.ensure_control_visible(row)
			var ed: Control = panel.editors.get(p["field"])
			if ed != null:
				var f := _first_focusable(ed)
				if f != null:
					f.grab_focus()
			return
	_scroll.scroll_vertical = 0


func _show(primary: String, ids: Array) -> void:
	var doc := ctx.doc
	var count := ids.size()
	if primary == "" or not doc.has_entity(primary):
		_shown = ""
		_multi_key = ""
		panel.visible = false
		DialogReason.set_greyed(popout_btn, "Select an entity first")
		info_slot.visible = false
		header.text = "Inspector"
		note.text = "Nothing selected. Click an entity on the map or in the tree."
		note.visible = true
		_show_problems()
		return
	panel.visible = true
	info_slot.visible = true
	var many := multi_ids(ids)
	if many.size() >= 2:
		_show_multi(primary, many, count)
		return
	DialogReason.set_greyed(popout_btn, "")
	if primary != _shown or panel.source == null or _multi_key != "":
		_shown = primary
		_multi_key = ""
		if panel.doc == null:
			panel.setup(doc, EntitySource.new(doc, primary))
		else:
			panel.bind(EntitySource.new(doc, primary))
	note.text = "%d selected: showing the first one." % count if count > 1 else ""
	note.visible = count > 1
	_retitle()
	_show_problems()


## Several entities: the rows they have in common (a dash where they differ); an edit changes all of them as one undo step.
func _show_multi(primary: String, many: Array, count: int) -> void:
	var doc := ctx.doc
	var key := ",".join(many)
	_shown = primary
	DialogReason.set_greyed(popout_btn, "Several entities are selected: a pop-up shows one")
	if key != _multi_key or panel.source == null:
		_multi_key = key
		var src := MultiSource.new(doc, many)
		if panel.doc == null:
			panel.setup(doc, src)
		else:
			panel.bind(src)
	var src := panel.source as MultiSource
	var kind := src.common_kind()
	header.text = "%d × %s" % [many.size(), Schemas.short_label(kind) if kind != "" else "objects"]
	header.tooltip_text = ", ".join(many.map(func(i: String) -> String: return doc.display_name(i)))
	var skipped := count - many.size()
	note.text = "Showing what they have in common. A dash means they differ; an edit changes all %d.%s" % [many.size(),
		" (%d layer(s) left out.)" % skipped if skipped > 0 else ""]
	if src.schema().is_empty():
		note.text += " Nothing in common to edit."
	note.visible = true
	_show_problems()


func _retitle() -> void:
	var doc := ctx.doc
	if _shown == "" or _multi_key != "" or not doc.has_entity(_shown):
		return
	var e: Entity = doc.get_entity(_shown)
	header.text = "%s · %s" % [Schemas.short_label(Schemas.kind_of(e)), doc.display_name(_shown)]
	header.tooltip_text = "id: %s\nkind: %s" % [_shown, e.kind]
