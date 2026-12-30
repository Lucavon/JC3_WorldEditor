class_name WaterLevelTool
extends MapTool
## WB: "set the water level here". Started for a water box (its Inspector section's **Pick level on map**, or `start()`): the
## cursor shows the ground height; a click puts the box's surface WaterCheck.LEVEL_ABOVE_GROUND over the ground there (one
## undo step: the box's pos height only) and returns to Select. Esc = cancel. Where the ground is unknown (outside the island,
## no build or export yet) the click says so and changes nothing.

var probe: GroundProbe
var target := ""  ## the water box whose level the click sets
var last_info := ""  ## the last outcome (tests, the hint)
var _cursor := Vector2.ZERO
var _has_cursor := false


func _init(p_probe: GroundProbe = null) -> void:
	id = "water_level"
	probe = p_probe


## Makes this the map's tool for water box `box_id`.
func start(tools, box_id: String) -> void:
	target = box_id
	last_info = ""
	tools.set_tool(self)


func activate(map: MapView) -> void:
	_has_cursor = false
	map.queue_redraw()


func deactivate(map: MapView) -> void:
	_has_cursor = false
	map.queue_redraw()


func hint() -> String:
	return "Water level: click the ground where the water should stand (it goes %.1f m above it), Esc = cancel" % WaterCheck.LEVEL_ABOVE_GROUND


func cursor_shape() -> int:
	return Control.CURSOR_CROSS


func input(map: MapView, event: InputEvent) -> bool:
	if event is InputEventMouseMotion:
		_cursor = map.screen_to_world(event.position)
		_has_cursor = true
		map.queue_redraw()
		return false
	if event is InputEventKey and event.pressed and event.keycode == KEY_ESCAPE:
		finished.emit()
		return true
	if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_LEFT and event.pressed:
		apply(map.doc, map.screen_to_world(event.position))
		finished.emit()
		return true
	return false


## Sets the target's level from the ground at w. True when it changed the box.
func apply(doc: Document, w: Vector2) -> bool:
	if target == "" or not doc.has_entity(target) or doc.get_entity(target).kind != "water_box":
		last_info = "No water box selected."
		return false
	var g := probe.height(w) if probe != null else NAN
	if is_nan(g):
		last_info = "The ground there is unknown (outside the island, or no build yet): the level stays."
		return false
	last_info = "%s: water at %.1f m (ground %.1f m + %.1f m)." % [doc.display_name(target),
		g + WaterCheck.LEVEL_ABOVE_GROUND - HeightField.SEA, g - HeightField.SEA, WaterCheck.LEVEL_ABOVE_GROUND]
	doc.begin_interaction("Set the water level of %s" % doc.display_name(target))
	WaterFit.set_level(doc, WaterFit.lake_of(doc, target), g + WaterCheck.LEVEL_ABOVE_GROUND)
	WaterFit.refit(doc, target, probe.heights)
	doc.end_interaction()
	return true


func draw(map: MapView) -> void:
	if not _has_cursor or probe == null:
		return
	map.draw_circle(map.world_to_screen(_cursor), 4.0, Color(0.45, 0.75, 1.0))  # map colour (the value is the readout: no text on the map)


# --- the declaration (UI-3) --------------------------------------------------------------------------------------

func title() -> String:
	return "Water level"


func icon() -> String:
	return "tool_water"


func help() -> String:
	return "Click the ground where the water should stand."


func key_hints(_mods: Dictionary) -> Array:
	return [["Click", "set the level"], ["Esc", "cancel"]]


func status() -> String:
	return hint()


## UI-6: what a click here would set, in the status bar's readout (instead of text drawn at the cursor).
func readout(w: Vector2) -> String:
	var g := probe.height(w) if probe != null else NAN
	return ("ground %.1f m → water %.1f m" % [g - HeightField.SEA, g - HeightField.SEA + WaterCheck.LEVEL_ABOVE_GROUND]) if not is_nan(g) else "ground unknown"
