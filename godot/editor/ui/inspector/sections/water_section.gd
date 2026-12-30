class_name WaterSection
extends VBoxContainer
## WB: the water box's Inspector section (InspectorSections, kind `water_box`): the build's ground check live (WaterCheck against
## the editor's ground: rim below the water, buried box, bed below the box bottom; or "ok" / "ground unknown") and the level
## buttons: **Pick level on map** (WaterLevelTool: click the ground, the water goes 0.5 m above it) and **Lower to the rim** (the
## surface 0.1 m under the lowest rim ground, so the water nowhere ends in mid-air). **Fit to the basin** gives the lake the shape of the
## hollow it lies in, with as many boxes as that takes (WaterFit); **Set level in 3D** shows it in the 3D view, where the level is a
## handle. A level always goes for the whole lake (the boxes joined to this one). Each button = one undo step.

const RIM_MARGIN := 0.1

static var _probe: GroundProbe
static var _tools  # the map's ToolManager (null in a bare panel: no pick button)

var doc: Document
var box := ""
var _status: Label
var _pick: Button
var _stale := false  ## another box changed: refresh() comes at the end of this frame
var _lower: Button
var _fit: Button
var _in_3d: Button
var _said: Label  ## what the last button did, or why it did nothing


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
	var row := HFlowContainer.new()  # the buttons side by side, one under the other in a narrow dock
	_fit = Button.new()
	_fit.text = "Fit to the basin"
	_fit.tooltip_text = "Give the water the shape of the hollow it lies in, at this level. A lake that is not a rectangle gets several boxes. Its shape follows when you change the level."
	_fit.pressed.connect(fit_to_basin)
	row.add_child(_fit)
	_in_3d = Button.new()
	_in_3d.text = "Set level in 3D"
	_in_3d.tooltip_text = "Show this water in the 3D view and drag the arrow on it up or down."
	DialogReason.set_greyed(_in_3d, "" if _shell() != null else "Needs the main window")
	_in_3d.pressed.connect(show_in_3d)
	row.add_child(_in_3d)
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
	_said = Label.new()
	_said.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_said.custom_minimum_size.x = 200
	_said.visible = false
	add_child(_said)
	doc.bus.entity_added.connect(_on_other_box)
	doc.bus.entity_removed.connect(_on_other_box)
	doc.bus.entity_changed.connect(_on_other_changed)
	refresh()


func _on_other_changed(id: String, _props: Array) -> void:
	if id != box:
		_on_other_box(id)


## Another box came, went or changed: the rim it shares with this one may be open or closed now. Looked at once, when all is done.
func _on_other_box(id: String) -> void:
	var e: Entity = doc.get_entity(id)
	if _stale or (e != null and e.kind != "water_box"):
		return
	_stale = true
	_refresh_stale.call_deferred()


func _refresh_stale() -> void:
	_stale = false
	refresh()


func _check(id := box) -> Dictionary:
	var ground := (func(w: Vector2) -> float: return _probe.height(w)) if _probe != null else (func(_w: Vector2) -> float: return NAN)
	return WaterCheck.check(doc, id, ground)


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
	var lake := WaterFit.lake_of(doc, box)
	var low := INF
	for b: String in lake:
		var l := float(_check(b)["lowest"])
		low = low if is_nan(l) else minf(low, l)
	if low == INF:
		return
	doc.begin_interaction("Lower %s to the rim" % doc.display_name(box))
	WaterFit.set_level(doc, lake, low - RIM_MARGIN)
	doc.end_interaction()
	refresh()


func fit_to_basin() -> void:
	if _probe == null:
		return
	doc.begin_interaction("Fit %s to the basin" % doc.display_name(box))
	doc.set_property(box, "fit", true)
	var res := WaterFit.refit(doc, box, _probe.heights)
	if res["ok"]:
		doc.end_interaction()
	else:
		doc.cancel_interaction()  # nothing changed: no undo step
	_said.text = WaterFit.describe(res) + ("" if res["ok"] else ". The box stays as it was.")
	_said.visible = true
	refresh()


static func _shell() -> Shell:
	return _probe.ctx.shell as Shell if _probe != null and _probe.ctx != null else null


func show_in_3d() -> void:
	var sh := _shell()
	if sh == null:
		return
	if _probe.ctx.selection != null:
		_probe.ctx.selection.set_single(box)
	sh.show_centre(View3D.ID)
	_probe.ctx.actions.run("view3d.frame_selection")
