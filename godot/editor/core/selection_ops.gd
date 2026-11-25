class_name SelectionOps
extends RefCounted
## Edit actions on the selection that need no view: copy / paste / duplicate / delete / select all. The select tool, the Edit menu and
## the shell's global keys all call these, so a key and a menu item can never differ. Every call that changes the document is ONE
## undo step per layer (Document.execute_batch).


## Copies the selection's roots to the clipboard; returns how many entities were copied.
static func copy(doc: Document, sel: Selection) -> int:
	return Clipboard.copy(doc, sel.roots(doc))


## Pastes the clipboard centred on a world point and selects the copies. Returns the new root ids.
static func paste_at(doc: Document, sel: Selection, w: Vector2) -> Array:
	var ids := Clipboard.paste(doc, w)
	if not ids.is_empty():
		select_ids(doc, sel, ids)
	return ids


## Ctrl+D: copy + paste beside the original, offset by the selection's width plus a gap (side_offset); without known model bounds
## the old small offset (about 14 px on screen, at least 2 m).
static func duplicate_selection(doc: Document, sel: Selection, scale_px: float) -> Array:
	var roots := sel.roots(doc)
	if roots.is_empty() or Clipboard.copy(doc, roots) == 0:
		return []
	var off := side_offset(doc, roots)
	if off == Vector2.ZERO:
		var o := maxf(2.0, 14.0 / scale_px)
		off = Vector2(o, o)
	return paste_at(doc, sel, Clipboard.centre + off)


const DUP_GAP_M := 0.5  ## at least this much space between a duplicate and its original
const DUP_GAP_REL := 0.15  ## or this share of the width, whichever is more
const DUP_TRIES := 6  ## steps of one width tried while the spot overlaps another entity's footprint


## World offset that puts a copy of `roots` beside them without touching: one root along its own +X (its model's width, yaw and
## scale included), several along world +X (their combined width). It steps further while the copy would overlap another entity's
## footprint (a simple box test, up to DUP_TRIES widths). ZERO = no root has model bounds.
static func side_offset(doc: Document, roots: Array) -> Vector2:
	var pts := PackedVector2Array()
	for id: String in roots:
		pts.append_array(_corners(doc, id))
	if pts.is_empty():
		return Vector2.ZERO
	var dir := Vector2.RIGHT
	if roots.size() == 1:
		dir = Document.rot(Vector2.RIGHT, float(doc.world_xf(roots[0])[1]))
	var lo := INF
	var hi := -INF
	for p: Vector2 in pts:
		lo = minf(lo, p.dot(dir))
		hi = maxf(hi, p.dot(dir))
	var width := hi - lo
	var step := dir * (width + maxf(DUP_GAP_M, width * DUP_GAP_REL))
	var own := {}
	for id: String in roots:
		own[id] = true
		for d: String in doc.descendants_of(id):
			own[d] = true
	var others: Array = []  # Rect2 boxes of the other footprints
	for id: String in doc.entities:
		if not own.has(id):
			var c := _corners(doc, id)
			if not c.is_empty():
				others.append(_box(c))
	var box := _box(pts)
	for i in range(1, DUP_TRIES + 1):
		var moved := Rect2(box.position + step * i, box.size)
		if not others.any(func(r: Rect2) -> bool: return r.intersects(moved)):
			return step * i
	return step


## The 4 world corners of an entity's model footprint ([] = no bounds for it).
static func _corners(doc: Document, id: String) -> PackedVector2Array:
	var e := doc.get_entity(id)
	var key := Footprint.entity_key(e)
	if key == "":
		return PackedVector2Array()
	var xf: Array = doc.world_xf(id)
	var sc := GameXf.scale_prop(e)
	var w := Footprint.world_points(key, xf[0], xf[1], Vector2(sc.x, sc.z))
	return w.slice(0, 4) if w.size() >= 4 else PackedVector2Array()


static func _box(pts: PackedVector2Array) -> Rect2:
	var r := Rect2(pts[0], Vector2.ZERO)
	for p: Vector2 in pts:
		r = r.expand(p)
	return r


## Alt+drag: a copy of the selection exactly on top of it (the clipboard is used and now holds the selection); the copies become the selection.
static func paste_copy_here(doc: Document, sel: Selection) -> Array:
	var roots := sel.roots(doc)
	if roots.is_empty() or Clipboard.copy(doc, roots) == 0:
		return []
	return paste_at(doc, sel, Clipboard.centre)


