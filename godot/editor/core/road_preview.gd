class_name RoadPreview
extends RefCounted
## What a road looks like while it is edited (C1b): its width. What the build refuses is not decided here: the builder says (core/road_check.gd,
## S2); the old cross-slope guess was dropped (a graded road is cut and filled, so a side slope alone never fails the build).

const DEFAULT_WIDTH := 6.0


## The width of the road in metres: the terrain strip `half_width` when set, else the preset's own width (read from its option label, "... 6 m, 2 lanes"),
## times `width_scale`.
static func width_of(doc: Document, id: String) -> float:
	var e: Entity = doc.get_entity(id)
	if e == null:
		return DEFAULT_WIDTH
	var scale := float(e.props.get("width_scale", 1.0))
	if e.props.has("half_width"):
		return float(e.props["half_width"]) * 2.0
	var pdef := Schemas.prop_def(e.kind, "preset")
	var preset = e.props.get("preset", Schemas.default_value(pdef) if not pdef.is_empty() else "")
	var base := DEFAULT_WIDTH
	for o in pdef.get("options", []):
		if Schemas.same(o["value"], preset):
			var m := _metres_in(str(o["label"]))
			if m > 0.0:
				base = m
	return base * scale


## The first "<number> m" in a text ("dirt road, 6 m, 2 lanes" -> 6), 0 when none.
static func _metres_in(text: String) -> float:
	var parts := text.replace(",", " ").replace("(", " ").replace(")", " ").split(" ", false)
	for i in range(1, parts.size()):
		if parts[i] == "m" and parts[i - 1].is_valid_float():
			return parts[i - 1].to_float()
	return 0.0
