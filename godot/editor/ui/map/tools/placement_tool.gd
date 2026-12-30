class_name PlacementTool
extends MapTool
## Base of the two tools the Add palette starts: PlaceTool (one entity per click) and DrawCurveTool (a curve / border point by point).
## Holds what they share: the document, the kind and the browser's preset, the ground height lookup and ending (`end()` -> `finished` -> the
## ToolManager returns to Select). Esc / Enter / Backspace come from the Shortcuts rows place.*. UI-6: no text on the map (status() says it);
## the Assets panel gives the tool its sections (`sets`: what is placed, the Placement settings) and panel buttons (`buttons`).

signal added(id: String)
signal message(text: String)

var doc: Document
var kind := ""
var preset: Dictionary = {}  ## props from the model browser
var label := ""  ## what is placed, for the hint ("prop rock_boulder_03")
var build_dir := ""  ## the project's build directory (heights from its baked heightmap)
var project_dir := ""  ## PH: the open project's folder (sculpt tiles saved since the last build)
var sculpt: SculptGround  ## PH: the ground as sculpted now: the editor's shared ctx.ground (the palette sets it); own one in tests
var cursor := Vector2.ZERO  ## world X/Z under the mouse
var has_cursor := false
var _ended := false
var sets: Array = []  ## UI-6: SetRefs the Assets panel declares for this tool (shown under the Assets while it runs)
var buttons: Array = []  ## UI-6: action ids shown as buttons (Change model, Along curve..., At the game's crosshair)


## The right tool for a kind: a point kind is placed by clicks, a curve / border kind is drawn.
## `p_polygon`: a zone kind (audio / detail / wave area) drawn as an outline instead of placed as a circle.
static func make(p_doc: Document, p_kind: String, p_preset: Dictionary = {}, p_label: String = "", p_polygon: bool = false) -> PlacementTool:
	var poly := p_polygon and Placement.has_polygon_mode(p_kind)
	var t: PlacementTool = DrawCurveTool.new() if Placement.is_drawn(p_kind) or poly else PlaceTool.new()
	if poly:
		(t as DrawCurveTool).polygon = true
	t.doc = p_doc
	t.kind = Placement.kind_of(p_kind)  # (an entry of the list that is a ready-made form of a kind places that kind)
	t.preset = p_preset
	t.label = p_label if p_label != "" else Schemas.kind_label(p_kind)
	return t


## The tool that adds a kind: Bridge = two bank clicks (BridgeTool), else PlaceTool / DrawCurveTool (make).
static func for_kind(p_doc: Document, p_kind: String, p_preset: Dictionary, p_label: String, p_polygon: bool, p_ctx: EditorContext) -> PlacementTool:
	if p_kind == "bridge":
		return BridgeTool.create(p_doc, p_ctx)
	return PlaceTool.place(p_doc, p_kind, p_preset, p_label, p_polygon)


func activate(_map: MapView) -> void:
	_ended = false


func deactivate(_map: MapView) -> void:
	end()


## Ends the tool (Esc, Stop, a curve was added): the ToolManager returns to Select. Safe to call twice.
func end() -> void:
	if _ended:
		return
	_ended = true
	finished.emit()


## Ground height (m above sea, NAN unknown) at a world point: the sculpted ground where the layer has sculpt (PH: strokes
## not built yet included), else the baked heightmap of the layer that holds it.
func ground(w: Vector2) -> float:
	if sculpt == null:
		sculpt = SculptGround.new()
	if build_dir != "":
		sculpt.build_dir = build_dir
	if project_dir != "":
		sculpt.project_dir = project_dir
	var s: float = sculpt.height(doc, w)
	if not is_nan(s):
		return s
	var layer := Placement.layer_at(doc, w)
	var hf := HeightField.for_layer(doc, layer, build_dir) if layer != "" else null
	return hf.height(w) if hf != null else NAN


func cursor_shape() -> int:
	return Control.CURSOR_CROSS


func property_sets() -> Array:
	return sets


func panel_actions() -> Array:
	return buttons
