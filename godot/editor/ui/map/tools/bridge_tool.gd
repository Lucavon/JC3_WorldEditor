class_name BridgeTool
extends PlacementTool
## B1c: Add > Bridge. Click bank A, then bank B: the deck axis snaps to the two clicks and the tool lists the vanilla bridges that cover the gap
## (shortest first; a DLC bridge only when its archive is installed, badged "needs DLC"). The first one is previewed on the map (deck, end caps,
## pillars coloured by how their foot window meets the ground, red pin = cannot be met even with banks auto); pointing at a list row previews that
## one. Pressing a row (or Enter for the first) places it centred between the clicks: ONE undo step (an Add bridge), the new bridge is selected and its
## Inspector section offers Swap bridge... and Create road over the deck. A click while the list is open moves bank B. Backspace takes bank A back,
## Esc cancels. Nothing is changed before a row is chosen.

const MIN_GAP_M := 30.0  ## a gap shorter than this is not a bridge (the shortest vanilla span is 80 m)
const KEY_ENTER_CODES := [KEY_ENTER, KEY_KP_ENTER]

var ctx: EditorContext
var spans: Array = []
var a := Vector2.ZERO
var b := Vector2.ZERO
var stage := 0  ## 0 = waiting for bank A, 1 = A set (waiting for B), 2 = A and B set: the list is open
var offers: Array = []  ## Bridges.offer result for the gap
var hover := 0  ## the row previewed
var dlc_check := Callable()  ## (dlc name) -> bool; default: Bridges.dlc_present (tests inject one)
var _map: MapView
var _layer: BridgeLayer


static func create(p_doc: Document, p_ctx: EditorContext) -> BridgeTool:
	var t := BridgeTool.new()
	t.id = "bridge"
	t.doc = p_doc
	t.kind = "bridge"
	t.label = "bridge"
	t.ctx = p_ctx
	return t


func activate(map: MapView) -> void:
	super.activate(map)
	_map = map
	_layer = map.layer("bridges") as BridgeLayer
	spans = _layer.spans if _layer != null else Bridges.load_spans()
	_reset()
	message.emit(hint())


func deactivate(map: MapView) -> void:
	_close_panel()
	super.deactivate(map)


func _reset() -> void:
	stage = 0
	offers = []
	hover = 0
	_close_panel()


func hint() -> String:
	match stage:
		0:
			return "Bridge: click the first bank (A)"
		1:
			return "Bridge: click the other bank (B), Backspace = take A back, Esc = cancel"
	return "Bridge: choose one in the list (Enter = the first), click again to move bank B, Esc = cancel"


func input(map: MapView, event: InputEvent) -> bool:
	if event is InputEventMouseMotion:
		cursor = map.screen_to_world(event.position)
		has_cursor = true
		if stage == 1:
			status_changed.emit()  # the gap so far is in the status line
		map.queue_redraw()
		return false
	if event is InputEventKey and event.pressed:
		if event.keycode == KEY_ESCAPE:
			end()
			return true
		if event.keycode == KEY_BACKSPACE and stage > 0:
			_reset()
			message.emit(hint())
			map.queue_redraw()
			return true
		if event.keycode in KEY_ENTER_CODES and stage == 2 and not offers.is_empty():
			choose(map, str(offers[0]["span"]["from"]))
			return true
		return false
	if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_LEFT and event.pressed:
		click(map, map.screen_to_world(event.position))
		return true
	return false


## A click on the map at world w: bank A, then bank B (and B again to move it).
func click(map: MapView, w: Vector2) -> void:
	if stage == 0:
		a = w
		stage = 1
		message.emit(hint())
	else:
		b = w
		_offer(map)  # says why not, or opens the list
	map.queue_redraw()


func _offer(map: MapView) -> void:
	var gap := a.distance_to(b)
	offers = []
	hover = 0
	_close_panel()
	if gap < MIN_GAP_M:
		message.emit("Too short for a bridge: %.0f m between the banks (click a bank further away)" % gap)
		stage = 1
		return
	var dlc := dlc_check if dlc_check.is_valid() else Bridges.dlc_present
	offers = Bridges.offer(spans, gap, dlc)
	var fr := Bridges.frame(a, b)
	offers = offers.filter(func(o: Dictionary) -> bool: return Bridges.inside_world(o["span"], fr["centre"], fr["yaw"], WorldBounds.of_doc(doc).rect))
	if offers.is_empty():
		var longest := 0.0
		for s: Dictionary in spans:
			longest = maxf(longest, float(s["span"]) - 2.0 * Bridges.END_MARGIN_M)
		message.emit("No vanilla bridge covers %.0f m (the longest covers %.0f m): move a bank closer" % [gap, longest] if gap > longest else
			"No vanilla bridge fits here (it would leave the world)")
		stage = 1
		return
	stage = 2
	_open_panel(map, gap)
	message.emit(hint())


