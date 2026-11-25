class_name ScatterChannel
extends BrushChannel
## S1 (docs/brush-design.md §5, roadmap §2.7): the Scatter brush. It places ENTITIES, not tiles: the members of the active
## scatter set (a `group` entity whose `scatter` prop holds the set: models + weights, density per 100 m², minimum spacing,
## random yaw, align to slope, sink depth, slope / height limits). Paint adds `prop` children under the set's group by
## Poisson-disc darts inside the brush circle, never closer than `spacing` to any member (existing or new), skipping locked
## areas (pads, road beds: the build's locked.png), too steep or too high / low ground; the circle never gets more than
## `density` per 100 m² however often it is painted over. Erase (mode 1, or Shift) removes the set's members inside the
## circle. One stroke = ONE Batch (AddEntity / RemoveEntity). Members are normal props (`objects_place.py` builds them, they
## reload live); they go to the location `scatter_<set name>` split into 512 m cells (`location_grid`), and a cell never gets
## more than MAX_PER_CELL (one streamed location stays a sane size).

const DEFAULTS := {"models": [], "density": 2.0, "spacing": 3.0, "random_yaw": true, "align": false, "sink": 0.0,
	"slope_max": 35.0, "height_min": -50.0, "height_max": 3000.0, "seed": 1}
const CELL := 512.0
const MAX_PER_CELL := 1500  ## [assumption] members per 512 m streamed location: vanilla's busiest props cells hold ~1,000
const TRIES := 30  ## darts per wanted member

var doc: Document
var layer := ""  ## the island layer the sets live in
var set_id := ""  ## the active scatter set (a group with a `scatter` prop); "" = none
var ground := Callable()  ## (world X/Z) -> ground height above sea, NAN unknown (slope / height limits, align)
var locked := Callable()  ## (world X/Z) -> locked flags (0 = free; the height channel's locked.png)
var pending: Array = []  ## this stroke's new members: [{pos: Vector2, model, yaw, tilt, roll}]
var removing: Dictionary = {}  ## this stroke's erased member ids

var _erase := false
var _rng := RandomNumberGenerator.new()
var _grid: Dictionary = {}  # Vector2i (spacing cell) -> [world X/Z of members / pending] for the spacing test
var _grid_step := 3.0
var _cell_counts: Dictionary = {}  # Vector2i (512 m cell) -> member count
var refused := ""  ## why the last dab placed less than wanted ("" = nothing refused)


func _init() -> void:
	id = "scatter"
	title = "Scatter"


func modes() -> Array:
	return ["Paint", "Erase"]


## The active set's settings (DEFAULTS filled in).
func settings(gid: String = "") -> Dictionary:
	var g := gid if gid != "" else set_id
	if doc == null or not doc.has_entity(g):
		return DEFAULTS.duplicate(true)
	var s = doc.get_entity(g).props.get("scatter", {})
	return DEFAULTS.merged(s if s is Dictionary else {}, true)


## The scatter sets of the document (groups with a `scatter` prop), in tree order.
static func sets_of(doc: Document) -> Array:
	return doc.ids_of_kind("group").filter(func(id: String) -> bool: return doc.get_entity(id).props.get("scatter") is Dictionary)


## ONE undo step: a new scatter set (a group named scatter_N under `parent`, at world X/Z w) with these models. Returns its id.
static func new_set(doc: Document, parent: String, w: Vector2, models: Array) -> String:
	var lp := Placement.local_pos(doc, "group", parent, w, NAN)
	var layer := doc.layer_of(parent) if doc.get_entity(parent).kind != "layer" else parent
	var props := Placement.new_props(doc, "group", layer, lp, {"name": Placement.unique_name(doc, layer, "scatter_1")})
	var s := DEFAULTS.duplicate(true)
	s["models"] = models.duplicate(true)
	s["seed"] = randi() % 100000
	props["scatter"] = s
	var gid := doc.new_id()
	var c := Commands.AddEntity.new("group", parent, props, gid)
	c.label = "Add scatter set %s" % props["name"]
	doc.execute(c)
	return gid


