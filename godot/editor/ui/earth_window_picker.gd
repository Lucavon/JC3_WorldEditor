class_name EarthWindowPicker
extends Control
## W5 item 4: the map of an Earth window's cells (Europe: 16 x 16 cells of 4,096 m on the 65 km world) in the New Earth project dialog. Click = a block of the
## current size around that cell, drag = draw the block, `set_world_point` = centre it on a place. The backdrop is the generated relief preview when the Earth
## data has one (build/earth/<profile>/preview/hillshade_window_32m.png), else flat; the cities of the place index are marked so a block can be put on London.

signal selection_changed(from_drag: bool)

const PREVIEW := "preview/hillshade_window_32m.png"

var grid := 16  ## cells per side
var world := Rect2(-27648, -39936, 65536, 65536)
var cell := Vector2i(4, 9)  ## the block's first cell (column, row)
var cells := Vector2i(2, 2)  ## the block's size in cells
var interactive := true  ## false while the whole window is chosen: the block is the whole map and a click changes nothing
var marks: Array = []  ## [{name, pos: Vector2 world}]: places drawn as dots with their names
var _tex: Texture2D
var _drag_from := Vector2i(-1, -1)


func _init() -> void:
	custom_minimum_size = Vector2(300, 300)
	focus_mode = Control.FOCUS_CLICK
	mouse_default_cursor_shape = Control.CURSOR_POINTING_HAND


## Loads the relief preview of an Earth profile folder (no preview = a flat map).
func load_preview(profile_dir: String) -> bool:
	var f := profile_dir.path_join(PREVIEW)
	if not FileAccess.file_exists(f):
		_tex = null
		return false
	var img := Image.load_from_file(f)
	if img == null or img.is_empty():
		_tex = null
		return false
	img.resize(768, 768, Image.INTERPOLATE_BILINEAR)
	_tex = ImageTexture.create_from_image(img)
	queue_redraw()
	return true


func square() -> Rect2:
	var s := minf(size.x, size.y)
	return Rect2((size - Vector2(s, s)) * 0.5, Vector2(s, s))


## The cell under a control position (clamped to the grid).
func cell_at(p: Vector2) -> Vector2i:
	var sq := square()
	var u := (p - sq.position) / sq.size
	return Vector2i(clampi(floori(u.x * grid), 0, grid - 1), clampi(floori(u.y * grid), 0, grid - 1))


## "cx,cz,nx,nz" for new_earth.py.
func spec() -> String:
	return "%d,%d,%d,%d" % [cell.x, cell.y, cells.x, cells.y]


## The block's world rectangle.
func block_rect() -> Rect2:
	var cs := world.size.x / float(grid)
	return Rect2(world.position + Vector2(cell) * cs, Vector2(cells) * cs)


func set_block(first: Vector2i, size_cells: Vector2i, from_drag := false) -> void:
	cells = Vector2i(clampi(size_cells.x, 1, grid), clampi(size_cells.y, 1, grid))
	cell = Vector2i(clampi(first.x, 0, grid - cells.x), clampi(first.y, 0, grid - cells.y))
	queue_redraw()
	selection_changed.emit(from_drag)


## Puts a block of the current size around a world point (a place found by name).
func set_world_point(w: Vector2) -> void:
	var cs := world.size.x / float(grid)
	var c := Vector2i(floori((w.x - world.position.x) / cs), floori((w.y - world.position.y) / cs))
	set_block(c - Vector2i((cells.x - 1) / 2, (cells.y - 1) / 2), cells)


func _gui_input(event: InputEvent) -> void:
	if not interactive:
		return
	if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_LEFT:
		if event.pressed:
			_drag_from = cell_at(event.position)
			grab_focus()
		else:
			if _drag_from == cell_at(event.position):  # a click: the block of the current size around it
				var c := _drag_from
				set_block(c - Vector2i((cells.x - 1) / 2, (cells.y - 1) / 2), cells)
			_drag_from = Vector2i(-1, -1)
	elif event is InputEventMouseMotion and _drag_from.x >= 0:
		var c := cell_at(event.position)
		if c != _drag_from:
			var a := Vector2i(mini(_drag_from.x, c.x), mini(_drag_from.y, c.y))
			var b := Vector2i(maxi(_drag_from.x, c.x), maxi(_drag_from.y, c.y))
			set_block(a, b - a + Vector2i(1, 1), true)


func _draw() -> void:
	var sq := square()
	if _tex != null:
		draw_texture_rect(_tex, sq, false)
	else:
		draw_rect(sq, EditorTheme.color("panel"))
	var line := EditorTheme.color("border")
	for i in grid + 1:
		var t := float(i) / float(grid)
		draw_line(sq.position + Vector2(t * sq.size.x, 0), sq.position + Vector2(t * sq.size.x, sq.size.y), line, 1.0)
		draw_line(sq.position + Vector2(0, t * sq.size.y), sq.position + Vector2(sq.size.x, t * sq.size.y), line, 1.0)
	var cs := sq.size / float(grid)
	var r := Rect2(sq.position + Vector2(cell) * cs, Vector2(cells) * cs)
	draw_rect(r, EditorTheme.color("accent", 0.35))
	draw_rect(r, EditorTheme.color("accent"), false, 2.0)
	var font := get_theme_default_font()
	for m: Dictionary in marks:
		var u := ((m["pos"] as Vector2) - world.position) / world.size
		var p := sq.position + u * sq.size
		draw_circle(p, 3.0, EditorTheme.color("text"))
		draw_string(font, p + Vector2(5, -4), str(m["name"]), HORIZONTAL_ALIGNMENT_LEFT, -1, 12, EditorTheme.color("text"))
