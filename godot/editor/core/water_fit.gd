class_name WaterFit
extends RefCounted
## Fills a hollow (a caldera, a dug basin) with water: from a point in it, how high the water can stand before it runs out, the shore at a
## level, and the few water boxes that cover it. The game only knows axis-aligned boxes with a flat top, so a box may lie over the lake and
## under dry ground, but never over ground that is lower than the water outside the lake: there it would hang in mid-air. Boxes that touch
## at the same level are ONE lake (`lake_of`): its level changes as a whole and it is fitted again (`refit`) when it was made here (`fit`).
## `many` is GroundProbe.heights: PackedVector2Array of world X/Z -> world heights (NAN = unknown).

const SEA := HeightField.SEA
const WINDOW := 512.0  ## m: the first look around the point; doubled while the hollow turns out bigger
const MAX_WINDOW := 8192.0
const COARSE := 96  ## samples a side of the look around
const FINE := 128  ## samples a side of the lake itself
const MIN_STEP := 2.0  ## m: the terrain's own grid
const MIN_DEPTH := 1.0  ## m: a hollow shallower than this is none
const START_FILL := 2.0 / 3.0  ## a new lake stands this far between the bed and the rim
const UNDER_BED := 5.0  ## m the boxes reach below the lowest bed
const MAX_LAKE_BOXES := 24
const MAX_PROJECT_BOXES := 128  ## terrain_gen_water.MAX_BOXES: the build takes no more
const LEAST := 0.005  ## a box that would add less than this share of the lake is left out
const UNKNOWN := -1.0e9  ## the height of a sample without ground: water would run out there


class Grid:
	var o := Vector2.ZERO
	var step := 1.0
	var cols := 0
	var rows := 0
	var h := PackedFloat64Array()

	func at(i: int) -> Vector2:
		return o + Vector2(i % cols, i / cols) * step

	func index(w: Vector2) -> int:
		var c := ((w - o) / step).round()
		return clampi(int(c.y), 0, rows - 1) * cols + clampi(int(c.x), 0, cols - 1)


static func sample(many: Callable, r: Rect2, count: int) -> Grid:
	var g := Grid.new()
	g.o = r.position
	g.step = maxf(MIN_STEP, maxf(r.size.x, r.size.y) / count)
	g.cols = ceili(r.size.x / g.step) + 1
	g.rows = ceili(r.size.y / g.step) + 1
	var pts := PackedVector2Array()
	pts.resize(g.cols * g.rows)
	for i in pts.size():
		pts[i] = g.at(i)
	g.h = many.call(pts)
	for i in g.h.size():
		if is_nan(g.h[i]):
			g.h[i] = UNKNOWN
	return g


## The samples under water when it stands at `level` and starts at sample `seed_`: 1 = lake. EMPTY when it runs out: past the grid's edge or
## into the sea.
static func flood(g: Grid, seed_: int, level: float) -> PackedByteArray:
	var mask := PackedByteArray()
	var h := g.h
	var cols := g.cols
	var last_row := (g.rows - 1) * cols
	if h[seed_] >= level:
		return mask
	mask.resize(h.size())
	var floor_ := SEA if h[seed_] >= SEA else UNKNOWN + 1.0  # (a pit dug below sea level may go down there)
	var offs := PackedInt32Array([-cols - 1, -cols, -cols + 1, -1, 1, cols - 1, cols, cols + 1])
	var stack := PackedInt32Array([seed_])
	mask[seed_] = 1
	while not stack.is_empty():
		var i := stack[stack.size() - 1]
		stack.resize(stack.size() - 1)
		var c := i % cols
		if c == 0 or c == cols - 1 or i < cols or i >= last_row:
			return PackedByteArray()
		for d in offs:
			var j := i + d
			if mask[j] == 0 and h[j] < level:
				if h[j] < floor_:
					return PackedByteArray()
				mask[j] = 1
				stack.append(j)
	return mask


## The highest level the hollow round sample `seed_` holds in this grid; NAN = it holds none.
static func spill(g: Grid, seed_: int) -> float:
	var lo := g.h[seed_] + 0.1
	if g.h[seed_] <= UNKNOWN or flood(g, seed_, lo).is_empty():
		return NAN
	var hi := lo
	for v in g.h:
		hi = maxf(hi, v)
	while hi - lo > 0.2:
		var mid := (lo + hi) * 0.5
		if flood(g, seed_, mid).is_empty():
			hi = mid
		else:
			lo = mid
	return lo


