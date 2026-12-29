class_name PropertyPanel
extends VBoxContainer
## The body of the property window and of the docked Inspector (docs/editor-architecture.md §12.5): the rows of one PropertySource's schema.
## Knows nothing about buildings / roads: it renders the schema, turns edits into Commands (source.set_value) and executes them in the
## source's undo scope. Bound to one source at a time (`bind()`); the Inspector rebinds it when the selection changes, a pop-out
## PropertyWindow keeps one for good. Schema keys it honours: `label`, `tooltip`, `group`, `advanced`, `readonly`, `optional`, and
##   hidden: true               never shown
##   show_if: {prop: value | [values]}   shown only while those properties have those values (all of them); the key
##                              "@no_children_of_kind": kind hides the row while the entity has a child of that kind (R3-c)
## An OPTIONAL value that is not set shows its default greyed (still editable: editing it sets the value) and gets a "↺" once it is set;
## ↺ removes the value from the file again. id / kind / parent are not rows of their own: they sit in "Advanced". A refused value (invalid
## JSON, outside the guard limits) turns its field red with the reason in a line under the row. Section providers (InspectorSections)
## add custom blocks (the edit object table) under the rows.
## R3-c: `links: [action ids]` puts those actions as links under the row (they act on this panel's entity).
## R3-i: `help` = one dim line under the row (always visible), `doc` = a handbook page ("13-settlements.md#heading") opened by
## "Learn more"; a kind's `group_help: {group: text}` is a dim line under that group's header.
## Non-document sources (tool settings, preferences: `source.is_document()` false) need no Document (`setup(null, source)`): an edit calls
## `source.apply()` (no undo step), and the source's `changed` signal refreshes the rows; their rows use the tool style of PropEditor.
## UI-3 overrides (a tool's SetRef, plan §5.3): bind(source, {"hide": [names], "labels": {name: label}}) leaves rows out / relabels them;
## the one mechanism for sharing a set with differences (Ramp: Brush with "Width" and no strength).
## R3-b: with a `validator`, the problems of the shown entity are marked where they are (plan §R3.1): the severity icon after the field's
## label, the problem's text + its fix buttons under the field, an icon + count on the group header; problems without a shown field are
## `unplaced()` (the Inspector puts them in its top banner).

const ADVANCED_NAMES := ["id", "kind", "parent"]

## R3-b: the problems at the fields changed (the Inspector redraws its banner of the unplaced ones).
signal problems_placed
## A `pick` row's eyedropper was pressed (the Tool panel hands it to the tool).
signal pick_requested(source: PropertySource, name: String)

var doc: Document
var source: PropertySource
var target := ""
var editors: Dictionary = {}  # prop name -> PropEditor
var rows: Dictionary = {}  # prop name -> the row control (label + editor + reset + message)
var reset_buttons: Dictionary = {}  # optional prop name -> its ↺ button
var badge: Button  ## UI-10: the detail preset in effect, an info icon with the text in its tooltip (plan §4.8)
var badge_host: Control  ## where the icon goes (the Inspector's header row); null = a row of its own at the top
var advanced_toggle: Button
var advanced_box: VBoxContainer
var sections: Array = []  # controls made by section providers
var _kind := ""  ## the kind of `target` ("" for other sources)
var _refreshing := false
var _wired := false
var _msgs: Dictionary = {}  # prop name -> Label (the red line)
var _src_changed := Callable()  # the refresh connected to the bound source's `changed`
var overrides: Dictionary = {}  ## the SetRef overrides in effect: hide, labels
var validator: Validator  ## R3-b: problem marks (null: none)
var actions: Actions  ## R3-b: the fix buttons
var selection: Selection
var _marks: Dictionary = {}  # prop name -> {icon: TextureRect, slot: VBoxContainer}
var _group_heads: Dictionary = {}  # group -> {icon: TextureRect, count: Label, names: [prop names]}
var _unplaced: Array = []
var _problem_sig := ""


