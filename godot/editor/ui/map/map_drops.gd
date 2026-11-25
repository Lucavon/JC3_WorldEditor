class_name MapDrops
extends RefCounted
## The map's drop handlers (moved out of MapView, UI-1b): Godot gives a Control ONE drop target, so features that accept drops on the map
## register a pair here; the first handler whose can_drop says yes gets the drop.

var _handlers: Array = []  ## [{can: Callable, drop: Callable}] in registration order


func add(can_drop: Callable, drop: Callable) -> void:
	_handlers.append({"can": can_drop, "drop": drop})


func remove(drop: Callable) -> void:
	_handlers = _handlers.filter(func(h: Dictionary) -> bool: return h["drop"] != drop)


## The drop Callable of the first handler that accepts (an invalid Callable = none).
func handler_for(at_position: Vector2, data: Variant) -> Callable:
	for h: Dictionary in _handlers:
		if (h["can"] as Callable).is_valid() and (h["can"] as Callable).call(at_position, data):
			return h["drop"]
	return Callable()
