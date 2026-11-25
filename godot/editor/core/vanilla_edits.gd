class_name VanillaEdits
extends RefCounted
## VE / PK (docs/work-plans/editor-push-2026-10-22.md §2.5a): turning "this thing in the game" into something the editor can edit.
## resolve() decides what a `pick` reply (D1, docs/harness.md) means for the project:
##   our own entity (objects.json by_oid, or a static of a location we built) -> {"action": "select", entity}
##   a game object we don't own (vanilla, other mods) -> {"action": "edit", target "<loc>:<oid48>", target_kind "object"}
##   collision without a game object id (a static building, or a prop prefab part whose body answers without an owner, as
##   the 51x49 farm street lamp did in-game): the nearest VX record within STATIC_RADIUS of the hit over statics, props and
##   lights; a prop / light wins when the hit is more than PROP_ABOVE_M above its origin (a pole, not the ground), else the
##   static           -> {"action": "edit", target "<loc>:mdicnl|mdicfl:<i>" (static) or "<loc>:<oid48>" (object)}
##   terrain                                    -> {"action": "centre", pos}
##   nothing / an error                         -> {"action": "none", message}
## create_edit() adds the `edit` entity (and the "Base edits" layer on first use) as ONE undo step; an object that already has
## an edit is selected instead of getting a second one. Core only: no UI, no link (the caller fetches `obj get` for the origin).

const STATIC_RADIUS := 4.0  ## m: a static/terrain hit without an id falls back to the VX static instance this close (horizontal)
const TERRAIN_STATIC_RADIUS := 1.0  ## m: a "terrain" hit this close to a static's origin is taken as that static (its foot)
const PROP_ABOVE_M := 0.5  ## m: a fallback hit this far above a prop / light's origin is taken as that prop, not a static
const LAYER_NAME := "Base edits"


## The first base_edit layer of the document ("" = none yet).
static func base_edit_layer(doc: Document) -> String:
	for id: String in doc.ids_of_kind("layer"):
		if str(doc.get_entity(id).props.get("kind", "")) == "base_edit":
			return id
	return ""


## The edit entity that already targets `target` ("" = none).
static func existing_edit(doc: Document, target: String) -> String:
	for id: String in doc.ids_of_kind("edit"):
		if str(doc.get_entity(id).props.get("target", "")) == target:
			return id
	return ""


static func _v3(a) -> Vector3:
	return Vector3(float(a[0]), float(a[1]), float(a[2])) if a is Array and a.size() >= 3 else Vector3.ZERO


## What a pick reply means (see the class comment). objects / index may be null (no build yet, no vanilla index).
static func resolve(reply: Dictionary, objects: ObjectsMap, index: VanillaIndex) -> Dictionary:
	if not reply.get("ok", false):
		return {"action": "none", "message": "Pick failed: %s" % str(reply.get("error", "no reply"))}
	if not reply.get("hit", false):
		return {"action": "none", "message": "Pick: nothing there (no collision within 2 km of the camera)"}
	var pos := _v3(reply.get("pos"))
	var kind := str(reply.get("kind", ""))
	var oid := str(reply.get("oid", "")).to_lower()
	if kind == "object" and oid != "":
		var ent := objects.entity_of(oid) if objects != null else ""
		if ent != "":
			return {"action": "select", "entity": ent, "pos": pos, "oid": oid}
		var loc := str(reply.get("loc", ""))
		var rec := {}
		if index != null and index.is_ready():
			rec = _record_of_oid(index, oid, pos, loc)
			if loc == "":
				loc = str(rec.get("location", ""))
		if loc == "":
			return {"action": "none", "message": "Pick: object %s has no owner location (spawned at runtime?): it can't be edited" % oid}
		return {"action": "edit", "target_kind": "object", "target": "%s:%s" % [loc, oid], "oid": oid, "loc": loc,
			"cls": str(reply.get("cls", "")), "pos": pos, "record": rec}
	if kind == "static" and objects != null:  # a static of a location we built (our building): select it
		var own := objects.entity_of_location(str(reply.get("loc", "")))
		if own != "":
			return {"action": "select", "entity": own, "pos": pos, "loc": str(reply.get("loc", ""))}
	if (kind == "static" or kind == "terrain") and index != null and index.is_ready():
		var r := STATIC_RADIUS if kind == "static" else TERRAIN_STATIC_RADIUS
		var w := Vector2(pos.x, pos.z)
		var st := index.nearest(w, r, {"static": true}, true)
		var pr := _nearest_3d(index, pos, r, {"prop": true, "light": true})
		if not pr.is_empty() and (st.is_empty() or pos.y - (pr["pos"] as Vector3).y > PROP_ABOVE_M):
			var o := "%012x" % int(pr["oid"])
			return {"action": "edit", "target_kind": "object", "target": str(pr["target"]), "oid": o, "loc": str(pr["location"]),
				"cls": str(pr["class"]), "pos": pos, "record": pr}
		if not st.is_empty():
			return {"action": "edit", "target_kind": "static", "target": str(st["target"]), "loc": str(st["location"]),
				"cls": "static", "pos": pos, "record": st}
	if kind == "static":
		return {"action": "none", "message": "Pick: a static building without an id, and no indexed static within %d m%s" % [
			int(STATIC_RADIUS), "" if index != null and index.is_ready() else " (vanilla index not built)"], "pos": pos}
	return {"action": "centre", "pos": pos}


