class_name BridgeLayer
extends MapLayer
## B1c: `bridge` entities on the map. Each is drawn as its deck (the vanilla span, end origin to end origin), the two 24 m end caps, and the pillars
## at their real footprints; every pillar is coloured by how its foot window meets the ground (Bridges.pillar_check against the editor's best
## ground): green = fits, amber = the build shapes the ground there (banks auto), a red pin = the window cannot be met (even with banks auto), grey =
## ground unknown. The selected bridge also gets the clearance (deck above ground) at each pillar and the deck height. Clicking the deck selects the
## bridge. `install()` registers the layer and the Inspector section (the Add palette calls it); BridgeTool draws its preview with `draw_info`.

const DECK := Color(0.62, 0.7, 0.82, 0.30)
const DECK_LINE := Color(0.75, 0.85, 1.0, 0.95)
const CAP := Color(0.85, 0.75, 0.5, 0.35)
const RAIL := Color(0.8, 0.65, 0.45, 0.30)
const FITS := Color(0.4, 0.85, 0.5, 0.85)
const SHAPED := Color(1.0, 0.72, 0.2, 0.9)
const RED := Color(1.0, 0.28, 0.25, 0.95)
const GREY := Color(0.6, 0.62, 0.66, 0.8)
const RECHECK_MS := 400  ## a bridge's check is redone at most this often while nothing about it changed (the ground may have)
const LABEL_MIN_PX_PER_M := 0.35  ## clearance labels only when the map is zoomed in this far

var ctx: EditorContext
var probe: GroundProbe
var spans: Array = []
var _info: Dictionary = {}  # bridge id -> {at: msec, res: Bridges.resolve result}
var _dirty: Dictionary = {}


func _init(p_ctx: EditorContext = null, p_probe: GroundProbe = null) -> void:
	id = "bridges"
	z = 33  # over the water boxes, under the vanilla dots and the entity markers
	ctx = p_ctx
	probe = p_probe
	spans = Bridges.load_spans()


## The Add palette's hook: the layer, the Inspector section. Returns the layer (null without a map).
static func install(p_ctx: EditorContext) -> BridgeLayer:
	var map: MapView = p_ctx.tools.map if p_ctx.tools != null else null
	if map == null:
		return null
	var existing := map.layer("bridges")
	if existing is BridgeLayer:
		return existing
	var water = map.layer("water")  # one ground probe per editor: its sculpt export is large
	var l := BridgeLayer.new(p_ctx, water.probe if water != null and water.get("probe") != null else GroundProbe.new(p_ctx))
	p_ctx.doc.bus.entity_changed.connect(func(eid: String, _p: Array) -> void: l._dirty[eid] = true)
	p_ctx.doc.bus.entity_added.connect(func(eid: String) -> void: l._dirty[eid] = true)
	p_ctx.doc.bus.entity_removed.connect(func(eid: String) -> void: l._info.erase(eid))
	BridgeSection.register_once(l)
	map.add_layer(l)
	return l


## World height of the ground at w (NAN unknown): the editor's ground probe.
func ground(w: Vector2) -> float:
	return probe.height(w) if probe != null else NAN


func info_of(doc: Document, id_: String) -> Dictionary:
	var c = _info.get(id_)
	var now := Time.get_ticks_msec()
	if c == null or _dirty.has(id_) or now - int(c["at"]) > RECHECK_MS:
		var xf: Array = doc.world_xf(id_)
		c = {"at": now, "res": Bridges.resolve(doc.get_entity(id_).props, xf[0], xf[1], spans, ground)}
		_info[id_] = c
		_dirty.erase(id_)
	return c["res"]


func bridges(doc: Document) -> Array:
	return doc.ids_of_kind("bridge").filter(func(i: String) -> bool: return doc.has_pos(i))


func draw(map: MapView) -> void:
	for id_: String in bridges(map.doc):
		var selected: bool = map.selection.ids.has(id_) if map.selection != null else false
		draw_info(map, info_of(map.doc, id_), selected, false)