## The candidate previewed: world resolve of offers[i] at the clicked frame.
func preview(i: int) -> Dictionary:
	var fr := Bridges.frame(a, b)
	var s: Dictionary = offers[i]["span"]
	return Bridges.resolve({"from": s["from"], "banks": "auto"}, fr["centre"], fr["yaw"], spans, _ground_world)


## World height of the ground (NAN unknown): the layer's probe (what the placed bridge will be checked against), else the tool's own lookup.
func _ground_world(w: Vector2) -> float:
	if _layer != null:
		return _layer.ground(w)
	var g := ground(w)
	return NAN if is_nan(g) else HeightField.SEA + g


## Places offers' bridge `from` between the clicks as one undo step and ends the tool. Returns the entity id ("" = refused).
func choose(map: MapView, from: String) -> String:
	var fr := Bridges.frame(a, b)
	var parent := Placement.parent_for(doc, "bridge", fr["centre"], map.selection.primary)
	if parent == "":
		MapCallout.refuse(map, fr["centre"], "Cannot add bridge: %s" % Placement.why("bridge"))
		return ""
	var xf: Array = doc.world_xf(parent)
	var props := Placement.new_props(doc, "bridge", doc.layer_of(parent), Placement.local_pos(doc, "bridge", parent, fr["centre"], NAN), {"from": from})
	props["yaw"] = snappedf(wrapf(float(fr["yaw"]) - float(xf[1]), -180.0, 180.0), 0.01)
	var id_ := doc.add_entity("bridge", parent, props)
	if id_ == "":
		return ""
	map.selection.set_single(id_)
	added.emit(id_)
	message.emit("Added bridge %s (%s) over %.0f m. Inspector: Swap bridge..., Create road over the deck" % [props["name"], from, float(fr["length"])])
	end()
	return id_


# ---------------------------------------------------------------- the list (UI-6: a declared section, no panel over the map)

var _gap := 0.0
var _choices: CallbackProps


func _open_panel(map: MapView, gap: float) -> void:
	_gap = gap
	_map = map
	sets_changed.emit()


## The tool's sections: what the Assets panel gives it, plus the candidates while the list is open.
func property_sets() -> Array:
	if stage != 2 or offers.is_empty():
		return sets
	if _choices == null:
		_choices = CallbackProps.new("bridge.choices", "Bridges for this gap", [{"name": "choices", "type": "string", "label": "Bridges",
			"widget": "bridge_candidates", "full_width": true, "rows": _rows, "title": func() -> String: return "%.0f m between the banks: choose a bridge" % _gap,
			"choose": func(i: int) -> void: choose(_map, str(offers[i]["span"]["from"])),
			"hover": func(i: int) -> void:
				hover = i
				if _map != null:
					_map.queue_redraw()}], func(_n: String) -> Variant: return _gap)
	return sets + [{"set": _choices}]


func _rows() -> Array:
	var out: Array = []
	for i in offers.size():
		var o: Dictionary = offers[i]
		var pc := preview(i)
		var t := "%s  +%.0f m" % [Bridges.label_of(o["span"]), float(o["slack"])]
		if int(pc["red"]) > 0:
			t += "  · %d red pin%s" % [int(pc["red"]), "" if int(pc["red"]) == 1 else "s"]
		out.append({"text": t, "red": int(pc["red"]) > 0, "tooltip": "Place it centred between the two clicks. +N m = how much longer the clear span is than the gap. Red pin = a pillar foot window that the ground cannot meet, even with banks auto."})
	return out


func _close_panel() -> void:
	if stage != 2:
		sets_changed.emit()


func end() -> void:
	_close_panel()
	super.end()


# ---------------------------------------------------------------- overlay

func draw(map: MapView) -> void:
	var col := Color("ffd060")
	if stage >= 1:
		map.draw_circle(map.world_to_screen(a), 6.0, col)  # bank A: a filled dot; B: a ring (the gap's length is in the status line)
		var to := b if stage == 2 else cursor
		if stage == 2 or has_cursor:
			map.draw_line(map.world_to_screen(a), map.world_to_screen(to), col, 2.0)
	if stage == 2:
		map.draw_arc(map.world_to_screen(b), 6.0, 0.0, TAU, 20, col, 2.5)
		if not offers.is_empty():
			BridgeLayer.draw_info(map, preview(clampi(hover, 0, offers.size() - 1)), true, true)


# --- the declaration (UI-3; the candidate list moves into the tool's section with UI-6) -----------------------

func title() -> String:
	return "Bridge"


func icon() -> String:
	return "tool_bridge"


func help() -> String:
	return "Click the two banks; then pick one of the bridges that span the gap."


func key_hints(_mods: Dictionary) -> Array:
	return [["Click", "bank"], ["Esc", "cancel"]]


func status() -> String:
	var to := b if stage == 2 else cursor
	return hint() + (" · %.0f m" % a.distance_to(to) if stage == 2 or (stage == 1 and has_cursor) else "")


func pending() -> bool:
	return stage > 0
