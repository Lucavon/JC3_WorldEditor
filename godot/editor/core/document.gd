class_name Document
extends RefCounted
## The only mutable state. Entities + one History (undo stack) per scope. Windows hold ids, never Entity references.

var bus := EventBus.new()
var entities: Dictionary = {}  # id -> Entity, insertion order = creation order (= file order on save)
var meta: Dictionary = {}  # loader-private data (project.json, layer dirs); never edited by commands
var tiles: Dictionary = {}  # "<layer id>/<sub>" -> TileStore (F1a brush tiles; saved by the loader)
var sculpt3d: Dictionary = {}  # island layer id -> Sculpt3dStore (S3D-E: the 3D sculpt op log; saved by the loader)
var dirty := false
var bulk := 0  ## > 0 while a command changes many entities at once (the Earth import: hundreds): expensive views wait for bus.bulk_ended instead of refreshing per entity
var frozen := false  ## a read-only project (project.json "frozen": true, set by Main): every change is refused, bus.edit_refused says so (FROZEN)
var _rng := RandomNumberGenerator.new()


func _init() -> void:
	_rng.randomize()


## Between begin_bulk() and end_bulk() the entity_added / removed / changed signals still fire for every entity, but a view whose refresh costs O(entities) may skip
## it and refresh once on bus.bulk_ended (EntityTree does).
func begin_bulk() -> void:
	bulk += 1


func end_bulk() -> void:
	bulk = maxi(bulk - 1, 0)
	if bulk == 0:
		bus.bulk_ended.emit()


# --- queries ---------------------------------------------------------------------------------

func has_entity(id: String) -> bool:
	return entities.has(id)


func get_entity(id: String) -> Entity:
	return entities.get(id)


func new_id() -> String:
	while true:
		var id := "ent_%012x" % (_rng.randi() & 0xffffffffff)
		if not entities.has(id):
			return id
	return ""


func children_of(id: String) -> Array:
	var out: Array = []
	for e: Entity in entities.values():
		if e.parent == id:
			out.append(e.id)
	return out


func descendants_of(id: String) -> Array:
	var out: Array = []
	_collect(id, out)
	out.erase(id)
	return out


func ids_of_kind(kind: String) -> Array:
	var out: Array = []
	for e: Entity in entities.values():
		if e.kind == kind:
			out.append(e.id)
	return out


## The layer entity above (or at) id, "" if none.
func layer_of(id: String) -> String:
	var cur: String = id
	while cur != "" and entities.has(cur):
		var e: Entity = entities[cur]
		if e.kind == "layer":
			return e.id
		cur = e.parent
	return ""


## Undo scope owning this entity: its layer ("layer:<id>"), else "project".
func scope_of(id: String) -> String:
	var l := layer_of(id)
	return "layer:" + l if l != "" else "project"


## Property by name; dotted names ("terrain.heightmap") walk nested dictionaries. Absent if missing.
static func path_get(d: Dictionary, path: String):
	var cur = d
	for part in path.split("."):
		if not (cur is Dictionary) or not (cur as Dictionary).has(part):
			return Absent.instance
		cur = cur[part]
	return cur


## Sets (or, for an Absent value, erases) a possibly dotted property.
static func path_set(d: Dictionary, path: String, value) -> void:
	var parts := path.split(".")
	var cur: Dictionary = d
	for i in parts.size() - 1:
		if not (cur.get(parts[i]) is Dictionary):
			if value is Absent:
				return
			cur[parts[i]] = {}
		cur = cur[parts[i]]
	var leaf := parts[parts.size() - 1]
	if value is Absent:
		cur.erase(leaf)
	else:
		cur[leaf] = value


func get_prop(id: String, path: String):
	var e: Entity = entities.get(id)
	return Absent.instance if e == null else path_get(e.props, path)


# --- transforms: the math is in core/transforms.gd; these keep the names everything else uses ----------------------------

static func xz(p) -> Vector2:
	return Transforms.xz(p)


