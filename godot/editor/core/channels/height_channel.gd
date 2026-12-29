class_name HeightChannel
extends BrushChannel
## The sculpt channel (docs/brush-design.md §3.5): float delta tiles (TileStore F32, `layers/<dir>/sculpt/`) on top of the
## layer's source heights (HeightSource; without an export the modes work on the deltas alone). Modes: raise (Shift lowers),
## smooth (also Ctrl in any mode), flatten (Alt+click picks the target, else the height at the stroke start), noise
## (deterministic per position: repeated dabs deepen the same pattern), stamp (BR2: one click = a hill / plateau / crater /
## cove of the brush's size; Shift inverts), ramp (BR2: drag A → B = an even slope between the ground heights at A and B, as
## wide as the brush: a beach from the sea up to the land). Every write keeps source + delta inside the world's height range. Locked areas come from the last build's `work/heightmap/locked.png` (pads, road beds, edge fade).

enum Mode { RAISE, SMOOTH, FLATTEN, NOISE, STAMP, RAMP }
enum Op { RAISE, LOWER, SMOOTH, FLATTEN, NOISE, STAMP, RAMP }


const RATE := 0.5  # m per dab at strength 1 (raise / lower)
const LUT_SIZE := 4096
const LOCK_PAD := 1
const LOCK_ROAD := 2
const LOCK_FADE := 4

var store: TileStore
var src: HeightSource  ## null until heightsrc.py export ran
var layer := ""
var flatten_target := NAN  ## m above sea; NAN = the height under the press
var flatten_raise_only := false
var flatten_lower_only := false
var noise_amp := 10.0  ## m at strength 1
var noise_scale := 60.0  ## m: feature size
var _stamp_label := "Stamp"

var _doc: Document
var _op: Op = Op.RAISE
var _sign := 1.0  # Shift at the press: a stamp's opposite
var _target := 0.0
var _lut := PackedFloat32Array()
var _lut_scale := 0.0
var _lut_key := ""
var _noise := FastNoiseLite.new()
var _noise_tiles: Dictionary = {}  # Vector2i -> PackedFloat32Array of fbm values, for _noise_scale_cached
var _noise_scale_cached := -1.0
var _locked: Image
var _zeros := PackedFloat32Array()
var _locked_mpp := 2.0
var _limit_nodes := Vector2i(1 << 30, 1 << 30)  # nodes with tiles: the extent minus its last row / column


func _init() -> void:
	id = "height"
	title = "Sculpt"
	_noise.noise_type = FastNoiseLite.TYPE_SIMPLEX_SMOOTH
	_noise.fractal_type = FastNoiseLite.FRACTAL_FBM
	_noise.fractal_octaves = 4
	_noise.seed = 1


## The channel of island layer `layer`: its sculpt store (made on first use, owned by the document), the source export in
## `build_dir` (null when missing) and the build's locked areas.
func setup(doc: Document, p_layer: String, project_dir: String, build_dir: String) -> void:
	_doc = doc
	layer = p_layer
	store = TileStore.of(doc, layer, "sculpt", TileStore.Format.F32, project_dir)
	src = HeightSource.load_layer(build_dir, layer) if build_dir != "" else null
	if src != null:
		_limit_nodes = Vector2i(src.cols - 1, src.rows - 1)
	else:
		var cells := Placement.layer_cells(doc, layer)
		_limit_nodes = Vector2i(int(cells.x) * 2048, int(cells.y) * 2048)
	load_locked(build_dir)


func modes() -> Array:
	return ["Raise / lower", "Smooth", "Flatten", "Noise", "Stamp", "Ramp"]


## How the brush tool feeds this stroke (after begin_stroke): "drag" = dabs along the mouse path, "click" = one dab at the press
## and the stroke ends (stamp), "line" = no dabs; on release line(start, end) (ramp).
func stroke_style() -> String:
	return "line" if _op == Op.RAMP else "drag"


# --- stroke ----------------------------------------------------------------------------------

func begin_stroke(mods: Dictionary, at: Vector2) -> void:
	_sync_origin()
	_op = [Op.RAISE, Op.SMOOTH, Op.FLATTEN, Op.NOISE, Op.STAMP, Op.RAMP][mode]
	_sign = -1.0 if mods.get("shift", false) else 1.0
	if mods.get("ctrl", false):
		_op = Op.SMOOTH
	elif _op == Op.RAISE and mods.get("shift", false):
		_op = Op.LOWER
	if _op == Op.FLATTEN:
		_target = flatten_target if not is_nan(flatten_target) else height_at(at)
		if is_nan(_target):
			_target = 0.0
	store.begin_stroke()


