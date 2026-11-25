class_name TunnelSection
extends VBoxContainer
## RD-11 / S3D-E: what the build does with this road's `tunnels` setting (the schema row above it: auto / off), in the Inspector of a road. The answer is the
## road check's own (RoadCheck.bores: the bores r6_track.bore_curves finds on the check's ground, the same call the build makes), so it follows every edit
## 0.7 s after the last one: "1 tunnel, 308 m", or why there is none. When the last build refused a tunnel for this road ("tunnel refused here: <reason>", an
## error row at the road) the reason is shown red with **Turn tunnels off** (one undo step: the build then cuts the ground there). No tunnel is made for a
## road that follows the ground (a new road does: **Grade the road** switches Terrain to graded), and `off` roads are cut.

var doc: Document
var road := ""
var map: MapView
var _info: Label
var _refused: Label
var _off: Button
var _grade: Button


static func build(panel: Control, p_doc: Document, p_id: String) -> Control:
	var s := TunnelSection.new()
	var maps: Array = panel.get_tree().root.find_children("*", "MapView", true, false) if panel != null and panel.is_inside_tree() else []
	if maps.is_empty():
		return null
	s.setup(maps[0] as MapView, p_doc, p_id)
	return s


func setup(p_map: MapView, p_doc: Document, p_id: String) -> void:
	map = p_map
	doc = p_doc
	road = p_id
	add_theme_constant_override("separation", 4)
	var head := Label.new()
	head.text = "Tunnels on this road"
	head.add_theme_font_size_override("font_size", 13)
	head.tooltip_text = "Where the road runs deep under the ground the build bores a tunnel (3D sculpt) instead of cutting a canyon. Set Tunnels to off above to always cut."
	add_child(head)
	_info = Label.new()
	_info.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_info.custom_minimum_size.x = 200
	add_child(_info)
	_refused = Label.new()
	_refused.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_refused.custom_minimum_size.x = 200
	_refused.add_theme_color_override("font_color", BoreLayer.REFUSED)
	add_child(_refused)
	_off = Button.new()
	_off.text = "Turn tunnels off"
	_off.tooltip_text = "Sets this road's Tunnels to off: the build cuts the ground instead of boring. One undo step."
	_off.pressed.connect(func() -> void:
		if doc.has_entity(road):
			doc.set_property(road, "tunnels", "off"))
	add_child(_off)
	_grade = Button.new()
	_grade.text = "Grade the road (allows tunnels)"
	_grade.tooltip_text = "Sets Terrain to graded: the road keeps its own heights on a levelled bed (and may be bored through deep ground) instead of following the ground. One undo step."
	_grade.pressed.connect(func() -> void:
		if doc.has_entity(road):
			doc.set_property(road, "terrain", "graded"))
	add_child(_grade)
	doc.bus.entity_changed.connect(func(i: String, _p: Array) -> void:
		if i == road:
			refresh())
	var rc = map.layer("road_check")
	if rc != null and rc.has_signal("answered"):
		rc.answered.connect(refresh)  # the road check publishes every answer
	refresh()


## The text of the road's tunnel state for the given settings and bores (pure: the tests call it).
static func describe(terrain: String, tunnels: String, bores: Array, checked: bool) -> String:
	if terrain == "follow":
		return "None: a road that follows the ground is never bored."
	if tunnels == "off":
		return "Off: the build cuts the ground."
	if not checked:
		return "Checking where the ground is deep enough..."
	if bores.is_empty():
		return "None: this road does not run deep enough under the ground (a tunnel needs 30 m of cut, 6 m of rock over a 10.7 m high bore all along, 60 m of length, 48 m from junctions and the road's ends)."
	var parts: Array = []
	for b: Dictionary in bores:
		parts.append("%d m (road %.0f → %.0f m)" % [roundi(float(b["length"])), float(b["y0"]) - HeightField.SEA, float(b["y1"]) - HeightField.SEA])
	return "%d tunnel%s: %s. They show on the map (View > Map layers > Road tunnels) and the build bores them." % [bores.size(), "" if bores.size() == 1 else "s", "; ".join(parts)]


func refresh() -> void:
	if not doc.has_entity(road):
		return
	var e: Entity = doc.get_entity(road)
	var name_ := str(e.props.get("name", ""))
	var rc = map.layer("road_check")
	var model: RoadCheck = rc.model if rc != null and rc.get("model") != null else null
	var mine: Array = []
	if model != null:
		mine = model.bores.filter(func(b: Dictionary) -> bool: return str(b["road"]) == name_)
	_info.text = describe(str(e.props.get("terrain", "graded")), str(e.props.get("tunnels", "auto")), mine, model != null)
	_grade.visible = str(e.props.get("terrain", "graded")) == "follow"
	var refused: Dictionary = BoreLayer.refused_of(map)
	var bad := refused.has(name_) and str(e.props.get("tunnels", "auto")) != "off"
	_refused.visible = bad
	_off.visible = bad
	if bad:
		_refused.text = str(refused[name_])
