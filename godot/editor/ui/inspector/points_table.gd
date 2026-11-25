class_name PointsTable
extends VBoxContainer
## A list of 3-part points (curve / border / path points) as a small table: a header with the count that folds the rows, one row per point
## (x / y / z spin boxes and a remove button) and "+ point". Used by PropEditor for `list` defs with `item_type: "vec3"`. Emits `edited(points)`
## with the whole list in the representation it was given (arrays or Vector3); keeps its rows when the model echoes its own edit.

signal edited(points: Array)

const MIN_POINTS := 2  # unless the def says `min_items`
const MAX_H := 220.0

var min_points := MIN_POINTS
var readonly := false
var head: Button
var grid: GridContainer
var spins: Array = []  # per point [x, y, z] SpinBoxes
var _scroll: ScrollContainer
var _add: Button
var _points: Array = []  # [[x, y, z], ...] as shown
var _array_mode := true
var _block := false


func _init() -> void:
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	head = Button.new()
	head.toggle_mode = true
	head.flat = true
	head.alignment = HORIZONTAL_ALIGNMENT_LEFT
	head.text = "▸ 0 points"
	head.tooltip_text = "The control points as a table: edit a number, remove a point (✕) or add one (+). Drag the points on the map as well."
	head.toggled.connect(func(on: bool) -> void:
		_scroll.visible = on
		_add.visible = on
		if on:
			_rebuild()
		head.text = _head_text())
	add_child(head)
	_scroll = ScrollContainer.new()
	_scroll.visible = false
	_scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	_scroll.custom_minimum_size.y = MAX_H
	add_child(_scroll)
	grid = GridContainer.new()
	grid.columns = 5
	grid.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_scroll.add_child(grid)
	_add = Button.new()
	_add.text = "+ point"
	_add.visible = false
	_add.tooltip_text = "Adds a point 10 m after the last one"
	_add.pressed.connect(add_point)
	add_child(_add)


static func _as_xyz(p) -> Array:
	if p is Vector3:
		return [p.x, p.y, p.z]
	if p is Array and p.size() == 3:
		return [float(p[0]), float(p[1]), float(p[2])]
	if p is Array and p.size() == 2:
		return [float(p[0]), 0.0, float(p[1])]
	return [0.0, 0.0, 0.0]


func _head_text() -> String:
	return "%s %d points" % ["▾" if head.button_pressed else "▸", _points.size()]


## Shows `v` (a list of [x, y, z] / Vector3); the same list as the table already holds changes nothing.
func set_points(v: Array) -> void:
	var pts: Array = v.map(func(p) -> Variant: return _as_xyz(p))
	_array_mode = not v.any(func(p) -> bool: return p is Vector3)
	if Schemas.same(pts, _points) and (not head.button_pressed or spins.size() == pts.size()):
		return  # the model echoes our own edit: keep the rows (and the focus) as they are
	_block = true
	_points = pts
	head.text = _head_text()
	if head.button_pressed:
		_rebuild()
	_block = false


## The points as shown, [[x, y, z], ...].
func points() -> Array:
	return _points.duplicate(true)


func spin(i: int, k: int) -> SpinBox:
	return spins[i][k]


func _out() -> Array:
	return _points.map(func(p: Array) -> Variant: return p.duplicate() if _array_mode else Vector3(p[0], p[1], p[2]))


func _rebuild() -> void:
	for c in grid.get_children():
		grid.remove_child(c)
		c.queue_free()
	spins = []
	for i in _points.size():
		var l := Label.new()
		l.text = str(i + 1)
		l.custom_minimum_size.x = 26
		grid.add_child(l)
		var row: Array = []
		for k in 3:
			var s := SpinBox.new()
			s.size_flags_horizontal = Control.SIZE_EXPAND_FILL
			s.step = 0.01
			s.min_value = -1.0e7
			s.max_value = 1.0e7
			s.prefix = "xyz"[k]
			s.custom_minimum_size.x = 0  # three of them must fit a narrow dock: no minimum width from the text box
			s.get_line_edit().custom_minimum_size.x = 0
			s.get_line_edit().expand_to_text_length = false
			s.set_value_no_signal(_points[i][k])
			s.value_changed.connect(_on_edited.bind(i, k))
			s.editable = not readonly
			grid.add_child(s)
			row.append(s)
		spins.append(row)
		var rm := Button.new()
		rm.text = "✕"
		rm.flat = true
		rm.tooltip_text = "Remove this point (at least %d stay)" % min_points
		DialogReason.set_greyed(rm, DialogReason.READ_ONLY if readonly else ("This shape needs at least %d points" % min_points if _points.size() <= min_points else ""))
		rm.pressed.connect(remove_point.bind(i))
		grid.add_child(rm)


func _on_edited(v: float, i: int, k: int) -> void:
	if _block or i >= _points.size():
		return
	_points[i][k] = v
	edited.emit(_out())


func remove_point(i: int) -> void:
	if _points.size() <= min_points or i >= _points.size() or readonly:
		return
	_points.remove_at(i)
	_rebuild()
	head.text = _head_text()
	edited.emit(_out())


## Appends a point 10 m after the last one.
func add_point() -> void:
	if readonly:
		return
	var last: Array = _points.back().duplicate() if not _points.is_empty() else [0.0, 0.0, 0.0]
	last[0] += 10.0
	_points.append(last)
	_rebuild()
	head.text = _head_text()
	edited.emit(_out())
