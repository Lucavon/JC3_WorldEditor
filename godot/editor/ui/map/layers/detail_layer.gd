class_name DetailLayer
extends MapLayer
## The detail map (F7/F8): one translucent rectangle per unit of the selected dial (what the last build resolved per terrain patch /
## navmesh tile), value text when the unit is big on screen. `data` comes from the last build's manifest; `dial` "" = off.

var data: DetailMap
var dial := ""


func _init() -> void:
	id = "detail"
	z = 20


func draw(map: MapView) -> void:
	if data == null or dial == "":
		return
	var font := ThemeDB.fallback_font
	var view := Rect2(Vector2.ZERO, map.size)
	for c: Dictionary in data.cells(dial):
		var r: Rect2 = c["rect"]
		var sr := Rect2(map.world_to_screen(r.position), r.size * map.scale_px)
		if not view.intersects(sr):
			continue
		var col: Color = data.colour(dial, c["value"])
		map.draw_rect(sr, Color(col, 0.28))
		map.draw_rect(sr, Color(col, 0.7), false, 1.0)
		if sr.size.x > 40:
			map.draw_string(font, sr.position + Vector2(4, 13), str(c["value"]), HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color(1, 1, 1, 0.8))
	# UI-1b: the dial's name and values are in the Layers ▾ legend, not a line drawn at the map's bottom
