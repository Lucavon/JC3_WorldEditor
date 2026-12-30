class_name SurfaceChannel
extends BrushChannel
## The ground material channel (docs/brush-design.md §4, M1): paints the share 0..255 of the active **paint layer** (a
## `paint_layer` entity under the island layer: its look = what the ground becomes) into its U8 tiles (TileStore U8,
## `layers/<dir>/paint/<paint layer id>/`). Modes: paint (Shift erases), smooth (Ctrl, any mode); Alt+click picks the layer
## that dominates under the cursor. The layers' shares at a point never sum above 255: painting one scales the others down
## (weight-blended layers), so one stroke can touch several stores (one TileStroke, one undo step). The builder mixes the
## shares into the material rule (tools/re/terrain_paint.py).

enum Mode { PAINT, SMOOTH }
enum Op { PAINT, ERASE, SMOOTH }

const RATE := 0.25  # share added per dab at strength 1 (of the remaining room)
const LUT_SIZE := 2048
const NEW := "+"  ## before a look's name: that look's layer before it is made ("+forest"), for the questions about limits

var layer := ""  ## the island layer
var active := ""  ## the paint layer being painted ("" = none: the panel asks to add one)
var ground: HeightChannel  ## the island's heights (the brush panel sets it): where a layer cannot grow (blocked_at); null = not asked
var _doc: Document
var _project_dir := ""
var _op: Op = Op.PAINT
var _stroke_stores: Array = []  # stores begun in this stroke
var _lut := PackedFloat32Array()
var _lut_scale := 0.0
var _lut_key := ""


func _init() -> void:
	id = "ground"
	title = "Ground"


func setup(doc: Document, p_layer: String, project_dir: String) -> void:
	_doc = doc
	layer = p_layer
	_project_dir = project_dir
	var ls := paint_layers()
	if not ls.has(active):
		active = ls[0] if not ls.is_empty() else ""


func modes() -> Array:
	return ["Paint", "Smooth"]


## The island layer's paint_layer entities in file order (= paint order).
func paint_layers() -> Array:
	if _doc == null or layer == "":
		return []
	return _doc.children_of(layer).filter(func(i: String) -> bool: return _doc.get_entity(i).kind == "paint_layer")


## The tiles of a paint layer (owned by the document, made on first use).
func store_of(pid: String) -> TileStore:
	var st := TileStore.of(_doc, layer, "paint/" + pid, TileStore.Format.U8, _project_dir)
	var e: Entity = _doc.get_entity(layer)
	if e != null:
		st.origin = Document.xz(e.props.get("origin", [0, 0]))
	return st


## A new paint layer with a look (one undo step); it becomes the active one.
func add_layer(look: String, p_name: String = "") -> String:
	var n := p_name if p_name != "" else look.replace("_", " ")
	var pid := _doc.add_entity("paint_layer", layer, {"name": n, "look": look})
	active = pid
	return pid


# --- stroke ----------------------------------------------------------------------------------

func begin_stroke(mods: Dictionary, _at: Vector2) -> void:
	_op = Op.SMOOTH if mods.get("ctrl", false) or mode == Mode.SMOOTH else (Op.ERASE if mods.get("shift", false) else Op.PAINT)
	_stroke_stores = []
	for pid: String in paint_layers():
		var st := store_of(pid)
		st.begin_stroke()
		_stroke_stores.append(st)


## Alt+click: the layer with the largest share under the cursor becomes the active one ("" = nothing painted there).
func pick_layer(w: Vector2) -> String:
	var best := ""
	var bv := 0.0
	for pid: String in paint_layers():
		var st := store_of(pid)
		var v := st.sample(st.node_of(w))
		if v > bv:
			bv = v
			best = pid
	if best != "":
		active = best
	return best


