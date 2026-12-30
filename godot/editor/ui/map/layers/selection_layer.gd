class_name SelectionLayer
extends MapLayer
## What belongs to the selection but not to an entity: the yaw ring and height handle of a single selection (MapGizmos), the point
## handles of a selected border (ShapeHandles) and the "N selected" count.


func _init() -> void:
	id = "selection"
	z = 50


func draw(map: MapView) -> void:
	var sel := map.selection
	map.handles.draw(map)
	map.boxes.draw(map)
	if sel.size() <= 1 or not map.gizmos.group_members().is_empty():  # SN: with several selected, the group ring (a lone ring only for one)
		map.gizmos.draw(map)
	if sel.size() > 1:
		map.draw_string(ThemeDB.fallback_font, Vector2(8, 18), "%d selected" % sel.size(), HORIZONTAL_ALIGNMENT_LEFT, -1, 12, Color("60e0ff"))