## Deletes the selection (roots only: children go with their parent): one undo step per layer.
static func delete(doc: Document, sel: Selection) -> void:
	var cmds: Array = []
	for id: String in sel.roots(doc):
		cmds.append(Commands.RemoveEntity.new(id))
	if cmds.size() == 1:
		doc.execute(cmds[0])
	elif cmds.size() > 1:
		doc.execute_batch(cmds, "Delete %d objects" % cmds.size())


## Replaces (or, additive, extends) the selection with the given ids; the first of a fresh selection is the primary.
static func select_ids(doc: Document, sel: Selection, ids: Array, additive: bool = false) -> void:
	var list: Array = sel.ids.duplicate() if additive else []
	for i in ids:
		if doc.has_entity(i) and not list.has(i):
			list.append(i)
	sel.set_many(list)


## Every positioned entity except layers (Ctrl+A).
static func all_ids(doc: Document) -> Array:
	var out: Array = []
	for id: String in doc.entities:
		if doc.get_entity(id).kind != "layer" and doc.has_pos(id):
			out.append(id)
	return out


static func select_all(doc: Document, sel: Selection) -> void:
	select_ids(doc, sel, all_ids(doc))


## UI-1a Select menu: the direct children of the selected entities.
static func children_of_selection(doc: Document, sel: Selection) -> Array:
	var out: Array = []
	for id: String in sel.ids:
		for c: String in doc.children_of(id):
			if not out.has(c):
				out.append(c)
	return out


## The parents of the selected entities (layers left out: a layer is a section, not something to select from here).
static func parents_of_selection(doc: Document, sel: Selection) -> Array:
	var out: Array = []
	for id: String in sel.ids:
		if not doc.has_entity(id):
			continue
		var p: String = doc.get_entity(id).parent
		if p != "" and doc.has_entity(p) and doc.get_entity(p).kind != "layer" and not out.has(p):
			out.append(p)
	return out


static func select_children(doc: Document, sel: Selection) -> void:
	var ids := children_of_selection(doc, sel)
	if not ids.is_empty():
		sel.set_many(ids, ids[0])


static func select_parent(doc: Document, sel: Selection) -> void:
	var ids := parents_of_selection(doc, sel)
	if not ids.is_empty():
		sel.set_many(ids, ids[0])


# --- groups and reparenting (GRP) -----------------------------------------------------------------

## Can `id` be moved under `new_parent` (a group or other entity of the SAME layer, or that layer itself)? Never under itself or its own
## subtree, never a layer, never across layers (a section's undo history must stay in one place).
static func can_reparent(doc: Document, id: String, new_parent: String) -> bool:
	if not doc.has_entity(id) or not doc.has_entity(new_parent) or doc.get_entity(id).kind == "layer":
		return false
	if id == new_parent or doc.get_entity(id).parent == new_parent or doc.descendants_of(id).has(new_parent):
		return false
	return doc.layer_of(id) == doc.layer_of(new_parent)


## Moves `ids` under `new_parent`, each keeping its world pose (Commands.SetParent): ONE undo step. Entries that cannot go there are skipped.
## Returns how many moved. Roots only: an id whose ancestor is also listed rides along with that ancestor.
static func reparent(doc: Document, ids: Array, new_parent: String) -> int:
	var cmds: Array = []
	var scope := ""
	for id: String in ids:
		var covered := false
		for other: String in ids:
			if other != id and doc.descendants_of(other).has(id):
				covered = true
		if covered or not can_reparent(doc, id, new_parent):
			continue
		var c := Commands.SetParent.new(id, new_parent)
		scope = c.scope(doc)
		cmds.append(c)
	if cmds.is_empty():
		return 0
	doc.execute(cmds[0] if cmds.size() == 1 else Commands.Batch.new(cmds, "Move %d objects into %s" % [cmds.size(), doc.display_name(new_parent)], scope))
	return cmds.size()


## Ctrl+G: a new `group` at the centre of the selection's roots (same layer), the roots moved under it keeping their world poses; one undo
## step; the group becomes the selection. Returns the group id, "" when there is nothing to group (needs at least one non-layer entity, all in
## one layer).
static func group(doc: Document, sel: Selection) -> String:
	var roots := sel.roots(doc).filter(func(i: String) -> bool: return doc.get_entity(i).kind != "layer")
	if roots.is_empty():
		return ""
	var layer := doc.layer_of(roots[0])
	var centre := Vector2.ZERO
	var n := 0
	var parent: String = doc.get_entity(roots[0]).parent
	for id: String in roots:
		if doc.layer_of(id) != layer or layer == "":
			return ""
		if doc.get_entity(id).parent != parent:
			parent = layer  # mixed parents: the group goes to the layer's top level
		if doc.has_pos(id):
			centre += doc.world_pos(id)
			n += 1
	if n == 0:
		return ""
	centre /= n
	if not doc.has_entity(parent):
		parent = layer
	var lp := Placement.local_pos(doc, "group", parent, centre, NAN)
	var props := Placement.new_props(doc, "group", layer, lp)
	var gid := doc.new_id()
	var scope := doc.scope_of(parent)
	var cmds: Array = [Commands.AddEntity.new("group", parent, props, gid)]
	for id: String in roots:
		cmds.append(Commands.SetParent.new(id, gid))
	doc.execute(Commands.Batch.new(cmds, "Group %d objects" % roots.size(), scope))
	sel.set_single(gid)
	return gid


