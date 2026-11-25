class_name Selection
extends RefCounted
## The selection service (A1, docs/editor-architecture.md §12.6): UI state, never undone. `ids` is the multi-selection in pick order,
## `primary` the entity the Inspector / gizmos / Follow work on (always one of `ids` when `ids` is not empty). Tree, map, palette,
## Follow and the property windows read ONE instance (`ctx.selection`) and change it through these functions, never by emitting bus
## signals. `changed` fires on every change; while the bus still has `selection_changed(id)` (kept through waves 0-1 for the
## compatibility of listeners that were not migrated yet) the service forwards its primary to it, and an id emitted on the bus from
## outside is taken over as the primary. Removed entities leave the selection.

signal changed(primary: String, ids: Array)

var ids: Array = []
var primary := ""

var _doc: Document
var _forwarding := false


## Connects the service to a document: drops removed entities and mirrors the bus's selection_changed (see the class comment).
func bind(doc: Document) -> void:
	if _doc == doc:
		return
	_doc = doc
	doc.bus.entity_removed.connect(_on_removed)
	doc.bus.selection_changed.connect(_on_bus)


func size() -> int:
	return ids.size()


func has(id: String) -> bool:
	return ids.has(id)


func is_empty() -> bool:
	return ids.is_empty()


func set_single(id: String) -> void:
	ids = [] if id == "" else [id]
	primary = id
	_changed(true)


## Replaces the selection; the primary is `p` when it is in the list, else the first entry.
func set_many(list: Array, p: String = "") -> void:
	ids = []
	for i in list:
		if not ids.has(i):
			ids.append(i)
	primary = p if ids.has(p) else (ids[0] if not ids.is_empty() else "")
	_changed(true)


## Adds id (it becomes the primary).
func add(id: String) -> void:
	if id == "":
		return
	if not ids.has(id):
		ids.append(id)
	primary = id
	_changed(true)


func remove(id: String) -> void:
	if not ids.has(id):
		return
	ids.erase(id)
	if primary == id:
		primary = ids[0] if not ids.is_empty() else ""
	_changed(false)


func clear() -> void:
	set_single("")


## Ctrl / Shift click: adds the id (primary) or removes it (the last picked becomes primary). True when it is in the set afterwards.
func toggle(id: String) -> bool:
	if id == "":
		return false
	var now := not ids.has(id)
	if now:
		ids.append(id)
		primary = id
	else:
		ids.erase(id)
		if primary == id:
			primary = ids.back() if not ids.is_empty() else ""
	_changed(true)
	return now


## Makes an id that is already selected the primary (a multi-selection stays); anything else becomes the single selection.
func set_primary(id: String) -> void:
	if ids.has(id):
		primary = id
		_changed(true)
	else:
		set_single(id)


## The ids the move / delete / copy commands act on: layers are left out of a multi-selection, and an entity whose ancestor is
## also selected is dropped (the ancestor already carries it). Order = selection order. The primary alone when it was set without
## being in `ids` is not a thing: callers get [] for an empty selection.
func roots(doc: Document) -> Array:
	var out: Array = []
	for id: String in ids:
		var e: Entity = doc.get_entity(id)
		if e == null or (e.kind == "layer" and ids.size() > 1):
			continue
		var covered := false
		var cur := e.parent
		var guard := 0
		while cur != "" and guard < 64:
			var pe: Entity = doc.get_entity(cur)
			if ids.has(cur) and not (pe != null and pe.kind == "layer" and ids.size() > 1):
				covered = true
				break
			cur = pe.parent if pe != null else ""
			guard += 1
		if not covered:
			out.append(id)
	return out


func _changed(forward: bool) -> void:
	changed.emit(primary, ids)
	if forward and _doc != null:
		_forwarding = true
		_doc.bus.selection_changed.emit(primary)
		_forwarding = false


func _on_removed(id: String) -> void:
	remove(id)


## An id announced on the bus from outside (code that was not migrated): it becomes the primary; a multi-selection that holds it stays.
func _on_bus(id: String) -> void:
	if _forwarding:
		return
	if id == "":
		ids = []
		primary = ""
	elif ids.has(id):
		primary = id
	else:
		ids = [id]
		primary = id
	_changed(false)
