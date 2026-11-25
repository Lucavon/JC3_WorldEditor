class_name Clipboard
extends RefCounted
## Copy / paste / duplicate of entity subtrees. A copy holds snapshots (parents first); a paste makes new stable ids
## (`ent_...`), remaps entity references that point inside the copied set, moves the copied roots so that their centre lands on
## a world point, and adds everything as one undo step per scope. Children travel with their parent (prefabs stay whole).

static var snaps: Array = []  # Entity.snapshot() dictionaries, parents before children
static var roots: Array = []  # ids (in `snaps`) of the copied top-level entities
static var centre := Vector2.ZERO  # mean world X/Z of the roots that have a position


static func is_empty() -> bool:
	return snaps.is_empty()


## Copies the subtrees of `root_ids` (see Selection.roots). Returns how many entities were copied.
static func copy(doc: Document, root_ids: Array) -> int:
	snaps = []
	roots = []
	var sum := Vector2.ZERO
	var n := 0
	for id: String in root_ids:
		if not doc.has_entity(id) or doc.get_entity(id).kind == "layer":
			continue
		roots.append(id)
		if doc.has_pos(id):
			sum += doc.world_pos(id)
			n += 1
		var order: Array = [id]
		order.append_array(doc.descendants_of(id))
		for i: String in order:
			snaps.append(doc.get_entity(i).snapshot())
	centre = sum / n if n > 0 else Vector2.ZERO
	return snaps.size()


## Pastes the clipboard so that the copied roots' centre is at `target` (world X/Z). Roots keep their parent (the first layer
## when that parent no longer exists). Returns the new root ids; they are not selected here.
static func paste(doc: Document, target: Vector2) -> Array:
	var new_roots: Array = []
	if snaps.is_empty():
		return new_roots
	var map: Dictionary = {}
	for s: Dictionary in snaps:
		var nid := doc.new_id()
		while map.values().has(nid):
			nid = doc.new_id()
		map[s["id"]] = nid
	var fresh := _fresh_names(doc)
	var delta := target - centre
	var batches: Dictionary = {}  # scope -> [AddEntity]; a child goes into the batch of its root
	var scope_of_old: Dictionary = {}  # snapshot id -> undo scope
	var layers := doc.ids_of_kind("layer")
	var moves: Array = []  # [new id, new local pos] of the roots
	for s: Dictionary in snaps:
		var old_id: String = s["id"]
		var parent: String = s["parent"]
		var props: Dictionary = (s["props"] as Dictionary).duplicate(true)
		var scope := ""
		if roots.has(old_id):
			if not doc.has_entity(parent) and not layers.is_empty():
				parent = layers[0]
			var shifted := props.duplicate(true)
			_shift_pos(shifted, delta, doc.world_xf(parent)[1] if doc.has_entity(parent) else 0.0)
			if props.has("pos"):  # the shift is a MOVE of the new copy (MoveRules: kinds with a rule see it); `origin` kinds carry it in the props
				moves.append([map[old_id], shifted["pos"]])
			else:
				props = shifted
			scope = doc.scope_of(parent) if doc.has_entity(parent) else "project"
			new_roots.append(map[old_id])
		else:
			scope = scope_of_old.get(parent, "project")
			parent = map.get(parent, parent)
		scope_of_old[old_id] = scope
		_remap_refs(s["kind"], props, map)
		_rename(s["kind"], props, old_id, fresh)
		var cmd := Commands.AddEntity.new(s["kind"], parent, props, map[old_id])
		cmd.snap["extra"] = (s.get("extra", {}) as Dictionary).duplicate(true)
		if not batches.has(scope):
			batches[scope] = []
		batches[scope].append(cmd)
	doc.begin_interaction("Paste")  # the copies, then the move of each root to its place (MoveRules): one undo step per section
	for scope: String in batches:
		doc.execute(Commands.Batch.new(batches[scope], "Paste", scope))
	for m: Array in moves:
		MoveRules.move(doc, m[0], m[1], false)
	doc.end_interaction()
	return new_roots


