class_name Commands
extends RefCounted
## The concrete commands, one small inner class each.


class SetProperty extends Command:
	var id: String
	var prop: String
	var new_value
	var old_value
	var _have_old := false
	var _order: Array = []

	func _init(p_id: String, p_prop: String, p_value, merge: bool = true) -> void:
		id = p_id
		prop = p_prop
		new_value = p_value
		label = "Set %s" % p_prop
		if merge and not (p_value is Absent):  # removing a key is always its own undo step
			merge_key = "set:%s:%s" % [p_id, p_prop]

	func _compute_scope(doc: Document) -> String:
		return doc.scope_of(id)

	func describe(doc: Document) -> String:
		return "Set %s of %s" % [prop, doc.display_name(id)] if doc.has_entity(id) else label

	func touched_ids() -> Array:
		return [id]

	func do(doc: Document) -> void:
		if not _have_old:
			old_value = doc.get_prop(id, prop)
			_order = doc.get_entity(id).props.keys()
			_have_old = true
		doc.set_prop_raw(id, prop, new_value)

	func undo(doc: Document) -> void:
		doc.set_prop_raw(id, prop, old_value)
		doc.restore_order_raw(id, _order)


## A project.json setting by its dotted name ("build.out" = meta.project.build.out); Absent removes the key. "frozen" also sets
## Document.frozen, and a frozen document still takes this one (allowed_frozen). Scope "project"; bus.project_changed tells the editor.
class SetProjectMeta extends Command:
	var key: String
	var new_value
	var old_value
	var _have_old := false

	func _init(p_key: String, p_value) -> void:
		key = p_key
		new_value = p_value
		label = "Set project %s" % p_key
		allowed_frozen = p_key == "frozen"

	func touched_ids() -> Array:
		return []

	static func read(doc: Document, k: String):
		var d = doc.meta.get("project", {})
		for part: String in k.split("."):
			if not (d is Dictionary) or not (d as Dictionary).has(part):
				return Absent.instance
			d = d[part]
		return d

	static func write(doc: Document, k: String, v) -> void:
		if not doc.meta.has("project"):
			doc.meta["project"] = {}
		var d: Dictionary = doc.meta["project"]
		var parts := k.split(".")
		for i in parts.size() - 1:
			if not (d.get(parts[i]) is Dictionary):
				if v is Absent:
					return
				d[parts[i]] = {}
			d = d[parts[i]]
		if v is Absent:
			d.erase(parts[-1])
		else:
			d[parts[-1]] = v
		if k == "frozen":
			doc.frozen = (not (v is Absent)) and bool(v)
		doc.bus.project_changed.emit(k)

	func do(doc: Document) -> void:
		if not _have_old:
			old_value = read(doc, key)
			_have_old = true
		write(doc, key, new_value)

	func undo(doc: Document) -> void:
		write(doc, key, old_value)


## Moves an entity under another parent WITHOUT moving it: its local pos / yaw / tilt / roll are recomputed from the old world pose, so the
## entity stays where it was in the world (and in the game: LiveObjects sees no pose change). Undo restores the old parent and old values.
class SetParent extends Command:
	const EPS := 1.0e-4

	var id: String
	var new_parent: String
	var old_parent := ""
	var _have_old := false
	var _old: Dictionary = {}  # prop -> old value (Absent.instance when the key was not there)
	var _new: Dictionary = {}  # prop -> value that keeps the world pose under the new parent

	func _init(p_id: String, p_parent: String) -> void:
		id = p_id
		new_parent = p_parent
		label = "Set parent"

	func _compute_scope(doc: Document) -> String:
		return doc.scope_of(id)

	func describe(doc: Document) -> String:
		return "Move %s to another parent" % doc.display_name(id) if doc.has_entity(id) else label

	func touched_ids() -> Array:
		return [id]

	func do(doc: Document) -> void:
		if not _have_old:
			var e := doc.get_entity(id)
			old_parent = e.parent
			var w: Array = doc.world_xf3(id)  # the pose to keep
			for k in ["pos", "yaw", "tilt", "roll"]:
				_old[k] = e.props[k] if e.props.has(k) else Absent.instance
			doc.set_parent_raw(id, new_parent)
			if doc.has_pos(id) and not (e.props.has("origin") and not e.props.has("pos")):
				_compute_new(doc, e, w)
			_have_old = true
		else:
			doc.set_parent_raw(id, new_parent)
		for k: String in _new:
			doc.set_prop_raw(id, k, _new[k])

	func _compute_new(doc: Document, e: Entity, w: Array) -> void:
		var pose: Dictionary = doc.local_pose(new_parent, w[0], w[1])
		var l: Vector3 = pose["pos"]
		var cur = e.props.get("pos")
		l = Vector3(snappedf(l.x, 0.001), snappedf(l.y, 0.001), snappedf(l.z, 0.001))
		if cur is Vector3:
			_new["pos"] = l
		elif cur is Array and cur.size() == 3:
			_new["pos"] = [l.x, l.y, l.z]
		elif cur is Vector2:
			_new["pos"] = Vector2(l.x, l.z)
		elif cur is Array and cur.size() == 2:
			_new["pos"] = [l.x, l.z]
		for k in ["yaw", "tilt", "roll"]:
			var v := snappedf(float(pose[k]), 0.001)
			var had: bool = not (_old[k] is Absent)
			if had or absf(v) > EPS:
				_new[k] = wrapf(v, -180.0, 180.0) if k != "tilt" else v

	func undo(doc: Document) -> void:
		doc.set_parent_raw(id, old_parent)
		for k: String in _old:
			if _new.has(k):
				doc.set_prop_raw(id, k, _old[k])