static func rot(v: Vector2, deg: float) -> Vector2:
	return Transforms.rot(v, deg)


static func rot3(yaw: float, pitch: float, roll: float) -> Array:
	return Transforms.rot3(yaw, pitch, roll)


static func mul3(a: Array, b: Array) -> Array:
	return Transforms.mul3(a, b)


## [world X/Z (Vector2), world yaw in degrees] (Transforms.world_xf).
func world_xf(id: String) -> Array:
	return Transforms.world_xf(self, id)


## [world position (Vector3), world rotation rows] (Transforms.world_xf3).
func world_xf3(id: String) -> Array:
	return Transforms.world_xf3(self, id)


## The local pose that keeps a world pose under `parent` (Transforms.local_pose; used by SetParent).
func local_pose(parent: String, wpos: Vector3, wrows: Array) -> Dictionary:
	return Transforms.local_pose(self, parent, wpos, wrows)


func world_pos(id: String) -> Vector2:
	return Transforms.world_xf(self, id)[0]


func has_pos(id: String) -> bool:
	var e: Entity = entities.get(id)
	if e == null:
		return false
	var p = e.props.get("pos", e.props.get("origin"))
	return p is Vector2 or p is Vector3 or (p is Array and p.size() >= 2)


## Local pos value (same representation as the current one) that puts the entity at a world X/Z (Transforms.local_from_world).
func local_from_world(id: String, world: Vector2):
	return Transforms.local_from_world(self, id, world)


func display_name(id: String) -> String:
	var e: Entity = entities.get(id)
	if e == null:
		return id
	var n: String = str(e.props.get("name", ""))
	return n if n != "" else "%s %s" % [e.kind, e.id]


# --- commands & undo -------------------------------------------------------------------------
# One History per undo scope ("layer:<id>" / "project"); a command belongs to the scope of what it changes. A drag is an INTERACTION:
# begin_interaction() ... execute() ... end_interaction() = one undo step per touched scope. An action that spans scopes is one step in each,
# sharing a group id so the History view and the status bar can say "1 of 2 sections undone". Undo labels name the action and the section.

var history_max_steps := History.MAX_STEPS  ## caps of the histories made from now on (tests lower them)
var history_max_bytes := History.MAX_BYTES

var _hist: Dictionary = {}  # scope -> History
var _seq := 0
var _group_seq := 0
var _epoch := 0  # break_merge(): merging outside an interaction stops at an epoch boundary
var _ia: Dictionary = {}  # the open interaction: {label, depth, entries: [{scope, first, last}], index: {key -> entry}, ids}


## The history of a scope (made on first use).
func history(scope: String) -> History:
	if not _hist.has(scope):
		var h := History.new(scope)
		h.max_steps = history_max_steps
		h.max_bytes = history_max_bytes
		_hist[scope] = h
	return _hist[scope]


func in_interaction() -> bool:
	return not _ia.is_empty()


## Runs a command and records it: one undo step in its scope (outside an interaction a command with a merge key joins the newest step
## of the scope while it has the same key and nothing else happened since: spinner scrubbing), or an entry of the open interaction.
func execute(cmd: Command, scope_override: String = "") -> void:
	_execute_in(cmd, scope_override if scope_override != "" else cmd.scope(self), "", 0, 1)


func _execute_in(cmd: Command, s: String, label: String, group: int, group_size: int) -> void:
	if frozen and not cmd.allowed_frozen:
		bus.edit_refused.emit(label if label != "" else cmd.describe(self))
		return
	if not _ia.is_empty():
		cmd.do(self)
		_record(cmd, s)
		dirty = true
		return
	var text := label if label != "" else cmd.describe(self)
	cmd.do(self)
	var h := history(s)
	var top := h.top()
	if cmd.merge_key != "" and top != null and top.merge_key == cmd.merge_key and top.epoch == _epoch and h.redo_steps.is_empty() and group == 0:
		top.redo_cmd = cmd
	else:
		_push(s, text, cmd, cmd, cmd.merge_key, group, group_size)
	dirty = true
	bus.undo_changed.emit(s)


