class_name Validator
extends RefCounted
## R3-a (docs/work-plans/ui-redesign.md §R3.1, guidelines §4a): ctx.validator, the one list of problems of the project's STATE (entities,
## layers, project settings). Runtime and job states (game link off, Live terrain refused, settle failed, the last build's build-time
## failures) stay in Messages.set_problems; the same issue never comes from both (tested). Messages shows this list as source "checks".
## Three inputs, every problem names a stable rule id (`kind.what`):
##   register(rule)          a rule about one entity: {id, severity ("error" | "warning" | "info"), text, field, fixes: [action ids],
##                           kinds: [kinds] ([] = every entity kind but layers), check: Callable(doc, id) -> hit}. A hit is false / null /
##                           "" / {} (fine), true (the rule's own text), a String (its text), a Dictionary {text, field, point, pos,
##                           severity} or an Array of those (several hits).
##   provider(name, call)    checks over the whole document (geometry, several entities): call(doc) -> [problem rows]; a row names its
##                           `rule` (a registered rule: severity / text / field / fixes come from it unless the row has its own)
##   publish(source, rows)   the result of a background check (the road check, the builder's pre-check), replaced as a whole;
##                           set_stale(source, true) marks its rows stale (dimmed) while a recheck runs. A row also goes stale
##                           the moment its entity is edited (a row without an entity: any edit), until the source publishes again:
##                           a stale row is shown dimmed ("rechecking") but not counted and never blocks (user 2026-10-29: a fixed
##                           road kept 4 errors and Play blocked). refresher(source, call) registers how to rerun a source now;
##                           refresh_stale() reruns every source with stale rows (Play's pre-flight, so it decides on fresh rows)
## A problem: {rule, severity, text, entity, field, point (-1 = none), pos (Vector2 | null), fixes: [action ids], source, check, stale}
## (`source` = "checks" for every row, `check` = which input made it). De-duplicated by (rule, entity, field): one row, the higher
## severity (else the first: rules, providers, published rows), so a schema rule and a builder pre-check of the same thing show once;
## rows without an entity that name a place (`pos`: e.g. each wall too steep for the terrain mesh) are told apart by that place.
## Live: every document change marks the list dirty; the next idle frame re-evaluates once, however many edits came (`changed` fires when
## the list differs), and during a drag (an interaction) only when it ends; a reader never sees a stale list (problems() evaluates first).
## Severity, one meaning everywhere: error = the builder refuses it (blocks Build and Play only), warning = builds but very likely not what
## you want (never blocks), info = advice. Plain data + Callables (core rule 1.1: no UI classes).

signal changed

const SOURCE := "checks"
const SEVERITIES := ["error", "warning", "info"]
const RANK := {"error": 3, "warning": 2, "info": 1}

var doc: Document
var _rules: Dictionary = {}  # id -> rule
var _providers: Dictionary = {}  # name -> Callable(doc) -> Array
var _published: Dictionary = {}  # source name -> {rows: Array, stale: bool, touched: {entity id: true}, any: bool}
var _refreshers: Dictionary = {}  # source name -> Callable() -> bool (reran and published)
var _list: Array = []
var _by_entity: Dictionary = {}  # entity id -> [problem]
var _dirty := true
var _queued := false
var _bound := false


func bind(p_doc: Document) -> void:
	doc = p_doc
	if not _bound and doc != null:
		_bound = true
		doc.bus.entity_added.connect(func(i: String) -> void: _touch(i))
		doc.bus.entity_removed.connect(func(i: String) -> void: _touch(i))
		doc.bus.entity_changed.connect(func(i: String, _p: Array) -> void: _touch(i))
		doc.bus.project_changed.connect(func(_k: String) -> void: mark_dirty())
		doc.bus.bulk_ended.connect(func() -> void: mark_dirty())
		doc.bus.interaction_ended.connect(func(_l: String, _i: Array) -> void: mark_dirty())
	mark_dirty()


# --- inputs ------------------------------------------------------------------------------------------

## Registers (or replaces) a rule. Required: id, severity, text; check only for entity rules (a rule without one is a catalogue entry
## that providers and published rows refer to).
func register(rule: Dictionary) -> void:
	var r := {"id": str(rule["id"]), "severity": str(rule.get("severity", "error")), "text": str(rule.get("text", "")),
		"field": str(rule.get("field", "")), "fixes": (rule.get("fixes", []) as Array).duplicate(), "kinds": (rule.get("kinds", []) as Array).duplicate(),
		"check": rule.get("check", Callable()), "origin": str(rule.get("origin", ""))}
	assert(SEVERITIES.has(r["severity"]), "validator: unknown severity %s" % r["severity"])
	_rules[r["id"]] = r
	mark_dirty()