## The lake round world point `at`: {ok, why, level, spill (how high it could stand), bottom, rects: [Rect2], left (share of the lake no box
## covers)}. `level` NAN = a new lake: START_FILL between bed and rim.
static func plan(many: Callable, at: Vector2, level := NAN, max_boxes := MAX_LAKE_BOXES) -> Dictionary:
	var g: Grid = null
	var top := NAN
	var mask := PackedByteArray()
	var w := WINDOW
	while w <= MAX_WINDOW:
		var n := sample(many, Rect2(at - Vector2(w, w) * 0.5, Vector2(w, w)), COARSE)
		var s := n.index(at)
		if is_nan(level):  # how much does it hold? A bigger look that finds no more ends the search
			var t := spill(n, s)
			if not is_nan(t) and (is_nan(top) or t > top + maxf(1.0, 0.05 * (top - n.h[s]))):
				top = t
				g = n
			elif not is_nan(top):
				break
		else:
			mask = flood(n, s, level)
			if not mask.is_empty() or n.h[s] >= level:
				g = n
				break
		w *= 2.0
	if g == null:
		if not is_nan(level):
			var most := plan(many, at)
			if most["ok"]:
				return {"ok": false, "spill": most["spill"], "why": "the water runs out over the rim: this basin holds up to %.1f m" % (float(most["spill"]) - SEA)}
		return {"ok": false, "spill": NAN, "why": "no hollow here that holds water"}
	if is_nan(level):
		mask = flood(g, g.index(at), top)
	if mask.is_empty():
		return {"ok": false, "spill": NAN, "why": "the ground here is above the water"}
	# the lake itself, closer: its deepest sample leads to it in the finer grid
	var deep := -1
	var box := Rect2(at, Vector2.ZERO)
	for i in mask.size():
		if mask[i] == 1:
			box = box.expand(g.at(i))
			if deep < 0 or g.h[i] < g.h[deep]:
				deep = i
	var f := sample(many, box.grow(g.step * 2.5), FINE)
	var start := f.index(g.at(deep))
	if is_nan(level):
		top = spill(f, start)
		if is_nan(top) or top - f.h[start] < MIN_DEPTH:
			return {"ok": false, "spill": top, "why": "no hollow here that holds water"}
		level = snappedf(f.h[start] + (top - f.h[start]) * START_FILL, 0.1)
	mask = flood(f, start, level)
	if mask.is_empty():
		return {"ok": false, "spill": NAN, "why": "the water runs out over the rim: lower the level"}
	var bottom := INF
	for i in mask.size():
		if mask[i] == 1:
			bottom = minf(bottom, f.h[i])
	var c := cover(f, mask, level, max_boxes)
	return {"ok": true, "why": "", "level": level, "spill": top, "bottom": bottom, "rects": c[0], "left": c[1]}


## [the rectangles that cover the lake `mask`, the share of it left uncovered]. Works on the squares between four samples: one with a lake
## sample needs water, one with a sample below the water that is not the lake's must stay free. The biggest gain first; a later box never
## lies over water an earlier one has.
static func cover(g: Grid, mask: PackedByteArray, level: float, max_boxes: int) -> Array:
	var qc := g.cols - 1
	var qr := g.rows - 1
	var need := PackedByteArray()
	var bad := PackedByteArray()
	need.resize(qc * qr)
	bad.resize(qc * qr)
	var todo := 0
	for i in mask.size():
		var lake := mask[i] == 1
		if not lake and g.h[i] >= level:
			continue
		var c := i % g.cols
		var r := i / g.cols
		for q: Vector2i in [Vector2i(c - 1, r - 1), Vector2i(c, r - 1), Vector2i(c - 1, r), Vector2i(c, r)]:
			if q.x < 0 or q.y < 0 or q.x >= qc or q.y >= qr:
				continue
			var k := q.y * qc + q.x
			if not lake:
				bad[k] = 1
			elif need[k] == 0:
				need[k] = 1
				todo += 1
	var total := todo
	var out: Array = []
	while todo > 0 and out.size() < max_boxes:
		var sn := _sums(need, qc, qr)
		var sb := _sums(bad, qc, qr)
		var all := _trim(sn, qc, Rect2i(0, 0, qc, qr))
		var best := Rect2i()
		var gain := 0
		if _sum(sb, qc, all) == 0:
			best = all
			gain = todo
		else:
			for s: Vector2i in _seeds(need, qc, all):
				for order in 3:
					var r := _grow(sb, qc, s, all, order)
					var n := _sum(sn, qc, r)
					if n > gain:
						gain = n
						best = r
		if gain == 0 or (not out.is_empty() and gain < total * LEAST):
			break
		best = _trim(sn, qc, best)
		for y in range(best.position.y, best.end.y):
			for x in range(best.position.x, best.end.x):
				var k := y * qc + x
				if need[k] == 1:
					need[k] = 0
					bad[k] = 1
		todo -= gain
		out.append(Rect2(g.o + Vector2(best.position) * g.step, Vector2(best.size) * g.step))
	return [out, float(todo) / maxi(total, 1)]


