class_name GridLayer
extends MapLayer
## Metre grid (adaptive step), the 4096 m game cells with their indices, the world axes, the world outline and the north arrow. All of it
## is inside the project's world rectangle (MapView.world: the 32 km square without a `world`, 65 km for Europe); cell indices count from
## its south-west corner.


func _init() -> void:
	id = "grid"
	z = 10


func toggle_label() -> String:
	return "Grid and cells"


func draw(map: MapView) -> void:
	_draw_grid(map)
	map.draw_rect(Rect2(map.world_to_screen(map.world.rect.position), map.world.rect.size * map.scale_px), Color("6a8aa8"), false, 2.0)
	# UI-1b: the compass "N ↑" is the viewport header's last item, not text drawn on the map


static func grid_step(scale_px: float) -> float:
	var min_world := 50.0 / scale_px
	var step := 1.0
	while step < min_world:
		for m in [2.0, 5.0, 10.0]:
			if step * m >= min_world:
				return step * m
		step *= 10.0
	return step


## The game-cell lines of a world rectangle: {x: X of each vertical line, z: Z of each horizontal one}, both ends included (9 + 9 for
## the 32 km world, 17 + 17 for Europe).
static func cell_lines(rect: Rect2) -> Dictionary:
	var n := Vector2i(roundi(rect.size.x / MapView.CELL), roundi(rect.size.y / MapView.CELL))
	var xs := PackedFloat32Array()
	var zs := PackedFloat32Array()
	for i in n.x + 1:
		xs.append(rect.position.x + i * MapView.CELL)
	for j in n.y + 1:
		zs.append(rect.position.y + j * MapView.CELL)
	return {"x": xs, "z": zs}


func _draw_grid(map: MapView) -> void:
	var lo := map.world.rect.position
	var hi := map.world.rect.end
	var step := grid_step(map.scale_px)
	var a := map.screen_to_world(Vector2.ZERO).clamp(lo, hi)
	var b := map.screen_to_world(map.size).clamp(lo, hi)
	var minor := Color(1, 1, 1, 0.07)
	var font := ThemeDB.fallback_font
	var x := floorf(a.x / step) * step
	while x <= b.x:
		var sx := map.world_to_screen(Vector2(x, 0)).x
		map.draw_line(Vector2(sx, map.world_to_screen(Vector2(0, a.y)).y), Vector2(sx, map.world_to_screen(Vector2(0, b.y)).y), minor)
		x += step
	var z_ := floorf(a.y / step) * step
	while z_ <= b.y:
		var sz := map.world_to_screen(Vector2(0, z_)).y
		map.draw_line(Vector2(map.world_to_screen(Vector2(a.x, 0)).x, sz), Vector2(map.world_to_screen(Vector2(b.x, 0)).x, sz), minor)
		z_ += step
	# game cells (4096 m), always shown, with their lower-left-origin indices
	var cell := Color(0.55, 0.7, 0.9, 0.35)
	var n := map.world.cells()
	var lines := cell_lines(map.world.rect)
	for cx: float in lines["x"]:
		map.draw_line(map.world_to_screen(Vector2(cx, lo.y)), map.world_to_screen(Vector2(cx, hi.y)), cell)
	for cz: float in lines["z"]:
		map.draw_line(map.world_to_screen(Vector2(lo.x, cz)), map.world_to_screen(Vector2(hi.x, cz)), cell)
	if MapView.CELL * map.scale_px > 60.0:
		var shown := Rect2(Vector2(-80, -30), map.size + Vector2(160, 60))  # only the indices that are on screen (16 x 16 of them at 65 km)
		for ix in n.x:
			for iz in n.y:
				var o := map.world_to_screen(lo + Vector2(ix, iz) * MapView.CELL) + Vector2(4, 14)
				if shown.has_point(o):
					map.draw_string(font, o, "x%d z%d" % [ix, iz], HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color(0.6, 0.75, 0.9, 0.5))
	# the world axes (when the origin is inside the world)
	if lo.x <= 0.0 and hi.x >= 0.0:
		map.draw_line(map.world_to_screen(Vector2(0, lo.y)), map.world_to_screen(Vector2(0, hi.y)), Color(0.9, 0.5, 0.5, 0.25))
	if lo.y <= 0.0 and hi.y >= 0.0:
		map.draw_line(map.world_to_screen(Vector2(lo.x, 0)), map.world_to_screen(Vector2(hi.x, 0)), Color(0.5, 0.9, 0.5, 0.25))
