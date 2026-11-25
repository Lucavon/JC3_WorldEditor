class_name Bridges
extends RefCounted
## B1c (docs/work-plans/wave3.md 2.1, contract C3): the editor's pure model of vanilla bridges. The table of offered bridges (`from` ids with
## span, pillars and foot windows, written by `bridge_place.py spans --json`; until it lands the fixture copy of B1 section 5), which of them cover a
## gap between two clicks, where the deck, end caps and pillars stand in the world, and how each pillar's foot window meets the ground.
## No nodes, no document changes: BridgeTool, BridgeLayer and BridgeSection call it.
## The table is `bridge_place.py spans --json` ({frame, bridges: [{from, label, type, span, n, deck_width, deck_y, ends: [[x, y, z] x 2], pillars: [{pos: [x, z],
## levels, legs, window}], dlc, persist, obstacle ...}]}, deck-local frame); `load_spans` adds what the editor needs (kind, end_a / end_b, pillar x / z and footprint).
##
## Frame of a bridge (C3): the entity's `pos` is the deck centre (X/Z; y ignored) and `yaw` the deck axis (yaw 0 = along +X, Document.rot's
## convention: world = centre + rot(local, yaw)); a pillar's `x` runs along the deck, `z` across it. Heights: `deck_y` = world height of the
## CBridgeEnd origins (absent = the higher of the ground at the two end origins); a pillar's `window` = [lo, hi] relative to deck_y, the range in
## which the ground under its legs lets the foundation (4 x 4 m plinth, 19 to 85 m below the lowest leg top) stand.

const SPAN_FILES := ["tools/editor/schema/bridge_spans.json", "build/cache/bridge_place/spans.json"]  ## `bridge_place.py spans --json` (first found wins)
const FIXTURE := "res://tests/fixtures/bridge_spans.json"  ## a copy of that output (+ DLC records): the fallback when the builder has not written one
const END_CAP_M := 24.0  ## deck end to abutment (B1 section 2: the `end` piece sits 24 m back from the deck end)
const END_MARGIN_M := 10.0  ## abutment cap each end: the clear gap a bridge covers is span - 2 x this (B1 section 5 "Picking a span")
const MAX_SHAPE_M := 40.0  ## DECISION (default taken): banks `auto` reshapes at most this much ground under a pillar foot; beyond it the pin stays red
const WORLD_HALF := 16384.0

const OK := "ok"
const CUT := "cut"  ## ground above the window: terrain has to be cut down to it
const FILL := "fill"  ## ground below the window: terrain has to be filled up to it
const UNKNOWN := "unknown"

static var _cache: Array = []  ## the table of the last load_spans() (the layer asks every frame)
static var _cache_from := ""


# ---------------------------------------------------------------- the table

## The offered bridges. `path` "" = the first of SPAN_FILES below the workspace, else the fixture; cached per path.
static func load_spans(path: String = "") -> Array:
	var p := path
	if p == "":
		for rel: String in SPAN_FILES:
			var f := Paths.workspace().path_join(rel)
			if FileAccess.file_exists(f):
				p = f
				break
		if p == "":
			p = FIXTURE
	if p == _cache_from and not _cache.is_empty():
		return _cache
	var v = JSON.parse_string(FileAccess.get_file_as_string(p)) if FileAccess.file_exists(p) else null
	var list: Array = []
	if v is Dictionary:
		list = v.get("bridges", v.get("spans", []))
	elif v is Array:
		list = v
	_cache = list.map(_norm)
	_cache_from = p
	return _cache


## A record of the builder's table with the editor's helper keys: `kind` (small / wide / rail / static), `end_a` / `end_b` [x, z], and per pillar
## `x`, `z` and a `footprint` (the legs' box, 2 m round each 4 x 4 m leg).
static func _norm(r: Dictionary) -> Dictionary:
	var s: Dictionary = r.duplicate(true)
	var t := str(s.get("type", ""))
	s["kind"] = s.get("kind", "rail" if t.contains("rail") else ("static" if t.contains("static") or int(s.get("n", 0)) == 0 else ("small" if t.contains("small") else "wide")))
	var e: Array = s.get("ends", [])
	if e.size() == 2 and not s.has("end_a"):
		s["end_a"] = [e[0][0], e[0][2]]
		s["end_b"] = [e[1][0], e[1][2]]
	for p: Dictionary in s.get("pillars", []):
		if not p.has("x") and p.get("pos") is Array:
			p["x"] = p["pos"][0]
			p["z"] = p["pos"][1]
		if not p.has("footprint"):
			var lo := Vector2(INF, INF)
			var hi := Vector2(-INF, -INF)
			for l in p.get("legs", [[p["x"], p["z"]]]):
				lo = Vector2(minf(lo.x, float(l[0])), minf(lo.y, float(l[1])))
				hi = Vector2(maxf(hi.x, float(l[0])), maxf(hi.y, float(l[1])))
			p["footprint"] = [[lo.x - 2, lo.y - 2], [hi.x + 2, lo.y - 2], [hi.x + 2, hi.y + 2], [lo.x - 2, hi.y + 2]]
	return s