func members() -> Array:
	if doc == null or not doc.has_entity(set_id):
		return []
	return doc.children_of(set_id).filter(func(id: String) -> bool: return doc.get_entity(id).kind == "prop")


# --- stroke ---------------------------------------------------------------------------------------

func begin_stroke(mods: Dictionary, _at: Vector2) -> void:
	_erase = mode == 1 or bool(mods.get("shift", false))
	pending = []
	removing = {}
	refused = ""
	var s := settings()
	_rng.seed = int(s["seed"]) * 7919 + Time.get_ticks_usec()
	_grid_step = maxf(0.5, float(s["spacing"]))
	_grid = {}
	_cell_counts = {}
	for id: String in members():
		var w := doc.world_pos(id)
		_add_grid(w)
		var c := _cell(w)
		_cell_counts[c] = int(_cell_counts.get(c, 0)) + 1


func dab(w: Vector2, brush: Brush) -> void:
	if doc == null or not doc.has_entity(set_id):
		return
	var r := brush.radius
	if _erase:
		for id: String in members():
			if not removing.has(id) and doc.world_pos(id).distance_to(w) <= r:
				removing[id] = true
		pending = pending.filter(func(p: Dictionary) -> bool: return (p["pos"] as Vector2).distance_to(w) > r)
		return
	var s := settings()
	var models: Array = s["models"]
	if models.is_empty():
		refused = "the set has no models: add one in the Scatter options"
		return
	var want := int(floor(float(s["density"]) / 100.0 * PI * r * r * clampf(brush.strength * 2.0, 0.05, 1.0)))
	var have := 0
	for p: Vector2 in _near(w, r):
		if p.distance_to(w) <= r:
			have += 1
	var add := want - have
	var tries := maxi(add, 0) * TRIES
	while add > 0 and tries > 0:
		tries -= 1
		var a := _rng.randf() * TAU
		var p := w + Vector2(cos(a), sin(a)) * r * sqrt(_rng.randf())
		var why := _refuse(p, s)
		if why != "":
			refused = why
			continue
		var m := _pick_model(models)
		var yaw := snappedf(_rng.randf_range(0.0, 360.0), 0.1) if bool(s["random_yaw"]) else 0.0
		var tr := Placement.slope_tilt(ground, p, yaw) if bool(s["align"]) and ground.is_valid() else Vector2.ZERO
		pending.append({"pos": p, "model": m, "yaw": yaw, "tilt": tr.x, "roll": tr.y})
		_add_grid(p)
		var c := _cell(p)
		_cell_counts[c] = int(_cell_counts.get(c, 0)) + 1
		add -= 1


