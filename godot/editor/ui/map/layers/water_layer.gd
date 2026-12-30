class_name WaterLayer
extends MapLayer
## WB (docs/work-plans/editor-push-2026-10-22.md §2.5d/g): water boxes on the map. Each `water_box` is drawn as its surface rectangle (blue, sides
## swapped at yaw 90 / 270), with the build's ground checks live (WaterCheck against GroundProbe: the editor's best ground,
## sculpt included): rim ground below the surface marked red ("the water ends in mid-air"), a box whose ground is above the
## surface everywhere drawn hatched orange ("buried"), the selected box labelled with its surface height and depth. Inside the box the
## water is painted where it will show (the ground is below the surface; darker = deeper), so the shore is on the map. Clicking
## the outline selects the box. `install()` also puts the ground height under the cursor into the status bar (every tool) and
## registers the water box Inspector section and the water-level pick tool (terrain features install from BrushPanel.install).

const FILL := Color(0.25, 0.55, 0.95, 0.22)
const LINE := Color(0.45, 0.75, 1.0, 0.9)
const LOW := Color(1.0, 0.25, 0.2, 0.95)
const BURIED := Color(1.0, 0.6, 0.15, 0.85)
const DRY := Color(0.25, 0.55, 0.95, 0.07)  ## the part of a box that lies under dry ground
const WET := Color(0.16, 0.45, 0.85)
const WET_SAMPLES := 64  ## ground samples along the long side for the shore
const WET_MIN_PX := 40.0  ## a box smaller than this on the screen shows no shore
const PICK_PX := 6.0
const BUDGET_MS := 8  ## a draw spends at most this long on lake checks; the boxes still due wait for the next frame (65 km: 128 lakes)
const PUBLISH_MS := 1000  ## how often the boxes' warnings are handed to ctx.validator (R3-a: background source "water")
## R3-a: the rules of the water check (editor-only ground judgements: warnings), in ctx.validator's catalogue.
const RULES := [
	{"id": "water_box.rim_low", "field": "pos", "text": "Part of the rim ground is below the water surface: the water ends in mid-air there."},
	{"id": "water_box.buried", "field": "pos", "text": "The ground is above the water surface everywhere in the box: nothing to see."},
	{"id": "water_box.bed_below_bottom", "field": "depth", "text": "The lake bed drops below the box bottom: deeper water there is not water to the game."},
]

var probe: GroundProbe
var _checks: Dictionary = {}  # water box id -> {"gen": HeightField.generation it was made with, "key": [rect, surface, depth], "res": WaterCheck.check result}
var _dirty: Dictionary = {}  # ids whose props changed since their last check, or whose ground changed (a sculpt stroke under them)
var _watched: Dictionary = {}  # sculpt TileStore -> true: its changes mark the boxes under them
var _all: Dictionary = {}  # WaterCheck.surfaces of the last look
var _near: Dictionary = {}  # id -> the rects of the boxes joined to it (WaterCheck.near), made again when _all changes
var _wet: Dictionary = {}  # id -> {"rect", "gen", "g": the ground under it, "cols", "y", "tex"}
var _map: MapView
var _t_end := -1  ## msec the current draw stops starting checks (-1 = no limit: a check outside a draw is made at once)
var _checked_any := false  ## this draw has made a check (the first one is always allowed: the work moves on)
var _incomplete := false  ## this draw left a box unchecked
var validator: Validator  ## R3-a: the warnings of every box are problems of the project (published as "water")
var _published := 0


func _init(p_probe: GroundProbe = null) -> void:
	id = "water"
	z = 32  # above the region polygons, under the vanilla dots and the entity markers
	probe = p_probe


func toggle_label() -> String:
	return "Water boxes"


## Terrain feature hook (BrushPanel.install): the layer, the status bar's ground height, the Inspector section, the pick tool.
static func install(ctx: EditorContext) -> WaterLayer:
	var probe := GroundProbe.new(ctx)
	var l := WaterLayer.new(probe)
	l.validator = ctx.validator
	if ctx.validator != null:
		for r: Dictionary in RULES:
			ctx.validator.register(r.merged({"severity": "warning", "origin": "editor"}))
	ctx.doc.bus.entity_changed.connect(func(eid: String, _p: Array) -> void: l._dirty[eid] = true)
	ctx.doc.bus.entity_added.connect(func(eid: String) -> void: l._dirty[eid] = true)
	ctx.doc.bus.entity_removed.connect(func(eid: String) -> void:
		l._checks.erase(eid)
		l._wet.erase(eid))
	WaterSection.register_once(probe)
	if ctx.tools != null and ctx.tools.map != null:
		var map: MapView = ctx.tools.map
		map.add_layer(l)
		ctx.tools.register(WaterLevelTool.new(probe))
		if ctx.shell != null and "cursor_label" in ctx.shell and ctx.shell.cursor_label != null:
			var lbl: Label = ctx.shell.cursor_label
			# runs after main.gd's handler (connected before the terrain features install): appends to its "X: Z:" text
			map.world_cursor.connect(func(w: Vector2) -> void:
				var g := probe.status(w)
				if g != "" and not lbl.text.contains("ground"):
					lbl.text += "   " + g + "   ")
	return l


