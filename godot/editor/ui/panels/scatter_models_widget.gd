extends VBoxContainer
## UI-5: the `scatter_models` widget of a scatter set (plan §5.6; InspectorWidgets contract): the set's models with their weights (each
## member is one of them, picked by weight), Add picked model (the one last picked in Objects mode's Models), Remove and the selected
## model's weight. The value is the list [{asset, weight}]; every change emits the whole new list (the source makes it one undo step).
## The def carries `recent_model` () -> asset path ("" = none picked yet) and `post` (level, text).

signal edited(value)

var def: Dictionary
var list: ItemList
var weight: SpinBox
var empty: Label
var _value: Array = []
var _quiet := false


func _init(p_def: Dictionary) -> void:
	def = p_def
	name = "scatter_models"
	add_theme_constant_override("separation", 4)
	empty = Label.new()
	empty.text = "No models yet: pick a rock or bush in Objects > Models, then Add picked model."
	empty.theme_type_variation = "DimLabel"
	empty.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	empty.custom_minimum_size.x = 120
	add_child(empty)
	list = ItemList.new()
	list.custom_minimum_size.y = 80
	list.tooltip_text = "The set's models: each member is one of them, picked by weight"
	list.item_selected.connect(func(i: int) -> void:
		_quiet = true
		weight.value = float((_value[i] as Dictionary).get("weight", 1.0)) if _value[i] is Dictionary else 1.0
		_quiet = false)
	add_child(list)
	var row := HFlowContainer.new()
	add_child(row)
	var add := Button.new()
	add.text = "Add picked model"
	add.icon = EditorIcons.icon("add", EditorIcons.SIZE_SMALL)
	add.theme_type_variation = "FlatButton"
	add.tooltip_text = "Adds the model last picked in Objects > Models (or found by its search) to the set"
	add.pressed.connect(add_recent)
	row.add_child(add)
	var rm := Button.new()
	rm.text = "Remove"
	rm.icon = EditorIcons.icon("delete", EditorIcons.SIZE_SMALL)
	rm.theme_type_variation = "FlatButton"
	rm.pressed.connect(func() -> void:
		var sel := list.get_selected_items()
		if sel.is_empty():
			return
		var l := _value.duplicate(true)
		l.remove_at(sel[0])
		edited.emit(l))
	row.add_child(rm)
	weight = SpinBox.new()
	weight.min_value = 0.1
	weight.max_value = 100.0
	weight.step = 0.1
	weight.prefix = "×"
	weight.tooltip_text = "Weight of the selected model (how often it is picked)"
	NumberGuard.spin(weight, 0.1, 100.0)
	weight.value_changed.connect(func(v: float) -> void:
		var sel := list.get_selected_items()
		if _quiet or sel.is_empty() or not (_value[sel[0]] is Dictionary):
			return
		var l := _value.duplicate(true)
		l[sel[0]]["weight"] = snappedf(v, 0.1)
		edited.emit(l))
	row.add_child(weight)


func add_recent() -> void:
	var cb: Callable = def.get("recent_model", Callable())
	var a := str(cb.call()) if cb.is_valid() else ""
	if a == "":
		var post: Callable = def.get("post", Callable())
		if post.is_valid():
			post.call(Messages.WARNING, "Pick a model in Objects > Models first (a rock, a bush, a crate), then Add picked model")
		return
	if _value.any(func(m) -> bool: return m is Dictionary and str(m.get("asset", "")) == a):
		return
	var l := _value.duplicate(true)
	l.append({"asset": a, "weight": 1.0})
	edited.emit(l)


func set_value(v) -> void:
	_value = (v as Array).duplicate(true) if v is Array else []
	var keep := list.get_selected_items()
	list.clear()
	for m in _value:
		var a := str(m.get("asset", "")) if m is Dictionary else str(m)
		list.add_item("%s  ×%s" % [ModelCatalog.pretty_name(a.get_file().get_basename()), str(m.get("weight", 1.0)) if m is Dictionary else "1"])
	if not keep.is_empty() and keep[0] < list.item_count:
		list.select(keep[0])
	empty.visible = _value.is_empty()
	list.visible = not _value.is_empty()
