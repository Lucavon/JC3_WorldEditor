extends VBoxContainer
## CP: the island layer's `origin` row (schema widget "cell_picker", registered with InspectorWidgets by BrushPanel.install): the
## X / Z of the island's south-west corner in whole 4096 m cells (one row of two boxes), and **Map…** (CellPicker: pick the cell on the
## world map) as a full-width button under them: three controls in one row were 300 px wide, which pushed the docked Inspector (260 px at
## 1280 x 720) into a horizontal scroll and cut Map… off (ui-guidelines §7: no horizontal scroll in docks).
## InspectorWidgets contract: _init(def), signal edited(value) for user changes only, set_value(v) without a signal, set_enabled.

signal edited(value)

var def: Dictionary
var _spins: Array = []
var _map: Button
var _current = [0, 0]
var _block := false
var _enabled := true
var _map_world_ok := true  ## false in a project with its own world: the picker only knows the vanilla grid
const _MAP_TIP := "Pick the island's place on the world map (whole 4 km cells; islands already there are shown)."


func _init(p_def: Dictionary) -> void:
	def = p_def
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	var row := HBoxContainer.new()
	row.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	add_child(row)
	for i in 2:
		var s := SpinBox.new()
		s.min_value = float(def.get("min", -16384))
		s.max_value = float(def.get("max", 12288))
		s.step = float(def.get("step", 4096))
		s.prefix = "xz"[i]
		s.suffix = "m"
		s.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		s.custom_minimum_size.x = 40
		s.value_changed.connect(func(_v: float) -> void:
			if not _block:
				_emit(Vector2(_spins[0].value, _spins[1].value)))
		row.add_child(s)
		_spins.append(s)
	_map = CellPicker.button(self)
	_map.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	add_child(_map)


## The model's value ([x, z] or Vector2); no signal.
func set_value(v) -> void:
	_current = v
	var o := Document.xz(v if v != null else [0, 0])
	_fit_range()
	_block = true
	_spins[0].value = o.x
	_spins[1].value = o.y
	_block = false


func set_enabled(on: bool) -> void:
	_enabled = on
	for s: SpinBox in _spins:
		s.editable = on
	DialogReason.set_greyed(_map, _map_reason())


func _map_reason() -> String:
	if not _map_world_ok:
		return "The world map shows the vanilla 32 km world only. This project has its own world: type the cell's X and Z here."
	return "" if _enabled else DialogReason.READ_ONLY


## The boxes' range. A project with its own `world` (Europe: origin (-27648, -39936)) counts its cells from the world's corner, so the
## boxes start there (a box that counts from -65536 would round -27648 to -28672); without one the schema's range stays.
func _fit_range() -> void:
	var w := WorldBounds.of_doc(CellPicker.ctx.doc if CellPicker.ctx != null else null)
	var lo := Vector2(float(def.get("min", -16384)), float(def.get("min", -16384)))
	var hi := Vector2(float(def.get("max", 12288)), float(def.get("max", 12288)))
	if not w.is_vanilla():
		lo = w.origin_range().position
		hi = w.origin_range().end
	for i in 2:
		_spins[i].min_value = lo[i]
		_spins[i].max_value = hi[i]
	_map_world_ok = w.is_vanilla()
	DialogReason.set_greyed(_map, _map_reason(), _MAP_TIP)


## A new origin (from the boxes or the map), in the representation the model holds.
func _emit(o: Vector2) -> void:
	var v = o if _current is Vector2 else [o.x, o.y]
	_current = v
	set_value(v)
	edited.emit(v)