## Alt+click: the flatten target becomes the height under the cursor.
func pick_target(w: Vector2) -> float:
	_sync_origin()
	flatten_target = height_at(w)
	return flatten_target


func dab(w: Vector2, brush: Brush) -> void:
	if _op == Op.RAMP:  # the ramp is written on release (line)
		return
	var r := brush.radius  # UF-1: Smooth too (it costs ~9x a raise dab, brush-design §2.3; it used to stop at 128 m without saying so)
	var lut := _weights(brush, r)
	var c := (w - store.origin) / TileStore.STEP  # dab centre in node units
	var rn := r / TileStore.STEP
	var n0 := Vector2i(maxi(0, ceili(c.x - rn)), maxi(0, ceili(c.y - rn)))
	var n1 := Vector2i(mini(_limit_nodes.x - 1, floori(c.x + rn)), mini(_limit_nodes.y - 1, floori(c.y + rn)))
	if n0.x > n1.x or n0.y > n1.y:
		return
	var win: PackedFloat32Array
	var wo := n0 - Vector2i.ONE  # window origin (a ring of one node round the dab for the 3x3 blur)
	var ww := n1.x - n0.x + 3
	if _op == Op.SMOOTH:
		win = _window(wo, Vector2i(ww, n1.y - n0.y + 3))
	var s := brush.strength
	var amount := s * RATE * (-1.0 if _op == Op.LOWER else 1.0)
	var rect := Rect2(store.origin + Vector2(n0) * TileStore.STEP, Vector2(n1 - n0) * TileStore.STEP)
	var sa: PackedFloat32Array = src.source if src != null else _zero_row(n1.x + 1)
	var scols := src.cols if src != null else 0
	var lo := src.limits.x if src != null else -1152.0
	var hi := src.limits.y if src != null else 3200.0
	var ls := _lut_scale
	var lmax := LUT_SIZE - 1
	for t: Vector2i in _tiles_of(n0, n1):
		var data: PackedFloat32Array = store.touch(t)
		var tb := t * TileStore.TILE
		var r0 := maxi(n0.y, tb.y)
		var r1 := mini(n1.y, tb.y + TileStore.TILE - 1)
		var noise: PackedFloat32Array = _noise_tile(t) if _op == Op.NOISE else PackedFloat32Array()
		for gr in range(r0, r1 + 1):
			var dz := gr - c.y
			var span := rn * rn - dz * dz
			if span < 0.0:
				continue
			var half := sqrt(span)
			var g0 := maxi(maxi(n0.x, tb.x), ceili(c.x - half))
			var g1 := mini(mini(n1.x, tb.x + TileStore.TILE - 1), floori(c.x + half))
			var row := (gr - tb.y) * TileStore.TILE - tb.x  # + global column = index in the tile
			var srow := gr * scols  # + global column = index in the source (0 without one: a zero row)
			var dz2 := dz * dz
			# one tight loop per operation (GDScript: no per-sample branching or calls; brush-design §2.3 budget)
			if _op == Op.RAISE or _op == Op.LOWER:
				for gc in range(g0, g1 + 1):
					var dx := gc - c.x
					var h0 := sa[srow + gc]
					data[row + gc] = clampf(h0 + data[row + gc] + amount * lut[mini(int((dx * dx + dz2) * ls), lmax)], lo, hi) - h0
			elif _op == Op.SMOOTH:
				var wr := (gr - wo.y) * ww - wo.x
				for gc in range(g0, g1 + 1):
					var dx := gc - c.x
					var wi := wr + gc
					var blur := (win[wi - ww - 1] + win[wi - ww] + win[wi - ww + 1] + win[wi - 1] + win[wi] + win[wi + 1]
						+ win[wi + ww - 1] + win[wi + ww] + win[wi + ww + 1]) / 9.0
					var h0 := sa[srow + gc]
					var f := lut[mini(int((dx * dx + dz2) * ls), lmax)]
					data[row + gc] = clampf(h0 + data[row + gc] + s * f * (blur - win[wi]), lo, hi) - h0
			elif _op == Op.FLATTEN:
				for gc in range(g0, g1 + 1):
					var dx := gc - c.x
					var h0 := sa[srow + gc]
					var delta := _target - (h0 + data[row + gc])
					if (flatten_raise_only and delta < 0.0) or (flatten_lower_only and delta > 0.0):
						continue
					var f := lut[mini(int((dx * dx + dz2) * ls), lmax)]
					data[row + gc] = clampf(h0 + data[row + gc] + s * f * delta, lo, hi) - h0
			else:
				var amp := s * noise_amp
				for gc in range(g0, g1 + 1):
					var dx := gc - c.x
					var h0 := sa[srow + gc]
					var f := lut[mini(int((dx * dx + dz2) * ls), lmax)]
					data[row + gc] = clampf(h0 + data[row + gc] + amp * f * noise[row + gc], lo, hi) - h0
		store.put(t, data, rect)


