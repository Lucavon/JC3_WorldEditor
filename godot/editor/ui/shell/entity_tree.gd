class_name EntityTree
extends Tree
## The Outliner's tree (UI-7: OutlinerPanel adds the filter and the menu): every entity by name with its kind's icon (the kind is in the
## tooltip), parents above children. Click selects (through the Selection service, like the map), double-click / Enter asks for the
## property window, a right click selects the row and asks for the context menu. Rebuilds when entities are added, removed or renamed.
## R3-b: a row with a problem (ctx.validator) carries its worst severity icon at the right; a collapsed row shows the worst of what is
## under it. `problems_only` keeps the rows with a problem (and their parents) visible, with the text filter.

signal properties_requested(id: String)
signal context_requested(at: Vector2)  ## right click on a row (it is selected first)
signal rebuilt

var doc: Document
var selection: Selection
var _items: Dictionary = {}  # entity id -> TreeItem
var validator: Validator  ## R3-b: the problem icons (null: none)
var problems_only := false  ## R3-b: the Outliner's "only with problems" toggle
var _filter_text := ""
var _bulk_dirty := false  ## a rebuild was skipped during a bulk command (Document.begin_bulk): bulk_ended does it once


func setup(p_doc: Document, p_selection: Selection) -> void:
	doc = p_doc
	selection = p_selection
	hide_root = true
	custom_minimum_size.x = 100
	drop_mode_flags = Tree.DROP_MODE_ON_ITEM | Tree.DROP_MODE_INBETWEEN  # drag an entry onto another to make it a child (GRP)
	item_selected.connect(func() -> void:
		var it := get_selected()
		if it and it.get_metadata(0) != selection.primary:  # a programmatic select() echoes back: ignore it
			selection.set_primary(it.get_metadata(0)))
	item_activated.connect(func() -> void:
		var it := get_selected()
		if it:
			properties_requested.emit(it.get_metadata(0)))
	doc.bus.entity_added.connect(func(_i: String) -> void: _rebuild_unless_bulk())
	doc.bus.entity_removed.connect(func(_i: String) -> void: _rebuild_unless_bulk())
	doc.bus.entity_changed.connect(func(_i: String, p: Array) -> void:
		if "name" in p:
			_rebuild_unless_bulk())
	doc.bus.bulk_ended.connect(func() -> void:
		if _bulk_dirty:
			rebuild())
	selection.changed.connect(func(primary: String, _ids: Array) -> void: _on_selection(primary))
	item_collapsed.connect(func(_it: TreeItem) -> void: refresh_marks())
	rebuild()


## R3-b: shows the validator's problems on the rows (and keeps showing them as they change).
func set_validator(v: Validator) -> void:
	validator = v
	v.changed.connect(func() -> void:
		refresh_marks()
		if problems_only:
			set_filter(_filter_text))
	refresh_marks()


## The severity icon of every row: its own worst problem, or (collapsed) the worst under it.
func refresh_marks() -> void:
	if validator == null:
		return
	for id: String in _items:
		var it: TreeItem = _items[id]
		var sev := validator.worst_of(id, it.collapsed)
		if str(it.get_meta("problem", "")) == sev:
			continue
		it.set_meta("problem", sev)
		while it.get_button_count(0) > 0:
			it.erase_button(0, 0)
		if sev != "":
			var n := validator.problems_of(id).size()
			var tip := ("%d problem%s" % [n, "" if n == 1 else "s"]) if n > 0 else "A problem in something under it"
			it.add_button(0, ProblemMarks.icon(sev), 0, false,
				tip + ": select it to see %s in the Inspector" % ("them" if n > 1 else "it"))


## The worst severity a row shows ("" = none; tests).
func mark_of(id: String) -> String:
	return str((_items[id] as TreeItem).get_meta("problem", "")) if _items.has(id) else ""


## A bulk command (the Earth import) changes hundreds of entities: one rebuild at its end, not one per entity (it was minutes for a Europe import).
func _rebuild_unless_bulk() -> void:
	if doc.bulk > 0:
		_bulk_dirty = true
	else:
		rebuild()


func rebuild() -> void:
	_bulk_dirty = false
	clear()
	_items.clear()
	var root := create_item()
	var pending: Array = doc.entities.keys()
	# parents before children: roots first, then repeat
	var guard := 0
	while not pending.is_empty() and guard < 64:
		var next: Array = []
		for id: String in pending:
			var e: Entity = doc.entities[id]
			var parent_item: TreeItem = root if e.parent == "" else _items.get(e.parent)
			if parent_item == null:
				next.append(id)
				continue
			var it := create_item(parent_item)
			it.set_text(0, doc.display_name(id))
			it.set_icon(0, EditorIcons.icon(EditorIcons.kind_icon(e.kind), EditorIcons.SIZE_SMALL))
			it.set_metadata(0, id)
			it.set_tooltip_text(0, summary_of(id))
			_items[id] = it
		pending = next
		guard += 1
	refresh_marks()
	rebuilt.emit()


