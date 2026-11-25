class_name BrushDataSets
extends RefCounted
## UI-5: the declared sections of the Paint and Scatter tools beyond their Brush set (plan §5.3, §5.6): what the tools write into.
##   Paint:   Layers (widget `layer_list`: the island's paint layers, Add / Duplicate / Delete, eye per row) -> the selected layer
##            (EntitySource: its look, limits, trees, canopy, plants, colour; "island data · undo") -> This layer (notes: what grows up
##            close, the painted area and its estimate)
##   Scatter: Set (widget `scatter_set`: which set, New set) -> the selected set (NestedSource over its `scatter`: models with weights
##            (widget `scatter_models`), density, spacing, sink, max slope, random turn, align)
## One instance per BrushPanel (it owns the channels); BrushTool.property_sets() asks `refs(key)`. A change of the selected layer / set
## makes the tools rebuild their sections (sets_changed).

const SCATTER_DEFS := [
	{"name": "models", "type": "list", "label": "Models", "widget": "scatter_models", "full_width": true,
	 "tooltip": "The set's models: each member is one of them, picked by weight"},
	{"name": "density", "type": "float", "label": "Per 100 m²", "min": 0.05, "max": 100.0, "step": 0.05,
	 "tooltip": "Members per 100 m² the brush fills an area up to"},
	{"name": "spacing", "type": "float", "label": "Spacing", "unit": "m", "min": 0.5, "max": 100.0, "step": 0.5, "tooltip": "No two members closer than this"},
	{"name": "sink", "type": "float", "label": "Sink", "unit": "m", "min": 0.0, "max": 5.0, "step": 0.05,
	 "tooltip": "How deep they sit in the ground (rocks look better half buried)"},
	{"name": "slope_max", "type": "float", "label": "Max slope", "unit": "°", "min": 0.0, "max": 90.0, "step": 1.0, "tooltip": "No members on steeper ground"},
	{"name": "random_yaw", "type": "bool", "label": "Random turn", "tooltip": "Each member gets a random direction"},
	{"name": "align", "type": "bool", "label": "Align to slope", "tooltip": "Members lean with the ground"},
]

var panel  ## the BrushPanel
var paint_layers: CallbackProps
var paint_info: CallbackProps
var scatter_pick: CallbackProps
var _looks: Dictionary = {}
var _scatter_defs: Array = []  # SCATTER_DEFS with the models widget's callbacks
var _known: Dictionary = {}  # ids of the layers and sets listed now (a removal of one of them is a change)
var _sig := ""


func _init(p_panel) -> void:
	panel = p_panel
	_looks = SurfaceChannel.looks()
	paint_layers = CallbackProps.new("paint.layers", "Layers", [{"name": "layer", "type": "string", "label": "Layers", "widget": "layer_list",
		"full_width": true, "tooltip": "The paint layers of the island; the tools paint the selected one (1-9 pick one, Pick layer (I) from the map)",
		"layers": _layer_rows, "looks": func() -> Array: return _looks.keys().map(func(k: String) -> Array: return [k, str(_looks[k]["label"])]),
		"add": _add_layer, "duplicate": _duplicate_layer, "delete": _delete_layer, "set_visible": _set_visible}],
		func(_n: String) -> Variant: return _surface().active if _surface() != null else "",
		func(_n: String, v) -> void: select_layer(str(v)))
	paint_info = CallbackProps.new("paint.info", "This layer", [
		{"name": "grows", "type": "string", "label": "Grows up close", "widget": "note", "readonly": true},
		{"name": "estimate", "type": "string", "label": "Painted", "widget": "note", "readonly": true}],
		func(n: String) -> Variant: return _info(n))
	scatter_pick = CallbackProps.new("scatter.set", "Set", [{"name": "set", "type": "string", "label": "Set", "widget": "scatter_set",
		"full_width": true, "tooltip": "The scatter set the brush paints into",
		"sets": func() -> Array: return ScatterChannel.sets_of(panel.ctx.doc).map(func(id: String) -> Array: return [id, panel.ctx.doc.display_name(id)]),
		"new_set": new_set}],
		func(_n: String) -> Variant: return _scatter().set_id if _scatter() != null else "",
		func(_n: String, v) -> void: select_set(str(v)))
	for d: Dictionary in SCATTER_DEFS:
		var dd := d.duplicate()
		if dd["name"] == "models":
			dd["recent_model"] = recent_model
			dd["post"] = panel.post
		_scatter_defs.append(dd)
	panel.ctx.doc.bus.entity_added.connect(func(i: String) -> void:  # only layers and sets matter (a scatter stroke adds many members)
		if panel.ctx.doc.has_entity(i) and panel.ctx.doc.get_entity(i).kind in ["paint_layer", "group"]:
			_changed())
	panel.ctx.doc.bus.entity_removed.connect(func(i: String) -> void:
		if _known.has(i):
			_changed())
	panel.ctx.doc.bus.entity_changed.connect(func(_i: String, _p: Array) -> void: paint_info.notify())
	panel.stroke_done.connect(func(_r: Rect2) -> void: paint_info.notify())


