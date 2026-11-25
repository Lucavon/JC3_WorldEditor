class_name GameKeys
extends RefCounted
## GZ: the game's `key` events for GameSelection (docs/work-plans/ingame-gizmos.md §2.2): Del, Ctrl+Z, Ctrl+Y, Ctrl+D, Ctrl+C, Ctrl+V. The
## game keeps no history or clipboard of its own; these run the editor's (the clipboard is the editor's Ctrl+C / Ctrl+V one), and the
## results reach the game through the normal paths (LiveObjects `obj move`, GameHide `obj hide|show`, `sel set`, LiveSpawn).

var owner: GameSelection
var _in_undo := false
var _added: Array = []  # entities an undo / redo brought back (they become the selection)
const NUDGE_MERGE_MS := 1000  ## consecutive nudges of the same selection within this are ONE undo step
var _nudge_key := ""
var _nudge_at := -1000000
var _nudge_serial := 0


func _init(p_owner: GameSelection) -> void:
	owner = p_owner


func handle(action: String, ev: Dictionary = {}) -> void:
	match action:
		"delete":
			delete_selected()
		"undo":
			history_step(false)
		"redo":
			history_step(true)
		"physics":
			wake_physics()
		"duplicate":
			duplicate_selected()
		"copy":
			copy_selected()
		"paste":
			paste_at_aim(ev)


## Ctrl+D in the game: the editor's Duplicate (a copy beside the original, selected; the game shows it once it is built or spawned).
func duplicate_selected() -> void:
	var ids := SelectionOps.duplicate_selection(owner.ctx.doc, owner.ctx.selection, 1.0)
	owner.message.emit("Duplicated %d object(s) beside the original" % ids.size() if not ids.is_empty() else "Nothing selected to duplicate")


## Ctrl+C in the game: the editor's Copy (the selection's subtrees to the clipboard). Returns how many entities were copied.
func copy_selected() -> int:
	var n := SelectionOps.copy(owner.ctx.doc, owner.ctx.selection)
	owner.message.emit("Copied %d object(s): Ctrl+V in the game pastes where you aim" % n if n > 0 else "Nothing selected to copy")
	return n


## Ctrl+V in the game: the editor's Paste, centred on `at` (the game's pick under the cursor in mouse mode, at the crosshair in fly mode;
## X/Z only: a copy keeps its height above the ground). The copies become the selection, so the game highlights them (the gizmo moves
## there) once they stand in the game. Returns the new root ids.
func paste_at_aim(ev: Dictionary) -> Array:
	if Clipboard.is_empty():
		owner.message.emit("Nothing to paste: Ctrl+C an object first")
		return []
	var at = ev.get("at")
	if not (at is Array and (at as Array).size() == 3):
		owner.message.emit("Paste: the game sent no point to paste at")
		return []
	var ids := SelectionOps.paste_at(owner.ctx.doc, owner.ctx.selection, Vector2(float(at[0]), float(at[2])))
	owner.message.emit("Pasted %d object(s) where you aimed" % ids.size() if not ids.is_empty() else "Nothing pasted")
	return ids


## `xf` phase `nudge` (an arrow key in the game): the new pose is written at once, merged with the previous nudge of the same selection
## when it came within a second, so a held key is one undo step.
func nudge(ev: Dictionary) -> void:
	var res := owner.drag.resolve_items(ev.get("items", []))
	if res.is_empty():
		return
	var ids := res.keys()
	ids.sort()
	var key := ",".join(PackedStringArray(ids))
	var now := owner.ctx.link.now_ms() if owner.ctx.link != null else Time.get_ticks_msec()
	if key != _nudge_key or now - _nudge_at > NUDGE_MERGE_MS:
		_nudge_serial += 1
	_nudge_key = key
	_nudge_at = now
	owner.drag.apply_edit(res, str(ev.get("mode", "move")), "gznudge:%d" % _nudge_serial)


## B-3: `obj physics OID on` for every part of the given entities (default: the selection). Runtime only: no document change, no undo
## step. Returns how many objects were sent.
func wake_physics(ids: Array = []) -> int:
	if ids.is_empty():
		ids = owner.ctx.selection.roots(owner.ctx.doc)
	var n := 0
	for id: String in ids:
		for t: Array in owner.targets(id):
			if t[1] != GameSelection.STATIC:
				owner.send("obj physics %s on" % t[0])
				n += 1
	owner.message.emit("Physics woken for %d object(s) in the game (runtime only: no undo step)" % n if n > 0
		else "Wake physics: nothing selected that is in the game")
	return n


## GameSelection forwards entity_added while a game undo / redo runs.
func note_added(id: String) -> void:
	if _in_undo:
		_added.append(id)


## Deletes the selection as ONE step ("Delete <name>" / "Delete N entities"). A vanilla `edit` becomes op=delete (the build removes the
## object), the rest is removed; GameHide does the game side. Returns how many entities.
func delete_selected() -> int:
	var doc := owner.ctx.doc
	var cmds: Array = []
	var roots := owner.ctx.selection.roots(doc)
	for id: String in roots:
		var e: Entity = doc.get_entity(id)
		if e.kind == "edit":
			if str(e.props.get("op", "move")) != "delete":
				cmds.append(Commands.SetProperty.new(id, "op", "delete", false))
		else:
			cmds.append(Commands.RemoveEntity.new(id))
	if cmds.is_empty():
		return 0
	var label := "Delete %s" % (doc.display_name(roots[0]) if roots.size() == 1 else "%d entities" % roots.size())
	if cmds.size() == 1:
		(cmds[0] as Command).label = label
		doc.execute(cmds[0])
	else:
		doc.execute_batch(cmds, label)
	return roots.size()


## Ctrl+Z / Ctrl+Y: the newest undo step of ANY section (redo: the step undone last = the oldest undone one), and the other sections of
## the same multi-section action. Entities an undo brings back become the selection. True = something ran.
func history_step(redo: bool) -> bool:
	var doc := owner.ctx.doc
	var rows := doc.history_rows()
	var row := {}
	for r: Dictionary in rows:  # newest first
		if bool(r["undone"]) != redo:
			continue
		if not redo:
			row = r
			break
		if row.is_empty() or int(r["seq"]) < int(row["seq"]):
			row = r
	if row.is_empty():
		owner.message.emit("Nothing to %s" % ("redo" if redo else "undo"))
		return false
	_in_undo = true
	_added = []
	var scopes: Array = [row["scope"]]
	if int(row["group"]) > 0:
		for r: Dictionary in rows:
			if r["group"] == row["group"] and bool(r["undone"]) == redo and not scopes.has(r["scope"]):
				scopes.append(r["scope"])
	var ok := false
	for s: String in scopes:
		ok = (doc.redo(s) if redo else doc.undo(s)) or ok
	_in_undo = false
	var back := _added.filter(func(i: String) -> bool: return doc.has_entity(i))
	if not back.is_empty():
		owner.ctx.selection.set_many(back, back[0])
	owner.sync_selection(false)
	return ok
