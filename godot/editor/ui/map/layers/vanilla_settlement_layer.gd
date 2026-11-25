class_name VanillaSettlementLayer
extends MapLayer
## SL (docs/research/SL_settlements_live.md §5): the vanilla settlements, outposts and military bases as thin outlines from the
## backdrop's places.json (revolution records: name, type, border; tools/editor/backdrop.py). A click says what it is; a drag
## turns it into a `settlement` entity with props.vanilla = its record name (in the project's first island layer, border copied,
## one undo step) which the same drag then moves: the builder edits that vanilla record (region_place.settlement_edits) and the
## running game follows at once (LiveSettlements: `settle border`; the record name is the vanilla Name). Delete on that entity
## brings the vanilla border back; its `remove` switch takes the settlement out. Edited ones are drawn by the polygon layer.

const MIN_PX := 12.0  ## a border smaller than this on screen is not drawn (and not hit)
const COLOUR := Color(1.0, 0.6, 0.3, 0.75)
const MILITARY := [13, 14, 15, 16, 17]
const TYPE_NAMES := {0: "village", 1: "town", 2: "city", 3: "capital", 12: "safehouse", 13: "military outpost", 14: "military base",
	15: "military airbase", 16: "military radar", 17: "boss", 20: "monastery", 21: "sky fortress", 22: "detention camp",
	23: "weapons depot", 24: "eden science station", 26: "prisoner processing"}

var ctx: EditorContext
var path := ""  ## places.json ("" = the backdrop cache's)
var _sets: Array = []  # [{name, type, id, dlc, loop: PackedVector2Array (world X/Z), rect: Rect2}]
var _stamp := -1


func _init(p_ctx: EditorContext = null) -> void:
	id = "vanilla_settlements"
	z = 32  # above the project's polygons, under the vanilla objects and our markers
	ctx = p_ctx


func toggle_label() -> String:
	return "Vanilla settlements and outposts"


## (Re)reads places.json when it changed; false while there is none (no backdrop cache yet).
func ensure_loaded() -> bool:
	var p := path if path != "" else MapBackdrop.out_dir().path_join("vanilla/places.json")
	if not FileAccess.file_exists(p):
		return false
	var t := FileAccess.get_modified_time(p)
	if t == _stamp:
		return true
	_stamp = t
	_sets.clear()
	var d = JSON.parse_string(FileAccess.get_file_as_string(p))
	if not (d is Dictionary):
		return false
	for s: Dictionary in d.get("settlements", []):
		var f: Array = s.get("border", [])
		if f.size() < 8:
			continue
		var loop := PackedVector2Array()
		for i in range(0, f.size() - 1, 2):
			loop.append(Vector2(float(f[i]), float(f[i + 1])))
		var r := Rect2(loop[0], Vector2.ZERO)
		for q in loop:
			r = r.expand(q)
		_sets.append({"name": str(s["name"]), "type": int(s.get("type", 0)), "id": str(s.get("id", "")), "dlc": str(s.get("dlc", "")),
			"invisible": int(s.get("invisible", 0)), "loop": loop, "rect": r})
	return true


func settlements() -> Array:
	ensure_loaded()
	return _sets


## Names of the vanilla records the project edits already (settlement entities with props.vanilla).
func edited(doc: Document) -> Dictionary:
	var out := {}
	for eid: String in doc.ids_of_kind("settlement"):
		var v := str(doc.get_entity(eid).props.get("vanilla", ""))
		if v != "":
			out[v] = eid
	return out


static func type_name(t: int) -> String:
	return TYPE_NAMES.get(t, "type %d" % t)


func draw(map: MapView) -> void:
	if not ensure_loaded():
		return
	var done := edited(map.doc)
	var view := Rect2(map.screen_to_world(Vector2.ZERO), Vector2.ZERO).expand(map.screen_to_world(map.size))
	for s: Dictionary in _sets:
		if done.has(s["name"]) or not (s["rect"] as Rect2).intersects(view.grow(10)):
			continue
		var r: Rect2 = s["rect"]
		if r.size.x * map.scale_px < MIN_PX and r.size.y * map.scale_px < MIN_PX:
			continue
		var line := PackedVector2Array()
		for w in s["loop"]:
			line.append(map.world_to_screen(w))
		line.append(line[0])
		var col := COLOUR if int(s["type"]) in MILITARY else Color(0.95, 0.85, 0.5, 0.65)
		map.draw_polyline(line, col, 1.5, true)
		if r.size.x * map.scale_px > 60:
			map.label_layer.queue(map, str(s["name"]), map.world_to_screen(r.get_center()), 40, Color(col, 0.9), 11, "centre")