static func find(spans: Array, from: String) -> Dictionary:
	for s: Dictionary in spans:
		if str(s.get("from", "")) == from:
			return s
	return {}


## Is the DLC archive of a bridge present in the game folder (dlc_win64/<name>)? `null` dlc = base game = always.
static func dlc_present(dlc) -> bool:
	return dlc == null or DirAccess.dir_exists_absolute(Paths.workspace().path_join("../dlc_win64").path_join(str(dlc)))


## The bridges that cover a gap of `gap` metres (the span minus both abutment caps clears it), shortest first: [{span, slack, needs_dlc}] with
## `slack` = the clear gap the bridge covers minus `gap` (>= 0). A DLC bridge is offered (badged `needs_dlc`) only when its archive exists.
static func offer(spans: Array, gap: float, dlc_check: Callable = Callable()) -> Array:
	var out: Array = []
	for s: Dictionary in spans:
		var covers := float(s["span"]) - 2.0 * END_MARGIN_M
		if covers < gap:
			continue
		var d = s.get("dlc")
		if d != null and not (dlc_check.call(d) if dlc_check.is_valid() else dlc_present(d)):
			continue
		out.append({"span": s, "slack": covers - gap, "needs_dlc": d != null})
	out.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		return float(a["span"]["span"]) < float(b["span"]["span"]) or (float(a["span"]["span"]) == float(b["span"]["span"]) and str(a["span"]["from"]) < str(b["span"]["from"])))
	return out


## "Small concrete, 288 m (bridge_town_06)" + the badge.
static func label_of(s: Dictionary) -> String:
	return str(s.get("label", s.get("from", "?"))) + ("  [needs DLC]" if s.get("dlc") != null else "")


# ---------------------------------------------------------------- frame

## The deck frame for two bank clicks: {centre, yaw (deg), length}.
static func frame(a: Vector2, b: Vector2) -> Dictionary:
	var v := b - a
	return {"centre": (a + b) / 2.0, "yaw": rad_to_deg(atan2(-v.y, v.x)), "length": v.length()}


static func to_world(centre: Vector2, yaw: float, local: Vector2) -> Vector2:
	return centre + Document.rot(local, yaw)


## The two end origins in the world.
static func ends(span: Dictionary, centre: Vector2, yaw: float) -> Array:
	return [to_world(centre, yaw, _v2(span.get("end_a", [-float(span.get("span", 0)) / 2.0, 0.0]))),
		to_world(centre, yaw, _v2(span.get("end_b", [float(span.get("span", 0)) / 2.0, 0.0])))]


## The deck's footprint (4 corners, world) between the end origins, `deck_width` wide.
static func deck_polygon(span: Dictionary, centre: Vector2, yaw: float) -> PackedVector2Array:
	var h := float(span.get("span", 0)) / 2.0
	var w := float(span.get("deck_width", 10.0)) / 2.0
	return PackedVector2Array([to_world(centre, yaw, Vector2(-h, -w)), to_world(centre, yaw, Vector2(h, -w)),
		to_world(centre, yaw, Vector2(h, w)), to_world(centre, yaw, Vector2(-h, w))])


## The footprint of one pillar's plinth area (4 corners, world).
static func pillar_polygon(p: Dictionary, centre: Vector2, yaw: float) -> PackedVector2Array:
	var out := PackedVector2Array()
	for c in p.get("footprint", [[-2, -2], [2, -2], [2, 2], [-2, 2]]):
		out.append(to_world(centre, yaw, _v2(c)))
	return out


static func _v2(a) -> Vector2:
	return Vector2(float(a[0]), float(a[1]))


# ---------------------------------------------------------------- ground checks

