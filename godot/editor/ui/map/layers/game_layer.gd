class_name GameLayer
extends MapLayer
## L1d: the game camera wedge and Rico (GameOverlay owns the data and its bar; this layer calls its draw).


func _init() -> void:
	id = "game"
	z = 60


func toggle_label() -> String:
	return "Game camera and player"


func draw(map: MapView) -> void:
	if map.game_overlay != null:
		map.game_overlay.draw_over(map)