## Binds the panel to a source and builds its rows.
func setup(p_doc: Document, p_source: PropertySource, p_overrides: Dictionary = {}) -> void:
	doc = p_doc
	if not _wired:
		_wired = true
		add_theme_constant_override("separation", 6)
		size_flags_horizontal = Control.SIZE_EXPAND_FILL
		if doc != null:
			doc.bus.entity_changed.connect(_on_changed)
			doc.bus.entity_added.connect(_on_membership)
			doc.bus.entity_removed.connect(_on_membership)
	bind(p_source, p_overrides)


## Rebuilds the rows for another source (the Inspector's selection changed).
func bind(p_source: PropertySource, p_overrides: Dictionary = {}) -> void:
	overrides = p_overrides
	for c in get_children():
		remove_child(c)
		c.queue_free()
	editors = {}
	rows = {}
	reset_buttons = {}
	_msgs = {}
	_marks = {}
	_group_heads = {}
	_problem_sig = ""
	sections = []
	if badge != null and is_instance_valid(badge) and badge.get_parent() != self:
		badge.queue_free()  # (it lives in the host's row, not among this panel's children)
	badge = null
	advanced_toggle = null
	advanced_box = null
	if source != null and _src_changed.is_valid() and source.changed.is_connected(_src_changed):
		source.changed.disconnect(_src_changed)
	source = p_source
	if source != null and not source.is_document():
		_src_changed = func(_names: Array) -> void: refresh()
		source.changed.connect(_src_changed)
	target = (p_source as EntitySource).id if p_source is EntitySource else ""
	_kind = Schemas.kind_of(doc.get_entity(target)) if target != "" and doc != null and doc.has_entity(target) else ""
	if target != "":
		badge = Button.new()
		badge.name = "detail_info"
		badge.theme_type_variation = "FlatButton"
		badge.icon = EditorIcons.icon("info", EditorIcons.SIZE_SMALL, EditorTheme.color("dim"))
		badge.focus_mode = Control.FOCUS_NONE
		if badge_host != null:
			badge_host.add_child(badge)
		else:
			var brow := HBoxContainer.new()
			brow.alignment = BoxContainer.ALIGNMENT_END
			brow.add_child(badge)
			add_child(brow)
	var group := ""
	for d: Dictionary in by_group(_shown_schema()):
		if _is_advanced(d):
			continue
		if d.get("group", "") != group:
			group = d.get("group", "")
			if group != "":
				add_child(_group_head(group))
		add_child(_make_row(d))
		if group != "":
			(_group_heads[group]["names"] as Array).append(d["name"])
	for d: Dictionary in _shown_schema():
		if not _is_advanced(d):
			continue
		if advanced_box == null:
			advanced_toggle = Button.new()
			advanced_toggle.toggle_mode = true
			advanced_toggle.flat = true
			advanced_toggle.alignment = HORIZONTAL_ALIGNMENT_LEFT
			advanced_toggle.text = "▸ Advanced"
			advanced_box = VBoxContainer.new()
			advanced_box.add_theme_constant_override("separation", 6)
			advanced_box.visible = false
			advanced_toggle.toggled.connect(func(on: bool) -> void:
				advanced_box.visible = on
				advanced_toggle.text = ("▾" if on else "▸") + " Advanced"
				_problem_sig = ""
				refresh_problems())
			add_child(advanced_toggle)
			add_child(advanced_box)
		advanced_box.add_child(_make_row(d))
	if target != "" and doc != null and doc.has_entity(target):
		for builder: Callable in InspectorSections.for_kind(Schemas.kind_of(doc.get_entity(target))):
			var c: Control = builder.call(self, doc, target)
			if c != null:
				sections.append(c)
				add_child(c)
	refresh()


## The rows ordered by `group`: ungrouped rows first, then each group in the order it first appears (rows keep their order inside a group), so a
## group's rows are never split by another group's label.
## The source's schema with the overrides applied (hidden rows left out, labels replaced).
func _shown_schema() -> Array:
	var hide: Array = overrides.get("hide", [])
	var labels: Dictionary = overrides.get("labels", {})
	var out: Array = []
	for d: Dictionary in source.schema():
		if hide.has(d["name"]):
			continue
		if labels.has(d["name"]):
			d = d.duplicate()
			d["label"] = labels[d["name"]]
		out.append(d)
	return out