## UI-7: shows the rows whose name or kind label contains `text` (case-insensitive) plus their parents; "" shows all. Returns the
## number of matching rows.
func set_filter(text: String) -> int:
	_filter_text = text
	var t := text.strip_edges().to_lower()
	var only := problems_only and validator != null
	var n := 0
	for id: String in _items:
		(_items[id] as TreeItem).visible = t == "" and not only
	if t == "" and not only:
		return _items.size()
	for id: String in _items:
		var e: Entity = doc.get_entity(id)
		if t != "" and not (doc.display_name(id).to_lower().contains(t) or Schemas.short_label(e.kind).to_lower().contains(t)):
			continue
		if only and validator.problems_of(id).is_empty():
			continue
		n += 1
		var it: TreeItem = _items[id]
		while it != null and it != get_root():
			it.visible = true
			if it != _items[id]:
				it.collapsed = false
			it = it.get_parent()
	return n


func _gui_input(event: InputEvent) -> void:
	var mb := event as InputEventMouseButton
	if mb != null and mb.button_index == MOUSE_BUTTON_RIGHT and not mb.pressed:
		var it := get_item_at_position(mb.position)
		if it != null:
			var id := str(it.get_metadata(0))
			if not selection.has(id):
				selection.set_single(id)
			context_requested.emit(mb.position)
			accept_event()


## ---- drag and drop reparenting: drop ON an entry = its child; drop between entries = a sibling of the entry you drop next to. The entity keeps
## its world pose (Commands.SetParent); only entries of the SAME layer can be dropped (a layer's own entry counts as the top level of its layer).

func _get_drag_data(at_position: Vector2) -> Variant:
	var it := get_item_at_position(at_position)
	if it == null:
		return null
	var id := str(it.get_metadata(0))
	if doc.get_entity(id).kind == "layer":
		return null
	var ids: Array = selection.ids.duplicate() if selection.has(id) else [id]
	var l := Label.new()
	l.text = doc.display_name(id) if ids.size() == 1 else "%d objects" % ids.size()
	set_drag_preview(l)
	return {"entity_ids": ids}


func _can_drop_data(at_position: Vector2, data: Variant) -> bool:
	return drop_parent_at(at_position, data) != ""


func _drop_data(at_position: Vector2, data: Variant) -> void:
	var parent := drop_parent_at(at_position, data)
	if parent != "":
		var moved := SelectionOps.reparent(doc, data["entity_ids"], parent)
		if moved > 0:
			selection.set_many(data["entity_ids"])


## The entity the dragged ones would become children of at this tree position ("" = not droppable here).
func drop_parent_at(at_position: Vector2, data: Variant) -> String:
	var it := get_item_at_position(at_position)
	if it == null or not (data is Dictionary) or not data.has("entity_ids"):
		return ""
	return drop_parent_for(str(it.get_metadata(0)), get_drop_section_at_position(at_position), data["entity_ids"])


## Pure part: the new parent for dropping `ids` on (section 0) / above (-1) / below (1) the entry of `target`; "" when none of them may go there.
func drop_parent_for(target: String, section: int, ids: Array) -> String:
	if not doc.has_entity(target):
		return ""
	var parent := target if section == 0 else doc.get_entity(target).parent
	if parent == "":
		return ""
	for id: String in ids:
		if SelectionOps.can_reparent(doc, id, parent):
			return parent
	return ""


## The tooltip of a tree row: the id plus the properties the schema marks `summary: true` ("Height: 18").
func summary_of(id: String) -> String:
	var e: Entity = doc.get_entity(id)
	var lines: Array = [Schemas.short_label(e.kind), "ID: " + id]
	for d: Dictionary in Schemas.props_of(Schemas.kind_of(e)):
		if d.get("summary", false):
			var v = doc.get_prop(id, d["name"])
			if not (v is Absent):
				lines.append("%s: %s" % [Schemas.label_of(d), str(v)])
	return "
".join(lines)


func item_of(id: String) -> TreeItem:
	return _items.get(id)


func _on_selection(id: String) -> void:
	if _items.has(id):
		(_items[id] as TreeItem).select(0)
