class_name PrefabCommands
extends RefCounted
## The commands of the prefab system (S3D-F). Both rewrite many entities at once and are ONE undo step. While one runs, `busy` is above
## 0 so PrefabService does not mistake their raw changes for the user's edits (it turns a user's edit of a part into an override).

static var busy := 0


## A copy's parts follow its prefab: parts removed, parts changed (replaced in place), parts added, the copy's version / uid.
class Apply extends Command:
	var inst: String
	var remove_ids: Array
	var add_snaps: Array
	var change_snaps: Array
	var version: int
	var uid: String
	var _removed: Array = []
	var _changed: Array = []
	var _old := {}

	func _init(p_inst: String, p_remove: Array, p_add: Array, p_change: Array, p_version: int, p_uid: String) -> void:
		inst = p_inst
		remove_ids = p_remove
		add_snaps = p_add
		change_snaps = p_change
		version = p_version
		uid = p_uid
		label = "Update prefab copy"

	func _compute_scope(doc: Document) -> String:
		return doc.scope_of(inst)

	func describe(doc: Document) -> String:
		return "Update prefab copy %s" % doc.display_name(inst) if doc.has_entity(inst) else label

	func touched_ids() -> Array:
		var out: Array = [inst]
		out.append_array(remove_ids)
		for s: Dictionary in add_snaps:
			out.append(s["id"])
		for s: Dictionary in change_snaps:
			out.append(s["id"])
		return out

	func do(doc: Document) -> void:
		PrefabCommands.busy += 1
		_removed = []
		_changed = []
		var e: Entity = doc.get_entity(inst)
		_old = {"version": e.props.get("version"), "uid": e.props.get("uid")}
		for rid: String in remove_ids:
			if doc.has_entity(rid):
				_removed.append_array(doc.remove_subtree_raw(rid))
		for s: Dictionary in change_snaps:
			if doc.has_entity(s["id"]):
				_changed.append(doc.get_entity(s["id"]).snapshot())
				doc.replace_raw(Entity.from_snapshot(s))
		for s: Dictionary in add_snaps:
			if not doc.has_entity(s["id"]):
				doc.insert_raw(Entity.from_snapshot(s))
		doc.set_prop_raw(inst, "version", version)
		doc.set_prop_raw(inst, "uid", uid)
		PrefabCommands.busy -= 1

	func undo(doc: Document) -> void:
		PrefabCommands.busy += 1
		for s: Dictionary in add_snaps:
			if doc.has_entity(s["id"]):
				doc.remove_subtree_raw(s["id"])
		for s: Dictionary in _changed:
			doc.replace_raw(Entity.from_snapshot(s))
		var by_index := _removed.duplicate()
		by_index.sort_custom(func(a: Dictionary, b: Dictionary) -> bool: return a["index"] < b["index"])
		for s: Dictionary in by_index:
			doc.insert_raw(Entity.from_snapshot(s), s["index"])
		for k: String in _old:
			if _old[k] == null:
				doc.set_prop_raw(inst, k, Absent.instance)
			else:
				doc.set_prop_raw(inst, k, _old[k])
		PrefabCommands.busy -= 1


## Unpack: the copy becomes a plain group and its parts plain objects (the marks are dropped).
class Unpack extends Command:
	var inst: String
	var _old_inst: Dictionary = {}
	var _marks: Dictionary = {}  ## id -> old extra

	func _init(p_inst: String) -> void:
		inst = p_inst
		label = "Unpack prefab"

	func _compute_scope(doc: Document) -> String:
		return doc.scope_of(inst)

	func describe(doc: Document) -> String:
		return "Unpack prefab %s" % doc.display_name(inst) if doc.has_entity(inst) else label

	func touched_ids() -> Array:
		return [inst]

	func do(doc: Document) -> void:
		PrefabCommands.busy += 1
		var e: Entity = doc.get_entity(inst)
		_old_inst = {"kind": e.kind, "props": e.props.duplicate(true)}
		_marks = {}
		for id: String in doc.descendants_of(inst):
			var c: Entity = doc.get_entity(id)
			if c.extra.has("prefab_local"):
				_marks[id] = c.extra.duplicate(true)
				var loc: String = str(c.extra["prefab_local"])
				if loc.contains("/"):
					c.extra["prefab_local"] = loc.get_slice("/", loc.get_slice_count("/") - 1)  # a part of a nested copy: its own copy's part
				else:
					c.extra.erase("prefab_local")
		e.kind = "group"
		for k: String in ["prefab", "uid", "version", "overrides", "editing"]:
			e.props.erase(k)
		doc.bus.entity_changed.emit(inst, ["kind"])
		PrefabCommands.busy -= 1

	func undo(doc: Document) -> void:
		PrefabCommands.busy += 1
		var e: Entity = doc.get_entity(inst)
		e.kind = _old_inst["kind"]
		e.props = (_old_inst["props"] as Dictionary).duplicate(true)
		for id: String in _marks:
			if doc.has_entity(id):
				doc.get_entity(id).extra = (_marks[id] as Dictionary).duplicate(true)
		doc.bus.entity_changed.emit(inst, ["kind"])
		PrefabCommands.busy -= 1
