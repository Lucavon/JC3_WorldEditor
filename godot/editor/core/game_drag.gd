class_name GameDrag
extends RefCounted
## GZ: the gizmo-drag half of GameSelection (docs/work-plans/ingame-gizmos.md §2.2): `xf` events -> transient preview, one undoable command
## on end (also the End key: an end without a drag), nudges (GameKeys), cancel. The state (dragging, preview, ...) lives in GameSelection.

var owner: GameSelection


func _init(p_owner: GameSelection) -> void:
	owner = p_owner


func on_xf(ev: Dictionary) -> void:
	match str(ev.get("phase", "")):
		"drag":
			if not owner.dragging and owner.ctx.doc.in_interaction():
				owner.message.emit("Busy: dragging in the editor")
				return
			drag(ev)
		"end":
			if owner.dragging or not owner.ctx.doc.in_interaction():  # also the End key (drop to ground): an end without a drag
				_commit(ev)
		"nudge":
			if not owner.dragging and not owner.ctx.doc.in_interaction():
				owner.keys.nudge(ev)
		"cancel":
			if owner.dragging:
				owner.preview.clear()
				end_drag_state()
				owner.preview_changed.emit()
				owner.message.emit("Game edit cancelled")


## The editor's view of the game's items: entity id -> {oid, e1, world, local, scale, w}.
func resolve_items(items_: Array) -> Dictionary:
	var out: Dictionary = {}
	for raw in items_:
		var it: Dictionary = raw
		var oid := GameSelection.item_oid(it)
		var id := owner.entity_of_oid(oid)
		if id == "" or out.has(id) or not (it.get("xf") is Array) or (it["xf"] as Array).size() < 16:
			continue
		var w := LiveObjects.xf_to_transform(it["xf"])
		var pair = owner.pair(oid, id)
		var e0 := owner.live.pose_now(id, null)
		var base: Array = pair if pair != null else [e0, e0]  # no baseline: the game pose is taken as the editor's
		var e1 := GameXf.editor_pose(w, base[0], base[1])
		var gy := owner.ground_at(Vector2(e1.origin.x, e1.origin.z)) if GameXf.ground_relative(owner.ctx.doc.get_entity(id)) else NAN
		var local := GameXf.local_of(owner.ctx.doc, id, e1, gy)
		out[id] = {"oid": oid, "e1": e1, "w": w, "local": local, "scale": GameXf.scale_of(it),
			"world": Vector3(e1.origin.x, e1.origin.y, e1.origin.z)}
	return out


func drag(ev: Dictionary) -> void:
	if not owner.dragging:
		owner.dragging = true
		owner.drag_mode = str(ev.get("mode", owner.settings.mode))
		if not owner.ctx.doc.frozen:
			owner.ctx.doc.frozen = true  # the conflict rule: the game owns the selection until release
			owner._froze = true
		owner.drag_changed.emit(true)
	owner.preview = resolve_items(ev.get("items", []))
	owner.preview_changed.emit()
	var now := Time.get_ticks_msec()
	if now - owner._last_msg >= GameSelection.HIDE_MSG_MS and not owner.preview.is_empty():
		owner._last_msg = now
		var id: String = owner.preview.keys()[0]
		var p: Vector3 = owner.preview[id]["world"]
		owner.message.emit("%s: X %.2f  Y %.2f  Z %.2f" % [owner.ctx.doc.display_name(id), p.x, p.y, p.z])


func end_drag_state() -> void:
	if owner._froze:
		owner.ctx.doc.frozen = false
		owner._froze = false
	owner.dragging = false
	owner.drag_mode = ""
	owner.drag_changed.emit(false)


## Release (or the End key): ONE undoable command for all items.
func _commit(ev: Dictionary) -> void:
	var res := resolve_items(ev.get("items", []))
	if res.is_empty():
		res = owner.preview
	var mode := str(ev.get("mode", owner.drag_mode))
	owner.preview = {}
	end_drag_state()
	apply_edit(res, mode, "")
	owner.preview_changed.emit()


## Writes resolved items as one batch; a merge key joins it to the previous step of the same key (nudges within one second).
func apply_edit(res: Dictionary, mode: String, merge_key: String) -> void:
	var cmds: Array = []
	var ids: Array = []
	for id: String in res:
		var r: Dictionary = res[id]
		var c := GameXf.commands(owner.ctx.doc, id, r["local"], r["scale"] if mode == "scale" else null)
		if not c.is_empty():
			ids.append(id)
			cmds.append_array(c)
		for t: Array in owner.targets(id):
			owner.give_live_pair(t[0])
		owner.base[r["oid"]] = [r["w"], r["e1"]]
	if not cmds.is_empty():
		owner.ctx.doc.execute_batch(cmds, GameXf.label_for(owner.ctx.doc, mode, ids), merge_key)
		if owner.live != null and mode != "scale":
			owner.live.on_drop(ids)  # HL-6: a house dropped with the game's gizmo gets its ground levelled


