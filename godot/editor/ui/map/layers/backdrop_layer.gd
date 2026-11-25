class_name BackdropLayer
extends MapLayer
## E2 backdrop (PDA map, island hillshade, vanilla roads / places) as a layer. The MapBackdrop node keeps its class, its toggle bar and
## its own persistence; this layer only calls its draw.


func _init() -> void:
	id = "backdrop"
	z = 5


func draw(map: MapView) -> void:
	if map.backdrop != null:
		map.backdrop.draw_below(map)