static func by_group(defs: Array) -> Array:
	var order: Array = [""]
	for d: Dictionary in defs:
		var g: String = d.get("group", "")
		if not order.has(g):
			order.append(g)
	var out: Array = []
	for g: String in order:
		for d: Dictionary in defs:
			if d.get("group", "") == g:
				out.append(d)
	return out


func _is_advanced(d: Dictionary) -> bool:
	if d.has("advanced"):  # R3-f: a kind may bring a common row forward (a province's Region row)
		return bool(d["advanced"])
	return ADVANCED_NAMES.has(d["name"]) or (_kind != "" and InspectorSections.is_demoted(_kind, d["name"]))


func _make_row(d: Dictionary) -> Control:
	var box := VBoxContainer.new()
	var row: BoxContainer = VBoxContainer.new() if PropEditor.wants_full_width(d) else HBoxContainer.new()  # tables and vec rows get the full width (I-FIT)
	box.add_child(row)
	var l := Label.new()
	l.text = Schemas.label_of(d)
	l.custom_minimum_size.x = 110
	l.tooltip_text = d.get("tooltip", "")
	l.mouse_filter = Control.MOUSE_FILTER_STOP
	var mark := ProblemMarks.icon_rect("error")
	mark.visible = false
	if row is HBoxContainer:  # the label and its problem icon share the label column
		l.custom_minimum_size.x = 96
		l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART  # a long label wraps instead of widening the row past the dock (I-FIT)
		l.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		var lh := HBoxContainer.new()
		lh.custom_minimum_size.x = 110
		lh.add_theme_constant_override("separation", 4)
		lh.add_child(l)
		lh.add_child(mark)
		row.add_child(lh)
	else:
		var lh := HBoxContainer.new()
		lh.add_child(l)
		lh.add_child(mark)
		row.add_child(lh)
	var ed := PropEditor.new(d, not source.is_document())
	ed.tooltip_text = d.get("tooltip", "")
	ed.edited.connect(_on_edited.bind(d["name"]))
	ed.edited_props.connect(_on_edited_props)
	ed.next_step.connect(func() -> void:
		if doc != null:
			doc.break_merge())
	ed.pick_requested.connect(func() -> void: pick_requested.emit(source, d["name"]))
	editors[d["name"]] = ed
	row.add_child(ed)
	if d.get("optional", false):
		var rb := Button.new()
		rb.text = "↺"
		rb.flat = true
		rb.tooltip_text = "Reset to the default: removes the value (the builder then uses its default)"
		rb.visible = false
		rb.pressed.connect(func() -> void: _on_edited(Absent.instance, d["name"]))
		reset_buttons[d["name"]] = rb
		row.add_child(rb)
	var msg := Label.new()
	msg.add_theme_font_size_override("font_size", EditorTheme.FONT_MIN)
	msg.add_theme_color_override("font_color", EditorTheme.color("error"))
	msg.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	msg.visible = false
	box.add_child(msg)
	_msgs[d["name"]] = msg
	if str(d.get("help", "")) != "":  # R3-i: what the field means, in place
		var hl := Label.new()
		hl.name = "help"
		hl.text = str(d["help"])
		hl.theme_type_variation = "SmallLabel"
		hl.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		hl.custom_minimum_size.x = 120
		box.add_child(hl)
	if str(d.get("doc", "")) != "":
		var doc_ref := str(d["doc"])
		var lm := LinkButton.new()
		lm.name = "learn_more"
		lm.text = "Learn more"
		lm.tooltip_text = "Open the handbook page %s" % doc_ref.get_slice("#", 0)
		lm.pressed.connect(func() -> void: open_doc(doc_ref))
		box.add_child(lm)
	if d.get("links") is Array and actions != null:  # R3-c: actions about this row ("Rotate border… · Move border to…")
		var links := HFlowContainer.new()
		links.name = "links"
		for aid: String in d["links"]:
			if not actions.has_handler(aid):
				continue
			var lb := LinkButton.new()
			lb.text = actions.label(aid)
			lb.tooltip_text = actions.tooltip(aid)
			lb.set_meta("action", aid)
			lb.pressed.connect(func() -> void: ProblemMarks.run_fix(aid, {"entity": target}, actions, selection))
			links.add_child(lb)
		box.add_child(links)
	var slot := VBoxContainer.new()
	slot.name = "problems"
	slot.visible = false
	box.add_child(slot)
	_marks[d["name"]] = {"icon": mark, "slot": slot, "label": l}
	ed.error_changed.connect(func(text: String) -> void:
		msg.add_theme_color_override("font_color", EditorTheme.color("error"))
		msg.text = text
		msg.visible = text != "")
	if not source.is_document() or (source is EntitySource and doc != null and doc.has_entity((source as EntitySource).id) and doc.get_entity((source as EntitySource).id).kind == "layer"):  # UF-1: no validator rule behind tool settings and layers: the row says it itself
		ed.limit_line = true
		ed.limit_changed.connect(func(text: String) -> void:
			msg.add_theme_color_override("font_color", EditorTheme.color("warn"))
			msg.text = text
			msg.visible = text != "")
	rows[d["name"]] = box
	return box