## The prop / light record nearest to the hit in 3D among those within r (horizontal): a prefab's parts stand on one spot at
## different heights (street lamp: pole pieces up to 4.75 m, lantern 5.96 m), so the part at the hit's height wins.
static func _nearest_3d(index: VanillaIndex, pos: Vector3, r: float, cats: Dictionary) -> Dictionary:
	var w := Vector2(pos.x, pos.z)
	var area := Rect2(w - Vector2(r, r), Vector2(r, r) * 2.0)
	for n: String in index.tiles_in(area):
		index.load_now(n)
	var best := {}
	var bd := INF
	for e: Dictionary in index.objects_in(area, cats, 100000):
		var p: Vector3 = e["pos"]
		if Vector2(p.x, p.z).distance_to(w) <= r and p.distance_to(pos) < bd:
			bd = p.distance_to(pos)
			best = e
	return best


## The VX record of a .blo object (nearest within 25 m of the hit with that oid), {} if the index doesn't have it.
static func _record_of_oid(index: VanillaIndex, oid: String, pos: Vector3, loc: String) -> Dictionary:
	if not oid.is_valid_hex_number():
		return {}
	var o := oid.hex_to_int()
	if loc != "":
		var w := Vector2(pos.x, pos.z)
		for n: String in index.tiles_in(Rect2(w - Vector2(25, 25), Vector2(50, 50))):
			index.load_now(n)
		var r := index.find_id(loc, VanillaIndex.SRC_BLO, o)
		if not r.is_empty():
			return r
	for e: Dictionary in index.objects_in(Rect2(Vector2(pos.x, pos.z) - Vector2(25, 25), Vector2(50, 50)), {}, 200000):
		if int(e["oid"]) == o and int(e["src"]) == VanillaIndex.SRC_BLO:
			return e
	return {}