## Ctrl+Shift+G: every selected group is dissolved: its children move to the group's parent keeping their world poses, the group goes; one
## undo step; the former children become the selection. Returns how many groups were dissolved.
static func ungroup(doc: Document, sel: Selection) -> int:
	var cmds: Array = []
	var freed: Array = []
	var scope := ""
	var n := 0
	for gid: String in sel.ids:
		var g: Entity = doc.get_entity(gid)
		if g == null or g.kind != "group":
			continue
		n += 1
		scope = doc.scope_of(gid)
		for c: String in doc.children_of(gid):
			cmds.append(Commands.SetParent.new(c, g.parent))
			freed.append(c)
		cmds.append(Commands.RemoveEntity.new(gid))
	if n == 0:
		return 0
	doc.execute(Commands.Batch.new(cmds, "Ungroup %d group%s" % [n, "" if n == 1 else "s"], scope))
	if freed.is_empty():
		sel.set_single("")
	else:
		sel.set_many(freed)
	return n


# --- transform keys (SN) ----------------------------------------------------------------------------

const NO_TURN_KINDS := ["layer", "water_box"]  ## water boxes turn only in 90 degree steps about themselves (a lone box), never about a centre

## The selected roots a key transform moves: positioned, not layers.
static func movable_roots(doc: Document, sel: Selection) -> Array:
	return sel.roots(doc).filter(func(i: String) -> bool: return doc.has_entity(i) and doc.get_entity(i).kind != "layer" and doc.has_pos(i))


## Arrow keys: every selected root moves by `delta` (world X/Z) through MoveRules; ONE undo step ("Nudge 3 objects"), consecutive nudges of
## the same selection merge. Returns how many moved.
static func nudge(doc: Document, sel: Selection, delta: Vector2) -> int:
	var cmds: Array = []
	var ids := movable_roots(doc, sel)
	for id: String in ids:
		cmds.append_array(MoveRules.commands_for(doc, id, doc.local_from_world(id, doc.world_pos(id) + delta), false))
	if cmds.is_empty():
		return 0
	doc.execute_batch(cmds, "Nudge %s" % (doc.display_name(ids[0]) if ids.size() == 1 else "%d objects" % ids.size()), "nudge:" + ",".join(sel.ids))
	return ids.size()


## R: the selection turns `deg` degrees (default 90, anticlockwise on the map: the yaw ring's sense) about its centre (the mean of the roots' positions): positions and
## headings together, ONE undo step. One entity turns about itself. Water boxes only when alone (then by 90 degree steps).
static func turn(doc: Document, sel: Selection, deg: float = 90.0) -> int:
	var ids := movable_roots(doc, sel)
	if ids.size() > 1:
		ids = ids.filter(func(i: String) -> bool: return not NO_TURN_KINDS.has(doc.get_entity(i).kind))
	if ids.is_empty():
		return 0
	var centre := Vector2.ZERO
	for id: String in ids:
		centre += doc.world_pos(id)
	centre /= ids.size()
	var cmds: Array = []
	for id: String in ids:
		if ids.size() > 1:
			var w := centre + Document.rot(doc.world_pos(id) - centre, deg)
			cmds.append_array(MoveRules.commands_for(doc, id, doc.local_from_world(id, w), false))
		var te: Entity = doc.get_entity(id)
		if BorderOps.is_border_kind(te.kind):  # R3-c: a border turns its points (it has no heading of its own)
			cmds.append_array(BorderOps.rotate_cmds(doc, id, deg))
			continue
		if not Schemas.transform_of(Schemas.kind_of(te)).has("yaw"):
			continue  # a kind without a heading (a POI, a traffic zone) only moves
		var yaw := float(te.props.get("yaw", 0.0)) + deg
		cmds.append(Commands.SetProperty.new(id, "yaw", posmod(yaw, 360.0) if te.kind == "water_box" else wrapf(yaw, -180.0, 180.0), false))
	doc.execute_batch(cmds, "Turn %s" % (doc.display_name(ids[0]) if ids.size() == 1 else "%d objects" % ids.size()))
	return ids.size()
