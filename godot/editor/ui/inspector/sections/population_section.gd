class_name PopulationSection
extends VBoxContainer
## X1: the Inspector section of the population kinds (`parked_vehicle`, `people_spot`, `cover_point`, `poi`): what the entity will
## write and what the build would refuse, live. Parked vehicle: the rule in words (reach, chance, when). People spot: role vs
## activity (the writer refuses a civilian pacing like a guard), the patrol path it walks must exist, the group size. Cover point:
## how many points the line / ring will get (the builder's own count; tests/fixtures/x1_cover_counts.json is its table).
## Parking lot (SP): how many slots / rules it writes, which cars, and the vanilla-pair caveat outside a settlement.
## No document changes: the properties are edited in the rows above.

const KINDS := ["parked_vehicle", "parking_lot", "people_spot", "cover_point", "poi"]
## = population_place.ACTIVITIES by role (test_x1 compares these lines with the writer)
const ARMED := ["pace", "sentry", "sit", "lean", "binoculars", "clipboard"]
const CIVIL := ["fish", "sweep", "graffiti", "debris", "bus_stop", "pickaxe", "grapes", "grapes_kneel", "band", "watch", "photo", "selfie", "railing", "beg"]
const USE := ["bench", "wall"]
const COVER_STEP := 1.5
const COVER_OFFSET := 1.16
const COVER_MAX := 600

var doc: Document
var id := ""
var _label: Label


static func register_once() -> void:
	for kind: String in KINDS:
		if not InspectorSections.for_kind(kind).has(PopulationSection.build):
			InspectorSections.register(kind, PopulationSection.build)


static func build(_panel: Control, p_doc: Document, p_id: String) -> Control:
	var s := PopulationSection.new()
	s.setup(p_doc, p_id)
	return s


func setup(p_doc: Document, p_id: String) -> void:
	doc = p_doc
	id = p_id
	add_theme_constant_override("separation", 4)
	var title := Label.new()
	title.text = "Population"
	title.theme_type_variation = "TitleLabel"
	add_child(title)
	_label = Label.new()
	_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_label.custom_minimum_size.x = 200
	add_child(_label)
	refresh()


## The panel calls this whenever the entity changes.
func refresh() -> void:
	if doc == null or not doc.has_entity(id):
		return
	var s := summary(doc, id)
	_label.text = s["text"]
	_label.add_theme_color_override("font_color", EditorTheme.color("warn") if s["warn"] else EditorTheme.color("ok"))


## {"text": what the entity writes / what is wrong, "warn": true when the build would refuse or warn}.
static func summary(p_doc: Document, p_id: String) -> Dictionary:
	var e: Entity = p_doc.get_entity(p_id)
	match e.kind:
		"parked_vehicle":
			return _parked(e)
		"parking_lot":
			return _lot(e)
		"people_spot":
			return _people(p_doc, e)
		"cover_point":
			var n := cover_count(e.props)
			if n < 0:
				return {"text": "Needs %s." % ("3+ points (a ring)" if e.props.get("shape", "point") == "ring" else "2+ points (a line)"), "warn": true, "rule": "cover_point.too_few_points", "field": "points"}
			if n > COVER_MAX:
				return {"text": "%d points: more than %d, the build refuses. Shorten the line or raise the spacing." % [n, COVER_MAX], "warn": true, "rule": "cover_point.too_many_points", "field": "spacing"}
			return {"text": "%d cover point%s (%.2f m from the face, %.1f m apart, facing the obstacle)." % [n, "" if n == 1 else "s", float(e.props.get("offset", COVER_OFFSET)), float(e.props.get("spacing", COVER_STEP))], "warn": false}
		"poi":
			return {"text": "A marker%s%s." % [" on the map" if e.props.get("show_on_map", true) else "", " with a GPS line" if e.props.get("show_gps", false) else ""], "warn": false}
	return {"text": "", "warn": false}


static func _when(props: Dictionary) -> String:
	var t: String = props.get("time", "any")
	var st: String = props.get("status", "any")
	var parts: Array[String] = []
	parts.append({"any": "any time", "day": "by day", "night": "at night"}.get(t, t))
	if st != "any":
		parts.append("while the settlement is " + st)
	return ", ".join(parts)


static func _parked(e: Entity) -> Dictionary:
	var chance := float(e.props.get("chance", 0.3))
	var tags := String(e.props.get("tags", "civilian car, ambient")).strip_edges()
	if tags == "":
		return {"text": "Vehicle tags are empty: the build refuses.", "warn": true}  # (the schema rule parked_vehicle.tags.required marks it)
	return {"text": "Gets a car (tags: %s) with a chance of %d %% when the player is within %d m, %s. The game's spawn pools cap the live count." % [tags, roundi(chance * 100.0), int(e.props.get("distance_limit", 1200)), _when(e.props)], "warn": false}


const LOT_TAGS := {"civilian": "civilian cars", "military": "military cars", "rebel": "rebel cars", "trucks": "old commercial trucks", "military_trucks": "military trucks"}


