class_name GameHide
extends RefCounted
## GZ: the hide / show state machine of GameSelection (docs/work-plans/ingame-gizmos.md §2.2): a document change that deletes or restores an
## entity sends `obj hide` / `obj show` for its game objects, so Delete (editor or game), undo, redo and Ctrl+Z from the game all show the
## same in the running game. The only sender of `obj hide|show`. Hidden is a preview like Live move: the next build removes the objects from
## the files, a location reload shows them again. Batched: one line per BATCH oids, flushed deferred (once per command).

const BATCH := 64  ## oids per `obj hide|show` line

var owner: GameSelection
var _hidden: Dictionary = {}  # oid -> true: hidden in the game by us
var _oids: Dictionary = {}  # entity id -> [oid] (a removed entity has no props any more)
var _was_edit: Dictionary = {}  # entity id -> true
var _to_hide: Array = []
var _to_show: Array = []
var _queued := false


func _init(p_owner: GameSelection) -> void:
	owner = p_owner


## Another game process / a new build: nothing we hid is hidden there, nothing we knew is valid.
func reset() -> void:
	_hidden.clear()
	_oids.clear()


func is_hidden(oid: String) -> bool:
	return bool(_hidden.get(oid, false))


## What an entity is while it is selected (a deleted one has no props any more).
func remember(id: String) -> void:
	if owner.ctx.doc.has_entity(id):
		owner.refresh_objects()
		_was_edit[id] = owner.ctx.doc.get_entity(id).kind == "edit"
		_object_ids(id)


## Is the game object of this entity supposed to be hidden? A removed entity: yes; an `edit` is the other way round (removing it brings
## the vanilla object back, op=delete hides it).
func _want_hidden(id: String) -> bool:
	if owner.ctx.doc.has_entity(id):
		var e: Entity = owner.ctx.doc.get_entity(id)
		_was_edit[id] = e.kind == "edit"
		return e.kind == "edit" and str(e.props.get("op", "move")) == "delete"
	return not _was_edit.get(id, false)


func _object_ids(id: String) -> Array:
	if owner.ctx.doc.has_entity(id):
		var list: Array = []
		for t: Array in owner.targets(id):
			list.append(t[0])
		if owner.ctx.doc.get_entity(id).kind == "edit" or not list.is_empty():
			_oids[id] = list
		return list
	if _oids.has(id):
		return _oids[id]
	var from_build: Array = []  # a removed entity never seen before (a layer's children): its record in objects.json
	var rec := owner.ctx.objects.record(id)
	if not rec.is_empty() and str(rec.get("oid", "")) != "" and owner.live.live_class(str(rec.get("class", ""))):
		for t: Array in owner.live.record_targets(rec):
			from_build.append(t[0])
	if from_build.is_empty() and GameSelection.static_id(rec) != "":
		from_build.append(GameSelection.static_id(rec))
	return from_build


func sync(id: String) -> void:
	if owner.ctx == null or owner.live == null:
		return
	owner.refresh_objects()
	var want := _want_hidden(id)
	for oid: String in _object_ids(id):
		if bool(_hidden.get(oid, false)) == want:
			continue
		_hidden[oid] = want
		(_to_hide if want else _to_show).append(oid)
	if not (_to_hide.is_empty() and _to_show.is_empty()) and not _queued:
		_queued = true
		flush.call_deferred()


## Sends the queued `obj hide` / `obj show` lines (batched; also called by tests).
func flush() -> void:
	_queued = false
	for list: Array in [_to_hide, _to_show]:
		var verb := "hide" if list == _to_hide else "show"
		for i in range(0, list.size(), BATCH):
			owner.send("obj %s %s" % [verb, " ".join(PackedStringArray(list.slice(i, i + BATCH)))])
		list.clear()