func has_rule(id: String) -> bool:
	return _rules.has(id)


## The rule's catalogue entry ({} = unknown).
func rule(id: String) -> Dictionary:
	return _rules.get(id, {})


func rule_ids() -> Array:
	return _rules.keys()


func unregister(id: String) -> void:
	if _rules.erase(id):
		mark_dirty()


func provider(name: String, call: Callable) -> void:
	_providers[name] = call
	mark_dirty()


## Replaces the rows of one background source (each names its rule; a row may carry its own text / severity).
func publish(source: String, rows: Array) -> void:
	_published[source] = {"rows": rows.duplicate(true), "stale": false, "touched": {}, "any": false}
	mark_dirty()


## An edit: the background rows of that entity (and those without an entity) are stale until their source publishes again.
func _touch(id: String) -> void:
	for src: String in _published:
		(_published[src]["touched"] as Dictionary)[id] = true
		_published[src]["any"] = true
	mark_dirty()


func refresher(source: String, call: Callable) -> void:
	_refreshers[source] = call


## Reruns now every background source that has stale rows (or is marked stale); returns the sources still stale afterwards (their
## rerun failed or none is registered).
func refresh_stale() -> Array:
	for src: String in _published.keys():
		if _has_stale(src) and _refreshers.has(src) and (_refreshers[src] as Callable).is_valid():
			(_refreshers[src] as Callable).call()
	flush()
	return _published.keys().filter(func(src: String) -> bool: return _has_stale(src))


func _has_stale(src: String) -> bool:
	var st: Dictionary = _published.get(src, {})
	if st.is_empty():
		return false
	if bool(st["stale"]):
		return true
	for row: Dictionary in st["rows"]:
		if _row_stale(st, row):
			return true
	return false


static func _row_stale(st: Dictionary, row: Dictionary) -> bool:
	var e := str(row.get("entity", ""))
	return bool(st["stale"]) or (e == "" and bool(st["any"])) or (st["touched"] as Dictionary).has(e)


func set_stale(source: String, on: bool) -> void:
	if _published.has(source) and bool(_published[source]["stale"]) != on:
		_published[source]["stale"] = on
		mark_dirty()


func clear_published(source: String) -> void:
	if _published.erase(source):
		mark_dirty()


func is_stale(source: String) -> bool:
	return bool(_published.get(source, {}).get("stale", false))


# --- evaluation --------------------------------------------------------------------------------------

func mark_dirty() -> void:
	_dirty = true
	if not _queued:
		_queued = true
		_flush_deferred.call_deferred()


func _flush_deferred() -> void:
	_queued = false
	if doc != null and doc.in_interaction():  # a drag: no pass per frame; interaction_ended asks again (a reader still gets a fresh list)
		return
	flush()


## Re-evaluates now when anything changed since the last pass; `changed` fires when the list differs.
func flush() -> void:
	if not _dirty or (doc != null and doc.bulk > 0):  # a bulk command (the Earth import) is changing hundreds of entities: one pass when it ends, readers get the last list meanwhile
		return
	_dirty = false
	var old := _list
	_list = evaluate()
	_by_entity = {}
	for p: Dictionary in _list:
		if str(p["entity"]) != "":
			if not _by_entity.has(p["entity"]):
				_by_entity[p["entity"]] = []
			(_by_entity[p["entity"]] as Array).append(p)
	if not _same(old, _list):
		changed.emit()


## Entity rules by kind ("" = every entity kind but layers); a rule listing "layer" also sees layers of other layer kinds.
func _rules_by_kind() -> Dictionary:
	var out := {}
	for r: Dictionary in _rules.values():
		if not (r["check"] as Callable).is_valid():
			continue
		for k: String in (r["kinds"] as Array) if not (r["kinds"] as Array).is_empty() else [""]:
			if not out.has(k):
				out[k] = []
			(out[k] as Array).append(r)
	return out


## Every problem of the document (no caching: tests and the pre-flight call it for a fresh answer).
func evaluate() -> Array:
	var out: Array = []
	var seen := {}
	if doc == null:
		return out
	var by_kind := _rules_by_kind()
	for id: String in doc.entities:
		var e: Entity = doc.get_entity(id)
		var list: Array = by_kind.get(Schemas.kind_of(e), [])
		if e.kind != "layer":
			list = list + (by_kind.get("", []) as Array)
		elif Schemas.kind_of(e) != "layer":
			list = list + (by_kind.get("layer", []) as Array)
		for r: Dictionary in list:
			for hit: Dictionary in _hits((r["check"] as Callable).call(doc, id)):
				_add(out, seen, _row(r["id"], id, hit, "rule"))
	for name: String in _providers:
		for row: Dictionary in ((_providers[name] as Callable).call(doc) as Array):
			_add(out, seen, _row(str(row.get("rule", "")), str(row.get("entity", "")), row, name))
	for src: String in _published:
		var st: Dictionary = _published[src]
		for row: Dictionary in st["rows"]:
			var p := _row(str(row.get("rule", "")), str(row.get("entity", "")), row, src)
			p["stale"] = _row_stale(st, row)
			if str(p["entity"]) == "" or doc.has_entity(p["entity"]):  # a removed entity's background row goes at once
				_add(out, seen, p)
	return out