func _push(s: String, text: String, undo_cmd: Command, redo_cmd: Command, key: String, group: int, group_size: int) -> void:
	var st := History.Step.new()
	_seq += 1
	st.seq = _seq
	st.scope = s
	st.label = text
	st.undo_cmd = undo_cmd
	st.redo_cmd = redo_cmd
	st.merge_key = key
	st.epoch = _epoch
	st.time_ms = Time.get_ticks_msec()
	st.group = group
	st.group_size = group_size
	var dropped := history(s).push(st)
	if dropped > 0:
		bus.history_trimmed.emit(s, dropped)


## Starts an interaction (a drag, a brush stroke): everything executed until end_interaction() becomes ONE undo step per scope,
## labelled `label`. Nested calls count; only the outermost ends it. `interaction_started` tells live consumers.
func begin_interaction(label: String) -> void:
	if not _ia.is_empty():
		_ia["depth"] += 1
		return
	_epoch += 1
	_ia = {"label": label, "depth": 1, "entries": [], "index": {}, "ids": []}
	bus.interaction_started.emit(label, [])


func end_interaction() -> void:
	if _ia.is_empty():
		return
	_ia["depth"] -= 1
	if _ia["depth"] > 0:
		return
	var ia := _ia
	_ia = {}
	var by_scope: Dictionary = {}
	for e: Dictionary in ia["entries"]:
		if not by_scope.has(e["scope"]):
			by_scope[e["scope"]] = []
		by_scope[e["scope"]].append(e)
	var group := 0
	if by_scope.size() > 1:
		_group_seq += 1
		group = _group_seq
	for s: String in by_scope:
		var list: Array = by_scope[s]
		if list.size() == 1:
			_push(s, ia["label"], list[0]["first"], list[0]["last"], "", group, by_scope.size())
		else:
			var pairs: Array = list.map(func(e: Dictionary) -> Array: return [e["first"], e["last"]])
			var c := Commands.Interaction.new(pairs, ia["label"], s)
			_push(s, ia["label"], c, c, "", group, by_scope.size())
		bus.undo_changed.emit(s)
	bus.interaction_ended.emit(ia["label"], ia["ids"])


## Esc during a drag / stroke: undoes everything the open interaction did and records nothing.
func cancel_interaction() -> void:
	if _ia.is_empty():
		return
	var ia := _ia
	_ia = {}
	var entries: Array = ia["entries"]
	for i in range(entries.size() - 1, -1, -1):
		(entries[i]["first"] as Command).undo(self)
	bus.interaction_ended.emit(ia["label"], ia["ids"])


func _record(cmd: Command, s: String) -> void:
	var key: String = (s + "|" + cmd.merge_key) if cmd.merge_key != "" else ""
	if key != "" and (_ia["index"] as Dictionary).has(key):
		(_ia["index"][key] as Dictionary)["last"] = cmd
	else:
		var e := {"scope": s, "first": cmd, "last": cmd}
		_ia["entries"].append(e)
		if key != "":
			_ia["index"][key] = e
	for i in cmd.touched_ids():
		if not (_ia["ids"] as Array).has(i):
			(_ia["ids"] as Array).append(i)


## Ends the current merge run outside an interaction: the next command with the same merge_key starts a new undo step.
func break_merge() -> void:
	_epoch += 1


## Runs commands as one undo step per scope (a multi-selection spanning layers is one step in each layer's history, sharing a group).
## `merge_key` (optional) merges consecutive batches of the same selection while nothing else happened, e.g. a group drag.
func execute_batch(cmds: Array, label: String, merge_key: String = "") -> void:
	var by_scope: Dictionary = {}
	for c: Command in cmds:
		var s := c.scope(self)
		if not by_scope.has(s):
			by_scope[s] = []
		by_scope[s].append(c)
	var group := 0
	if by_scope.size() > 1 and _ia.is_empty():
		_group_seq += 1
		group = _group_seq
	for s: String in by_scope:
		_execute_in(Commands.Batch.new(by_scope[s], label, s, merge_key), s, "", group, by_scope.size())


