class_name WaterSection
extends VBoxContainer
## WB: the water box's Inspector section (InspectorSections, kind `water_box`): the build's ground check live (WaterCheck against
## the editor's ground: rim below the water, buried box, bed below the box bottom; or "ok" / "ground unknown") and the level
## buttons: **Pick level on map** (WaterLevelTool: click the ground, the water goes 0.5 m above it) and **Lower to the rim** (the
## surface 0.1 m under the lowest rim ground, so the water nowhere ends in mid-air). Each button = one undo step.

const RIM_MARGIN := 0.1

static var _probe: GroundProbe
static var _tools  # the map's ToolManager (null in a bare panel: no pick button)

var doc: Document
var box := ""
var _status: Label
var _pick: Button
var _lower: Button


## Registered once per editor (WaterLayer.install); a new install (another project / a test) replaces the probe and tools.
static func register_once(probe: GroundProbe) -> void:
	_probe = probe
	_tools = probe.ctx.tools if probe != null and probe.ctx != null else null
	if not InspectorSections.for_kind("water_box").has(WaterSection.build):
		InspectorSections.register("water_box", WaterSection.build)


static func build(_panel: Control, p_doc: Document, p_id: String) -> Control:
	var s := WaterSection.new()
	s.setup(p_doc, p_id)
	return s


func setup(p_doc: Document, p_id: String) -> void:
	doc = p_doc
	box = p_id
	add_theme_constant_override("separation", 4)
	var title := Label.new()
	title.text = "Water and ground"
	title.theme_type_variation = "TitleLabel"
	add_child(title)
	_status = Label.new()
	_status.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_status.custom_minimum_size.x = 200
	add_child(_status)
	var row := HFlowContainer.new()  # the two buttons side by side, one under the other in a narrow dock (together they were 267 px)
	_pick = Button.new()
	_pick.text = "Pick level on map"
	_pick.tooltip_text = "Then click the ground where the water should stand: the surface goes %.1f m above it (Esc = cancel)." % WaterCheck.LEVEL_ABOVE_GROUND
	DialogReason.set_greyed(_pick, "Needs the map's tools: use the Inspector in the main window" if _tools == null else "")
	_pick.pressed.connect(pick_level)
	row.add_child(_pick)
	_lower = Button.new()
	_lower.text = "Lower to the rim"
	_lower.tooltip_text = "Put the surface %.1f m under the lowest ground along the box's rim, so the water nowhere ends in mid-air." % RIM_MARGIN
	_lower.pressed.connect(lower_to_rim)
	row.add_child(_lower)
	add_child(row)
	refresh()


func _check() -> Dictionary:
	var ground := (func(w: Vector2) -> float: return _probe.height(w)) if _probe != null else (func(_w: Vector2) -> float: return NAN)
	return WaterCheck.check(doc, box, ground)


## The panel calls this whenever the box changes.
func refresh() -> void:
	if doc == null or not doc.has_entity(box):
		return
	var res := _check()
	var ws: Array = res["warnings"]
	DialogReason.set_greyed(_lower, "The ground under the box is unknown: build first" if is_nan(float(res["lowest"])) else (
		"The water already stands low enough" if float(res["low_share"]) <= 0.0 else ""))
	if not res["known"]:
		_status.text = "Ground unknown here (outside the island, or no build yet): the build checks it."
		_status.add_theme_color_override("font_color", EditorTheme.color("dim"))
	elif ws.is_empty():
		_status.text = "OK: the rim is above the water everywhere, the box reaches below the lake bed."
		_status.add_theme_color_override("font_color", EditorTheme.color("ok"))
	else:
		_status.text = "\n".join(ws.map(func(w: String) -> String: return w.trim_prefix(doc.display_name(box) + ": ")))
		_status.add_theme_color_override("font_color", EditorTheme.color("warn"))


func pick_level() -> void:
	if _tools != null and _tools.set_tool_by_id("water_level") and _tools.active is WaterLevelTool:
		(_tools.active as WaterLevelTool).target = box


func lower_to_rim() -> void:
	var res := _check()
	if is_nan(float(res["lowest"])):
		return
	doc.set_property(box, "pos", WaterCheck.level_pos(doc, box, float(res["lowest"]) - RIM_MARGIN - WaterCheck.LEVEL_ABOVE_GROUND), false)
	refresh()
