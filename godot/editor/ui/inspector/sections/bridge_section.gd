class_name BridgeSection
extends VBoxContainer
## B1c: the bridge's Inspector section (InspectorSections, kind `bridge`): what the chosen vanilla bridge is (type, span, pillars, DLC badge), the
## pillar table (ground, foot window and what the build does there: fits / cut / fill, red = cannot be met even with banks auto), **Swap bridge...**
## (another vanilla bridge that covers the same gap; one undo step) and **Create road over the deck** (a road across the deck, 40 m beyond each
## end origin, joined to a road end within 80 m on either bank; one undo step, sets the bridge's `road`). The schema rows above it (from, deck_y,
## banks, road, persist, location) stay the ordinary property rows.

const ROAD_OVERRUN_M := 40.0  ## the created road starts / ends this far beyond the end origins
const JOIN_M := 80.0  ## an outer road end joins a road end of the layer this close
const CAP_CLEAR_M := 24.0  ## a joined road end must lie this far beyond the end origin (16 m end cap + 8 m level approach pad)

static var _layer: BridgeLayer

var doc: Document
var bridge := ""
var _info: Label
var _pillars: VBoxContainer
var _swap: MenuButton
var _road: Button
var _road_msg: Label


static func register_once(layer: BridgeLayer) -> void:
	_layer = layer
	if not InspectorSections.for_kind("bridge").has(BridgeSection.build):
		InspectorSections.register("bridge", BridgeSection.build)


static func build(_panel: Control, p_doc: Document, p_id: String) -> Control:
	var s := BridgeSection.new()
	s.setup(p_doc, p_id)
	return s


func setup(p_doc: Document, p_id: String) -> void:
	doc = p_doc
	bridge = p_id
	add_theme_constant_override("separation", 4)
	var title := Label.new()
	title.text = "Bridge"
	title.theme_type_variation = "TitleLabel"
	add_child(title)
	_info = Label.new()
	_info.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_info.custom_minimum_size.x = 200
	add_child(_info)
	_pillars = VBoxContainer.new()
	add_child(_pillars)
	var row := HBoxContainer.new()
	add_child(row)
	_swap = MenuButton.new()
	_swap.text = "Swap bridge..."
	_swap.flat = false
	_swap.tooltip_text = "Another vanilla bridge that covers the same gap (the deck centre and direction stay). One undo step."
	_swap.about_to_popup.connect(_fill_swap)
	_swap.get_popup().id_pressed.connect(_swap_chosen)
	row.add_child(_swap)
	_road = Button.new()
	_road.text = "Create road over the deck"
	_road.tooltip_text = "A road across the deck (40 m beyond each end), joined to a road end of this island within 80 m, and set as this bridge's road."
	_road.pressed.connect(create_road)
	row.add_child(_road)
	_road_msg = Label.new()
	_road_msg.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_road_msg.custom_minimum_size.x = 200
	add_child(_road_msg)
	refresh()


func _resolve() -> Dictionary:
	var xf: Array = doc.world_xf(bridge)
	return Bridges.resolve(doc.get_entity(bridge).props, xf[0], xf[1], _layer.spans if _layer != null else Bridges.load_spans(),
		(func(w: Vector2) -> float: return _layer.ground(w)) if _layer != null else (func(_w: Vector2) -> float: return NAN))