func dab(w: Vector2, brush: Brush) -> void:
	if active == "" or not _doc.has_entity(active):
		return
	var st := store_of(active)
	var others: Array = []
	for pid: String in paint_layers():
		if pid != active:
			others.append(store_of(pid))
	var lut := _weights(brush)
	var c := (w - st.origin) / TileStore.STEP
	var rn := brush.radius / TileStore.STEP
	var n0 := Vector2i(maxi(0, ceili(c.x - rn)), maxi(0, ceili(c.y - rn)))
	var n1 := Vector2i(floori(c.x + rn), floori(c.y + rn))
	if n0.x > n1.x or n0.y > n1.y:
		return
	var rect := Rect2(st.origin + Vector2(n0) * TileStore.STEP, Vector2(n1 - n0) * TileStore.STEP)
	var amount := brush.strength * RATE
	var win := _window(st, n0 - Vector2i.ONE, Vector2i(n1.x - n0.x + 3, n1.y - n0.y + 3)) if _op == Op.SMOOTH else PackedFloat32Array()
	var ww := n1.x - n0.x + 3
	var t0 := TileStore.tile_of_node(n0)
	var t1 := TileStore.tile_of_node(n1)
	for tj in range(t0.y, t1.y + 1):
		for ti in range(t0.x, t1.x + 1):
			var t := Vector2i(ti, tj)
			var data: PackedByteArray = st.touch(t)
			var od: Array = []  # other layers' tiles that exist here (painting scales them down)
			for o: TileStore in others:
				if o.get_tile(t) != null:
					od.append([o, o.touch(t)])
			var tb := t * TileStore.TILE
			for gr in range(maxi(n0.y, tb.y), mini(n1.y, tb.y + TileStore.TILE - 1) + 1):
				var dz := gr - c.y
				var span := rn * rn - dz * dz
				if span < 0.0:
					continue
				var half := sqrt(span)
				var g0 := maxi(maxi(n0.x, tb.x), ceili(c.x - half))
				var g1 := mini(mini(n1.x, tb.x + TileStore.TILE - 1), floori(c.x + half))
				var row := (gr - tb.y) * TileStore.TILE - tb.x
				for gc in range(g0, g1 + 1):
					var dx := gc - c.x
					var f := lut[mini(int((dx * dx + dz * dz) * _lut_scale), LUT_SIZE - 1)]
					if f <= 0.0:
						continue
					var k := row + gc
					var v := float(data[k])
					match _op:
						Op.PAINT:
							v += (255.0 - v) * amount * f
						Op.ERASE:
							v -= v * amount * f
						Op.SMOOTH:
							var wi := (gr - (n0.y - 1)) * ww + gc - (n0.x - 1)
							var blur := (win[wi - ww - 1] + win[wi - ww] + win[wi - ww + 1] + win[wi - 1] + win[wi] + win[wi + 1]
								+ win[wi + ww - 1] + win[wi + ww] + win[wi + ww + 1]) / 9.0
							v += (blur - v) * brush.strength * f
					var nv := clampi(roundi(v), 0, 255)
					data[k] = nv
					if _op == Op.PAINT and not od.is_empty():  # the others share what is left
						var rest := 0
						for p: Array in od:
							rest += (p[1] as PackedByteArray)[k]
						if nv + rest > 255 and rest > 0:
							var scale := float(255 - nv) / rest
							for p: Array in od:
								var a: PackedByteArray = p[1]
								a[k] = int(floor(a[k] * scale))
			st.put(t, data, rect)
			for p: Array in od:
				(p[0] as TileStore).put(t, p[1], rect)


