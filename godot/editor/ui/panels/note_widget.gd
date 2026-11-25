extends Label
## UI-5: the `note` widget (InspectorWidgets contract): a read-only text row that wraps (a computed estimate, "grows up close"), dim.
## Its value is the text; it never emits `edited`.

signal edited(value)


func _init(_def: Dictionary) -> void:
	autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	custom_minimum_size.x = 120
	theme_type_variation = "DimLabel"
	mouse_filter = Control.MOUSE_FILTER_PASS


func set_value(v) -> void:
	text = str(v) if v != null else ""
	tooltip_text = text