func can_undo(scope: String) -> bool:
	return _hist.has(scope) and (_hist[scope] as History).can_undo()


func can_redo(scope: String) -> bool:
	return _hist.has(scope) and (_hist[scope] as History).can_redo()


func undo(scope: String) -> bool:
	if not _ia.is_empty() or not can_undo(scope):
		return false
	var step: History.Step = (_hist[scope] as History).pop_undo()
	step.undo_cmd.undo(self)
	_epoch += 1
	dirty = true
	bus.undo_changed.emit(scope)
	bus.undo_performed.emit(_performed_text("Undid", step, "Ctrl+Z"))
	return true


func redo(scope: String) -> bool:
	if not _ia.is_empty() or not can_redo(scope):
		return false
	var step: History.Step = (_hist[scope] as History).pop_redo()
	step.redo_cmd.do(self)
	_epoch += 1
	dirty = true
	bus.undo_changed.emit(scope)
	bus.undo_performed.emit(_performed_text("Redid", step, "Ctrl+Y"))
	return true


## Undoes a scope back to a step (including it), or redoes up to it when it is one of the undone ones. Only that scope is touched.
func undo_to(scope: String, seq: int) -> bool:
	if not _hist.has(scope):
		return false
	var h: History = _hist[scope]
	var done := h.undo_steps.any(func(s: History.Step) -> bool: return s.seq == seq)
	var undone := h.redo_steps.any(func(s: History.Step) -> bool: return s.seq == seq)
	if done:
		while h.can_undo() and h.top().seq >= seq:
			undo(scope)
		return true
	if undone:
		while h.can_redo():
			var next: History.Step = h.redo_steps.back()
			redo(scope)
			if next.seq == seq:
				break
		return true
	return false


## "Undid Move 3 objects in Test island", plus for an action that spans sections what is still left to undo / redo.
func _performed_text(verb: String, step: History.Step, key: String) -> String:
	var text := "%s %s in %s" % [verb, step.label, scope_label(step.scope)]
	if step.group > 0:
		var others: Array = []
		for s: String in _hist:
			if s == step.scope:
				continue
			var h: History = _hist[s]
			for st: History.Step in (h.undo_steps if verb == "Undid" else h.redo_steps):
				if st.group == step.group:
					others.append(scope_label(s))
		if not others.is_empty():
			text += " (%d of %d sections %s: %s again in %s)" % [step.group_size - others.size(), step.group_size,
				"undone" if verb == "Undid" else "redone", key, ", ".join(others)]
	return text


## What a scope's undo button says: "Undo Move 3 objects in Test island" / "Nothing to undo in Test island".
func undo_label(scope: String) -> String:
	var h := _hist.get(scope) as History
	if h == null or not h.can_undo():
		return "Nothing to undo in %s" % scope_label(scope)
	return "Undo %s in %s" % [h.top().label, scope_label(scope)]


func redo_label(scope: String) -> String:
	var h := _hist.get(scope) as History
	if h == null or not h.can_redo():
		return "Nothing to redo in %s" % scope_label(scope)
	return "Redo %s in %s" % [(h.redo_steps.back() as History.Step).label, scope_label(scope)]


## A scope in words: the layer's name, "Project".
func scope_label(scope: String) -> String:
	if scope == "project" or scope == "":
		return "Project"
	var id := scope.trim_prefix("layer:")
	var e: Entity = entities.get(id)
	return str(e.props.get("name", id)) if e != null else id