## R3-i: opens a handbook page (docs/handbook/<file>; the heading part is for readers that follow anchors).
static func open_doc(doc_ref: String) -> void:
	var f := Paths.workspace().path_join("docs/handbook").path_join(doc_ref.get_slice("#", 0))
	if DisplayServer.get_name() != "headless" and FileAccess.file_exists(f):
		OS.shell_open(f)


## A group header: its title, then (R3-b) the worst problem icon of its fields and their count; (R3-i) the kind's group help under it.
func _group_head(group: String) -> Control:
	var gh_text := str((Schemas.kinds().get(_kind, {}).get("group_help", {}) as Dictionary).get(group, "")) if _kind != "" else ""
	if gh_text != "":
		var wrap := VBoxContainer.new()
		wrap.name = "groupwrap_" + group.validate_node_name()
		wrap.add_theme_constant_override("separation", 0)
		wrap.add_child(_group_head_row(group))
		var gl := Label.new()
		gl.name = "group_help"
		gl.text = gh_text
		gl.theme_type_variation = "SmallLabel"
		gl.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		gl.custom_minimum_size.x = 120
		wrap.add_child(gl)
		return wrap
	return _group_head_row(group)


func _group_head_row(group: String) -> Control:
	var h := HBoxContainer.new()
	h.name = "group_" + group.validate_node_name()
	var gl := Label.new()
	gl.text = group
	gl.theme_type_variation = "DimLabel"
	h.add_child(gl)
	var ic := ProblemMarks.icon_rect("error")
	ic.visible = false
	h.add_child(ic)
	var n := Label.new()
	n.theme_type_variation = "SmallLabel"
	n.visible = false
	h.add_child(n)
	_group_heads[group] = {"icon": ic, "count": n, "names": []}
	return h