static func _sums(a: PackedByteArray, qc: int, qr: int) -> PackedInt32Array:
	var out := PackedInt32Array()
	out.resize((qc + 1) * (qr + 1))
	for y in qr:
		var run := 0
		for x in qc:
			run += a[y * qc + x]
			out[(y + 1) * (qc + 1) + x + 1] = out[y * (qc + 1) + x + 1] + run
	return out


static func _sum(s: PackedInt32Array, qc: int, r: Rect2i) -> int:
	var a := r.position.y * (qc + 1)
	var b := r.end.y * (qc + 1)
	return s[b + r.end.x] - s[b + r.position.x] - s[a + r.end.x] + s[a + r.position.x]


## Up to about 40 squares that still need water, spread over the lake.
static func _seeds(need: PackedByteArray, qc: int, r: Rect2i) -> Array:
	var out: Array = []
	var stride := maxi(1, maxi(r.size.x, r.size.y) / 8)
	for pass_ in 2:  # what is left may be thinner than the stride: then every square, thinned out
		for y in range(r.position.y + (stride / 2 if pass_ == 0 else 0), r.end.y, stride if pass_ == 0 else 1):
			for x in range(r.position.x + (stride / 2 if pass_ == 0 else 0), r.end.x, stride if pass_ == 0 else 1):
				if need[y * qc + x] == 1:
					out.append(Vector2i(x, y))
		if out.size() >= 6:
			break
	if out.size() > 40:
		var thin: Array = []
		for i in 40:
			thin.append(out[i * out.size() / 40])
		return thin
	return out


## The square `s` grown to all sides inside `lim` as far as nothing bad is in it. order 0 = along X first, 1 = along Z first, 2 = evenly.
static func _grow(sb: PackedInt32Array, qc: int, s: Vector2i, lim: Rect2i, order: int) -> Rect2i:
	var r := Rect2i(s, Vector2i.ONE)
	var sides: Array = [SIDE_TOP, SIDE_BOTTOM, SIDE_LEFT, SIDE_RIGHT] if order == 1 else [SIDE_LEFT, SIDE_RIGHT, SIDE_TOP, SIDE_BOTTOM]
	for by: int in ([4, 2, 1] if order == 2 else [32, 8, 2, 1]):
		var moved := true
		while moved:
			moved = false
			for side: int in sides:
				var n := r.grow_side(side, by).intersection(lim)
				while n != r and _sum(sb, qc, n) == 0:
					r = n
					moved = true
					if order == 2:
						break
					n = r.grow_side(side, by).intersection(lim)
	return r


## `r` without the rows and columns at its sides that need no water.
static func _trim(sn: PackedInt32Array, qc: int, r: Rect2i) -> Rect2i:
	while r.size.x > 1 and _sum(sn, qc, Rect2i(r.position, Vector2i(1, r.size.y))) == 0:
		r = r.grow_side(SIDE_LEFT, -1)
	while r.size.x > 1 and _sum(sn, qc, Rect2i(r.end.x - 1, r.position.y, 1, r.size.y)) == 0:
		r = r.grow_side(SIDE_RIGHT, -1)
	while r.size.y > 1 and _sum(sn, qc, Rect2i(r.position, Vector2i(r.size.x, 1))) == 0:
		r = r.grow_side(SIDE_TOP, -1)
	while r.size.y > 1 and _sum(sn, qc, Rect2i(r.position.x, r.end.y - 1, r.size.x, 1)) == 0:
		r = r.grow_side(SIDE_BOTTOM, -1)
	return r