## Draws one resolved bridge (the layer's, or the tool's preview: `ghost` = a candidate, drawn lighter with its pillar text).
static func draw_info(map: MapView, res: Dictionary, labels: bool, ghost: bool) -> void:
	var span: Dictionary = res["span"]
	var c: Vector2 = res["centre"]
	var yaw: float = res["yaw"]
	if span.is_empty():
		map.draw_circle(map.world_to_screen(c), 6.0, RED)
		map.draw_string(ThemeDB.fallback_font, map.world_to_screen(c) + Vector2(9, 4), "bridge: unknown span", HORIZONTAL_ALIGNMENT_LEFT, -1, 12, RED)
		return
	var a := 0.55 if ghost else 1.0
	var deck := PackedVector2Array()
	for w: Vector2 in res["deck"]:
		deck.append(map.world_to_screen(w))
	if not Rect2(Vector2.ZERO, map.size).grow(200).intersects(_bounds(deck)):
		return
	map.draw_colored_polygon(deck, (RAIL if span.get("kind") == "rail" else DECK) * Color(1, 1, 1, a))
	map.draw_polyline(PackedVector2Array([deck[0], deck[1], deck[2], deck[3], deck[0]]), DECK_LINE * Color(1, 1, 1, a), 1.5)
	var h := float(span["span"]) / 2.0
	var hw := float(span.get("deck_width", 10.0)) / 2.0
	for sgn: float in [-1.0, 1.0]:  # the end caps: the 24 m of deck between the end origin and the first girder
		var q := PackedVector2Array()
		for p: Vector2 in [Vector2(sgn * h, -hw), Vector2(sgn * (h - Bridges.END_CAP_M), -hw), Vector2(sgn * (h - Bridges.END_CAP_M), hw), Vector2(sgn * h, hw)]:
			q.append(map.world_to_screen(Bridges.to_world(c, yaw, p)))
		map.draw_colored_polygon(q, CAP * Color(1, 1, 1, a))
	var font := ThemeDB.fallback_font
	var px_per_m := map.scale_px
	for pc: Dictionary in res["pillars"]:
		var poly := PackedVector2Array()
		for w: Vector2 in Bridges.pillar_polygon(span["pillars"][int(pc["i"])], c, yaw):
			poly.append(map.world_to_screen(w))
		var red: bool = pc["state"] != Bridges.UNKNOWN and not pc["reach"]
		var col := _state_color(pc, red)
		map.draw_colored_polygon(poly, col * Color(1, 1, 1, 0.55 * a + 0.2))
		map.draw_polyline(PackedVector2Array([poly[0], poly[1], poly[2], poly[3], poly[0]]), col, 1.5)
		var sp := map.world_to_screen(pc["pos"])
		if red:  # the red pin: this foot cannot stand even with banks auto
			map.draw_circle(sp + Vector2(0, -16), 8.0, RED)
			map.draw_string(font, sp + Vector2(-3, -12), "!", HORIZONTAL_ALIGNMENT_LEFT, -1, 12, Color.WHITE)
			map.draw_line(sp, sp + Vector2(0, -8), RED, 1.5)
		if (labels or ghost) and px_per_m >= LABEL_MIN_PX_PER_M and pc["state"] != Bridges.UNKNOWN:
			var t := "%.0f m" % float(pc["clearance"])  # deck above ground
			if pc["state"] != Bridges.OK:
				t = ("cut %.0f" if pc["state"] == Bridges.CUT else "fill %.0f") % float(pc["amount"])  # what the build reshapes there
			map.draw_string_outline(font, sp + Vector2(8, 4), t, HORIZONTAL_ALIGNMENT_LEFT, -1, 11, 3, Color(0, 0, 0, 0.8))
			map.draw_string(font, sp + Vector2(8, 4), t, HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color(0.92, 0.95, 1.0))
	if (labels or ghost) and not is_nan(float(res["deck_y"])):
		var mid := map.world_to_screen(c) + Vector2(-30, -hw * px_per_m - 8)
		var t2 := "deck %.1f m · %s" % [float(res["deck_y"]) - HeightField.SEA, str(span.get("label", span.get("from", "")))]
		map.draw_string_outline(font, mid, t2, HORIZONTAL_ALIGNMENT_LEFT, -1, 12, 3, Color(0, 0, 0, 0.8))
		map.draw_string(font, mid, t2, HORIZONTAL_ALIGNMENT_LEFT, -1, 12, Color(0.85, 0.92, 1.0))


static func _state_color(pc: Dictionary, red: bool) -> Color:
	if pc["state"] == Bridges.UNKNOWN:
		return GREY
	if red:
		return RED
	return FITS if pc["state"] == Bridges.OK else SHAPED


static func _bounds(pts: PackedVector2Array) -> Rect2:
	var r := Rect2(pts[0], Vector2.ZERO)
	for p in pts:
		r = r.expand(p)
	return r


## Clicking the deck selects the bridge.
func pick(map: MapView, screen: Vector2) -> String:
	for id_: String in bridges(map.doc):
		var res := info_of(map.doc, id_)
		if (res["deck"] as PackedVector2Array).is_empty():
			if map.world_to_screen(res["centre"]).distance_to(screen) <= 8.0:
				return id_
			continue
		var poly := PackedVector2Array()
		for w: Vector2 in res["deck"]:
			poly.append(map.world_to_screen(w))
		if Geometry2D.is_point_in_polygon(screen, poly):
			return id_
	return ""