func _surface() -> SurfaceChannel:
	return panel.channel("ground") as SurfaceChannel


func _scatter() -> ScatterChannel:
	return panel.channel("scatter") as ScatterChannel


## The sections of a brush tool beyond its Brush set (key = BrushSets.TOOLS key).
func refs(mode: String) -> Array:
	var doc: Document = panel.ctx.doc
	match mode:
		"paint":
			var sc := _surface()
			var out: Array = [{"set": paint_layers}]
			if sc != null and sc.active != "" and doc.has_entity(sc.active):
				out.append({"set": EntitySource.new(doc, sc.active), "title": "Layer: " + doc.display_name(sc.active),
					"hide": ["pos", "yaw", "tilt", "roll"]})  # a paint layer has no place of its own: its paint is where it is
				out.append({"set": paint_info, "collapsed": true})
			return out
		"scatter":
			var ch := _scatter()
			var out: Array = [{"set": scatter_pick}]
			if ch != null and ch.set_id != "" and doc.has_entity(ch.set_id):
				out.append({"set": NestedSource.new(doc, ch.set_id, "scatter", _scatter_defs, ScatterChannel.DEFAULTS, "Scatter set")})
			return out
	return []


# --- paint layers --------------------------------------------------------------------------------

func _layer_rows() -> Array:
	var sc := _surface()
	if sc == null:
		return []
	var doc: Document = panel.ctx.doc
	return sc.paint_layers().map(func(pid: String) -> Dictionary:
		return {"id": pid, "name": doc.display_name(pid), "color": SurfaceChannel.color_of(doc, pid, _looks),
			"visible": bool(doc.get_entity(pid).props.get("visible", true))})


## The layer the paint tools paint (1-9, Pick layer, a row of the list).
func select_layer(pid: String) -> void:
	var sc := _surface()
	if sc == null or sc.active == pid:
		return
	sc.active = pid
	_changed()


func _add_layer(look: String) -> String:
	var sc := _surface()
	if sc == null or not panel.prepare():
		return ""
	var pid := sc.add_layer(look)
	_changed()
	return pid


func _duplicate_layer(pid: String) -> String:
	var sc := _surface()
	var doc: Document = panel.ctx.doc
	if sc == null or not doc.has_entity(pid):
		return ""
	var props: Dictionary = doc.get_entity(pid).props.duplicate(true)
	props["name"] = str(props.get("name", "layer")) + " copy"
	sc.active = doc.add_entity("paint_layer", sc.layer, props)
	_changed()
	return sc.active


func _delete_layer(pid: String) -> void:
	var sc := _surface()
	var doc: Document = panel.ctx.doc
	if sc == null or not doc.has_entity(pid):
		return
	doc.remove_entity(pid)
	sc.active = ""
	sc.setup(doc, sc.layer, str(panel.ctx.project.get("dir", "")))
	_changed()


func _set_visible(pid: String, on: bool) -> void:
	var doc: Document = panel.ctx.doc
	if doc.has_entity(pid) and bool(doc.get_entity(pid).props.get("visible", true)) != on:
		doc.set_property(pid, "visible", on, false)