## The panel calls this whenever the bridge changes.
func refresh() -> void:
	if doc == null or not doc.has_entity(bridge):
		return
	var res := _resolve()
	var s: Dictionary = res["span"]
	for c in _pillars.get_children():
		c.queue_free()
	if s.is_empty():
		_info.text = "Unknown bridge '%s': pick one with Swap bridge..." % str(doc.get_prop(bridge, "from"))
		_info.add_theme_color_override("font_color", BridgeLayer.RED)
	else:
		var np := (s["pillars"] as Array).size()
		var t := "%s: %d m between the end origins, one piece (no pillars to place)." % [str(s.get("label", s["from"])), int(s["span"])]
		if int(s.get("n", 0)) > 0:
			t = "%s: %d m between the end origins, %d spans of 48 m, %d pillar%s." % [str(s.get("label", s["from"])), int(s["span"]), int(s["n"]), np, "" if np == 1 else "s"]
		if not is_nan(float(res["deck_y"])):
			t += " Deck %.1f m above sea." % (float(res["deck_y"]) - HeightField.SEA)
		if s.get("dlc") != null:
			t += " Needs the %s DLC to be installed." % str(s["dlc"])
		_info.text = t
		_info.add_theme_color_override("font_color", BridgeLayer.SHAPED if s.get("dlc") != null else EditorTheme.color("text"))
	for pc: Dictionary in res["pillars"]:
		var l := Label.new()
		l.text = Bridges.pillar_text(pc)
		l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		l.custom_minimum_size.x = 200
		l.add_theme_font_size_override("font_size", 12)
		var red: bool = pc["state"] != Bridges.UNKNOWN and not pc["reach"]
		if red:   # F7: the same words as the build's warning (steps/bridges.py: banks auto shapes any depth, warns past MAX_SHAPE_M)
			l.text += (" (banks auto %s the ground %.0f m here: more than %.0f m, a %s; another bridge or deck height fits better)" % [
				"digs" if pc["state"] == Bridges.CUT else "raises", float(pc["amount"]), Bridges.MAX_SHAPE_M,
				"pit" if pc["state"] == Bridges.CUT else "mound"]) if res["banks_auto"] else " (not met: banks are off)"
		l.add_theme_color_override("font_color", BridgeLayer._state_color(pc, red).lightened(0.2))
		_pillars.add_child(l)
	var road := str(doc.get_prop(bridge, "road")) if doc.get_prop(bridge, "road") is String else ""
	var has_road := road != "" and _road_entity(road) != ""
	DialogReason.set_greyed(_road, "This bridge has no vanilla model chosen" if s.is_empty() else ("It already has a road" if has_road else (
		"A rail viaduct carries a rail: draw the rail over it" if s.get("kind") == "rail" else "")))
	_road_msg.text = ("Road over the deck: %s." % road) if has_road else ("A rail viaduct carries a rail: draw the rail over it." if s.get("kind") == "rail" else "")


func _road_entity(name_: String) -> String:
	for r: String in doc.ids_of_kind("road"):
		if doc.layer_of(r) == doc.layer_of(bridge) and str(doc.get_entity(r).props.get("name", "")) == name_:
			return r
	return ""


# ---------------------------------------------------------------- Swap bridge...

var _swap_ids: Array = []


func _fill_swap() -> void:
	var p := _swap.get_popup()
	p.clear()
	_swap_ids = []
	var spans: Array = _layer.spans if _layer != null else Bridges.load_spans()
	var cur := Bridges.find(spans, str(doc.get_prop(bridge, "from")))
	var gap := (float(cur["span"]) if not cur.is_empty() else 0.0) - 2.0 * Bridges.END_MARGIN_M
	for o: Dictionary in Bridges.offer(spans, gap):
		var s: Dictionary = o["span"]
		p.add_item(Bridges.label_of(s) + ("  (current)" if s == cur else ""), _swap_ids.size())
		p.set_item_disabled(_swap_ids.size(), s == cur)
		_swap_ids.append(str(s["from"]))
	if _swap_ids.is_empty():
		p.add_item("(no vanilla bridge covers this gap)")
		p.set_item_disabled(0, true)


func _swap_chosen(i: int) -> void:
	if i >= 0 and i < _swap_ids.size():
		swap_to(_swap_ids[i])


## Swaps the bridge for another vanilla one (one undo step: the `from` only).
func swap_to(from: String) -> void:
	doc.set_property(bridge, "from", from, false)
	refresh()


# ---------------------------------------------------------------- Create road over the deck