## A row of zeros standing in for the source (no export): index srow + column with srow = 0.
func _zero_row(n: int) -> PackedFloat32Array:
	if _zeros.size() < n:
		_zeros.resize(n)
	return _zeros


## STAMP (ST-2): the placed stamp `spec` written into the sculpt tiles as ONE stroke (a TileStroke command, null when it touches nothing).
## Modes: add (delta += weight x amount), level (the ground is pulled to a target height by weight x strength: the median of the ground
## inside the shape, the height at the centre, a picked or an absolute height; "cut" / "fill" only move the ground one way), relief (the
## stamp's grey values x `amount` metres). The shape comes from StampField.window.
func place_stamp(spec: StampField.Spec) -> Command:
	_sync_origin()
	store.begin_stroke()
	_op = Op.STAMP
	_stamp_label = "Stamp: %s" % spec.asset.name
	var win := StampField.window(spec, store.origin, _limit_nodes)
	if win.is_empty():
		store.cancel_stroke()
		return null
	var n0: Vector2i = win["n0"]
	var sz: Vector2i = win["size"]
	var w: PackedFloat32Array = win["w"]
	var lo := src.limits.x if src != null else -1152.0
	var hi := src.limits.y if src != null else 3200.0
	var target := 0.0
	if spec.mode == "level":
		target = stamp_target(spec, win)
	var n1 := n0 + sz - Vector2i.ONE
	var rect := Rect2(store.origin + Vector2(n0) * TileStore.STEP, Vector2(sz - Vector2i.ONE) * TileStore.STEP)
	var sa: PackedFloat32Array = src.source if src != null else _zero_row(n1.x + 1)
	var scols := src.cols if src != null else 0
	var amount := spec.amount * spec.polarity * spec.strength
	var lev := spec.strength
	var only_cut := spec.only == "cut"
	var only_fill := spec.only == "fill"
	var level := spec.mode == "level"
	for t: Vector2i in _tiles_of(n0, n1):
		var data: PackedFloat32Array = store.touch(t)
		var tb := t * TileStore.TILE
		for gr in range(maxi(n0.y, tb.y), mini(n1.y, tb.y + TileStore.TILE - 1) + 1):
			var row := (gr - tb.y) * TileStore.TILE - tb.x
			var srow := gr * scols
			var wrow := (gr - n0.y) * sz.x - n0.x
			for gc in range(maxi(n0.x, tb.x), mini(n1.x, tb.x + TileStore.TILE - 1) + 1):
				var wt := w[wrow + gc]
				if wt == 0.0:
					continue
				var h0 := sa[srow + gc]
				var cur := h0 + data[row + gc]
				if level:
					var dl := target - cur
					if (only_cut and dl > 0.0) or (only_fill and dl < 0.0):
						continue
					data[row + gc] = clampf(cur + wt * lev * dl, lo, hi) - h0
				else:
					data[row + gc] = clampf(cur + wt * amount, lo, hi) - h0
		store.put(t, data, rect)
	var parts := store.end_stroke()
	if parts.is_empty():
		return null
	return TileStroke.new(store, layer, parts, _stamp_label)