static func _lot(e: Entity) -> Dictionary:
	var n := int(e.props.get("slots", 6)) * int(e.props.get("rows", 1))
	if n < 1 or n > Parking.MAX_SLOTS:
		return {"text": "%d slots: allowed 1..%d, the build refuses." % [n, Parking.MAX_SLOTS], "warn": true, "rule": "parking_lot.slot_count", "field": "slots"}
	var veh: String = str(e.props.get("vehicles", "civilian"))
	var tags := String(e.props.get("tags", "")).strip_edges()
	if veh == "custom" and tags == "":
		return {"text": "Vehicles custom: enter the vehicle tags.", "warn": true, "rule": "parking_lot.custom_needs_tags", "field": "tags"}
	var status: String = str(e.props.get("status", "any"))
	var what: String = ("cars with the tags '%s'" % tags) if tags != "" else str(LOT_TAGS.get(veh, veh))
	if status == "follow":
		if veh != "civilian" or tags != "":
			return {"text": "Status 'follow' is the vanilla civilian pair: set Vehicles to civilian cars (no own tags).", "warn": true, "rule": "parking_lot.follow_needs_civilian", "field": "status"}
		return {"text": "%d slots, two rules each (oppressed-town cars, then liberated-town cars), chance %d %% per slot when the player is within %d m, %s. Use it inside a settlement only: elsewhere both rules pass and a slot can get two cars." % [n, roundi(float(e.props.get("chance", 0.3)) * 100.0), int(e.props.get("distance_limit", 1200)), _when({"time": e.props.get("time", "any")})], "warn": false}
	return {"text": "%d slots of %s, chance %d %% per slot when the player is within %d m, %s. The vehicle pool (25 incl. traffic) caps how many stand at once." % [n, what, roundi(float(e.props.get("chance", 0.3)) * 100.0), int(e.props.get("distance_limit", 1200)), _when(e.props)], "warn": false}


static func _people(p_doc: Document, e: Entity) -> Dictionary:
	var role: String = e.props.get("role", "soldier")
	var beh: String = e.props.get("behaviour", "stand")
	match beh:
		"patrol":
			var path: String = String(e.props.get("path", ""))
			var found := false
			for pid: String in p_doc.ids_of_kind("patrol_path"):
				if String(p_doc.get_entity(pid).props.get("name", "")) == path or pid == path:
					found = true
			if path == "" or not found:
				return {"text": "Patrol: pick a patrol_path entity (%s)." % ("none in the project yet" if p_doc.ids_of_kind("patrol_path").is_empty() else "Path"), "warn": true, "rule": "people_spot.needs_patrol_path", "field": "path"}
			return {"text": "A %s walks %s, %s." % [role, path, _when(e.props)], "warn": false}
		"group":
			if role == "civilian":
				return {"text": "A guard group is for soldiers or rebels.", "warn": true, "rule": "people_spot.group_needs_armed", "field": "role"}
			return {"text": "%d %ss spawn round this spot, %s." % [int(e.props.get("count", 3)), role, _when(e.props)], "warn": false}
		_:
			var act: String = e.props.get("activity", "pace" if role != "civilian" else "fish")
			var allowed: Array = USE if beh == "use" else (CIVIL if role == "civilian" else ARMED)
			if not allowed.has(act):
				return {"text": "Activity '%s' does not fit a %s%s: the build refuses. Use one of: %s." % [act, role, " (use)" if beh == "use" else "", ", ".join(allowed)], "warn": true, "rule": "people_spot.activity_mismatch", "field": "activity"}
			if beh == "use":
				return {"text": "Only the '%s' action (no character); experimental: the vanilla bench needs its prop." % act, "warn": false}
			return {"text": "A %s %s here, %s." % [role, act, _when(e.props)], "warn": false}


## Number of points the builder makes for a cover entity's props (a port of population_place.cover_points; -1 = too few points).
static func cover_count(props: Dictionary) -> int:
	var shape: String = props.get("shape", "point")
	if shape == "point":
		return 1
	var step := float(props.get("spacing", COVER_STEP))
	var pts: Array[Vector2] = []
	for p: Array in props.get("points", []):
		pts.append(Vector2(float(p[0]), float(p[2] if p.size() > 2 else p[1])))
	var ring := shape == "ring"
	if pts.size() < (3 if ring else 2):
		return -1
	var sides: int = 1 if ring else int({"both": 2, "left": 1, "right": 1}.get(props.get("sides", "both"), 2))
	var edges: Array = []
	if ring:
		for i in pts.size():
			edges.append([pts[i], pts[(i + 1) % pts.size()]])
	else:
		for i in pts.size() - 1:
			edges.append([pts[i], pts[i + 1]])
	var n := 0
	for ed: Array in edges:
		var length: float = (ed[1] - ed[0]).length()
		if length >= 0.5:
			n += maxi(1, int(floor(length / step))) * sides
	if ring:
		var sgn := -1.0 if _area(pts) > 0.0 else 1.0
		for i in pts.size():
			var pa: Vector2 = pts[i - 1]
			var pc: Vector2 = pts[i]
			var pb: Vector2 = pts[(i + 1) % pts.size()]
			if (_normal(pa, pc, sgn) + _normal(pc, pb, sgn)).length() >= 0.4:
				n += 2
	else:
		n += 4
	return n


static func _normal(a: Vector2, b: Vector2, s: float) -> Vector2:
	var d := (b - a) / maxf((b - a).length(), 1e-9)
	return s * Vector2(-d.y, d.x)


static func _area(pts: Array[Vector2]) -> float:
	var a := 0.0
	for i in pts.size():
		var q: Vector2 = pts[(i + 1) % pts.size()]
		a += pts[i].x * q.y - q.x * pts[i].y
	return a
