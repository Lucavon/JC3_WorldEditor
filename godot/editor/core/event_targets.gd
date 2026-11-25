class_name EventTargets
extends RefCounted
## R3-i: the vanilla event targets regions, provinces and settlements fire (build/cache/event_targets.json, made by
## tools/editor/event_targets.py from the game's .blo files). The event picker lists them by who fires them in vanilla
## ("Settlement Porto Vena · on_enter_event"); their owners (the mission graphs) are not known (R3-r3), so every vanilla target is
## RISKY: firing it outside its own mission can start or break that mission (warning events.vanilla_mission_trigger).
## Plain data (core rule 1.1).

const RULE := "events.vanilla_mission_trigger"
static var _rows: Dictionary = {}  # id "AAAAAAAA:b" -> row
static var _loaded := false


static func path() -> String:
	return Paths.workspace().path_join("build/cache/event_targets.json")


static func _load() -> void:
	if _loaded:
		return
	_loaded = true
	if not FileAccess.file_exists(path()):
		return
	var d = JSON.parse_string(FileAccess.get_file_as_string(path()))
	if d is Dictionary:
		for r: Dictionary in d.get("targets", []):
			_rows[str(r["id"])] = r


static func available() -> bool:
	_load()
	return not _rows.is_empty()


static func row(id: String) -> Dictionary:
	_load()
	var parts := id.strip_edges().split(":")
	if parts.size() != 2:
		return {}
	return _rows.get("%s:%s" % [parts[0].to_upper(), parts[1]], {})


## A readable name of an event id: who fires it in vanilla, else the id itself.
static func label_of(id: String) -> String:
	var r := row(id)
	return str(r.get("label", id)) if not r.is_empty() else id


## The picker's options: every vanilla target, grouped by the class that fires it, the firing objects as the detail.
static func options() -> Array:
	_load()
	var out: Array = []
	for id: String in _rows:
		var r: Dictionary = _rows[id]
		var by: Array = r.get("fired_by", [])
		var first: Dictionary = by[0] if not by.is_empty() else {}
		var group: String = {"CRegion": "Fired by a vanilla region", "CProvince": "Fired by a vanilla province"}.get(str(first.get("class", "")), "Fired by a vanilla settlement")
		out.append({"value": id, "label": str(r.get("label", id)), "group": group, "risk": true,
			"detail": "%s · fired by %d vanilla object%s · may start or change a mission" % [id, by.size(), "" if by.size() == 1 else "s"],
			"keywords": by.map(func(x: Dictionary) -> String: return "%s %s" % [x.get("name", ""), x.get("event", "")])})
	out.sort_custom(func(a: Dictionary, b: Dictionary) -> bool: return str(a["group"]) + str(a["label"]) < str(b["group"]) + str(b["label"]))
	return out


## Validator provider: an event list of a region / province that names a vanilla target is a warning at that field.
static func rows(doc: Document) -> Array:
	if not available():
		return []
	var out: Array = []
	for kind: String in ["region", "province", "settlement"]:
		for id: String in doc.ids_of_kind(kind):
			var e: Entity = doc.get_entity(id)
			for d: Dictionary in Schemas.props_of(Schemas.kind_of(e)):
				if str(d.get("widget", "")) != "event_list":
					continue
				var v = e.props.get(d["name"])
				if not (v is Array):
					continue
				for x in v:
					var r := row(str(x))
					if not r.is_empty():
						var by: Array = r.get("fired_by", [])
						out.append({"rule": RULE, "entity": id, "field": d["name"], "text": "%s is a vanilla event (%s fires it): firing it here can start or break the mission that owns it." % [
							str(x), "%s %s" % [str(by[0].get("class", "")).trim_prefix("C"), by[0].get("name", "")] if not by.is_empty() else "a vanilla object"]})
	return out


static func register(v: Validator) -> void:
	v.register({"id": RULE, "severity": "warning", "origin": "editor",
		"text": "A vanilla event target: firing it outside its own mission can start or break that mission."})
	v.provider("events", EventTargets.rows)
