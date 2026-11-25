class_name GamePreviewLayer
extends MapLayer
## GZ: the transient preview of a running in-game gizmo drag (GameSelection.preview): a ghost marker and the live X / Y / Z where the
## game has the object. The document is not touched until the drag ends (then ONE undo step).

const COLOUR := Color("4fd8ff")

var _gs: GameSelection


func _init(gs: GameSelection) -> void:
	id = "game_preview"
	z = 62
	_gs = gs


func draw(map: MapView) -> void:
	if _gs.preview.is_empty():
		return
	var font := ThemeDB.fallback_font
	for eid: String in _gs.preview:
		var w: Vector3 = _gs.preview[eid]["world"]
		var p := map.world_to_screen(Vector2(w.x, w.z))
		if map.doc.has_entity(eid):
			map.draw_line(map.world_to_screen(map.doc.world_pos(eid)), p, Color(COLOUR, 0.5), 1.0)
		map.draw_arc(p, 8.0, 0.0, TAU, 20, COLOUR, 2.0)
		map.draw_circle(p, 3.0, COLOUR)
		map.draw_string(font, p + Vector2(11, -8), "%s  %.1f %.1f %.1f" % [map.doc.display_name(eid), w.x, w.y, w.z], HORIZONTAL_ALIGNMENT_LEFT, -1, 11, COLOUR)