## Props of a new edit entity for a resolved "edit". origin = the object's current world position (from `obj get` xf row 3
## when the game answered; else the VX record; else the hit point) is the entity's map pos. A fresh edit changes nothing:
## op move with offset [0, 0, 0] (the merger rebuilds the bundle byte for byte); the first drag / Inspector change writes
## position (or offset). Guards filled in. DECISION (default taken): `linked: true` for objects, so a vanilla prefab (street
## lamp: pole pieces, base, lamp, constraints) moves and deletes as a whole, as in the M5 in-game test; statics keep the
## merger's default (twins + collision + occluders on).
static func edit_props(doc: Document, layer: String, res: Dictionary, origin = null) -> Dictionary:
	var rec: Dictionary = res.get("record", {})
	var p: Vector3
	if origin is Vector3:
		p = origin
	elif not rec.is_empty():
		p = rec["pos"]
	else:
		p = res.get("pos", Vector3.ZERO)
	var at := [snappedf(p.x, 0.001), snappedf(p.y, 0.001), snappedf(p.z, 0.001)]
	var model := str(rec.get("model", ""))
	var base := model.get_file().get_basename()
	if base == "":  # no index record: the location's file name + the id's first 6 digits ("51x49_house_22c44c")
		base = "%s_%s" % [str(res.get("loc", "")).get_file(), str(res.get("oid", "")).left(6)]
	var props := {"name": Placement.unique_name(doc, layer, "edit_" + Placement.ident(base)), "pos": at.duplicate(),
		"target": str(res["target"]), "op": "move", "offset": [0.0, 0.0, 0.0]}
	if res.get("target_kind", "") == "static":
		props["expect_model"] = model.get_file()
		props["expect_position"] = at.duplicate()
	else:
		props["linked"] = true
		if str(res.get("cls", "")) != "":
			props["expect_class"] = str(res["cls"])
	return props


## SL-B3: a target that names a whole location (its path, no ":<oid>"): the build moves the location in place
## (tools/re/location_move.py), the running game through house_live (`house move <loc> F M`, LiveObjects).
static func is_location_target(t: String) -> bool:
	return t != "" and not t.contains(":")


## SL-B3: the edit that moves a whole vanilla location by offset / turn about `pivot` (kept in expect_position; the marker starts
## there). One undo step (+ the Base edits layer on first use); an existing one is reused. Returns {edit, reused}.
static func create_location_edit(doc: Document, loc: String, pivot: Vector3) -> Dictionary:
	var have := existing_edit(doc, loc)
	if have != "":
		return {"edit": have, "reused": true}
	var layer := base_edit_layer(doc)
	var cmds: Array = []
	if layer == "":
		layer = doc.new_id().replace("ent_", "lyr_")
		cmds.append(Commands.AddEntity.new("layer", "", layer_props(), layer))
	var at := [snappedf(pivot.x, 0.001), snappedf(pivot.y, 0.001), snappedf(pivot.z, 0.001)]
	var props := {"name": Placement.unique_name(doc, layer, "edit_loc_" + Placement.ident(loc.get_file())), "pos": at.duplicate(),
		"target": loc, "op": "move", "offset": [0.0, 0.0, 0.0], "expect_position": at.duplicate()}
	var id := doc.new_id()
	cmds.append(Commands.AddEntity.new("edit", layer, props, id))
	doc.execute(Commands.Batch.new(cmds, "Move vanilla location %s" % loc.get_file(), "project") if cmds.size() > 1 else cmds[0])
	return {"edit": id, "reused": false}


## Adds the Base edits layer (if missing) and the edit (op "move" with offset 0, or "delete") as one undo step; selects nothing
## (the caller does). Returns
## {edit, layer, created_layer, reused}: reused = an edit of that target existed already (nothing added).
static func create_edit(doc: Document, res: Dictionary, origin = null, op: String = "move") -> Dictionary:
	var target := str(res.get("target", ""))
	var have := existing_edit(doc, target)
	if have != "":
		return {"edit": have, "layer": doc.layer_of(have), "created_layer": false, "reused": true}
	var layer := base_edit_layer(doc)
	var cmds: Array = []
	var created := layer == ""
	if created:
		layer = doc.new_id().replace("ent_", "lyr_")
		cmds.append(Commands.AddEntity.new("layer", "", layer_props(), layer))
	var props := edit_props(doc, layer, res, origin)
	if op == "delete":  # delete uses nothing else (edit.json)
		props["op"] = "delete"
		props.erase("offset")
	var id := doc.new_id()
	cmds.append(Commands.AddEntity.new("edit", layer, props, id))
	if created:
		doc.execute(Commands.Batch.new(cmds, "Edit vanilla object (+ Base edits layer)", "project"))
	else:
		(cmds[0] as Command).label = "Delete vanilla object" if op == "delete" else "Edit vanilla object"
		doc.execute(cmds[0])
	return {"edit": id, "layer": layer, "created_layer": created, "reused": false}