## ST-4: a placed stamp scattered with the active set: as many members as the set's density asks for over the stamp's weighted area
## (weight x strength = the share of the density), darts picked by weight, the usual refusals (spacing, locked, slope, height, full
## cell). Opposite (polarity < 0) erases the members under the stamp's footprint instead. ONE Batch (own undo step, the set's scope).
func place_stamp(spec: StampField.Spec, origin: Vector2, limit: Vector2i) -> Command:
	if doc == null or not doc.has_entity(set_id):
		return null
	var win := StampField.window(spec, origin, limit)
	if win.is_empty():
		return null
	begin_stroke({}, spec.centre)
	var sz: Vector2i = win["size"]
	var n0: Vector2i = win["n0"]
	var w: PackedFloat32Array = win["w"]
	var area := 0.0
	var cum := PackedFloat32Array()
	cum.resize(w.size())
	for i in w.size():
		area += maxf(w[i], 0.0)
		cum[i] = area
	if area <= 0.0:
		return null
	var node_m := TileStore.STEP
	if spec.polarity < 0.0:  # erase the members whose nodes carry weight
		_erase = true
		for id: String in members():
			var q := (doc.world_pos(id) - origin) / node_m - Vector2(n0)
			var cx := roundi(q.x)
			var cy := roundi(q.y)
			if cx >= 0 and cy >= 0 and cx < sz.x and cy < sz.y and w[cy * sz.x + cx] * spec.strength > 0.5:
				removing[id] = true
		return end_stroke()
	var s := settings()
	var models: Array = s["models"]
	if models.is_empty():
		refused = "the set has no models: add one in the Scatter options"
		return null
	var want := int(floor(float(s["density"]) / 100.0 * area * node_m * node_m * clampf(spec.strength, 0.0, 1.0)))
	var tries := want * TRIES
	while want > 0 and tries > 0:
		tries -= 1
		var x := _rng.randf() * area
		var lo := 0
		var hi := cum.size() - 1
		while lo < hi:  # first cell whose cumulative weight reaches x
			var mid := (lo + hi) / 2
			if cum[mid] < x:
				lo = mid + 1
			else:
				hi = mid
		var node := Vector2(n0) + Vector2(lo % sz.x, lo / sz.x)
		var p := origin + (node + Vector2(_rng.randf() - 0.5, _rng.randf() - 0.5)) * node_m
		if _refuse(p, s) != "":
			continue
		var yaw := snappedf(_rng.randf_range(0.0, 360.0), 0.1) if bool(s["random_yaw"]) else 0.0
		var tr := Placement.slope_tilt(ground, p, yaw) if bool(s["align"]) and ground.is_valid() else Vector2.ZERO
		pending.append({"pos": p, "model": _pick_model(models), "yaw": yaw, "tilt": tr.x, "roll": tr.y})
		_add_grid(p)
		var c := _cell(p)
		_cell_counts[c] = int(_cell_counts.get(c, 0)) + 1
		want -= 1
	return end_stroke()


## Why a point cannot take a member ("" = it can): spacing, locked, slope, height, the cell's limit.
func _refuse(p: Vector2, s: Dictionary) -> String:
	var sp := float(s["spacing"])
	for q: Vector2 in _near(p, sp):
		if q.distance_to(p) < sp:
			return "spacing"
	if locked.is_valid() and int(locked.call(p)) != 0:
		return "locked (a pad or a road bed)"
	if int(_cell_counts.get(_cell(p), 0)) >= MAX_PER_CELL:
		return "this 512 m cell is full (%d)" % MAX_PER_CELL
	if ground.is_valid():
		var h := float(ground.call(p))
		if not is_nan(h):
			if h < float(s["height_min"]) or h > float(s["height_max"]):
				return "height limit"
			var dx := float(ground.call(p + Vector2(1, 0))) - float(ground.call(p - Vector2(1, 0)))
			var dz := float(ground.call(p + Vector2(0, 1))) - float(ground.call(p - Vector2(0, 1)))
			if not is_nan(dx) and not is_nan(dz) and rad_to_deg(atan(Vector2(dx, dz).length() / 2.0)) > float(s["slope_max"]):
				return "too steep"
	return ""


func _pick_model(models: Array) -> String:
	var total := 0.0
	for m in models:
		total += maxf(0.0, float(m.get("weight", 1.0))) if m is Dictionary else 1.0
	var x := _rng.randf() * total
	for m in models:
		var wgt := maxf(0.0, float(m.get("weight", 1.0))) if m is Dictionary else 1.0
		if x <= wgt:
			return str(m.get("asset", "")) if m is Dictionary else str(m)
		x -= wgt
	var last = models[-1]
	return str(last.get("asset", "")) if last is Dictionary else str(last)


## The 4096 m cell a point is counted in (the per-cell cap only; any fixed offset works, so it is the same at any world size and origin).
func _cell(w: Vector2) -> Vector2i:
	return Vector2i(floori((w.x + 16384.0) / CELL), floori((w.y + 16384.0) / CELL))


func _add_grid(w: Vector2) -> void:
	var k := Vector2i(floori(w.x / _grid_step), floori(w.y / _grid_step))
	if not _grid.has(k):
		_grid[k] = []
	_grid[k].append(w)


