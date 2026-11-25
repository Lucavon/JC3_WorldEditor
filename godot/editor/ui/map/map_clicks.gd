class_name MapClicks
extends RefCounted
## UI-1b: tells a right click from a right drag on the map (UE's viewport rule: press and release without moving CONTEXT_DRAG_PX opens the
## context menu, a drag pans), and closes popups a click on the map should close. MapView feeds it its mouse events.

const CONTEXT_DRAG_PX := 4.0

var _press := Vector2.ZERO
var _moved := 0.0
var _down := false


## Feed every mouse event while the map handles it; true on the release that ends a right click.
func feed(event: InputEvent) -> bool:
	if event is InputEventMouseMotion and _down:
		_moved += (event as InputEventMouseMotion).relative.length()
	elif event is InputEventMouseButton and (event as InputEventMouseButton).button_index == MOUSE_BUTTON_RIGHT:
		if event.pressed:
			_down = true
			_press = event.position
			_moved = 0.0
		elif _down:
			_down = false
			return _moved < CONTEXT_DRAG_PX and event.position.distance_to(_press) < CONTEXT_DRAG_PX
	return false


## Hides every open PopupMenu (a click on the map is "outside" for them, but an embedded popup could stay up).
static func close_popups(node: Node) -> void:
	var root_node := node.get_tree().root if node.is_inside_tree() else null
	if root_node == null:
		return
	for p in root_node.find_children("*", "PopupMenu", true, false):
		if (p as PopupMenu).visible:
			(p as PopupMenu).hide()
