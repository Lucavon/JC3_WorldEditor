class_name SectionRules
extends RefCounted
## R3-a: the editor's own checks of the Inspector sections (settlement, chaos object, population kinds) as validator rules. Each section's
## summary() names the rule it breaks (`rule`, `field`, `problem` text); one provider runs them over the document. They are editor-only
## judgements (a plain polygon test, a port of the writer's tables), so they are WARNINGS (plan §R3.1: an error needs the builder's own
## check, which the builder pre-check of R3-e brings with the same rule id: the higher severity wins the de-duplication).

const CATALOGUE := [
	{"id": "settlement.no_chaos", "field": "type", "fixes": ["settlement.add_chaos"],
		"text": "No chaos objects inside the border: the settlement is liberated the moment the player enters."},
	{"id": "settlement.too_many_chaos", "field": "points", "text": "More than 60 chaos objects inside the border: the build refuses."},
	{"id": "settlement.uncounted_chaos", "field": "counted", "text": "Not counted: the chaos objects inside do nothing for it."},
	{"id": "settlement.no_required_chaos", "field": "", "text": "No chaos object inside is required: it is liberated with the first one destroyed."},
	{"id": "chaos.not_destructible", "field": "chaos", "text": "This model can never be destroyed, so it cannot be a chaos object: in the game it is a plain prop."},
	{"id": "chaos.outside_settlement", "field": "chaos", "text": "This chaos object lies inside no settlement border: it can be destroyed, but counts for nothing."},
	{"id": "chaos.in_uncounted", "field": "chaos", "text": "This chaos object lies in a settlement that is not counted: it does nothing."},
	{"id": "cover_point.too_few_points", "field": "points", "text": "Too few points for the shape: the build refuses (a line needs 2, a ring 3)."},
	{"id": "cover_point.too_many_points", "field": "spacing", "text": "Too many cover points: the build refuses more than 600."},
	{"id": "parking_lot.slot_count", "field": "slots", "text": "Slots × rows is outside 1..the limit: the build refuses."},
	{"id": "parking_lot.custom_needs_tags", "field": "tags", "text": "Vehicles custom: enter the vehicle tags."},
	{"id": "parking_lot.follow_needs_civilian", "field": "status", "text": "Status 'follow' is the vanilla civilian pair: set Vehicles to civilian cars."},
	{"id": "people_spot.needs_patrol_path", "field": "path", "text": "Patrol: pick the patrol path this spot walks."},
	{"id": "people_spot.group_needs_armed", "field": "role", "text": "A guard group is for soldiers or rebels."},
	{"id": "people_spot.activity_mismatch", "field": "activity", "text": "The activity does not fit the role: the build refuses."},
]


static func register_all(v: Validator) -> void:
	for r: Dictionary in CATALOGUE:
		var rule := r.duplicate()
		rule["severity"] = "warning"
		rule["origin"] = "editor"
		v.register(rule)
	v.provider("sections", SectionRules.rows)


## Every section problem of the document.
static func rows(doc: Document) -> Array:
	var out: Array = []
	var chaos := {}  # every chaos prop's world position and every settlement's loop, once per pass (not per settlement / prop)
	for id: String in doc.ids_of_kind("prop"):
		var c = doc.get_entity(id).props.get("chaos")
		if c is Dictionary and not (c as Dictionary).is_empty():
			chaos[id] = doc.world_pos(id)
	var loops := {}
	for id: String in doc.ids_of_kind("settlement"):
		var l := SettlementSection.world_loop(doc, id)
		if l.size() >= 3:
			loops[id] = PackedVector2Array(l)
		_add(out, id, SettlementSection.summary(doc, id, chaos))
	for id: String in chaos:
		_add(out, id, ChaosSection.summary(doc, id, loops))
	for kind: String in PopulationSection.KINDS:
		for id: String in doc.ids_of_kind(kind):
			_add(out, id, PopulationSection.summary(doc, id))
	return out


static func _add(out: Array, id: String, s: Dictionary) -> void:
	if str(s.get("rule", "")) != "":
		out.append({"rule": s["rule"], "entity": id, "field": str(s.get("field", "")), "text": str(s.get("problem", s["text"]))})
