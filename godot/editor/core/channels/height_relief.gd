class_name HeightRelief
extends RefCounted
## The live relief of a sculpted layer (docs/brush-design.md §3.6): per 512 m tile an RGBA image at 4 m (128²) in the backdrop's
## look (tools/editor/backdrop.py hillshade_rgba: height tint, hillshade from the north-west, teal sea fading out with depth,
## the coastline, contours), recomputed from the float source + sculpt deltas only where a stroke changed something, within a
## pixel budget per frame. Plus the locked-area hatch per tile from the last build's locked.png. Pure data (Images); the brush
## map layer turns them into textures and draws them over the E2 backdrop. Row 0 = Z min, drawn unflipped into tile_rect().
## OP-8: update() can be limited to the tiles the map shows (`within`), so nothing is shaded for a tile nobody looks at; forget()
## drops a tile's image (the layer's texture cache evicted it) and marks it for shading again. The hatch image is made on each
## call and not kept here: the layer keeps the texture.

const RES := 128  # px per tile side (4 m)
const STRIDE := 2  # nodes per pixel (2 m nodes)
const MPP := 4.0  # m per pixel
const TINT_H := [0.0, 3.0, 40.0, 150.0, 350.0, 600.0, 900.0]
const TINT_C := [Color8(196, 182, 130), Color8(128, 152, 88), Color8(92, 130, 72), Color8(104, 118, 74), Color8(132, 114, 92),
	Color8(164, 158, 152), Color8(236, 236, 236)]
const LIGHT := Vector3(-0.5, 0.70710678, -0.5)  # from the north-west (−X, −Z), 45° up
const HATCH := {1: Color(1.0, 0.55, 0.1, 0.55), 2: Color(0.75, 0.8, 0.95, 0.55), 4: Color(1.0, 1.0, 1.0, 0.18)}  # pad, road, fade

var channel: HeightChannel
var contour := 25.0  ## m between contour lines (0 = none); the 0 m coastline is always drawn; set from the island's peak
var exaggerate := 1.0  ## hillshade slope factor (low islands look flat otherwise); set from the island's peak
var images: Dictionary = {}  # Vector2i -> Image (RGBA8, RES²)
var _dirty: Dictionary = {}  # Vector2i -> Rect2i (pixels still to recompute)


func _init(p_channel: HeightChannel) -> void:
	channel = p_channel
	channel.store.changed.connect(mark)
	if channel.src != null and not is_nan(channel.src.peak):
		var rp := relief_params(channel.src.peak)
		contour = rp[0]
		exaggerate = rp[1]


## [contour interval m, hillshade exaggeration] for an island `peak` m high: tools/editor/backdrop.py relief_params, so the live
## tiles match the backdrop under them.
static func relief_params(peak: float) -> Array:
	var c := 10.0 if peak < 120.0 else 25.0 if peak < 500.0 else 50.0
	return [c, clampf(300.0 / maxf(peak, 1.0), 1.0, 6.0)]


## Tiles that have a relief of their own: every tile of the sculpt store (the E2 backdrop is right everywhere else).
func tiles() -> Array:
	return channel.store.keys()


## A world rect changed: its pixels (plus a 1 px ring for the gradients) are recomputed by the next update().
func mark(rect: Rect2) -> void:
	var o := channel.store.origin
	for t: Vector2i in Brush.tiles_in(rect.grow(MPP), o):
		if t.x < 0 or t.y < 0:
			continue
		var tr := channel.store.tile_rect(t)
		var r := rect.grow(MPP).intersection(tr)
		if not r.has_area():
			continue
		var p0 := Vector2i(clampi(floori((r.position.x - tr.position.x) / MPP), 0, RES - 1), clampi(floori((r.position.y - tr.position.y) / MPP), 0, RES - 1))
		var p1 := Vector2i(clampi(ceili((r.end.x - tr.position.x) / MPP), 0, RES - 1), clampi(ceili((r.end.y - tr.position.y) / MPP), 0, RES - 1))
		var pr := Rect2i(p0, p1 - p0 + Vector2i.ONE)
		_dirty[t] = (_dirty[t] as Rect2i).merge(pr) if _dirty.has(t) else pr


