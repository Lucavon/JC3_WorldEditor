class_name SettlementSection
extends VBoxContainer
## G4: the Inspector section of a `settlement`: what the border will do, live. Its type, how many chaos props lie inside, and the
## things the build warns about or refuses (no chaos object, a counted settlement keeping its province DISCOVERED).
## No document changes: the properties are edited in the rows above. Containment here is a plain polygon test; the build uses the
## game's own border test (tools/re/settlement_place.py).

const TYPES := ["Village", "Town", "City", "Capital", "Lighthouse", "Harbor", "Airport", "Train station", "Farm", "Prison", "Press center",
	"Overlook", "Safehouse", "Military outpost", "Military base", "Military airbase", "Military radar", "Boss", "Mission",
	"Province battle mission", "Monastery", "Sky fortress", "Detention camp", "Weapons depot", "Eden science station", "Topsec",
	"Prisoner processing"]
const MAX_CHAOS := 60

var doc: Document
var id := ""
var _label: Label


static func register_once() -> void:
	if not InspectorSections.for_kind("settlement").has(SettlementSection.build):
		InspectorSections.register("settlement", SettlementSection.build)


static func build(_panel: Control, p_doc: Document, p_id: String) -> Control:
	var s := SettlementSection.new()
	s.setup(p_doc, p_id)
	return s


func setup(p_doc: Document, p_id: String) -> void:
	doc = p_doc
	id = p_id
	add_theme_constant_override("separation", 4)
	var title := Label.new()
	title.text = "Settlement"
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
	_label.add_theme_color_override("font_color", EditorTheme.color("warn") if s["warn"] else EditorTheme.color("ok"))


## {"text", "warn"} for a settlement entity.
## `chaos` (optional, SectionRules): {prop id: world position} of every chaos prop, computed once for many settlements.
static func summary(p_doc: Document, p_id: String, chaos = null) -> Dictionary:
	var e: Entity = p_doc.get_entity(p_id)
	var loop := world_loop(p_doc, p_id)
	if loop.size() < 4:
		return {"text": "Draw a border: at least 4 points, at most 256 m apart.", "warn": true}  # (the schema rules mark it: settlement.points.*)
	var ty := int(e.props.get("type", 13))
	var counted: bool = e.props.get("counted", true)
	var inside := chaos_inside(p_doc, loop, chaos)
	var head := "%s '%s'" % [TYPES[ty] if ty >= 0 and ty < TYPES.size() else "type %d" % ty, str(e.props.get("label", ""))]
	if not counted:
		var s := {"text": "%s: not counted. It is discovered on entry (PDA icon, fast travel) and completes at once; its province stays completed. Chaos objects inside do nothing for it (%d)." % [head, inside.size()], "warn": inside.size() > 0}
		if inside.size() > 0:
			s.merge({"rule": "settlement.uncounted_chaos", "field": "counted", "problem": "Not counted: the %d chaos object%s inside do nothing for it." % [inside.size(), "" if inside.size() == 1 else "s"]})
		return s
	if inside.is_empty():
		return {"text": "%s has no chaos object: it completes the moment the player enters. Give props inside the border a Chaos object section." % head, "warn": true,
			"rule": "settlement.no_chaos", "field": "type", "problem": "No chaos objects inside the border: the %s is liberated the moment the player enters." % (TYPES[ty].to_lower() if ty >= 0 and ty < TYPES.size() else "settlement")}
	if inside.size() > MAX_CHAOS:
		return {"text": "%s holds %d chaos objects: the build refuses more than %d." % [head, inside.size(), MAX_CHAOS], "warn": true,
			"rule": "settlement.too_many_chaos", "field": "points", "problem": "%d chaos objects inside the border: the build refuses more than %d." % [inside.size(), MAX_CHAOS]}
	var req := 0
	for pid: String in inside:
		if bool((p_doc.get_entity(pid).props.get("chaos", {}) as Dictionary).get("required", true)):
			req += 1
	var tail := "Its province stays DISCOVERED until it is liberated (own_provinces_only rules there pause)."
	if req == 0:
		tail = "No chaos object is required: it liberates with the first one destroyed. " + tail
	var out := {"text": "%s: %d chaos object%s (%d required). Destroy the required ones to liberate it. %s" % [head, inside.size(), "" if inside.size() == 1 else "s", req, tail], "warn": req == 0}
	if req == 0:
		out.merge({"rule": "settlement.no_required_chaos", "field": "", "problem": "No chaos object inside is required: it is liberated with the first one destroyed."})
	return out


## The border loop in world metres.
static func world_loop(p_doc: Document, p_id: String) -> Array[Vector2]:
	var e: Entity = p_doc.get_entity(p_id)
	var xf: Array = p_doc.world_xf(p_id)
	var out: Array[Vector2] = []
	for p: Variant in e.props.get("points", []):
		var l := Vector2(float(p[0]), float(p[2] if p.size() > 2 else p[1]))
		out.append(Document.rot(l, xf[1]) + (xf[0] as Vector2))
	return out


## Ids of the props with a chaos dict whose position lies inside `loop`.
static func chaos_inside(p_doc: Document, loop: Array[Vector2], chaos = null) -> Array:
	var out: Array = []
	if chaos is Dictionary:
		var poly := PackedVector2Array(loop)
		var box := Rect2(poly[0], Vector2.ZERO)
		for q in poly:
			box = box.expand(q)
		for pid: String in chaos:
			if box.has_point(chaos[pid]) and Geometry2D.is_point_in_polygon(chaos[pid], poly):
				out.append(pid)
		return out
	for pid: String in p_doc.ids_of_kind("prop"):
		var c: Variant = p_doc.get_entity(pid).props.get("chaos")
		if c is Dictionary and not (c as Dictionary).is_empty() and Geometry2D.is_point_in_polygon(p_doc.world_pos(pid), PackedVector2Array(loop)):
			out.append(pid)
	return out
