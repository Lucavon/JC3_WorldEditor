class_name JunctionSection
extends VBoxContainer
## The junction list of a road or sea lane in the Inspector (C1), instead of the raw JSON row (which moves to Advanced): one line per join
## ("start joins road Main street, point 3") with **Re-snap** (puts the end back on its target's control point, e.g. after the other road
## moved) and **Remove**. Joining is done on the map: drag an end of the road onto another road's point (a ring shows it).
## Roads also get **Model** (R5a, the entry's `model`): auto / none / a vanilla junction model (docs/roads.md "Junction objects").

## R5a: the `model` values of a road join (tools/re/junction_place.py MODELS); "auto" is the default (key absent)
const MODELS := ["auto", "none", "junction_t_12_12_001", "junction_t_12_12_sharp_001", "junction_x_12_12_sharp_001"]
const MODEL_LABELS := ["Model: auto", "Model: none (plain node)", "T junction", "T junction (sharp corners)", "X junction"]

var doc: Document
var target := ""
var _list: VBoxContainer


static func build(_panel: Control, p_doc: Document, p_id: String) -> Control:
	var s := JunctionSection.new()
	s.setup(p_doc, p_id)
	return s


func setup(p_doc: Document, p_id: String) -> void:
	doc = p_doc
	target = p_id
	add_theme_constant_override("separation", 4)
	var head := Label.new()
	head.text = "Junctions"
	head.add_theme_font_size_override("font_size", 13)
	head.tooltip_text = "Where an end of this line joins another one (shared graph node). Drag an end onto another line's point on the map to join."
	add_child(head)
	_list = VBoxContainer.new()
	_list.add_theme_constant_override("separation", 2)
	add_child(_list)
	refresh()


func refresh() -> void:
	for c in _list.get_children():
		_list.remove_child(c)
		c.queue_free()
	if not doc.has_entity(target):
		return
	var list := Junctions.entries(doc, target)
	if list.is_empty():
		var none := Label.new()
		none.text = "No joins. Drag an end of the line onto another line's point on the map: a ring shows where it will join."
		none.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		none.custom_minimum_size.x = 200
		none.add_theme_color_override("font_color", EditorTheme.color("dim"))
		_list.add_child(none)
		return
	for k in list.size():
		if not (list[k] is Dictionary):
			continue
		var j: Dictionary = list[k]
		var row := VBoxContainer.new()
		var l := Label.new()
		l.text = Junctions.describe(doc, target, j)
		l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		l.custom_minimum_size.x = 200
		row.add_child(l)
		var btns := HBoxContainer.new()
		var snap := Button.new()
		snap.text = "Re-snap"
		snap.tooltip_text = "Move this end back onto the control point it joins"
		DialogReason.set_greyed(snap, "The control point it joins is gone" if Junctions.target_world(doc, target, j) == null else "")
		snap.pressed.connect(resnap.bind(k))
		btns.add_child(snap)
		if (doc.entities.get(target) as Entity).kind == "road":
			btns.add_child(_model_picker(k, str(j.get("model", "auto"))))
		var rm := Button.new()
		rm.text = "Remove"
		rm.tooltip_text = "Forget this join (the end stays where it is)"
		rm.pressed.connect(remove.bind(k))
		btns.add_child(rm)
		row.add_child(btns)
		_list.add_child(row)


## Moves the joined point of entry k onto its target's control point (one undo step).
func resnap(k: int) -> void:
	var list := Junctions.entries(doc, target)
	if k < 0 or k >= list.size() or not (list[k] is Dictionary):
		return
	var j: Dictionary = list[k]
	var w = Junctions.target_world(doc, target, j)
	var pts: Array = (doc.get_prop(target, "points") as Array).duplicate()
	var i := Junctions.index_of(j.get("at"), pts.size())
	if w == null or i < 0:
		return
	pts[i] = ShapeHandles.local_point(doc, target, w, pts[i])
	doc.set_property(target, "points", pts, false)


func _model_picker(k: int, cur: String) -> OptionButton:
	var o := OptionButton.new()
	for i in MODELS.size():
		o.add_item(MODEL_LABELS[i], i)
	o.selected = maxi(0, MODELS.find(cur))
	o.tooltip_text = "Junction model (R5a): auto = vanilla's junction model where every road here is 'Asphalt 2 Lanes', a T or X with " 		+ "24 m of fairly straight road on each arm; the roads fade out under it. none = a plain node (the road meshes overlap)."
	o.item_selected.connect(func(i: int) -> void: set_model(k, MODELS[i]))
	return o


## Sets the `model` of entry k (one undo step); "auto" removes the key (the default).
func set_model(k: int, m: String) -> void:
	var list := Junctions.entries(doc, target)
	if k < 0 or k >= list.size() or not (list[k] is Dictionary):
		return
	var nl := list.duplicate(true)
	if m == "auto":
		(nl[k] as Dictionary).erase("model")
	else:
		nl[k]["model"] = m
	doc.set_property(target, "junctions", nl, false)


## Removes entry k from the list (one undo step); an empty list removes the key.
func remove(k: int) -> void:
	var list := Junctions.entries(doc, target)
	if k < 0 or k >= list.size():
		return
	var nl := Junctions.without(list, k)
	doc.set_property(target, "junctions", nl if not nl.is_empty() else Absent.instance, false)