func _info(n: String) -> String:
	var sc := _surface()
	var doc: Document = panel.ctx.doc
	if sc == null or sc.active == "" or not doc.has_entity(sc.active):
		return ""
	var look := str(doc.get_entity(sc.active).props.get("look", "forest"))
	if n == "grows":
		return str((_looks.get(look, {}) as Dictionary).get("grows", "?"))
	return estimate(sc, doc, sc.active, _looks)


## The painted area, about how many baked trees, plants factor, canopy, and the limits that apply (V1).
static func estimate(sc: SurfaceChannel, doc: Document, pid: String, looks: Dictionary) -> String:
	var v := SurfaceChannel.vegetation_of(doc, pid, looks)
	var a := sc.painted_area(pid)
	if a <= 0.0:
		return ("This ground grows no trees (pick a forest look for trees). " if v["no_trees"] else "") + \
			"Not painted yet: paint it on the island (left drag). Settings apply wherever this layer is painted."
	var trees := a / 64.0 * 0.9 * float(v["trees"])  # vanilla forest: one tree per 8 m square at 0.9 acceptance
	var parts: Array = ["%s" % (("%.1f ha" % (a / 10000.0)) if a >= 5000.0 else ("%d m²" % roundi(a)))]
	if v["no_trees"]:
		parts.append("no trees (this ground grows none)")
	else:
		var n := "%.1fk" % (trees / 1000.0) if trees >= 1000.0 else str(roundi(trees / 10.0) * 10 if trees >= 100.0 else roundi(trees))
		parts.append("about %s trees" % n + (" (auto)" if v["trees_auto"] else ""))
	parts.append("small plants x%.2f" % v["plants"])
	parts.append("far canopy " + ("on" if v["canopy"] else "off"))
	return ", ".join(parts) + ". Trees are seen from 160 m to 15 km, plants from 40 to 450 m; at most 2,000 trees per 512 m square."


# --- scatter sets --------------------------------------------------------------------------------

func select_set(id: String) -> void:
	var ch := _scatter()
	if ch == null or ch.set_id == id:
		return
	ch.set_id = id
	_changed()


## New set at the view centre under the island layer, with the model last picked in Objects > Models.
func new_set() -> String:
	var ch := _scatter()
	var layer: String = panel.island_layer()
	if ch == null or layer == "":
		panel.post(Messages.WARNING, "No island layer to scatter on")
		return ""
	var ctx: EditorContext = panel.ctx
	var w: Vector2 = ctx.tools.map.center if ctx.tools != null and ctx.tools.map != null else ctx.doc.world_pos(layer)
	var picked := recent_model()
	ch.set_id = ScatterChannel.new_set(ctx.doc, layer, w, [{"asset": picked, "weight": 1.0}] if picked != "" else [])
	_changed()
	return ch.set_id


## The model last picked in Objects > Models ("" = none yet).
static func recent_model() -> String:
	for r in ModelPrefs.recent("prop"):
		var a := str((r as Dictionary).get("preset", {}).get("asset", "")) if r is Dictionary else ""
		if a != "":
			return a
	return ""


func _changed() -> void:
	var sc := _surface()
	if sc != null:
		var ls := sc.paint_layers()
		if sc.active != "" and not ls.has(sc.active):
			sc.active = ls[0] if not ls.is_empty() else ""
		elif sc.active == "" and not ls.is_empty():
			sc.active = ls[0]
	var ch := _scatter()
	if ch != null:
		var sets := ScatterChannel.sets_of(panel.ctx.doc)
		if not sets.has(ch.set_id):
			ch.set_id = sets[0] if not sets.is_empty() else ""
	var ls: Array = sc.paint_layers() if sc != null else []
	var ss: Array = ScatterChannel.sets_of(panel.ctx.doc) if ch != null else []
	_known = {}
	for i: String in ls + ss:
		_known[i] = true
	paint_layers.notify()
	scatter_pick.notify()
	paint_info.notify()
	var sig := str([sc.active if sc != null else "", ls, ch.set_id if ch != null else "", ss])
	if sig == _sig:
		return
	_sig = sig
	for t in panel.tools.values():
		if (t as BrushTool).mode in ["paint", "scatter"]:
			(t as BrushTool).sets_changed.emit()
			(t as BrushTool).status_changed.emit()