## The check of one box (cached; redone when the box changed or the ground under the cache did: a sculpt stroke over it, a new build,
## HeightField.clear_cache). Not on a timer: that re-read every lake of a 65 km project once a second. During a draw a check that would
## run past BUDGET_MS waits for the next frame: the old result is returned meanwhile, {} for a box never checked.
func check(map: MapView, id_: String, force := false) -> Dictionary:
	var c = _checks.get(id_)
	if _t_end < 0:  # (a draw has looked at the boxes already)
		_look(map)
	var beside: Array = _near.get(id_, [])
	var key := [WaterCheck.rect(map.doc, id_), WaterCheck.surface(map.doc, id_), WaterCheck.depth(map.doc, id_), beside]  # what the check reads of the boxes
	if c != null and not _dirty.has(id_) and int(c["gen"]) == HeightField.generation and c["key"] == key:
		return c["res"]
	if not force and _t_end >= 0 and _checked_any and Time.get_ticks_msec() >= _t_end:
		_incomplete = true
		return c["res"] if c != null else {}
	_checked_any = true
	var ground := (func(w: Vector2) -> float: return probe.height(w)) if probe != null else (func(_w: Vector2) -> float: return NAN)
	var many := (func(pts: PackedVector2Array) -> PackedFloat64Array: return probe.heights(pts)) if probe != null else Callable()
	c = {"gen": HeightField.generation, "key": key, "res": WaterCheck.check(map.doc, id_, ground, many, beside)}
	_checks[id_] = c
	_dirty.erase(id_)
	return c["res"]


## A sculpt store of the document is being changed: the boxes under the changed rect are checked again (a stroke, an undo).
func _ground_changed(rect: Rect2) -> void:
	if _map == null:
		return
	for id_: String in boxes(_map):
		if not rect.has_area() or WaterCheck.rect(_map.doc, id_).intersects(rect.grow(8.0)):
			_dirty[id_] = true
			_wet.erase(id_)
	_map.queue_redraw()


func _watch_sculpt(map: MapView) -> void:
	for key: String in map.doc.tiles:
		var st: TileStore = map.doc.tiles[key]
		if key.ends_with("/sculpt") and not _watched.has(st):
			_watched[st] = true
			st.changed.connect(_ground_changed)


## Which boxes there are and which are joined (only when one of them changed).
func _look(map: MapView) -> void:
	var now := WaterCheck.surfaces(map.doc)
	if now != _all:
		_all = now
		_near = {}
		for id_: String in now:
			_near[id_] = WaterCheck.near(now, id_)


## The picture of the water inside box `id_`: clear where the ground is above the surface. null = no ground known, or not now (budget).
func wet_texture(map: MapView, id_: String) -> Texture2D:
	var r := WaterCheck.rect(map.doc, id_)
	var y := WaterCheck.surface(map.doc, id_)
	var w: Dictionary = _wet.get(id_, {})
	if w.is_empty() or w["rect"] != r or int(w["gen"]) != HeightField.generation:
		if probe == null or (_t_end >= 0 and _checked_any and Time.get_ticks_msec() >= _t_end):
			_incomplete = _incomplete or probe != null
			return w.get("tex") if not w.is_empty() and w["rect"] == r else null
		_checked_any = true
		var g := WaterFit.sample(probe.heights, r, WET_SAMPLES)
		w = {"rect": r, "gen": HeightField.generation, "g": g, "y": NAN, "tex": null}
		_wet[id_] = w
	if w["y"] != y:
		w["y"] = y
		w["tex"] = null
		var g: WaterFit.Grid = w["g"]
		var px := PackedByteArray()
		px.resize(g.h.size() * 4)
		var known := false
		for i in g.h.size():
			var d := y - g.h[i]
			known = known or g.h[i] > WaterFit.UNKNOWN
			px[i * 4] = WET.r8
			px[i * 4 + 1] = WET.g8
			px[i * 4 + 2] = WET.b8
			px[i * 4 + 3] = 0 if d <= 0.0 else int(lerpf(110.0, 215.0, clampf(d / 25.0, 0.0, 1.0)))
		if known:
			w["tex"] = ImageTexture.create_from_image(Image.create_from_data(g.cols, g.rows, false, Image.FORMAT_RGBA8, px))
	return w["tex"]


func boxes(map: MapView) -> Array:
	return map.doc.ids_of_kind("water_box").filter(func(i: String) -> bool: return map.doc.has_pos(i))