## The move rule of an `edit` (for MoveRules.commands_for, roadmap §1.1: a model rule, not a view's): moving its marker to
## `new_local_pos` also moves what the build reads. `position` follows the marker; else `offset` grows by the same amount.
## Read from the document as it is now, so a drag's many motion events (merged per property) stay in step; one undo restores
## marker and offset together. Any other kind: just its pos.
static func move_commands(doc: Document, id: String, new_local_pos: Array, merge: bool = true) -> Array:
	var cmds: Array = [Commands.SetProperty.new(id, "pos", new_local_pos, merge)]
	var e: Entity = doc.get_entity(id)
	if e == null or e.kind != "edit":
		return cmds
	var now := _v3(new_local_pos)
	if e.props.has("position"):
		if _v3(e.props["position"]).distance_to(now) > 0.0005:
			cmds.append(Commands.SetProperty.new(id, "position", _snap3(now), merge))
	else:
		var d := now - _v3(e.props.get("pos"))
		if d.length() > 0.0005:
			cmds.append(Commands.SetProperty.new(id, "offset", _snap3(_v3(e.props.get("offset", [0.0, 0.0, 0.0])) + d), merge))
	return cmds


## Registers the `edit` move rule with MoveRules (idempotent; EditorContext does it). Returns true.
static func register_rules() -> bool:
	MoveRules.register("edit", _move_rule)  # a static method, not a lambda: a lambda kept in a static var crashed Godot at exit
	return true


static func _move_rule(doc: Document, id: String, new_pos, merge: bool) -> Variant:
	return move_commands(doc, id, new_pos, merge) if new_pos is Array else null


static func _snap3(v: Vector3) -> Array:
	return [snappedf(v.x, 0.001), snappedf(v.y, 0.001), snappedf(v.z, 0.001)]


## VE3: a readable name of a vanilla object for people: "Streetlight rural A (51x49 house)" from its index record; without a
## model "building piece 953 (49x43 town)" / "object 22c44c0a93ed (...)". Never the raw target ("49x43:mdicfl:953").
static func pretty_record(rec: Dictionary, with_place: bool = true) -> String:
	var stem := str(rec.get("model", "")).get_file().get_basename()
	var nm := ModelCatalog.pretty_name(stem) if stem != "" else _piece_name(int(rec.get("src", 0)), rec.get("oid", 0))
	var place := str(rec.get("location", rec.get("loc", ""))).get_file().replace("_", " ")
	return "%s (%s)" % [nm, place] if with_place and place != "" else nm


## The same for a target string alone (no index record at hand).
static func pretty_target(target: String) -> String:
	var p := VanillaIndex.parse_target(target)
	if p.is_empty():
		return target
	return "%s (%s)" % [_piece_name(int(p["src"]), p["oid"]), str(p["loc"]).get_file().replace("_", " ")]


static func _piece_name(src: int, oid) -> String:
	if src == VanillaIndex.SRC_BLO:
		return "object %s" % ("%012x" % int(oid) if (oid is int or oid is float) else str(oid))
	return "building piece %d" % int(oid)


## A new "Base edits" layer on its own (Project > Add layer > Base edits): one undo step. Returns its id.
static func add_layer(doc: Document) -> String:
	var id := doc.new_id().replace("ent_", "lyr_")
	var c := Commands.AddEntity.new("layer", "", layer_props(), id)
	c.label = "Add layer Base edits"
	doc.execute(c)
	return id


static func layer_props() -> Dictionary:
	return {"name": LAYER_NAME, "kind": "base_edit", "origin": [0.0, 0.0], "enabled": true}


## The world position of an `obj get` reply's matrix (row 3), or null.
static func origin_of(get_reply: Dictionary):
	var xf = get_reply.get("xf")
	if get_reply.get("found", false) and xf is Array and xf.size() == 16:
		return Vector3(float(xf[12]), float(xf[13]), float(xf[14]))
	return null