## The ground over a stamp window before and after the stamp (what place_stamp would write, nothing is written): [old, new] heights in
## m above sea, row-major like the window (stride 1 only). The ghost shades them.
func stamp_heights(spec: StampField.Spec, win: Dictionary) -> Array:
	var n0: Vector2i = win["n0"]
	var sz: Vector2i = win["size"]
	var w: PackedFloat32Array = win["w"]
	var lo := src.limits.x if src != null else -1152.0
	var hi := src.limits.y if src != null else 3200.0
	var target := stamp_target(spec, win) if spec.mode == "level" else 0.0
	var amount := spec.amount * spec.polarity * spec.strength
	var old := PackedFloat32Array()
	var new_h := PackedFloat32Array()
	old.resize(sz.x * sz.y)
	new_h.resize(sz.x * sz.y)
	for r in sz.y:
		for q in sz.x:
			var n := Vector2i(n0.x + q, n0.y + r)
			var cur := store.sample(n) + (src.source[n.y * src.cols + n.x] if src != null and n.x < src.cols and n.y < src.rows else 0.0)
			var wt := w[r * sz.x + q]
			var nv := cur
			if wt != 0.0:
				if spec.mode == "level":
					var dl := target - cur
					if not ((spec.only == "cut" and dl > 0.0) or (spec.only == "fill" and dl < 0.0)):
						nv = clampf(cur + wt * spec.strength * dl, lo, hi)
				else:
					nv = clampf(cur + wt * amount, lo, hi)
			old[r * sz.x + q] = cur
			new_h[r * sz.x + q] = nv
	return [old, new_h]


## The level target (m above sea) of a stamp window: the median ground where the weight is nearly full (the PAD rule), the height under
## the centre, a picked or an absolute height. NAN-safe: without a height export the ground counts as 0.
func stamp_target(spec: StampField.Spec, win: Dictionary) -> float:
	match spec.target_kind:
		"absolute", "picked":
			return spec.target_y
		"centre":
			var h := height_at(spec.centre)
			return 0.0 if is_nan(h) else h
	var n0: Vector2i = win["n0"]
	var sz: Vector2i = win["size"]
	var stride := int(win.get("stride", 1))
	var w: PackedFloat32Array = win["w"]
	var hs := PackedFloat32Array()
	for r in sz.y:
		for q in sz.x:
			if w[r * sz.x + q] >= 0.95:
				var n := Vector2i(n0.x + q * stride, n0.y + r * stride)
				hs.append(store.sample(n) + (src.source[n.y * src.cols + n.x] if src != null else 0.0))
	var m := StampField.median(hs)
	if is_nan(m):
		var h := height_at(spec.centre)
		return 0.0 if is_nan(h) else h
	return m


## Every sculpt tile back to zero as ONE stroke (null when there is nothing sculpted): "Reset sculpt".
func reset_sculpt() -> Command:
	_sync_origin()
	store.begin_stroke()
	var any := false
	for t: Vector2i in store.keys():
		var data: PackedFloat32Array = store.touch(t)
		data.fill(0.0)
		store.put(t, data)
		any = true
	var parts := store.end_stroke()
	if not any or parts.is_empty():
		return null
	return TileStroke.new(store, layer, parts, "Reset sculpt")


## RAMP: an even slope from the ground at a to the ground at b, brush.radius to each side of the line (the brush's falloff
## softens the sides), pulling the ground onto it. Unknown heights (no export) count as 0.
func line(a: Vector2, b: Vector2, brush: Brush) -> void:
	var ha := height_at(a)
	var hb := height_at(b)
	ha = 0.0 if is_nan(ha) else ha
	hb = 0.0 if is_nan(hb) else hb
	var pa := (a - store.origin) / TileStore.STEP
	var pb := (b - store.origin) / TileStore.STEP
	var rn := brush.radius / TileStore.STEP
	var ab := pb - pa
	var len2 := maxf(ab.length_squared(), 1e-6)
	var lut := _weights(brush, brush.radius)
	var ls := _lut_scale
	var lmax := LUT_SIZE - 1
	var lo := src.limits.x if src != null else -1152.0
	var hi := src.limits.y if src != null else 3200.0
	var n0 := Vector2i(maxi(0, ceili(minf(pa.x, pb.x) - rn)), maxi(0, ceili(minf(pa.y, pb.y) - rn)))
	var n1 := Vector2i(mini(_limit_nodes.x - 1, floori(maxf(pa.x, pb.x) + rn)), mini(_limit_nodes.y - 1, floori(maxf(pa.y, pb.y) + rn)))
	if n0.x > n1.x or n0.y > n1.y:
		return
	var rect := Rect2(store.origin + Vector2(n0) * TileStore.STEP, Vector2(n1 - n0) * TileStore.STEP)
	for t: Vector2i in _tiles_of(n0, n1):
		var data: PackedFloat32Array = store.touch(t)
		var tb := t * TileStore.TILE
		for gr in range(maxi(n0.y, tb.y), mini(n1.y, tb.y + TileStore.TILE - 1) + 1):
			for gc in range(maxi(n0.x, tb.x), mini(n1.x, tb.x + TileStore.TILE - 1) + 1):
				var p := Vector2(gc, gr)
				var s := clampf((p - pa).dot(ab) / len2, 0.0, 1.0)
				var d2 := p.distance_squared_to(pa + ab * s)
				if d2 >= rn * rn:
					continue
				var f := lut[mini(int(d2 * ls), lmax)]
				var h0 := src.source[gr * src.cols + gc] if src != null else 0.0
				var k := (gr - tb.y) * TileStore.TILE + (gc - tb.x)
				var cur := h0 + data[k]
				data[k] = clampf(cur + f * (lerpf(ha, hb, s) - cur), lo, hi) - h0
		store.put(t, data, rect)


