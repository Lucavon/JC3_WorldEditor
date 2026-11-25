class_name CallbackProps
extends PropertySource
## UI-5: a small non-document source whose values a feature reads and writes through two Callables (session state that is not a tool
## setting: the selected paint layer, the selected scatter set, read-only notes). `getter(name) -> value`, `setter(name, value)`; the
## feature calls `notify()` when the state changed outside the panel. No undo (what the setter does to the document is its own command).

var id := ""
var label := ""
var defs: Array = []
var getter := Callable()
var setter := Callable()


func _init(p_id: String, p_label: String, p_defs: Array, p_getter: Callable, p_setter: Callable = Callable()) -> void:
	id = p_id
	label = p_label
	defs = p_defs
	getter = p_getter
	setter = p_setter


func title() -> String:
	return label


func is_document() -> bool:
	return false


func schema() -> Array:
	return defs


func get_value(name: String):
	return getter.call(name) if getter.is_valid() else null


func apply(name: String, value) -> void:
	if setter.is_valid():
		setter.call(name, value)
	changed.emit([name])


## The state changed outside the panel (a stroke, a pick, undo): every view re-reads it.
func notify() -> void:
	changed.emit([])