## The deck height: the entity's own `deck_y`, else the higher ground at the two end origins (NAN when neither is known).
## `ground(world X/Z) -> world y or NAN`.
static func deck_y(span: Dictionary, props: Dictionary, centre: Vector2, yaw: float, ground: Callable) -> float:
	var d = props.get("deck_y")
	if d != null and not (d is String):
		return float(d)
	var best := NAN
	for e: Vector2 in ends(span, centre, yaw):
		var g: float = ground.call(e)
		if not is_nan(g) and (is_nan(best) or g > best):
			best = g
	return best


## One pillar against the ground: {i, pos, ground, lo, hi (world heights of the window), state ok / cut / fill / unknown, amount (m of terrain to
## move, 0 when ok), reach (the build can meet the window: ok, or banks auto and amount <= MAX_SHAPE_M), clearance (deck minus ground)}.
static func pillar_check(i: int, p: Dictionary, centre: Vector2, yaw: float, deck: float, ground: Callable, banks_auto: bool) -> Dictionary:
	var pos := to_world(centre, yaw, Vector2(float(p["x"]), float(p["z"])))
	var g: float = ground.call(pos)
	var win: Array = p.get("window", [-100.0, -30.0])
	var lo := deck + float(win[0])
	var hi := deck + float(win[1])
	var r := {"i": i, "pos": pos, "ground": g, "lo": lo, "hi": hi, "state": UNKNOWN, "amount": 0.0, "reach": false, "clearance": NAN}
	if is_nan(g) or is_nan(deck):
		return r
	r["clearance"] = deck - g
	if g > hi:
		r["state"] = CUT
		r["amount"] = g - hi
	elif g < lo:
		r["state"] = FILL
		r["amount"] = lo - g
	else:
		r["state"] = OK
	r["reach"] = r["state"] == OK or (banks_auto and float(r["amount"]) <= MAX_SHAPE_M)
	return r


## Everything the layer and the Inspector show about one bridge: {span, centre, yaw, deck_y, ends, deck, pillars: [pillar_check ...], red (pillars
## that cannot be met), banks_auto}. `span` {} = an unknown `from` (a table without it): only the frame.
static func resolve(props: Dictionary, centre: Vector2, yaw: float, spans: Array, ground: Callable) -> Dictionary:
	var s := find(spans, str(props.get("from", "")))
	var banks_auto := str(props.get("banks", "auto")) != "off"
	var r := {"span": s, "centre": centre, "yaw": yaw, "deck_y": NAN, "ends": [], "deck": PackedVector2Array(), "pillars": [], "red": 0, "banks_auto": banks_auto}
	if s.is_empty():
		return r
	var dy := deck_y(s, props, centre, yaw, ground)
	r["deck_y"] = dy
	r["ends"] = ends(s, centre, yaw)
	r["deck"] = deck_polygon(s, centre, yaw)
	var pl: Array = []
	var red := 0
	for i in (s.get("pillars", []) as Array).size():
		var c := pillar_check(i, s["pillars"][i], centre, yaw, dy, ground, banks_auto)
		pl.append(c)
		if c["state"] != UNKNOWN and not c["reach"]:
			red += 1
	r["pillars"] = pl
	r["red"] = red
	return r


## Is the whole bridge inside the world (every end and pillar)? `world`: the project's world rectangle (default: the 8 x 8 cell vanilla square).
static func inside_world(span: Dictionary, centre: Vector2, yaw: float, world := Rect2(-WORLD_HALF, -WORLD_HALF, 2.0 * WORLD_HALF, 2.0 * WORLD_HALF)) -> bool:
	var pts: Array = ends(span, centre, yaw)
	for p: Dictionary in span.get("pillars", []):
		pts.append(to_world(centre, yaw, Vector2(float(p["x"]), float(p["z"]))))
	return pts.all(func(w: Vector2) -> bool: return w.x > world.position.x and w.x < world.end.x and w.y > world.position.y and w.y < world.end.y)


## One line for a pillar: "Pillar 2: ground 41.2 m (above sea), foot window 38.0 to 44.0 m: cut 3.1 m".
static func pillar_text(c: Dictionary) -> String:
	var n := int(c["i"]) + 1
	if c["state"] == UNKNOWN:
		return "Pillar %d: ground unknown here (the build checks it)" % n
	var what := "fits"
	if c["state"] == CUT:
		what = "ground %.1f m too high: cut" % float(c["amount"])
	elif c["state"] == FILL:
		what = "ground %.1f m too low: fill" % float(c["amount"])
	return "Pillar %d: ground %.1f m (above sea), foot window %.1f to %.1f m: %s" % [n, float(c["ground"]) - HeightField.SEA,
		float(c["lo"]) - HeightField.SEA, float(c["hi"]) - HeightField.SEA, what]
