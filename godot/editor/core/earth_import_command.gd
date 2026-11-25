class_name EarthImportCommand
extends Command
## The Earth import as ONE undo step (tools/editor/earth_import.py plans it, EarthImport runs the planner): the layer's entities become the plan's list.
## Entities the plan removed are taken out, ones it changed are replaced in place (same position in the file), new ones are appended in plan order
## (parents first, as the source has them). Everything the plan does not list stays: it only ever lists the layer's WHOLE new entity list, in which
## hand-made entities are carried over unchanged. Undo puts every removed and replaced entity back exactly where it was.

var layer: String
var added: Array = []      ## entity snapshots appended, in plan order
var replaced: Array = []   ## [{old: snapshot, new: Entity}] in file order
var removed: Array = []    ## snapshots (with their old "index"), file order
var _removed_done: Array = []
var _replaced_old: Array = []


## `entities`: the plan's list in entities.json form. The diff against the document is taken now, so touched_ids() and the counts are known before do().
func _init(doc: Document, p_layer: String, entities: Array) -> void:
	layer = p_layer
	label = "Import Earth data"
	var keep := {}
	for s: Dictionary in entities:
		keep[str(s["id"])] = s
	var ours := {}
	for e: Entity in doc.entities.values():
		if e.kind != "layer" and doc.layer_of(e.id) == layer:
			ours[e.id] = e
	for id: String in ours:
		var e: Entity = ours[id]
		if not keep.has(id):
			removed.append(id)
		elif JC3ProjLoader.entity_json(e) != keep[id] and not _same(JC3ProjLoader.entity_json(e), keep[id]):
			replaced.append({"id": id, "new": JC3ProjLoader.entity_from_json(keep[id])})
	for s: Dictionary in entities:
		if not ours.has(str(s["id"])):
			added.append(JC3ProjLoader.entity_from_json(s))


## Deep equality that treats 1 and 1.0 as one number (the file has "1", the planner's float rounding may write "1.0").
static func _same(a, b) -> bool:
	if a is Dictionary and b is Dictionary:
		if a.size() != b.size():
			return false
		for k in a:
			if not b.has(k) or not _same(a[k], b[k]):
				return false
		return true
	if a is Array and b is Array:
		if a.size() != b.size():
			return false
		for i in a.size():
			if not _same(a[i], b[i]):
				return false
		return true
	if (a is int or a is float) and (b is int or b is float):
		return absf(float(a) - float(b)) < 1e-9
	return a == b


func is_empty() -> bool:
	return added.is_empty() and replaced.is_empty() and removed.is_empty()


func _compute_scope(doc: Document) -> String:
	return doc.scope_of(layer)


func describe(_doc: Document) -> String:
	return "Import Earth data: %d added, %d changed, %d removed" % [added.size(), replaced.size(), removed.size()]


func touched_ids() -> Array:
	var out: Array = []
	for e: Entity in added:
		out.append(e.id)
	for r: Dictionary in replaced:
		out.append(r["id"])
	out.append_array(removed)
	return out


func cost_bytes() -> int:
	return (added.size() + replaced.size() * 2 + removed.size()) * 600


func do(doc: Document) -> void:
	doc.begin_bulk()
	_removed_done = []
	_replaced_old = []
	for i in range(removed.size() - 1, -1, -1):  # children before parents: the file lists parents first
		if doc.has_entity(removed[i]):
			_removed_done.append(doc.remove_one_raw(removed[i]))
	for r: Dictionary in replaced:
		_replaced_old.append((doc.get_entity(r["id"]) as Entity).snapshot())
		doc.replace_raw(JC3ProjLoader.entity_from_json(JC3ProjLoader.entity_json(r["new"])))
	for e: Entity in added:
		doc.insert_raw(JC3ProjLoader.entity_from_json(JC3ProjLoader.entity_json(e)))
	doc.end_bulk()


func undo(doc: Document) -> void:
	doc.begin_bulk()
	for i in range(added.size() - 1, -1, -1):
		var id: String = (added[i] as Entity).id
		if doc.has_entity(id):
			doc.remove_one_raw(id)
	for s: Dictionary in _replaced_old:
		doc.replace_raw(Entity.from_snapshot(s))
	var back := _removed_done.duplicate()
	back.sort_custom(func(a: Dictionary, b: Dictionary) -> bool: return a["index"] < b["index"])
	for s: Dictionary in back:
		doc.insert_raw(Entity.from_snapshot(s), s["index"])
	doc.end_bulk()