## UF-8: a copy never keeps its original's name (the builder refuses a road, building, bridge, region ... whose name is used twice: it names game
## files). {by_id: {snapshot id: new name}, by_name: {old name: new name}, region_province: {snapshot id: new `province`}}, unused anywhere in the project.
static func _fresh_names(doc: Document) -> Dictionary:
	var used := {}
	for e: Entity in doc.entities.values():
		used[str(e.props.get("name", ""))] = true
		if e.props.get("province") is String:
			used[str(e.props["province"])] = true
	var out := {"by_id": {}, "by_name": {}, "region_province": {}}
	for s: Dictionary in snaps:
		var props: Dictionary = s["props"]
		var nm := str(props.get("name", ""))
		if nm != "":
			var fresh := copy_name(nm, used)
			out["by_id"][s["id"]] = fresh
			if not out["by_name"].has(nm):
				out["by_name"][nm] = fresh
		if s["kind"] == "region" and props.get("province") is String and props["province"] != "":  # a region's own province is a record name too
			out["region_province"][s["id"]] = copy_name(str(props["province"]), used)
	return out


## The next free name of `nm`'s series (road, road_2, road_3 ...: a copy of road_2 is road_3, not road_2_2); it is added to `used`.
static func copy_name(nm: String, used: Dictionary) -> String:
	var base := nm
	var i := 2
	var m := RegEx.create_from_string("^(.*)_(\\d+)$").search(nm)
	if m != null:
		base = m.get_string(1)
		i = int(m.get_string(2)) + 1
	while used.has("%s_%d" % [base, i]):
		i += 1
	var out := "%s_%d" % [base, i]
	used[out] = true
	return out


## Writes a copy's new name, and what points at names: a join or a bridge's road inside the copied set follows the copy. One to something outside is
## dropped: the copy lands elsewhere, and a join further than 10 m from its target or a second bridge on one road is refused by the build.
static func _rename(kind: String, props: Dictionary, old_id: String, fresh: Dictionary) -> void:
	var names: Dictionary = fresh["by_name"]
	if fresh["by_id"].has(old_id):
		props["name"] = fresh["by_id"][old_id]
	if fresh["region_province"].has(old_id):
		props["province"] = fresh["region_province"][old_id]
	if kind == "bridge" and props.get("road") is String:
		if names.has(props["road"]):
			props["road"] = names[props["road"]]
		else:
			props.erase("road")
	if Junctions.KEYS.has(kind) and props.get("junctions") is Array:
		var key: String = Junctions.KEYS[kind]
		var kept: Array = []
		for j in props["junctions"]:
			var to = j.get("to") if j is Dictionary else null
			if to is Dictionary and names.has(str(to.get(key, ""))):
				to[key] = names[str(to[key])]
				kept.append(j)
		if kept.is_empty():
			props.erase("junctions")
		else:
			props["junctions"] = kept


## Moves a position value (Array [x,z] / [x,y,z], Vector2 / Vector3; `pos`, else `origin`) by a world delta seen from a
## parent that is turned by `parent_yaw` degrees.
static func _shift_pos(props: Dictionary, delta: Vector2, parent_yaw: float) -> void:
	var key := "pos" if props.has("pos") else ("origin" if props.has("origin") else "")
	if key == "":
		return
	var d := Document.rot(delta, -parent_yaw)
	var p = props[key]
	if p is Vector3:
		props[key] = Vector3(p.x + d.x, p.y, p.z + d.y)
	elif p is Vector2:
		props[key] = p + d
	elif p is Array and p.size() == 3:
		props[key] = [snappedf(p[0] + d.x, 0.01), p[1], snappedf(p[2] + d.y, 0.01)]
	elif p is Array and p.size() == 2:
		props[key] = [snappedf(p[0] + d.x, 0.01), snappedf(p[1] + d.y, 0.01)]


## entity_ref props (and lists of them) that point into the copied set follow the copies; references to outside stay.
static func _remap_refs(kind: String, props: Dictionary, map: Dictionary) -> void:
	for d: Dictionary in Schemas.props_of(kind):
		var name: String = d["name"]
		if name == "parent" or not props.has(name):
			continue
		if d.get("type") == "entity_ref":
			if props[name] is String and map.has(props[name]):
				props[name] = map[props[name]]
		elif d.get("type") == "list" and d.get("item_type") == "entity_ref" and props[name] is Array:
			props[name] = (props[name] as Array).map(func(v): return map.get(v, v))