# --- the project's boxes (callers open the interaction: one undo step) --------------------------------

## The box and every water box joined to it: touching, at the same level.
static func lake_of(doc: Document, id: String) -> Array:
	var all := WaterCheck.surfaces(doc)
	var out: Array = [id] if all.has(id) else []
	var i := 0
	while i < out.size():
		for o: String in all:
			if not out.has(o) and WaterCheck.joined(all[out[i]], all[o]):
				out.append(o)
		i += 1
	return out


## Puts the surface of all these boxes at world height y.
static func set_level(doc: Document, ids: Array, y: float) -> void:
	for id: String in ids:
		if doc.has_entity(id):
			doc.set_property(id, "pos", WaterCheck.at_level(doc, id, y))


## Makes box `id` (and the boxes joined to it) the lake round `at`: more boxes are added, spare ones removed. `level` NAN = a new lake.
## The plan with "ids" and "before" (how many boxes there were); not ok = nothing changed.
static func fill(doc: Document, id: String, many: Callable, at: Vector2, level := NAN) -> Dictionary:
	var ids := lake_of(doc, id)
	var others := doc.ids_of_kind("water_box").size() - ids.size()
	var res := plan(many, at, level, clampi(MAX_PROJECT_BOXES - others, 1, MAX_LAKE_BOXES))
	res["before"] = ids.size()
	res["ids"] = ids
	if not res["ok"]:
		return res
	var depth := snappedf(float(res["level"]) - float(res["bottom"]) + UNDER_BED, 0.1)
	var made: Array = []
	for r: Rect2 in res["rects"]:
		var b: String = ids[made.size()] if made.size() < ids.size() else _another(doc, id)
		_set_rect(doc, b, r, float(res["level"]), depth)
		made.append(b)
	for k in range(made.size(), ids.size()):
		doc.remove_entity(ids[k])
	res["ids"] = made
	return res


## After a change of level: a lake made by `fill` gets the shape of its new level. {} = not one of those.
static func refit(doc: Document, id: String, many: Callable) -> Dictionary:
	if not doc.has_entity(id) or not bool(doc.get_entity(id).props.get("fit", false)):
		return {}
	var at := WaterCheck.rect(doc, id).get_center()
	var deep := INF
	for b: String in lake_of(doc, id):  # start at the lowest ground of its boxes: a middle may be an island
		var r := WaterCheck.rect(doc, b)
		var g := sample(many, r, 12)
		for i in g.h.size():
			if g.h[i] < deep and g.h[i] > UNKNOWN and r.has_point(g.at(i)):
				deep = g.h[i]
				at = g.at(i)
	return fill(doc, id, many, at, WaterCheck.surface(doc, id))


static func _another(doc: Document, like: String) -> String:
	var e: Entity = doc.get_entity(like)
	var props: Dictionary = e.props.duplicate(true)
	props["name"] = Placement.unique_name(doc, doc.layer_of(like), str(e.props.get("name", "water_box")))
	return doc.add_entity("water_box", e.parent, props)


static func _set_rect(doc: Document, id: String, r: Rect2, y: float, depth: float) -> void:
	var p := BoxShape.pose(doc, id)
	p["centre"] = r.get_center()
	p["size"] = Vector2(r.size.y, r.size.x) if WaterCheck.swapped(doc, id) else r.size
	BoxShape.write(doc, id, p)
	set_level(doc, [id], y)
	doc.set_property(id, "depth", depth)
	doc.set_property(id, "fit", true)


## What to tell the user about a `fill` / `refit`.
static func describe(res: Dictionary) -> String:
	if res.is_empty():
		return ""
	if not res["ok"]:
		return str(res["why"]).left(1).to_upper() + str(res["why"]).substr(1)
	var t := "Lake at %.1f m, %.0f m deep, %d box%s" % [float(res["level"]) - SEA, float(res["level"]) - float(res["bottom"]),
		(res["rects"] as Array).size(), "" if (res["rects"] as Array).size() == 1 else "es"]
	if not is_nan(float(res["spill"])):
		t += "; the basin holds up to %.1f m" % (float(res["spill"]) - SEA)
	if float(res["left"]) > 0.02:
		t += "; %d %% of the lake has no water (too thin a rim for boxes there)" % roundi(100.0 * float(res["left"]))
	return t