## Every tile of the store from scratch (after load / undo of many tiles).
func mark_all() -> void:
	for t: Vector2i in tiles():
		_dirty[t] = Rect2i(0, 0, RES, RES)


## Tiles still to shade; with `within` (tile indices, an empty rect = everywhere) only those inside it.
func pending(within: Rect2i = Rect2i()) -> int:
	return _dirty.size() if not within.has_area() else _dirty_in(within).size()


## The whole tile is shaded again on a later update() (its image was dropped, or the layer wants it now).
func mark_tile(t: Vector2i) -> void:
	_dirty[t] = Rect2i(0, 0, RES, RES)


## The tile's image is dropped (its texture left the layer's cache); update() shades it again when it is shown.
func forget(t: Vector2i) -> void:
	if images.erase(t) and not _dirty.has(t):
		mark_tile(t)


## The dirty tiles inside `within`: through the smaller of the two sets, so the cost follows what is dirty or what is shown.
func _dirty_in(within: Rect2i) -> Array:
	var out: Array = []
	if _dirty.size() <= within.get_area():
		for t: Vector2i in _dirty:
			if within.has_point(t):
				out.append(t)
		return out
	for y in range(within.position.y, within.end.y):
		for x in range(within.position.x, within.end.x):
			if _dirty.has(Vector2i(x, y)):
				out.append(Vector2i(x, y))
	return out


## Recomputes dirty pixels, at most `budget` of them (the rest stays dirty for the next frame). Returns the tiles whose image
## changed. Without a source export there is nothing to shade (returns []). `within` = tile indices: only dirty tiles inside it are
## worked on (an empty rect = all of them).
func update(budget: int = 20000, within: Rect2i = Rect2i()) -> Array:
	var out: Array = []
	if channel.src == null:
		_dirty.clear()
		return out
	for t: Vector2i in (_dirty.keys() if not within.has_area() else _dirty_in(within)):
		if budget <= 0:
			break
		var r: Rect2i = _dirty[t]
		var rows := mini(r.size.y, maxi(1, budget / maxi(1, r.size.x)))
		var part := Rect2i(r.position, Vector2i(r.size.x, rows))
		_render(t, part)
		budget -= part.get_area()
		if rows >= r.size.y:
			_dirty.erase(t)
		else:
			_dirty[t] = Rect2i(r.position + Vector2i(0, rows), Vector2i(r.size.x, r.size.y - rows))
		out.append(t)
	return out


## Bake height (m above sea) at a node: source + delta, the floor clamp and the edge fade (HeightSource.composite inline).
func _heights(n0: Vector2i, w: int, h: int) -> PackedFloat32Array:
	var src := channel.src
	var st := channel.store
	var out := PackedFloat32Array()
	out.resize(w * h)
	var sa := src.source
	var fa := src.floor_h
	var cols := src.cols
	var rows := src.rows
	var clamp_floor := src.base != "vanilla" and not src.lower
	var fade_n := src.fade / TileStore.STEP
	for r in h:
		var gr := clampi(n0.y + r * STRIDE, 0, rows - 1)
		var tj := floori(gr / float(TileStore.TILE))
		var cur := -2147483647
		var data = null
		for c in w:
			var gc := clampi(n0.x + c * STRIDE, 0, cols - 1)
			var ti := floori(gc / float(TileStore.TILE))
			if ti != cur:
				cur = ti
				data = st.get_tile(Vector2i(ti, tj))
			var d := 0.0
			if data != null and gc < (ti + 1) * TileStore.TILE:
				d = data[(gr - tj * TileStore.TILE) * TileStore.TILE + gc - ti * TileStore.TILE]
			var k := gr * cols + gc
			var b := fa[k]
			var y := clampf(sa[k] + d, src.limits.x, src.limits.y)
			if clamp_floor:
				y = maxf(y, b)
			if fade_n > 0.0:
				var e := float(mini(mini(gc, cols - 1 - gc), mini(gr, rows - 1 - gr))) / fade_n
				if e < 1.0:
					y = b + (y - b) * e * e * (3.0 - 2.0 * e)
			out[r * w + c] = y
	return out