func end_stroke() -> Command:
	var parts := store.end_stroke()
	if parts.is_empty():
		return null
	var label := "Sculpt stroke"  # BR2: the History says what it was
	match _op:
		Op.STAMP:
			label = _stamp_label
		Op.RAMP:
			label = "Ramp"
		Op.SMOOTH:
			label = "Smooth stroke"
		Op.FLATTEN:
			label = "Flatten stroke"
		Op.NOISE:
			label = "Noise stroke"
		Op.LOWER:
			label = "Lower stroke"
	return TileStroke.new(store, layer, parts, label)


func cancel_stroke() -> void:
	store.cancel_stroke()


# --- queries ---------------------------------------------------------------------------------

## Sculpt delta at a world point (bilinear between nodes).
func delta_at(w: Vector2) -> float:
	var c := (w - store.origin) / TileStore.STEP
	var n := Vector2i(floori(c.x), floori(c.y))
	var f := c - Vector2(n)
	var a := lerpf(store.sample(n), store.sample(n + Vector2i(1, 0)), f.x)
	var b := lerpf(store.sample(n + Vector2i(0, 1)), store.sample(n + Vector2i(1, 1)), f.x)
	return lerpf(a, b, f.y)


## The bake's height (m above sea) at the node nearest to a world point, NAN outside the extent or without a source export.
func height_at(w: Vector2) -> float:
	if src == null:
		return NAN
	var n := store.node_of(w)
	return src.composite(n, store.sample(n)) if src.has_node(n) else NAN


## The ground's slope in degrees at the node nearest to a world point (0 at the extent's border), NAN where height_at is.
func slope_at(w: Vector2) -> float:
	if src == null:
		return NAN
	var n := store.node_of(w)
	if not src.has_node(n):
		return NAN
	var gx := src.composite(n + Vector2i(1, 0), store.sample(n + Vector2i(1, 0))) - src.composite(n - Vector2i(1, 0),
		store.sample(n - Vector2i(1, 0))) if n.x > 0 and n.x < src.cols - 1 else 0.0
	var gz := src.composite(n + Vector2i(0, 1), store.sample(n + Vector2i(0, 1))) - src.composite(n - Vector2i(0, 1),
		store.sample(n - Vector2i(0, 1))) if n.y > 0 and n.y < src.rows - 1 else 0.0
	return rad_to_deg(atan(Vector2(gx, gz).length() / (2.0 * TileStore.STEP)))


func locked_at(w: Vector2) -> int:
	if _locked == null:
		return 0
	var p := ((w - store.origin) / _locked_mpp).round()
	if p.x < 0 or p.y < 0 or p.x >= _locked.get_width() or p.y >= _locked.get_height():
		return 0
	return int(round(_locked.get_pixel(int(p.x), int(p.y)).r * 255.0))


func readout(w: Vector2) -> String:
	var n := store.node_of(w)
	if src == null:
		return "delta %+.1f m (no height export: run a build)" % store.sample(n)
	if not src.has_node(n):
		return "outside the island"
	var h := src.composite(n, store.sample(n))
	var parts := ["height %.1f m" % h, "slope %d°" % roundi(slope_at(w)), "delta %+.1f m" % store.sample(n)]
	var lk := locked_at(w)
	if lk & LOCK_PAD:
		parts.append("pad")
	if lk & LOCK_ROAD:
		parts.append("road")
	if lk & LOCK_FADE:
		parts.append("edge fade")
	if src.clamped(n, store.sample(n)):
		parts.append("clamped to seabed")
	return " · ".join(parts)


## The last build's locked.png (L8 flags, row 0 = Z min) and its metres per pixel; null without a build.
func locked_image() -> Image:
	return _locked