## ST-4: a placed stamp (StampField.window) painted into the active paint layer as ONE stroke (Opposite = erase): the share moves towards
## 255 by weight x strength, the other layers share what is left, exactly as a dab does. The feather is at least 3 m (the 2.67 m material
## texel). `limit` = the node counts of the extent. Null when it touches nothing.
func place_stamp(spec: StampField.Spec, limit: Vector2i) -> Command:
	if active == "" or not _doc.has_entity(active):
		return null
	var st := store_of(active)
	var sp := spec.copy()
	sp.feather = maxf(sp.feather, 3.0)
	var win := StampField.window(sp, st.origin, limit)
	if win.is_empty():
		return null
	_stroke_stores = []
	var others: Array = []
	for pid: String in paint_layers():
		var ps := store_of(pid)
		ps.begin_stroke()
		_stroke_stores.append(ps)
		if pid != active:
			others.append(ps)
	var erase := spec.polarity < 0.0
	var n0: Vector2i = win["n0"]
	var sz: Vector2i = win["size"]
	var w: PackedFloat32Array = win["w"]
	var n1 := n0 + sz - Vector2i.ONE
	var rect := Rect2(st.origin + Vector2(n0) * TileStore.STEP, Vector2(sz - Vector2i.ONE) * TileStore.STEP)
	var k_amount := clampf(spec.strength, 0.0, 1.0)
	var t0 := TileStore.tile_of_node(n0)
	var t1 := TileStore.tile_of_node(n1)
	for tj in range(t0.y, t1.y + 1):
		for ti in range(t0.x, t1.x + 1):
			var t := Vector2i(ti, tj)
			var data: PackedByteArray = st.touch(t)
			var od: Array = []
			for o: TileStore in others:
				if o.get_tile(t) != null:
					od.append([o, o.touch(t)])
			var tb := t * TileStore.TILE
			for gr in range(maxi(n0.y, tb.y), mini(n1.y, tb.y + TileStore.TILE - 1) + 1):
				var row := (gr - tb.y) * TileStore.TILE - tb.x
				var wrow := (gr - n0.y) * sz.x - n0.x
				for gc in range(maxi(n0.x, tb.x), mini(n1.x, tb.x + TileStore.TILE - 1) + 1):
					var f := maxf(w[wrow + gc], 0.0) * k_amount
					if f <= 0.0:
						continue
					var k := row + gc
					var v := float(data[k])
					v = v - v * f if erase else v + (255.0 - v) * f
					var nv := clampi(roundi(v), 0, 255)
					data[k] = nv
					if not erase and not od.is_empty():
						var rest := 0
						for p: Array in od:
							rest += (p[1] as PackedByteArray)[k]
						if nv + rest > 255 and rest > 0:
							var scale := float(255 - nv) / rest
							for p: Array in od:
								var a: PackedByteArray = p[1]
								a[k] = int(floor(a[k] * scale))
			st.put(t, data, rect)
			for p: Array in od:
				(p[0] as TileStore).put(t, p[1], rect)
	var cmd := end_stroke()
	if cmd is TileStroke:
		(cmd as TileStroke).label = "Stamp ground: %s" % spec.asset.name
	return cmd


func end_stroke() -> Command:
	var parts: Array = []
	var first: TileStore = null
	for st: TileStore in _stroke_stores:
		for p: Array in st.end_stroke():
			parts.append([p[0], p[1], p[2], st])
			if first == null:
				first = st
	_stroke_stores = []
	if parts.is_empty():
		return null
	return TileStroke.new(first, layer, parts, "Paint ground")


## A stroke is being drawn (on the map or in the game: they share this channel).
func in_stroke() -> bool:
	return not _stroke_stores.is_empty()


func cancel_stroke() -> void:
	for st: TileStore in _stroke_stores:
		st.cancel_stroke()
	_stroke_stores = []


# --- queries ---------------------------------------------------------------------------------

## Shares 0..1 of every paint layer at a world point {paint layer id: share}.
func shares_at(w: Vector2) -> Dictionary:
	var out := {}
	for pid: String in paint_layers():
		var st := store_of(pid)
		var v := st.sample(st.node_of(w)) / 255.0
		if v > 0.0:
			out[pid] = v
	return out


## Is there 3D-sculpted ground at a world point? Its height and slope are its own: the map's heights say nothing about them.
func on_sculpt(w: Vector2) -> bool:
	var st: Sculpt3dStore = _doc.sculpt3d.get(layer) if _doc != null else null
	return st != null and st.cells().has(Vector2i((w / Sculpt3dStore.CELL).floor()))