static func _hits(v) -> Array:
	if v == null or (v is bool and not v) or (v is String and v == "") or (v is Dictionary and (v as Dictionary).is_empty()):
		return []
	if v is bool:
		return [{}]
	if v is String:
		return [{"text": v}]
	if v is Dictionary:
		return [v]
	if v is Array:
		var out: Array = []
		for x in v:
			out.append_array(_hits(x))
		return out
	return []


## A problem row: the rule's catalogue fields, overridden by the hit's own.
func _row(rule_id: String, entity: String, hit: Dictionary, check: String) -> Dictionary:
	var r: Dictionary = _rules.get(rule_id, {})
	var p := {"rule": rule_id, "severity": str(hit.get("severity", r.get("severity", "error"))), "text": str(hit.get("text", r.get("text", ""))),
		"entity": entity, "field": str(hit.get("field", r.get("field", ""))), "point": int(hit.get("point", -1)), "pos": hit.get("pos"),
		"fixes": (hit.get("fixes", r.get("fixes", [])) as Array).duplicate(), "source": SOURCE, "check": check, "stale": false,
		"n": int(hit.get("n", 0))}
	if p["text"] == "":
		p["text"] = rule_id
	return p


static func _add(out: Array, seen: Dictionary, p: Dictionary) -> void:
	var key := "%s|%s|%s" % [p["rule"], p["entity"], p["field"]]
	if str(p["entity"]) == "" and p["pos"] is Vector2:  # a place, not an entity: one row per place
		key += "|" + str(p["pos"])
	if seen.has(key):  # the same problem twice (a schema rule and the builder's pre-check): one row: a fresh one, the higher severity
		var i: int = seen[key]
		var o: Dictionary = out[i]
		if (bool(o["stale"]) and not bool(p["stale"])) or (bool(o["stale"]) == bool(p["stale"]) and int(RANK.get(p["severity"], 0)) > int(RANK.get(o["severity"], 0))):
			out[i] = p
		return
	seen[key] = out.size()
	out.append(p)


static func _same(a: Array, b: Array) -> bool:
	if a.size() != b.size():
		return false
	for i in a.size():
		for k: String in ["rule", "severity", "text", "entity", "field", "point", "stale"]:
			if a[i][k] != b[i][k]:
				return false
		if str(a[i]["pos"]) != str(b[i]["pos"]):
			return false
	return true


# --- reading -----------------------------------------------------------------------------------------

func problems() -> Array:
	flush()
	return _list.duplicate()


func problems_of(entity_id: String) -> Array:
	flush()
	return (_by_entity.get(entity_id, []) as Array).duplicate()


## The problems of one field of an entity.
func problems_at(entity_id: String, field: String) -> Array:
	return problems_of(entity_id).filter(func(p: Dictionary) -> bool: return p["field"] == field)


## The worst severity of a list ("" = none); stale rows (rechecking) do not count.
static func worst(list: Array) -> String:
	var best := ""
	for p: Dictionary in list:
		if p.get("stale", false):
			continue
		if int(RANK.get(p["severity"], 0)) > int(RANK.get(best, 0)):
			best = p["severity"]
	return best


## The worst severity of an entity and (with `subtree`) of everything under it ("" = no problem): Outliner rows, collapsed parents.
func worst_of(entity_id: String, subtree: bool = false) -> String:
	flush()
	var list: Array = _by_entity.get(entity_id, [])
	var w := worst(list)
	if subtree and doc != null and doc.has_entity(entity_id):
		for d: String in doc.descendants_of(entity_id):
			var dw := worst(_by_entity.get(d, []))
			if int(RANK.get(dw, 0)) > int(RANK.get(w, 0)):
				w = dw
	return w


## Counts of the current problems (stale rows are rechecking: not counted).
func counts() -> Dictionary:
	var c := {"errors": 0, "warnings": 0, "infos": 0}
	for p: Dictionary in problems():
		if p["stale"]:
			continue
		var k: String = {"error": "errors", "warning": "warnings"}.get(p["severity"], "infos")
		c[k] = int(c[k]) + 1
	return c


## The errors now (Build / Play refuse while there is one).
func errors() -> Array:
	return problems().filter(func(p: Dictionary) -> bool: return p["severity"] == "error" and not p["stale"])
