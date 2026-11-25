class_name AlongCurveDialog
extends ConfirmationDialog
## AC: the options of "Along curve" (core/along_curve.gd): spacing or count, side and offset, facing, insets, ground. The
## palette opens it for the model being placed and the selected curve; OK places them (one undo step, a new group).
## The values stay for the next time (this dialog is kept by the palette).

var spacing: SpinBox
var count: SpinBox
var side: OptionButton
var offset: SpinBox
var facing: OptionButton
var start_inset: SpinBox
var end_inset: SpinBox
var ground: CheckBox
var info: Label

const SIDES := ["centre", "left", "right", "both"]
const FACINGS := ["along", "across", "random"]


func _init() -> void:
	title = "Along curve"
	ok_button_text = "Place"
	var g := GridContainer.new()
	g.columns = 2
	add_child(g)
	spacing = _spin(g, "Spacing", 0.5, 500.0, 0.5, AlongCurve.DEFAULTS["spacing"], " m", "Distance between two objects along the line")
	count = _spin(g, "Count", 0, AlongCurve.MAX_ITEMS, 1, 0, "", "0 = fill the line at the spacing; more = that many, spread evenly (the spacing is then ignored)")
	side = _options(g, "Side", ["On the line", "Left", "Right", "Both sides"], 3, "Left / right of the way the line's points run")
	offset = _spin(g, "Offset", 0.0, 200.0, 0.5, AlongCurve.DEFAULTS["offset"], " m", "Distance from the line (not used on the line)")
	facing = _options(g, "Facing", ["Along the line", "Towards the line", "Random"], 0, "Which way they turn")
	start_inset = _spin(g, "Start inset", 0.0, 10000.0, 1.0, 0.0, " m", "Leave this much of the line free at its first point")
	end_inset = _spin(g, "End inset", 0.0, 10000.0, 1.0, 0.0, " m", "Leave this much free at its last point")
	var l := Label.new()
	l.text = "Ground"
	g.add_child(l)
	ground = CheckBox.new()
	ground.text = "Stand on the ground"
	ground.button_pressed = true
	ground.tooltip_text = "Off: at the line's own heights (a bridge, a rail on a dam)"
	g.add_child(ground)
	info = Label.new()
	info.theme_type_variation = "DimLabel"
	add_child(info)


func _spin(g: GridContainer, text: String, lo: float, hi: float, step: float, v: float, suffix: String, tip: String) -> SpinBox:
	var l := Label.new()
	l.text = text
	g.add_child(l)
	var s := SpinBox.new()
	s.min_value = lo
	s.max_value = hi
	s.step = step
	s.value = v
	s.suffix = suffix
	s.tooltip_text = tip
	NumberGuard.spin(s, lo, hi)
	g.add_child(s)
	return s


func _options(g: GridContainer, text: String, items: Array, pick: int, tip: String) -> OptionButton:
	var l := Label.new()
	l.text = text
	g.add_child(l)
	var o := OptionButton.new()
	for it: String in items:
		o.add_item(it)
	o.select(pick)
	o.tooltip_text = tip
	g.add_child(o)
	return o


## The options for AlongCurve.place().
func options() -> Dictionary:
	return {"spacing": spacing.value, "count": int(count.value), "side": SIDES[maxi(side.selected, 0)], "offset": offset.value,
		"facing": FACINGS[maxi(facing.selected, 0)], "start": start_inset.value, "end": end_inset.value, "ground": ground.button_pressed,
		"seed": randi()}


## Shows the dialog for a model and a curve (`what`: "barrel along road_1", the line's length for the info line).
func open_for(what: String, length_m: float) -> void:
	info.text = "%s (the line is %.0f m long)" % [what, length_m]
	popup_centered()