## PN: why paint layer `pid` changes nothing at a world point though it is painted there: {} = it grows (or the ground is not known), else
## {kind: "steep" | "flat" | "low" | "high" | "water" | "pad" | "road", text}. The builder's own limits (terrain_paint.py: Slopes and Heights
## of the layer with their fades, the sea, the ground of buildings and roads). On 3D-sculpted ground the builder takes the sculpt's own height
## and slope (an arch over the sea grows a forest): nothing is claimed there from the heights under it, unless `seen` says what the surface is
## like: {h: m above sea, slope: degrees, roof: rock over it}, measured in the game (GamePaint). Under a roof only ground on which nothing grows shows (a look's `bare`);
## of a custom mix nothing is claimed there: its materials decide.
func blocked_at(w: Vector2, pid: String, looks_table: Dictionary, seen: Dictionary = {}) -> Dictionary:
	if _doc == null or (not pid.begins_with(NEW) and not _doc.has_entity(pid)):
		return {}
	var known := ground != null and ground.src != null and ground.layer == layer
	if not known and seen.is_empty():
		return {}
	var h := ground.height_at(w) if known else NAN
	if known and is_nan(h):
		return {"kind": "outside", "text": "outside the island"}
	var sculpted := on_sculpt(w)
	if known:
		if h < 0.0 and not sculpted:
			return {"kind": "water", "text": "under water"}
		var lock := ground.locked_at(w)
		if lock & HeightChannel.LOCK_PAD:
			return {"kind": "pad", "text": "under a building's pad"}
		if lock & HeightChannel.LOCK_ROAD:
			return {"kind": "road", "text": "on a road"}
	var measured := sculpted or not known
	if measured:
		if seen.is_empty():
			return {}
		if bool(seen.get("roof", false)):
			var look := pid.trim_prefix(NEW) if pid.begins_with(NEW) else str(_doc.get_entity(pid).props.get("look", "forest"))
			if look != "custom" and not bool((looks_table.get(look, {}) as Dictionary).get("bare", false)):
				return {"kind": "roof", "text": "under a roof of rock (sand and rock show there)"}
		h = float(seen["h"])
		if h < 0.0:
			return {"kind": "water", "text": "under water"}
	var hr := limit_of(_doc, pid, "height", looks_table)
	if h < hr.x - 2.5:
		return {"kind": "low", "text": "too low (%d m, this layer starts at %d m)" % [roundi(h), roundi(hr.x)]}
	if h > hr.y + 2.5:
		return {"kind": "high", "text": "too high (%d m, this layer stops at %d m)" % [roundi(h), roundi(hr.y)]}
	var sr := limit_of(_doc, pid, "slope", looks_table)
	if sr.y >= 90.0 and sr.x <= 0.0:
		return {}
	var s := float(seen["slope"]) if measured else ground.slope_at(w)
	if s > sr.y + 2.5:
		return {"kind": "steep", "text": "too steep (%d°, this layer stops at %d°)" % [roundi(s), roundi(sr.y)]}
	if s < sr.x - 2.5:
		return {"kind": "flat", "text": "too flat (%d°, this layer starts at %d°)" % [roundi(s), roundi(sr.x)]}
	return {}


## A paint layer's `slope` / `height` limits: its own, else its look's (NEW + look: the look's).
static func limit_of(doc: Document, pid: String, prop: String, looks_table: Dictionary) -> Vector2:
	var p: Dictionary = {"look": pid.trim_prefix(NEW)} if pid.begins_with(NEW) else doc.get_entity(pid).props
	var v = p.get(prop, (looks_table.get(str(p.get("look", "forest")), {}) as Dictionary).get(prop, [0, 90] if prop == "slope" else [-1152, 3200]))
	return v if v is Vector2 else Vector2(float(v[0]), float(v[1]))


## How much of a brush circle the layer cannot grow on: {share: 0..1, kind, text} (kind / text: the most frequent reason, as it is nearest
## to the middle). 19 points: the middle, a ring at half the radius, a ring near the edge.
func blocked_under(w: Vector2, radius: float, pid: String, looks_table: Dictionary) -> Dictionary:
	var n := {}
	var first := {}
	var bad := 0
	for i in 19:
		var at := w
		if i > 0:
			var inner := i <= 6
			at += Vector2.from_angle(TAU * (i - 1) / 6.0 if inner else TAU * (i - 7) / 12.0) * radius * (0.45 if inner else 0.85)
		var b := blocked_at(at, pid, looks_table)
		if b.is_empty():
			continue
		bad += 1
		var k: String = b["kind"]
		n[k] = int(n.get(k, 0)) + 1
		if not first.has(k):
			first[k] = b
	var out := {"share": bad / 19.0, "kind": "", "text": ""}
	var most := 0
	for k: String in n:
		if int(n[k]) > most:
			most = n[k]
			out["kind"] = k
			out["text"] = first[k]["text"]
	return out


## The limit a layer has to lose to grow on ground that is `kind`: [prop, new value], [] when no limit of it is the reason (water, a road).
static func without_limit(doc: Document, pid: String, kind: String, looks_table: Dictionary) -> Array:
	var prop := "slope" if kind in ["steep", "flat"] else "height"
	var v := limit_of(doc, pid, prop, looks_table)
	match kind:
		"steep":
			return [prop, Vector2(v.x, 90.0)]
		"flat":
			return [prop, Vector2(0.0, v.y)]
		"low":
			return [prop, Vector2(-1152.0, v.y)]
		"high":
			return [prop, Vector2(v.x, 3200.0)]
	return []


## The words of the button (the game: of the key) that takes the limit away.
static func allow_label(kind: String) -> String:
	return {"steep": "Allow steep ground", "flat": "Allow flat ground"}.get(kind, "Allow any height")