## The smallest drawn vanilla settlement under a screen point that the project does not edit yet ({} = none).
func settlement_at(map: MapView, screen: Vector2) -> Dictionary:
	if not visible or not ensure_loaded():
		return {}
	var w := map.screen_to_world(screen)
	var done := edited(map.doc)
	var best := {}
	var best_area := INF
	for s: Dictionary in _sets:
		var r: Rect2 = s["rect"]
		if done.has(s["name"]) or not r.has_point(w) or (r.size.x * map.scale_px < MIN_PX and r.size.y * map.scale_px < MIN_PX):
			continue
		if Geometry2D.is_point_in_polygon(w, s["loop"]) and r.get_area() < best_area:
			best_area = r.get_area()
			best = s
	return best


func hit(map: MapView, screen: Vector2) -> String:
	var s := settlement_at(map, screen)
	return "" if s.is_empty() else str(s["name"])


func describe(map: MapView, screen: Vector2) -> String:
	var s := settlement_at(map, screen)
	if s.is_empty():
		return ""
	var t := "%s: vanilla %s%s. Drag it to move it (its border becomes editable; the running game follows)" % [
		s["name"], type_name(int(s["type"])), (" (DLC %s)" % s["dlc"]) if str(s["dlc"]) != "" else ""]
	if ctx != null and ctx.shell != null:
		ctx.shell.say(t)
	return t


func activate(map: MapView, screen: Vector2) -> String:
	var s := settlement_at(map, screen)
	return "" if s.is_empty() else edit_settlement(map.doc, s)


## The `settlement` entity that edits vanilla record `s` (made if missing, one undo step): in the first island layer, centred on the
## border's mean point, the border copied into props.points. Returns its id ("" = the project has no island layer).
static func edit_settlement(doc: Document, s: Dictionary) -> String:
	for eid: String in doc.ids_of_kind("settlement"):
		if str(doc.get_entity(eid).props.get("vanilla", "")) == str(s["name"]):
			return eid
	var layer := ""
	for lid: String in doc.ids_of_kind("layer"):
		if str(doc.get_entity(lid).props.get("kind", "")) == "island":
			layer = lid
			break
	if layer == "":
		return ""
	var loop: PackedVector2Array = s["loop"]
	var c := Vector2.ZERO
	for q in loop:
		c += q
	c /= loop.size()
	var xf: Array = doc.world_xf(layer)
	var local := Document.rot(c - (xf[0] as Vector2), -float(xf[1]))
	var pts: Array = []
	for q in loop:
		var l := Document.rot(q - c, -float(xf[1]))
		pts.append([snappedf(l.x, 0.01), 0.0, snappedf(l.y, 0.01)])
	var props := {"name": entity_name(str(s["name"])), "vanilla": str(s["name"]), "label": str(s["name"]), "type": int(s["type"]),
		"points": pts, "pos": [snappedf(local.x, 0.01), 0.0, snappedf(local.y, 0.01)], "yaw": 0.0}
	var nid := doc.new_id()
	var cmd := Commands.AddEntity.new("settlement", layer, props, nid)
	cmd.label = "Edit vanilla settlement %s" % s["name"]
	doc.execute(cmd)
	return nid


## An entity name for a vanilla record name ("Cima Leon: Centcom" -> "v_Cima_Leon_Centcom").
static func entity_name(record: String) -> String:
	var out := "v_"
	var last_us := true
	for ch in record:
		var ok := (ch >= "a" and ch <= "z") or (ch >= "A" and ch <= "Z") or (ch >= "0" and ch <= "9")
		if ok:
			out += ch
			last_us = false
		elif not last_us:
			out += "_"
			last_us = true
	return out.trim_suffix("_")