## Members and pending points within r of w (from the spacing grid; erased ones still count until the stroke ends).
func _near(w: Vector2, r: float) -> Array:
	var out: Array = []
	var n := ceili(r / _grid_step)
	var k0 := Vector2i(floori(w.x / _grid_step), floori(w.y / _grid_step))
	for dz in range(-n, n + 1):
		for dx in range(-n, n + 1):
			out.append_array(_grid.get(k0 + Vector2i(dx, dz), []))
	return out


func end_stroke() -> Command:
	if doc == null or not doc.has_entity(set_id) or (pending.is_empty() and removing.is_empty()):
		pending = []
		removing = {}
		return null
	var gname := str(doc.get_prop(set_id, "name"))
	var gxf: Array = doc.world_xf(set_id)
	var gy := float(doc.world_xf3(set_id)[0].y) if doc.has_pos(set_id) else 0.0
	var s := settings()
	var cmds: Array = []
	for id: String in removing:
		cmds.append(Commands.RemoveEntity.new(id))
	var used := {}
	for e: Entity in doc.entities.values():
		if e.kind != "layer" and doc.layer_of(e.id) == doc.layer_of(set_id):
			used[str(e.props.get("name", ""))] = true
	var n := 1
	for p: Dictionary in pending:
		var base := Placement.ident(str(p["model"]).get_file().get_basename())
		while used.has("%s_%d" % [base, n]):
			n += 1
		var nm := "%s_%d" % [base, n]
		used[nm] = true
		var l := Document.rot((p["pos"] as Vector2) - gxf[0], -float(gxf[1]))
		var props := {"name": nm, "pos": [snappedf(l.x, 0.01), snappedf(-float(s["sink"]) - gy, 0.01), snappedf(l.y, 0.01)],
			"yaw": snappedf(fposmod(float(p["yaw"]) - float(gxf[1]), 360.0), 0.1), "asset": p["model"], "ground": true,
			"location": Placement.ident("scatter_" + gname), "location_grid": CELL}
		if bool(s["align"]):
			props["tilt"] = p["tilt"]
			props["roll"] = p["roll"]
		cmds.append(Commands.AddEntity.new("prop", set_id, props, doc.new_id()))
	var added := pending.size()
	var gone := removing.size()
	pending = []
	removing = {}
	var label := "Scatter %d in %s" % [added, gname] if gone == 0 else ("Erase %d from %s" % [gone, gname] if added == 0 else
		"Scatter %d, erase %d in %s" % [added, gone, gname])
	return Commands.Batch.new(cmds, label, doc.scope_of(set_id))


func cancel_stroke() -> void:
	pending = []
	removing = {}


func readout(w: Vector2) -> String:
	if doc == null or not doc.has_entity(set_id):
		return "Scatter: make or pick a set in the options"
	var n := members().size()
	var t := "%s: %d members · %.1f per 100 m² · spacing %.1f m" % [doc.display_name(set_id), n, float(settings()["density"]),
		float(settings()["spacing"])]
	if locked.is_valid() and int(locked.call(w)) != 0:
		t += " · locked here"
	return t + (" · %s" % refused if refused != "" else "")


func locked_at(w: Vector2) -> int:
	return int(locked.call(w)) if locked.is_valid() else 0


## The stroke's new members (dots) and the members that will go (crosses) under the brush.
func draw_preview(map, _at: Vector2, _brush: Brush) -> void:
	for p: Dictionary in pending:
		map.draw_circle(map.world_to_screen(p["pos"]), 2.5, Color(0.6, 1.0, 0.5, 0.9))
	for id: String in removing:
		if doc.has_entity(id):
			var sp: Vector2 = map.world_to_screen(doc.world_pos(id))
			map.draw_line(sp + Vector2(-3, -3), sp + Vector2(3, 3), Color(1, 0.4, 0.3, 0.9), 1.5)
			map.draw_line(sp + Vector2(-3, 3), sp + Vector2(3, -3), Color(1, 0.4, 0.3, 0.9), 1.5)