class AddEntity extends Command:
	var snap: Dictionary

	func _init(kind: String, parent: String, props: Dictionary, p_id: String) -> void:
		snap = {"id": p_id, "kind": kind, "parent": parent, "props": props.duplicate(true)}
		label = "Add %s" % kind

	func _compute_scope(doc: Document) -> String:
		return "project" if snap["kind"] == "layer" else doc.scope_of(snap["parent"])

	func describe(_doc: Document) -> String:
		var n := str((snap["props"] as Dictionary).get("name", ""))
		return "Add %s %s" % [snap["kind"], n] if n != "" else label

	func touched_ids() -> Array:
		return [snap["id"]]

	func do(doc: Document) -> void:
		doc.insert_raw(Entity.from_snapshot(snap))

	func undo(doc: Document) -> void:
		doc.remove_subtree_raw(snap["id"])


class RemoveEntity extends Command:
	var id: String
	var snaps: Array = []  # pre-order: parents before children, each with its old "index"

	func _init(p_id: String) -> void:
		id = p_id
		label = "Delete"

	## Deleting a layer is a cross-scope action: one command in the project scope.
	func _compute_scope(doc: Document) -> String:
		return "project" if doc.get_entity(id).kind == "layer" else doc.scope_of(id)

	func describe(doc: Document) -> String:
		return "Delete %s" % doc.display_name(id) if doc.has_entity(id) else label

	func touched_ids() -> Array:
		return [id]

	func do(doc: Document) -> void:
		snaps = doc.remove_subtree_raw(id)

	func undo(doc: Document) -> void:
		var by_index := snaps.duplicate()
		by_index.sort_custom(func(a, b) -> bool: return a["index"] < b["index"])
		for s in by_index:
			doc.insert_raw(Entity.from_snapshot(s), s["index"])


## Several commands as one undo step (multi-select move / delete, paste). All parts live in one scope.
class Batch extends Command:
	var parts: Array = []
	var batch_scope := "project"

	func _init(p_parts: Array, p_label: String, p_scope: String, p_merge_key: String = "") -> void:
		parts = p_parts
		label = p_label
		batch_scope = p_scope
		merge_key = p_merge_key

	func _compute_scope(_doc: Document) -> String:
		return batch_scope

	func touched_ids() -> Array:
		var out: Array = []
		for c: Command in parts:
			for i in c.touched_ids():
				if not out.has(i):
					out.append(i)
		return out

	func cost_bytes() -> int:
		var n := 0
		for c: Command in parts:
			n += c.cost_bytes()
		return n

	func do(doc: Document) -> void:
		for c: Command in parts:
			c.do(doc)

	func undo(doc: Document) -> void:
		for i in range(parts.size() - 1, -1, -1):
			(parts[i] as Command).undo(doc)


## The commands of one interaction (a drag) as ONE undo step: commands with the same merge key were merged into [first, last] pairs while it
## ran (the first holds the old values, the last the final ones); undo runs the firsts backwards, redo the lasts in order.
class Interaction extends Command:
	var entries: Array = []  # [[first Command, last Command], ...] in execution order
	var step_scope := "project"

	func _init(p_entries: Array, p_label: String, p_scope: String) -> void:
		entries = p_entries
		label = p_label
		step_scope = p_scope

	func _compute_scope(_doc: Document) -> String:
		return step_scope

	func touched_ids() -> Array:
		var out: Array = []
		for e: Array in entries:
			for i in (e[0] as Command).touched_ids():
				if not out.has(i):
					out.append(i)
		return out

	func cost_bytes() -> int:
		var n := 0
		for e: Array in entries:
			n += (e[0] as Command).cost_bytes() + ((e[1] as Command).cost_bytes() if e[1] != e[0] else 0)
		return n

	func do(doc: Document) -> void:
		for e: Array in entries:
			(e[1] as Command).do(doc)

	func undo(doc: Document) -> void:
		for i in range(entries.size() - 1, -1, -1):
			(entries[i][0] as Command).undo(doc)