## The nearest END of an open road of `layer` within JOIN_M of `w` that lies at least CAP_CLEAR_M beyond the end origin `origin` (along
## `out_dir`, away from the deck): {name, point ("start" | "end"), w}; {} = none. An end in reach but on the end cap / approach pad is
## named in `notes` (the user shortens that road).
static func road_end_near(doc: Document, layer: String, w: Vector2, origin: Vector2, out_dir: Vector2, notes: Array) -> Dictionary:
	var best := JOIN_M
	var hit := {}
	for oid: String in doc.ids_of_kind("road"):
		var closed_ = doc.get_prop(oid, "closed")
		if doc.layer_of(oid) != layer or not (closed_ is bool and closed_ == false):
			continue
		var wp := Curves.world_points(doc, oid)
		if wp.size() < 2:
			continue
		for k in [0, wp.size() - 1]:
			var d := wp[k].distance_to(w)
			if d > JOIN_M:
				continue
			var nm := str(doc.get_entity(oid).props.get("name", ""))
			if (wp[k] - origin).dot(out_dir) < CAP_CLEAR_M:
				notes.append("Road %s ends on the bridge's end cap (%.0f m from the deck end): end it at least %.0f m from the deck and join it." % [
					nm, (wp[k] - origin).length(), CAP_CLEAR_M])
				continue
			if d <= best:
				best = d
				hit = {"name": nm, "point": "start" if k == 0 else "end", "w": wp[k]}
	return hit


## World points of the road over the deck: 40 m before end A, end A, end B, 40 m after end B.
static func road_points(span: Dictionary, centre: Vector2, yaw: float) -> Array:
	var e := Bridges.ends(span, centre, yaw)
	var u: Vector2 = ((e[1] as Vector2) - (e[0] as Vector2)).normalized()
	return [e[0] - u * ROAD_OVERRUN_M, e[0], e[1], e[1] + u * ROAD_OVERRUN_M]


## Adds the road and sets the bridge's `road` as ONE undo step; returns the road's entity id ("" = nothing done, `_road_msg` says why).
func create_road() -> String:
	var res := _resolve()
	var s: Dictionary = res["span"]
	if s.is_empty():
		_road_msg.text = "Choose a known bridge first."
		return ""
	var parent := doc.get_entity(bridge).parent
	var layer := doc.layer_of(bridge)
	var pts := road_points(s, res["centre"], res["yaw"])
	var junctions: Array = []
	var notes: Array = []
	var ident := func(p: Vector2) -> Vector2: return p
	for end_: String in ["start", "end"]:
		var i := 0 if end_ == "start" else pts.size() - 1
		var origin: Vector2 = pts[1] if end_ == "start" else pts[2]
		var out_dir: Vector2 = ((pts[i] as Vector2) - origin).normalized()
		# F2: an open road's END in reach (beyond the end cap) first: joining a road's middle point leaves its end stub beside the new road
		var hit := road_end_near(doc, layer, pts[i], origin, out_dir, notes)
		if hit.is_empty():
			hit = Junctions.candidate_in(doc, "road", layer, "", pts[i], ident, JOIN_M)
			if not hit.is_empty() and ((hit["w"] as Vector2) - origin).dot(out_dir) < CAP_CLEAR_M:
				hit = {}
		if not hit.is_empty():
			pts[i] = hit["w"]
			junctions.append({"at": end_, "to": {"road": hit["name"], "point": hit["point"]}})
	var hs: Array = pts.map(func(w: Vector2) -> float:
		var g: float = _layer.ground(w) if _layer != null else NAN
		return NAN if is_nan(g) else g - HeightField.SEA)
	var props := Placement.curve_props(doc, "road", parent, pts, hs, false)
	props["terrain"] = "graded"  # F1: the deck stretch needs a graded road (the build refuses terrain-following roads over a deck)
	props["name"] = Placement.unique_name(doc, layer, Placement.ident(str(doc.get_prop(bridge, "name")) + "_road"))
	if not junctions.is_empty():
		props["junctions"] = junctions
	var rid := doc.new_id()
	doc.execute_batch([Commands.AddEntity.new("road", parent, props, rid), Commands.SetProperty.new(bridge, "road", props["name"], false)],
		"Add road over %s" % doc.display_name(bridge))
	_road_msg.text = "Added road %s over the deck%s." % [props["name"], (", joined to %d road end(s)" % junctions.size()) if not junctions.is_empty() else
		" (no road end of this island within %d m to join: join it in its junction list)" % int(JOIN_M)] + 		("" if notes.is_empty() else " " + " ".join(notes))
	refresh()
	return rid