func draw(map: MapView) -> void:
	_map = map
	_watch_sculpt(map)
	_t_end = Time.get_ticks_msec() + BUDGET_MS  # the boxes in view are checked first, the rest in publish() below
	_checked_any = false
	_incomplete = false
	_look(map)
	_draw_boxes(map)
	publish(map)
	_t_end = -1
	if _incomplete:
		redraw_next_frame(map)  # the lakes still due are checked in the next frames


func _draw_boxes(map: MapView) -> void:
	for id_: String in boxes(map):
		var r := WaterCheck.rect(map.doc, id_)
		var a := map.world_to_screen(r.position)
		var b := map.world_to_screen(r.end)
		var sr := Rect2(Vector2(minf(a.x, b.x), minf(a.y, b.y)), (b - a).abs())
		if not sr.grow(40).intersects(Rect2(Vector2.ZERO, map.size)):
			continue
		var picked := map.selection.ids.has(id_) if map.selection != null else false
		var res := check(map, id_)
		var tex: Texture2D = wet_texture(map, id_) if maxf(sr.size.x, sr.size.y) >= WET_MIN_PX or picked else null
		map.draw_rect(sr, DRY if tex != null else FILL)
		if tex != null:  # (the samples lie on the box's rim: the outer half texels reach past it)
			map.draw_texture_rect_region(tex, sr, Rect2(Vector2(0.5, 0.5), r.size / (_wet[id_]["g"] as WaterFit.Grid).step))
		if res.is_empty():  # not checked yet (budget): the outline alone
			map.draw_rect(sr, LINE, false, 2.5 if picked else 1.5)
			continue
		if res["buried"]:
			_hatch(map, sr, BURIED)
		map.draw_rect(sr, BURIED if res["buried"] else LINE, false, 2.5 if picked else 1.5)
		var dot := clampf(2.0 + map.scale_px * 2.0, 2.0, 4.0)
		for p: Vector2 in res["low_points"]:
			map.draw_circle(map.world_to_screen(p), dot, LOW)
		if picked or not (res["warnings"] as Array).is_empty():
			var y := float(res["surface"]) - HeightField.SEA
			var t := "%s: water %.1f m, %.0f m deep" % [map.doc.display_name(id_), y, WaterCheck.depth(map.doc, id_)]
			if res["buried"]:
				t += " · under ground"
			elif res["low_share"] > WaterCheck.RIM_LOW_SHARE:
				t += " · rim %d %% below the water" % roundi(100.0 * res["low_share"])
			elif not res["known"]:
				t += " · ground unknown (build once)"
			map.label_layer.queue(map, t, Vector2(sr.get_center().x, sr.position.y - 10), 185 if picked else 120,
				Color(1, 0.75, 0.6) if not (res["warnings"] as Array).is_empty() else Color(0.75, 0.88, 1.0), 12, "centre")


## R3-a: every box's warnings (the builder's wording) as validator rows of the background source "water", at most once per PUBLISH_MS
## (from draw: the checks need the map's ground).
func publish(map: MapView, force: bool = false) -> void:
	var now := Time.get_ticks_msec()
	if validator == null or (not force and now - _published < PUBLISH_MS):
		return
	_published = now
	var items: Array = []
	for id_: String in boxes(map):
		var res := check(map, id_, force)
		if res.is_empty():
			continue  # not checked yet: its warnings arrive with a later publish
		for i in (res["warnings"] as Array).size():
			items.append({"rule": res["rules"][i], "text": res["warnings"][i], "entity": id_})
	validator.publish("water", items)


func _hatch(map: MapView, sr: Rect2, col: Color) -> void:
	var step := 10.0
	var x := sr.position.x - sr.size.y
	while x < sr.end.x:
		var p0 := Vector2(x, sr.end.y)
		var p1 := Vector2(x + sr.size.y, sr.position.y)
		# clip the 45 degree line to the rectangle
		if p0.x < sr.position.x:
			p0 = Vector2(sr.position.x, sr.end.y - (sr.position.x - p0.x))
		if p1.x > sr.end.x:
			p1 = Vector2(sr.end.x, sr.position.y + (p1.x - sr.end.x))
		if p0.x <= p1.x:
			map.draw_line(p0, p1, Color(col, 0.45), 1.0)
		x += step


## The box whose outline is under the point (the inside stays free: a lake must not hide what lies in it).
func pick(map: MapView, screen: Vector2) -> String:
	for id_: String in boxes(map):
		var r := WaterCheck.rect(map.doc, id_)
		var a := map.world_to_screen(r.position)
		var b := map.world_to_screen(r.end)
		var sr := Rect2(Vector2(minf(a.x, b.x), minf(a.y, b.y)), (b - a).abs())
		if sr.grow(PICK_PX).has_point(screen) and not sr.grow(-PICK_PX).has_point(screen):
			return id_
	return ""