func readout(w: Vector2) -> String:
	var sh := shares_at(w)
	if sh.is_empty():
		return "not painted (the island's own ground)" + ("" if active != "" else " · add a ground layer to paint")
	var parts: Array = []
	var table := looks()
	for pid: String in sh:
		var b := blocked_at(w, pid, table)
		parts.append("%s %d %%" % [_doc.display_name(pid), roundi(sh[pid] * 100.0)] + (", no effect here: %s" % b["text"] if not b.is_empty() else ""))
	return " · ".join(parts)


## The map colour of a paint layer (its `color`, else its look's).
static func color_of(doc: Document, pid: String, looks: Dictionary) -> Color:
	var e: Entity = doc.get_entity(pid)
	var c = e.props.get("color") if e != null else null
	if not (c is Array):
		c = (looks.get(str(e.props.get("look", "forest")), {}) as Dictionary).get("color", [0.8, 0.4, 0.8]) if e != null else [0.8, 0.4, 0.8]
	return Color(float(c[0]), float(c[1]), float(c[2]))


## V1: a paint layer's effective vegetation as the builder resolves it (tools/re/terrain_paint.py resolve / Paint.veg):
## {trees, trees_auto: bool, canopy: bool, canopy_mode, plants, no_trees: bool (a fixed ground that grows no trees)}.
## trees empty / "auto" = the look's "trees" (custom: 1); canopy auto = on above 0.3 trees.
static func vegetation_of(doc: Document, pid: String, looks: Dictionary) -> Dictionary:
	var e: Entity = doc.get_entity(pid)
	var p: Dictionary = e.props if e != null else {}
	var lk: Dictionary = looks.get(str(p.get("look", "forest")), {})
	var t = p.get("trees")
	var auto := not (t is float or t is int)
	var no_trees := lk.has("ground") and str(p.get("look", "")) != "custom" and float(lk.get("trees", 1.0)) <= 0.0
	var trees := float(lk.get("trees", 1.0)) if auto else float(t)
	if no_trees:
		trees = 0.0
	var cm := str(p.get("canopy", "auto"))
	return {"trees": trees, "trees_auto": auto, "canopy_mode": cm, "canopy": cm == "on" or (cm == "auto" and trees > 0.3),
		"plants": float(p.get("plants", 1.0)), "no_trees": no_trees}


## V1: the painted area of a paint layer in m2 (sum of shares x 4 m2 per node), for the Vegetation tab's estimate.
func painted_area(pid: String) -> float:
	var st := store_of(pid)
	var total := 0
	for t: Vector2i in st.keys():
		var data = st.get_tile(t)
		if data is PackedByteArray:
			for v in data:
				total += v
	return total / 255.0 * TileStore.STEP * TileStore.STEP


## The looks catalogue (tools/editor/schema/constants/ground_looks.json): {name: {label, class | ground, slope, height, color, grows, bare}}.
static func looks() -> Dictionary:
	if _looks_table.is_empty():
		var p := Paths.workspace().path_join("tools/editor/schema/constants/ground_looks.json")
		var j = JSON.parse_string(FileAccess.get_file_as_string(p)) if FileAccess.file_exists(p) else null
		_looks_table = j["looks"] if j is Dictionary else {}
	return _looks_table


static var _looks_table: Dictionary = {}  # read once: the hover asks for it on every move


# --- internals -------------------------------------------------------------------------------

func _weights(brush: Brush) -> PackedFloat32Array:
	var k := "%s|%s|%s" % [brush.radius, brush.falloff, brush.curve]
	if k != _lut_key:
		_lut_key = k
		_lut.resize(LUT_SIZE)
		var rn := brush.radius / TileStore.STEP
		_lut_scale = (LUT_SIZE - 1) / (rn * rn)
		var b := Brush.new()
		b.radius = rn
		b.falloff = brush.falloff
		b.curve = brush.curve
		for i in LUT_SIZE:
			_lut[i] = b.weight(sqrt(i / _lut_scale))
		_lut[LUT_SIZE - 1] = 0.0
	return _lut


func _window(st: TileStore, o: Vector2i, s: Vector2i) -> PackedFloat32Array:
	var out := PackedFloat32Array()
	out.resize(s.x * s.y)
	for r in s.y:
		for c in s.x:
			out[r * s.x + c] = st.sample(Vector2i(maxi(0, o.x + c), maxi(0, o.y + r)))
	return out