## The steps of all scopes, newest first (the History view): [{seq, scope, scope_label, label, undone, group, group_size, time_ms}].
func history_rows(limit: int = 300) -> Array:
	var rows: Array = []
	for s: String in _hist:
		var h: History = _hist[s]
		for st: History.Step in h.undo_steps:
			rows.append(_row(st, false))
		for st: History.Step in h.redo_steps:
			rows.append(_row(st, true))
	rows.sort_custom(func(a: Dictionary, b: Dictionary) -> bool: return a["seq"] > b["seq"])
	return rows.slice(0, limit)


func _row(st: History.Step, undone: bool) -> Dictionary:
	return {"seq": st.seq, "scope": st.scope, "scope_label": scope_label(st.scope), "label": st.label, "undone": undone,
		"group": st.group, "group_size": st.group_size, "time_ms": st.time_ms}


# convenience: build + run
func set_property(id: String, prop: String, value, merge: bool = true) -> void:
	execute(Commands.SetProperty.new(id, prop, value, merge))


func add_entity(kind: String, parent: String, props: Dictionary, id: String = "") -> String:
	if frozen:
		bus.edit_refused.emit("Add %s" % kind)
		return ""
	var nid := id if id != "" else new_id()
	execute(Commands.AddEntity.new(kind, parent, props, nid))
	return nid


func remove_entity(id: String) -> void:
	execute(Commands.RemoveEntity.new(id))


# --- raw mutations: only Commands and loaders call these -------------------------------------

func set_prop_raw(id: String, prop: String, value) -> void:
	var e: Entity = entities[id]
	path_set(e.props, prop, value)
	bus.entity_changed.emit(id, [prop])


## Restores the key order of an entity's props (undoing an erase must not move the key to the end).
func restore_order_raw(id: String, keys: Array) -> void:
	var e: Entity = entities[id]
	var nd := {}
	for k in keys:
		if e.props.has(k):
			nd[k] = e.props[k]
	for k in e.props:
		if not nd.has(k):
			nd[k] = e.props[k]
	e.props = nd


func set_parent_raw(id: String, parent: String) -> void:
	(entities[id] as Entity).parent = parent
	bus.entity_changed.emit(id, ["parent"])


## index >= 0 puts the entity back at its old position (file order is part of the data).
func insert_raw(e: Entity, index: int = -1) -> void:
	if index < 0 or index >= entities.size():
		entities[e.id] = e
	else:
		var nd := {}
		var i := 0
		for k in entities:
			if i == index:
				nd[e.id] = e
			nd[k] = entities[k]
			i += 1
		entities = nd
	bus.entity_added.emit(e.id)


## Puts `e` in the place of the entity with the same id (same position in the order; the Earth import replaces what it owns this way).
func replace_raw(e: Entity) -> void:
	entities[e.id] = e
	bus.entity_changed.emit(e.id, [] if e.props.is_empty() else e.props.keys())


## Removes ONE entity (its children stay: the caller removes them as well). Returns its snapshot with the "index" it had.
func remove_one_raw(id: String) -> Dictionary:
	var s: Dictionary = (entities[id] as Entity).snapshot()
	s["index"] = entities.keys().find(id)
	entities.erase(id)
	bus.entity_removed.emit(id)
	return s


## Removes id and all descendants (children first in the events). Returns snapshots, parents first,
## each with its "index" in the entity order.
func remove_subtree_raw(id: String) -> Array:
	var order: Array = []
	_collect(id, order)
	var all := entities.keys()
	var snaps: Array = []
	for i in order:
		var s: Dictionary = (entities[i] as Entity).snapshot()
		s["index"] = all.find(i)
		snaps.append(s)
	for i in range(order.size() - 1, -1, -1):
		entities.erase(order[i])
		bus.entity_removed.emit(order[i])
	return snaps


func _collect(id: String, out: Array) -> void:
	out.append(id)
	for c in children_of(id):
		_collect(c, out)


## Loader helper: no undo.
func load_entity(kind: String, id: String, parent: String, props: Dictionary, extra: Dictionary = {}) -> void:
	var e := Entity.new()
	e.id = id
	e.kind = kind
	e.parent = parent
	e.props = props
	e.extra = extra
	insert_raw(e)
