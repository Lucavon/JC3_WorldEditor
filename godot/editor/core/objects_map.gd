class_name ObjectsMap
extends RefCounted
## The last build's `out/objects.json` (L1c, tools/editor/objects_map.py): which game object (`<loc>:<oid48>`) each built
## entity became, incl. prefab parts and nested sub-objects (`by_oid`). Prop object ids are index-based, so this must be
## re-read after every build (load_file() again; `stamp` tells whether the file changed). Used by Pick (an oid from the game ->
## our entity) and later by live move (entity -> oid).

var path := ""
var entities: Dictionary = {}  # entity id -> {kind, name, location, oid, class, pos, parts, ...}
var by_oid: Dictionary = {}  # oid48 hex (lower case) -> entity id
var stamp := 0  # modified time of the file loaded (0 = none)
## LS (docs/live-spawn.md): entities spawned live in the running game, not built yet (LiveSpawn): entity id -> a record of the same
## shape as objects.json's (oid, class, pos, parts, plus "live": slot). record() / entity_of() answer from here when the build has none,
## so live move, pick, hide and the gizmos treat a preview like a built prop.
var live: Dictionary = {}
var live_by_oid: Dictionary = {}  # oid48 hex (lower case) -> entity id


## objects.json of a build directory.
static func path_in(build_dir: String) -> String:
	return build_dir.path_join("out/objects.json")


## Loads (or re-loads when the file changed) `p`; false when it is missing or not a jc3-objects file (the map is then empty).
func load_file(p: String) -> bool:
	path = p
	if not FileAccess.file_exists(p):
		entities = {}
		by_oid = {}
		stamp = 0
		return false
	var t := FileAccess.get_modified_time(p)
	if t == stamp and not by_oid.is_empty():
		return true
	var d = JSON.parse_string(FileAccess.get_file_as_string(p))
	if not (d is Dictionary) or str(d.get("format", "")) != "jc3-objects":
		entities = {}
		by_oid = {}
		stamp = 0
		return false
	entities = d.get("entities", {})
	by_oid = {}
	var raw: Dictionary = d.get("by_oid", {})
	for k: String in raw:
		by_oid[k.to_lower()] = str(raw[k])
	stamp = t
	return true


## Re-reads when the file changed since load_file(); true when it is loaded afterwards.
func refresh() -> bool:
	return load_file(path) if path != "" else false


## The entity a game object belongs to ("" = not ours). oid = 12 hex digits (any case) or an int.
func entity_of(oid) -> String:
	var key := ("%012x" % int(oid)) if (oid is int) else str(oid).to_lower()
	if key.length() == 16:  # a full map key (a pick of an object with a user-data word): one live instance, else its objectid48
		if live_by_oid.has(key):
			return str(live_by_oid[key])
		key = oid48_of_key(key)
	return str(by_oid.get(key, live_by_oid.get(key, "")))


## The objectid48 (12 hex digits) of a full object-map key (16 hex digits; pick_math::Oid48FromKey).
static func oid48_of_key(key: String) -> String:
	var v := key.hex_to_int()
	return "%012x" % (((v & 0xffffffff) << 16) | ((v >> 32) & 0xffff))


## The entity a built location belongs to (a building, or an own static piece in its own location): "" = none. A pick that hits a
## static of our own location answers with that location (no object id), so Pick selects the building.
func entity_of_location(loc: String) -> String:
	if loc == "":
		return ""
	var any := ""
	for id: String in entities:
		var rec: Dictionary = entities[id]
		if str(rec.get("location", "")) == loc:
			if str(rec.get("kind", "")) in ["building", "static"]:
				return id
			if any == "":
				any = id
	return any


## objects.json's record of an entity ({} when it was not built).
func record(entity_id: String) -> Dictionary:
	return entities.get(entity_id, live.get(entity_id, {}))


## LS: a live-spawned entity's record (replaces an earlier one of the same entity).
func set_live(entity_id: String, rec: Dictionary) -> void:
	drop_live(entity_id)
	live[entity_id] = rec
	for o: Dictionary in [rec] + rec.get("parts", []):
		if str(o.get("oid", "")) != "":
			live_by_oid[str(o["oid"]).to_lower()] = entity_id
		for n in o.get("nested", []):
			live_by_oid[str(n).to_lower()] = entity_id


func drop_live(entity_id: String) -> void:
	if not live.has(entity_id):
		return
	live.erase(entity_id)
	for k: String in live_by_oid.keys():
		if live_by_oid[k] == entity_id:
			live_by_oid.erase(k)
