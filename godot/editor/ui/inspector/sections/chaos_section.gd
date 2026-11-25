class_name ChaosSection
extends VBoxContainer
## G4 / R3-j: the Chaos object block of a prop: which settlement it counts for and what destroying it does. The `chaos` dict
## {type, amount, required} (schema kinds/prop.json) is edited in the prop's Chaos object field (the chaos_object widget, R3-j); the
## build puts the prop's vanilla prefab with its CChaosReward in and writes the ChaosInfo (tools/re/objects_place.py, settlement_place.py).

var doc: Document
var id := ""
var _label: Label


static func register_once() -> void:
	if not InspectorSections.for_kind("prop").has(ChaosSection.build):
		InspectorSections.register("prop", ChaosSection.build)


static func build(_panel: Control, p_doc: Document, p_id: String) -> Control:
	var s := ChaosSection.new()
	s.setup(p_doc, p_id)
	return s


func setup(p_doc: Document, p_id: String) -> void:
	doc = p_doc
	id = p_id
	add_theme_constant_override("separation", 4)
	var title := Label.new()
	title.text = "Chaos object"
	title.theme_type_variation = "TitleLabel"
	add_child(title)
	_label = Label.new()
	_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_label.custom_minimum_size.x = 200
	add_child(_label)
	refresh()


func refresh() -> void:
	if doc == null or not doc.has_entity(id):
		return
	var s := summary(doc, id)
	_label.text = s["text"]
	_label.add_theme_color_override("font_color", EditorTheme.color("dim"))  # (problems are marked at the field: R3-a / R3-b)


## The settlement (entity id) whose border holds the prop, "" if none.
## `loops` (optional, SectionRules): {settlement id: world loop} computed once for many props.
static func settlement_of(p_doc: Document, p_id: String, loops = null) -> String:
	if loops is Dictionary:
		var at: Vector2 = p_doc.world_pos(p_id)
		for sid: String in loops:
			if Geometry2D.is_point_in_polygon(at, loops[sid]):
				return sid
		return ""
	var w: Vector2 = p_doc.world_pos(p_id)
	for sid: String in p_doc.ids_of_kind("settlement"):
		if Geometry2D.is_point_in_polygon(w, PackedVector2Array(SettlementSection.world_loop(p_doc, sid))):
			return sid
	return ""


## {"text", "warn"}: what the prop's chaos block does.
static func summary(p_doc: Document, p_id: String, loops = null) -> Dictionary:
	var c: Variant = p_doc.get_entity(p_id).props.get("chaos")
	if not (c is Dictionary) or (c as Dictionary).is_empty():
		return {"text": "A plain prop. Make it a chaos object to let destroying it count towards a settlement's liberation (the model must be destructible).", "warn": false}
	if ModelCatalog.chaos_capable(str(p_doc.get_entity(p_id).props.get("asset", ""))) == 0:
		return {"text": "This model can never be destroyed (no vanilla copy has a damage controller): the build refuses it. Pick a preset or another model.",
			"warn": true, "rule": "chaos.not_destructible", "field": "chaos",
			"problem": "This model can never be destroyed, so it cannot be a chaos object: the build refuses it. Pick a Chaos object preset or a destructible model."}
	var sid := settlement_of(p_doc, p_id, loops)
	if sid == "":
		return {"text": "Outside every settlement border: the build refuses. Draw a settlement round it.", "warn": true, "rule": "chaos.outside_settlement",
			"field": "chaos", "problem": "This chaos object lies inside no settlement border: the build refuses it. Draw a settlement round it."}
	var s: Entity = p_doc.get_entity(sid)
	var nm := str(s.props.get("label", s.props.get("name", "")))
	if not bool(s.props.get("counted", true)):
		return {"text": "In '%s', which is not counted: this object does nothing for it." % nm, "warn": true, "rule": "chaos.in_uncounted",
			"field": "chaos", "problem": "It lies in '%s', which is not counted: this chaos object does nothing for it." % nm}
	var dict := c as Dictionary
	return {"text": "A %s of '%s': destroying it awards chaos%s." % [str(dict.get("type", "FUEL_TANK")).capitalize(), nm, "" if dict.has("amount") else " (the vanilla points)"], "warn": false}


## R3 leftover (the map showed only the preset model): the diameter in m of the whole vanilla chaos object the build places for this
## prop (objects_place "with": "chaos"), when its model is its type's whole-object model (chaos_types.json `model` / `size_m`, measured
## by tools/re/r3_chaos_parts.py); 0 otherwise (a plain prop, another model: its own footprint is all the editor knows).
static func whole_size(p_doc: Document, p_id: String) -> float:
	var e: Entity = p_doc.get_entity(p_id)
	var c: Variant = e.props.get("chaos") if e != null else null
	if not (c is Dictionary) or (c as Dictionary).is_empty():
		return 0.0
	var t := str((c as Dictionary).get("type", "FUEL_TANK"))
	var defs: Variant = Schemas.prop_def("prop", "chaos").get("options", [])
	for o: Dictionary in defs if defs is Array else []:
		if str(o["value"]) == t:
			return float(o.get("size_m", 0)) if str(o.get("model", "")) == str(e.props.get("asset", "")) else 0.0
	return 0.0
