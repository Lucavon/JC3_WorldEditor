class_name WorldLayer
extends MapLayer
## The map's background: the empty canvas and the world rectangle (the project's `world`: 32 km without one), under the backdrop.


func _init() -> void:
	id = "world"
	z = 0


func draw(map: MapView) -> void:
	map.draw_rect(Rect2(Vector2.ZERO, map.size), Color("14181c"))
	var tl := map.world_to_screen(map.world.rect.position)
	map.draw_rect(Rect2(tl, map.world.rect.size * map.scale_px), Color("1f2a33"))
