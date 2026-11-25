extends HBoxContainer
## UI-5: the `scatter_set` widget of the Scatter tools (plan §5.3; InspectorWidgets contract): which scatter set the brush paints into
## (a combo of the sets) and New set. The value is the set's id. Empty state: "No scatter set yet" + New set. The def carries the
## feature's callbacks: `sets` () -> [[id, name]], `new_set` () -> id ("" = refused: the feature posts why).

signal edited(value)

var def: Dictionary
var pick: OptionButton
var empty: Label
var _value := ""


func _init(p_def: Dictionary) -> void:
	def = p_def
	name = "scatter_set"
	empty = Label.new()
	empty.text = "No scatter set yet"
	empty.theme_type_variation = "DimLabel"
	add_child(empty)
	pick = OptionButton.new()
	pick.fit_to_longest_item = false
	pick.clip_text = true
	pick.custom_minimum_size.x = 80
	pick.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	pick.tooltip_text = "The scatter set the brush paints into (a group: its members move, copy and delete with it)"
	pick.item_selected.connect(func(i: int) -> void:
		_value = str(pick.get_item_metadata(i))
		edited.emit(_value))
	add_child(pick)
	var nb := Button.new()
	nb.text = "New set"
	nb.icon = EditorIcons.icon("add", EditorIcons.SIZE_SMALL)
	nb.tooltip_text = "A new scatter set at the map's centre, with the model last picked in Objects mode's Models"
	nb.pressed.connect(func() -> void:
		var cb: Callable = def.get("new_set", Callable())
		var id := str(cb.call()) if cb.is_valid() else ""
		if id != "":
			_value = id
			edited.emit(id)
		refresh())
	add_child(nb)
	refresh()


func set_value(v) -> void:
	_value = str(v) if v != null else ""
	refresh()


func refresh() -> void:
	pick.clear()
	var cb: Callable = def.get("sets", Callable())
	var sets: Array = cb.call() if cb.is_valid() else []
	for s: Array in sets:
		pick.add_item(str(s[1]))
		pick.set_item_metadata(pick.item_count - 1, s[0])
		if s[0] == _value:
			pick.select(pick.item_count - 1)
	pick.visible = not sets.is_empty()
	empty.visible = sets.is_empty()