## R3-b: marks the shown entity's problems at their fields and group headers; the rest are unplaced() (the Inspector's banner).
## Rebuilt only when the problems changed (they are re-read on every refresh).
func refresh_problems() -> void:
	var list: Array = validator.problems_of(target) if validator != null and target != "" and not (source is MultiSource) else []
	var sig := str(list.map(func(p: Dictionary) -> String: return "%s|%s|%s|%s|%s" % [p["rule"], p["field"], p["text"], p["severity"], p["stale"]]))
	sig += "|" + str(_marks.keys().filter(func(n: String) -> bool: return (rows[n] as Control).is_visible_in_tree()))
	if sig == _problem_sig:
		return
	_problem_sig = sig
	var at := {}
	_unplaced = []
	for p: Dictionary in list:
		var f := str(p["field"])
		if f != "" and _marks.has(f) and (rows[f] as Control).visible and not _in_closed_advanced(f):
			if not at.has(f):
				at[f] = []
			(at[f] as Array).append(p)
		else:
			_unplaced.append(p)
	for n: String in _marks:
		var m: Dictionary = _marks[n]
		var slot: VBoxContainer = m["slot"]
		for c in slot.get_children():
			slot.remove_child(c)
			c.queue_free()
		var mine: Array = at.get(n, [])
		(m["icon"] as TextureRect).visible = not mine.is_empty()
		slot.visible = not mine.is_empty()
		if mine.is_empty():
			continue
		var sev := Validator.worst(mine)
		(m["icon"] as TextureRect).texture = ProblemMarks.icon(sev)
		(m["icon"] as TextureRect).tooltip_text = ProblemMarks.count_text(mine.size())
		slot.add_child(ProblemMarks.block(mine, actions, selection))
	for g: String in _group_heads:
		var gh: Dictionary = _group_heads[g]
		var mine: Array = []
		for n: String in gh["names"]:
			mine.append_array(at.get(n, []))
		(gh["icon"] as TextureRect).visible = not mine.is_empty()
		(gh["count"] as Label).visible = mine.size() > 1
		if not mine.is_empty():
			(gh["icon"] as TextureRect).texture = ProblemMarks.icon(Validator.worst(mine))
			(gh["icon"] as TextureRect).tooltip_text = "%s in this group" % ProblemMarks.count_text(mine.size())
			(gh["count"] as Label).text = str(mine.size())
	problems_placed.emit()


func _in_closed_advanced(prop: String) -> bool:
	return advanced_box != null and not advanced_box.visible and (rows[prop] as Control).get_parent() == advanced_box


## The problems of the shown entity that no shown field holds (no field, a hidden row, a collapsed Advanced row).
func unplaced() -> Array:
	return _unplaced.duplicate()


## The problem block under a field (null = none; tests, the Inspector's "1 problem" link).
func problem_block_of(prop: String) -> Control:
	if not _marks.has(prop) or not (_marks[prop]["slot"] as Control).visible:
		return null
	return (_marks[prop]["slot"] as Control).get_child(0) as Control


func mark_visible(prop: String) -> bool:
	return _marks.has(prop) and (_marks[prop]["icon"] as Control).visible


## The text of the red line under a row ("" = none).
func message_of(prop: String) -> String:
	return (_msgs[prop] as Label).text if _msgs.has(prop) and (_msgs[prop] as Label).visible else ""


func _on_edited(value, prop: String) -> void:
	if _refreshing or source == null:
		return
	if not source.is_document():  # tool settings / preferences: applied directly, no undo step
		source.apply(prop, value)
		return
	if target != "" and not doc.has_entity(target):
		return
	if source is MultiSource:  # several entities: one grouped undo step for all of them
		(source as MultiSource).apply_all(prop, value)
		return
	var cur = source.get_value(prop)
	if not (cur is Absent) and not (value is Absent) and Schemas.same(cur, value):
		return  # no-op edit: no command, no undo step
	var cmd := source.set_value(prop, value)
	if cmd == null:
		return
	doc.execute(cmd, source.scope())


## R3-k: a widget's edit of several fields ({field: value}): one undo step (a chaos preset sets the model and the chaos dict).
func _on_edited_props(values: Dictionary) -> void:
	if _refreshing or source == null:
		return
	if not source.is_document() or source is MultiSource:  # tool settings / several entities: field by field
		for k: String in values:
			_on_edited(values[k], k)
		return
	if target != "" and not doc.has_entity(target):
		return
	var cmds: Array = []
	for k: String in values:
		var cur = source.get_value(k)
		if not (cur is Absent) and not (values[k] is Absent) and Schemas.same(cur, values[k]):
			continue
		var cmd := source.set_value(k, values[k])
		if cmd != null:
			cmds.append(cmd)
	if cmds.size() == 1:
		doc.execute(cmds[0], source.scope())
	elif cmds.size() > 1:
		doc.execute(Commands.Batch.new(cmds, "Set %s" % ", ".join(PackedStringArray(values.keys())), source.scope()), source.scope())