func locked_mpp() -> float:
	return _locked_mpp


## Reads `<build_dir>/work/heightmap/locked.png` (+ .json) of the last build; no build = nothing locked.
func load_locked(build_dir: String) -> void:
	_locked = null
	var p := build_dir.path_join("work/heightmap/locked.png")
	if build_dir == "" or not FileAccess.file_exists(p):
		return
	var img := Image.load_from_file(p)
	if img == null:
		return
	img.convert(Image.FORMAT_L8)
	_locked = img
	var meta = JSON.parse_string(FileAccess.get_file_as_string(p.get_basename() + ".json"))
	_locked_mpp = float(meta.get("m_per_px", 2.0)) if meta is Dictionary else 2.0


# --- internals -------------------------------------------------------------------------------

## The layer origin may have moved (the island dragged on the map): tiles count from it, so the store follows.
func sync_origin() -> void:
	_sync_origin()


func _sync_origin() -> void:
	var e: Entity = _doc.get_entity(layer) if _doc != null else null
	if e != null:
		store.origin = Document.xz(e.props.get("origin", [0, 0]))


## Weight by squared distance in node units (LUT_SIZE entries over 0..r²).
func _weights(brush: Brush, r: float) -> PackedFloat32Array:
	var k := "%s|%s|%s|%s" % [r, brush.falloff, brush.curve, brush.radius]
	if k != _lut_key:
		_lut_key = k
		_lut.resize(LUT_SIZE)
		var rn := r / TileStore.STEP
		_lut_scale = (LUT_SIZE - 1) / (rn * rn)
		var b := Brush.new()
		b.radius = rn
		b.falloff = brush.falloff
		b.curve = brush.curve
		for i in LUT_SIZE:
			_lut[i] = b.weight(sqrt(i / _lut_scale))
		_lut[LUT_SIZE - 1] = 0.0
	return _lut


func _tiles_of(n0: Vector2i, n1: Vector2i) -> Array:
	var out: Array = []
	var t0 := TileStore.tile_of_node(n0)
	var t1 := TileStore.tile_of_node(n1)
	for j in range(t0.y, t1.y + 1):
		for i in range(t0.x, t1.x + 1):
			out.append(Vector2i(i, j))
	return out


## Heights source + delta over a node window (origin `o`, size `s`), row-major; nodes outside the extent repeat the nearest.
func _window(o: Vector2i, s: Vector2i) -> PackedFloat32Array:
	var out := PackedFloat32Array()
	out.resize(s.x * s.y)
	var cols := PackedInt32Array()  # clamped global column per window column
	cols.resize(s.x)
	for c in s.x:
		cols[c] = clampi(o.x + c, 0, _limit_nodes.x)
	var sa: PackedFloat32Array = src.source if src != null else PackedFloat32Array()
	for r in s.y:
		var gr := clampi(o.y + r, 0, _limit_nodes.y)
		var tj := floori(gr / float(TileStore.TILE))
		var cur_t := Vector2i(-2147483647, tj)
		var data = null
		var base := r * s.x
		var srow := gr * src.cols if src != null else -1
		for c in s.x:
			var gc := cols[c]
			var ti := floori(gc / float(TileStore.TILE))
			if ti != cur_t.x:
				cur_t = Vector2i(ti, tj)
				data = store.get_tile(cur_t)
			var d := 0.0
			if data != null:
				d = data[(gr - tj * TileStore.TILE) * TileStore.TILE + gc - ti * TileStore.TILE]
			out[base + c] = d + (sa[srow + gc] if srow >= 0 and gc < src.cols and gr < src.rows else 0.0)
	return out


## fbm in -1..1 at every node of a tile, by layer-relative position (cached per tile for the current scale).
func _noise_tile(t: Vector2i) -> PackedFloat32Array:
	if noise_scale != _noise_scale_cached:
		_noise_tiles.clear()
		_noise_scale_cached = noise_scale
		_noise.frequency = TileStore.STEP / maxf(noise_scale, 1.0)
	if not _noise_tiles.has(t):
		if _noise_tiles.size() >= 64:
			_noise_tiles.clear()
		var a := PackedFloat32Array()
		a.resize(TileStore.N)
		var tb := t * TileStore.TILE
		for r in TileStore.TILE:
			for c in TileStore.TILE:
				a[r * TileStore.TILE + c] = _noise.get_noise_2d(tb.x + c, tb.y + r)
		_noise_tiles[t] = a
	return _noise_tiles[t]
