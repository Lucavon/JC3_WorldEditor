extends Button
## A stand-in special widget for the InspectorWidgets test: shows its value as text, a click "picks" 42.

signal edited(value)
var shown = null


func _init(_def: Dictionary) -> void:
	pressed.connect(func() -> void: edited.emit(42))


func set_value(v) -> void:
	shown = v
	text = str(v)
