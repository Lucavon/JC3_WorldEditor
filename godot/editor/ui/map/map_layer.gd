class_name MapLayer
extends RefCounted
## One drawn / hit-testable layer of the map (backdrop, grid, polygons, entities, game, labels ...). MapView draws its layers in `z`
## order (low first) and asks them for a hit from the top (high z first); a layer never calls another layer. Layers that need to
## put text on the map queue it with `map.label_layer.queue(...)`; the label layer flushes it once, last.

var id := ""
var z := 0
var visible := true
var _again := false


## A redraw of the map in the NEXT frame, for a layer that works in budgets (BrushLayer's relief, the lake checks). `queue_redraw.call_deferred()`
## from inside a draw is no help: the message queue runs what is queued while it flushes, so the "next" draw followed at once and a layer
## with 2,000 tiles to shade did all of them in one frame.
func redraw_next_frame(map: MapView) -> void:
	if _again or not map.is_inside_tree():
		return
	_again = true
	map.get_tree().process_frame.connect(_redraw_now.bind(map), CONNECT_ONE_SHOT)


func _redraw_now(map: MapView) -> void:
	_again = false
	if is_instance_valid(map):  # the map may be gone by the next frame (a project reopened, a test)
		map.queue_redraw()


func draw(_map: MapView) -> void:
	pass


## The id of the entity this layer finds at a screen point ("" = none). The topmost layer with a hit wins.
func pick(_map: MapView, _screen: Vector2) -> String:
	return ""


## Optional (VE), three steps for things a layer draws that are not entities yet (the vanilla layer: game objects). The Select
## tool asks the visible layers from the top on a plain press that hit no entity:
## hit(): is something of this layer under the point? Its short name (the drag's undo label "Move <name>"), "" = no. Pure.
func hit(_map: MapView, _screen: Vector2) -> String:
	return ""


## describe(): the press was a click (released without a drag): say what is there (status bar, the layer's own buttons).
## NEVER changes the document. Returns the text ("" = nothing here).
func describe(_map: MapView, _screen: Vector2) -> String:
	return ""


## activate(): the press became a drag (past the tool's threshold): turn the thing into an entity, which the same drag then moves.
## Called inside the drag's interaction, so making it and moving it are one undo step. Returns that entity's id (an existing one
## is reused); "" = nothing here (no change made).
func activate(_map: MapView, _screen: Vector2) -> String:
	return ""


## Non-empty = an on / off item in View > Map layers.
func toggle_label() -> String:
	return ""