func _render(t: Vector2i, part: Rect2i) -> void:
	var img: Image = images.get(t)
	if img == null:
		img = Image.create(RES, RES, false, Image.FORMAT_RGBA8)
		images[t] = img
	var w := part.size.x + 2
	var h := part.size.y + 2
	var n0 := t * TileStore.TILE + (part.position - Vector2i.ONE) * STRIDE
	var H := _heights(n0, w, h)
	for r in part.size.y:
		for c in part.size.x:
			var k := (r + 1) * w + c + 1
			var y := H[k]
			var gx := (H[k + 1] - H[k - 1]) / (2.0 * MPP)
			var gz := (H[k + w] - H[k - w]) / (2.0 * MPP)
			img.set_pixel(part.position.x + c, part.position.y + r, shade(y, gx, gz, contour, exaggerate))


## The backdrop's colour of a pixel: height `y` (m above sea) and its slope (gx, gz in m per m); `zf` exaggerates the slope
## for the hillshade only; contours every `contour_m` m, every 5th darker.
static func shade(y: float, gx: float, gz: float, contour_m: float, zf: float = 1.0) -> Color:
	var n := Vector3(-gx * zf, 1.0, -gz * zf).normalized()
	var lit := clampf(n.dot(LIGHT), 0.0, 1.0)
	var col: Color
	var a := 1.0
	if y >= 0.0:
		col = tint(y) * (0.45 + 0.75 * lit)
	else:
		col = Color8(60, 170, 175) * (0.75 + 0.35 * lit)
		var depth := -y
		a = (230.0 - 60.0 * clampf(depth / 10.0, 0, 1) - 80.0 * clampf((depth - 10.0) / 30.0, 0, 1) - 90.0 * clampf((depth - 40.0) / 110.0, 0, 1)) / 255.0
	var slope_px := Vector2(gx, gz).length() * MPP + 1e-6
	if contour_m > 0.0 and y > 0.5 * contour_m:
		var c := absf(fposmod(y + contour_m * 0.5, contour_m) - contour_m * 0.5)
		var major := absf(fposmod(y + 2.5 * contour_m, 5.0 * contour_m) - 2.5 * contour_m) < contour_m * 0.5
		col = col.lerp(Color8(30, 30, 30), clampf(1.0 - c / slope_px, 0.0, 1.0) * (0.55 if major else 0.3))
	var coast := clampf(1.5 - absf(y) / slope_px, 0.0, 1.0)
	col = col.lerp(Color8(255, 244, 205), coast)
	col.a = maxf(a, coast)
	return col


static func tint(y: float) -> Color:
	if y <= TINT_H[0]:
		return TINT_C[0]
	for i in range(1, TINT_H.size()):
		if y <= TINT_H[i]:
			return TINT_C[i - 1].lerp(TINT_C[i], (y - TINT_H[i - 1]) / (TINT_H[i] - TINT_H[i - 1]))
	return TINT_C[TINT_C.size() - 1]


## Diagonal hatch of the locked areas in a tile (pad orange, road blue-white, edge fade faint), or null when none. Made anew each
## call (the map layer keeps the texture, not this image).
func hatch(t: Vector2i) -> Image:
	var img: Image = null
	var lk := channel.locked_image()
	if lk != null:
		var mpp := channel.locked_mpp()
		var any := false
		img = Image.create(RES, RES, false, Image.FORMAT_RGBA8)
		for py in RES:
			for px in RES:
				if (px + py) % 6 > 1:
					continue
				var ix := int((t.x * TileStore.TILE_M + px * MPP) / mpp)
				var iy := int((t.y * TileStore.TILE_M + py * MPP) / mpp)
				if ix >= lk.get_width() or iy >= lk.get_height():
					continue
				var f := int(round(lk.get_pixel(ix, iy).r * 255.0))
				for bit: int in [1, 2, 4]:
					if f & bit:
						img.set_pixel(px, py, HATCH[bit])
						any = true
						break
		if not any:
			img = null
	return img