## Does the row's `show_if` hold? (no show_if = always)
func row_visible(d: Dictionary) -> bool:
	if d.get("hidden", false):
		return false
	var cond = d.get("show_if")
	if not (cond is Dictionary):
		return true
	for k: String in cond:
		if k == "@no_children_of_kind":  # R3-c: a field a child entity replaces (a region's own province fields once it has provinces)
			if target != "" and doc != null and doc.children_of(target).any(func(c: String) -> bool: return doc.get_entity(c).kind == str(cond[k])):
				return false
			continue
		var v = source.get_value(k)
		if v is Mixed:
			continue  # several entities that differ: the row stays (the edit decides)
		if v is Absent:
			var kd := Schemas.prop_def(Schemas.kind_of(doc.get_entity(target)), k) if target != "" and doc != null else {}
			v = Schemas.default_value(kd)
		var want = cond[k]
		var ok := false
		if want is Array:
			for w in want:
				ok = ok or Schemas.same(v, w)
		else:
			ok = Schemas.same(v, want)
		if not ok:
			return false
	return true


## Re-reads every value from the model (views never cache).
func refresh() -> void:
	if source == null:
		return
	_refreshing = true
	for d: Dictionary in _shown_schema():
		var ed: PropEditor = editors[d["name"]]
		if d["type"] == "entity_ref" and doc != null:
			var cands: Array = []
			var ids: Array = doc.ids_of_kind(d["ref_kind"]) if d.has("ref_kind") else (source as EntitySource).parent_candidates()
			if d["name"] == "parent" and d.has("ref_kind") and source is EntitySource:  # R3-f: a typed parent: that kind in its layer, or none
				var allowed := (source as EntitySource).parent_candidates()
				ids = ids.filter(func(i: String) -> bool: return allowed.has(i))
				cands.append({"id": doc.layer_of(target), "label": str(d.get("none_label", "None"))})
			for id in ids:
				cands.append({"id": id, "label": doc.display_name(id)})
			ed.set_ref_candidates(cands)
		ed.set_lookup(source.get_value)
		var v = source.get_value(d["name"])
		if v is Mixed:  # several entities with different values: a dash; the reset shows (some of them may have it set)
			ed.set_value(Schemas.default_value(d))
			ed.set_dimmed(false)
			ed.set_mixed(true)
			if reset_buttons.has(d["name"]):
				(reset_buttons[d["name"]] as Button).visible = true
		elif v is Absent:  # an unset optional value: the one in force (a preset's, else its default), greyed, editable
			ed.set_value(Schemas.value_when_unset(source.schema(), source.get_value, d))
			ed.set_dimmed(true)
			if reset_buttons.has(d["name"]):
				(reset_buttons[d["name"]] as Button).visible = false
		else:
			ed.set_value(v)
			ed.set_dimmed(false)
			if reset_buttons.has(d["name"]):
				(reset_buttons[d["name"]] as Button).visible = true
		(rows[d["name"]] as Control).visible = row_visible(d)
	if badge != null and doc != null and doc.has_entity(target):
		badge.tooltip_text = "%s\nThe detail preset in effect here: entity dials -> detail zone -> layer -> project -> standard" % DetailInfo.label(
			DetailInfo.at(doc, target))
	for s: Control in sections:
		if is_instance_valid(s) and s.has_method("refresh"):
			s.call("refresh")
	refresh_problems()
	_refreshing = false


## The object section of an edit entity (tests, the property window's old API).
func object_section() -> EditObjectSection:
	for s in sections:
		if s is EditObjectSection:
			return s
	return null


func show_object(info: Dictionary) -> void:
	var o := object_section()
	if o != null:
		o.show_object(info)


func _on_changed(id: String, props: Array) -> void:
	# a rename elsewhere changes entity-ref labels; a moved / edited detail zone or layer changes the badge
	if source == null or (target != "" and not doc.has_entity(target)):
		return
	if source is MultiSource:
		if (source as MultiSource).ids.has(id):
			refresh()
		return
	if id == target or "name" in props or (doc.has_entity(id) and doc.get_entity(id).kind in ["detail_zone", "layer"]):
		refresh()
	elif source is NestedSource and (source as NestedSource).id == id:  # UI-5: fields of one entity's dictionary (a scatter set)
		refresh()


func _on_membership(_id: String) -> void:
	if source != null and (target == "" or doc.has_entity(target)):
		refresh()
