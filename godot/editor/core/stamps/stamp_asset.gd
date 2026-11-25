class_name StampAsset
extends RefCounted
## One stamp of the library (docs/research/ST_shape_stamps.md §2, §4.3): a `<id>.stamp.json` plus its source (an SVG or PNG file next to
## it, a numpy field, or nothing for the parametric and radial shapes). A stamp answers two questions in **stamp space** (metres, origin
## at the centre, u along the width, v along the length): `sdf_at(p)` = signed distance to the shape's edge (negative inside; silhouette
## stamps) and `value_at(p)` = the grey value (relief stamps; radial stamps may be negative). Raster sources (SVG rendered by Godot's
## own rasteriser, PNG, npy) become a float grid at <= 1 m per pixel; a silhouette's grid is turned into a signed distance field (exact
## two-pass distance transform, anisotropic) so its edge stays clean at any scale and the feather is set in metres; a relief keeps its
## grey values and is sampled bilinearly. `prepare(size)` makes the grid for a stamp size; sampling a size other than the prepared one
## stretches the grid (cheap, used while the user drags a handle; the session calls prepare() when the drag ends).

enum Kind { SILHOUETTE, RELIEF }

const MAX_GRID := 512  ## px per side of the working grid (a 1 km stamp then has 2 m pixels: the node grid)
const MIN_PX := 0.5  ## m per pixel at the finest
const PARAM_SHAPES := ["rect", "rrect", "ellipse", "ngon"]
const RADIAL_SHAPES := ["hill", "plateau", "crater", "cove"]

var id := ""
var name := ""
var category := "My stamps"
var tags: Array = []
var source: Dictionary = {}
var size_m := Vector2(40, 40)  ## natural size (the aspect is its ratio)
var interpret := "silhouette"  ## "silhouette" | "relief"
var invert := false
var range_m := 20.0  ## relief: metres of the full grey range
var defaults: Dictionary = {}
var builtin := false
var dir := ""  ## folder of the json (where `source.file` is looked for)
var error := ""  ## non-empty: the source could not be read

var _lum := PackedFloat32Array()  # raw source (SVG render / PNG / npy) as luma, 0..1
var _alpha := PackedFloat32Array()  # same size; empty = opaque
var _sw := 0
var _sh := 0
var _svg_text := ""
var _grid := PackedFloat32Array()  # prepared grid: sdf (m) or relief value
var _gw := 0
var _gh := 0
var _prep := Vector2.ZERO  # the stamp size the grid was made for
var _loaded := false


## A stamp from its json file (`path` = .stamp.json). Null when unreadable.
static func from_file(path: String, p_builtin := false) -> StampAsset:
	var d = JSON.parse_string(FileAccess.get_file_as_string(path)) if FileAccess.file_exists(path) else null
	if not (d is Dictionary):
		return null
	var a := StampAsset.from_dict(d, path.get_base_dir(), path.get_file().replace(".stamp.json", ""))
	a.builtin = p_builtin
	return a


static func from_dict(d: Dictionary, p_dir := "", p_id := "") -> StampAsset:
	var a := StampAsset.new()
	a.id = str(d.get("id", p_id))
	a.name = str(d.get("name", a.id))
	a.category = str(d.get("category", "My stamps"))
	a.tags = d.get("tags", [])
	a.source = d.get("source", {"type": "param", "shape": "rect"})
	var sz = d.get("size_m", [40, 40])
	a.size_m = Vector2(float(sz[0]), float(sz[1]))
	a.interpret = str(d.get("interpret", "silhouette"))
	a.invert = bool(d.get("invert", false))
	a.range_m = float(d.get("range_m", 20.0))
	a.defaults = d.get("defaults", {})
	a.dir = p_dir
	return a


func to_dict() -> Dictionary:
	return {"format": 1, "name": name, "category": category, "tags": tags, "source": source, "size_m": [size_m.x, size_m.y],
		"interpret": interpret, "invert": invert, "range_m": range_m, "defaults": defaults}


## Changes how the picture is read (silhouette / relief) or inverts it; the grid is made again at the next prepare().
func set_reading(p_interpret: String, p_invert: bool) -> void:
	interpret = p_interpret
	invert = p_invert
	_grid = PackedFloat32Array()
	_prep = Vector2.ZERO


## Writes the json back (user / project stamps only).
func save() -> bool:
	if builtin or dir == "":
		return false
	var f := FileAccess.open(dir.path_join(id + ".stamp.json"), FileAccess.WRITE)
	if f == null:
		return false
	f.store_string(JSON.stringify(to_dict(), "  "))
	f.close()
	return true


func kind() -> Kind:
	return Kind.SILHOUETTE if interpret == "silhouette" else Kind.RELIEF


func source_type() -> String:
	return str(source.get("type", "param"))


## True for shapes that need no raster (parametric silhouettes, radial reliefs).
func analytic() -> bool:
	return source_type() in ["param", "radial"]


# --- sampling -------------------------------------------------------------------------------

## Makes the working grid for a stamp of `size` m (no-op when it is the prepared size). SVG sources are re-rendered at the new size.
func prepare(size: Vector2) -> void:
	if analytic():
		_prep = size
		return
	_load_source()
	if error != "" or _sw == 0:
		return
	if _prep.is_equal_approx(size) and _grid.size() > 0:
		return
	_prep = size
	var px := maxf(MIN_PX, maxf(size.x, size.y) / MAX_GRID)
	var gw := clampi(roundi(size.x / px), 4, MAX_GRID)
	var gh := clampi(roundi(size.y / px), 4, MAX_GRID)
	if source_type() == "svg":
		_render_svg(gw, gh)
	var lum := _resampled(_lum, _sw, _sh, gw, gh)
	var alpha := _resampled(_alpha, _sw, _sh, gw, gh) if _alpha.size() > 0 else PackedFloat32Array()
	_gw = gw
	_gh = gh
	if kind() == Kind.RELIEF:
		var n := gw * gh
		_grid.resize(n)
		for i in n:
			var v := lum[i] if not invert else 1.0 - lum[i]
			_grid[i] = v * (alpha[i] if alpha.size() > 0 else 1.0)
		return
	var cov := PackedFloat32Array()  # silhouette coverage: the alpha when the artwork has one, else the luma
	cov.resize(gw * gh)
	for i in cov.size():
		var c := alpha[i] if alpha.size() > 0 else lum[i]
		cov[i] = 1.0 - c if invert else c
	_grid = StampAsset.sdf_of(cov, gw, gh, Vector2(size.x / gw, size.y / gh))


## Signed distance (m, negative inside) of the silhouette at stamp-space point `p` for a stamp of `size` (the size the grid was
## prepared for, else stretched).
func sdf_at(p: Vector2, size: Vector2) -> float:
	match source_type():
		"param":
			return _param_sdf(p, size)
		"radial":
			return INF
	if _grid.is_empty():
		return INF
	var half := size * 0.5
	var q := Vector2(clampf(p.x, -half.x, half.x), clampf(p.y, -half.y, half.y))
	var out := (p - q).length()
	var f := (grid_scale(size)) if _prep.x > 0.0 else 1.0
	var gx := (q.x + half.x) / size.x * _gw - 0.5
	var gy := (q.y + half.y) / size.y * _gh - 0.5
	return _bilinear(gx, gy) * f + out


## The metres-per-grid-distance factor when the stamp is shown at a size other than the prepared one (1 = exact).
func grid_scale(size: Vector2) -> float:
	if _prep.x <= 0.0 or _prep.y <= 0.0:
		return 1.0
	return sqrt((size.x / _prep.x) * (size.y / _prep.y))


## Relief value at stamp-space point `p` (0 outside the stamp rectangle).
func value_at(p: Vector2, size: Vector2) -> float:
	if source_type() == "radial":
		return _radial(str(source.get("name", "hill")), Vector2(p.x / (size.x * 0.5), p.y / (size.y * 0.5)).length())
	if _grid.is_empty():
		return 0.0
	var half := size * 0.5
	if absf(p.x) > half.x or absf(p.y) > half.y:
		return 0.0
	return _bilinear((p.x + half.x) / size.x * _gw - 0.5, (p.y + half.y) / size.y * _gh - 0.5)


## Distance (m, negative inside) to the stamp's rectangle (relief stamps fade at it).
static func box_sdf(p: Vector2, size: Vector2) -> float:
	var d := p.abs() - size * 0.5
	return Vector2(maxf(d.x, 0.0), maxf(d.y, 0.0)).length() + minf(maxf(d.x, d.y), 0.0)


static func _radial(shape: String, t: float) -> float:
	t = minf(t, 1.0)
	match shape:
		"plateau":
			return 1.0 - smoothstep(0.6, 1.0, t)
		"crater":
			return (0.45 * exp(-pow((t - 0.8) / 0.13, 2.0)) - (1.0 - smoothstep(0.25, 0.7, t))) if t < 1.0 else 0.0
		"cove":
			return 1.0 - smoothstep(0.55, 1.0, t)
		_:
			return 1.0 - smoothstep(0.0, 1.0, t)


func _param_sdf(p: Vector2, size: Vector2) -> float:
	var half := size * 0.5
	match str(source.get("shape", "rect")):
		"rrect":
			var r := clampf(float(source.get("radius", 0.2)), 0.0, 1.0) * minf(half.x, half.y)
			var d := p.abs() - half + Vector2(r, r)
			return Vector2(maxf(d.x, 0.0), maxf(d.y, 0.0)).length() + minf(maxf(d.x, d.y), 0.0) - r
		"ellipse":
			var k0 := Vector2(p.x / half.x, p.y / half.y).length()
			var k1 := Vector2(p.x / (half.x * half.x), p.y / (half.y * half.y)).length()
			if k1 < 1e-9:
				return -minf(half.x, half.y)
			return k0 * (k0 - 1.0) / k1
		"ngon":
			var n := clampi(int(source.get("n", 6)), 3, 16)
			var m := minf(half.x, half.y)
			var q := Vector2(p.x / half.x, p.y / half.y)  # unit circle space, then back by the smaller half size
			var an := PI / n
			var ang := fposmod(atan2(q.y, q.x) + an, 2.0 * an) - an  # fold into one sector
			var apothem := cos(an)
			return (q.length() * cos(ang) - apothem) * m
		_:
			var d2 := p.abs() - half
			return Vector2(maxf(d2.x, 0.0), maxf(d2.y, 0.0)).length() + minf(maxf(d2.x, d2.y), 0.0)


func _bilinear(gx: float, gy: float) -> float:
	var x0 := floori(gx)
	var y0 := floori(gy)
	var tx := gx - x0
	var ty := gy - y0
	var xa := clampi(x0, 0, _gw - 1)
	var xb := clampi(x0 + 1, 0, _gw - 1)
	var ya := clampi(y0, 0, _gh - 1)
	var yb := clampi(y0 + 1, 0, _gh - 1)
	var a := lerpf(_grid[ya * _gw + xa], _grid[ya * _gw + xb], tx)
	var b := lerpf(_grid[yb * _gw + xa], _grid[yb * _gw + xb], tx)
	return lerpf(a, b, ty)


# --- source loading -------------------------------------------------------------------------

func _load_source() -> void:
	if _loaded:
		return
	_loaded = true
	error = ""
	var file := dir.path_join(str(source.get("file", "")))
	match source_type():
		"svg":
			_svg_text = FileAccess.get_file_as_string(file) if source.has("file") else str(source.get("svg", ""))
			if _svg_text == "":
				error = "SVG not readable: " + file
				return
			var img := Image.new()
			if img.load_svg_from_string(_svg_text, 1.0) != OK or img.get_width() < 1:
				error = "SVG not understood: " + file
				return
			_sw = img.get_width()
			_sh = img.get_height()
		"png", "image":
			var img := Image.load_from_file(file)
			if img == null:
				error = "Image not readable: " + file
				return
			_take_image(img)
		"npy":
			var hf := HeightField.load_npy(file)
			if hf == null:
				error = "Field not readable: " + file
				return
			_sw = hf.cols
			_sh = hf.rows
			_lum = hf.data
			if source.has("alpha_file"):
				var ha := HeightField.load_npy(dir.path_join(str(source["alpha_file"])))
				if ha != null and ha.cols == _sw and ha.rows == _sh:
					_alpha = ha.data


func _take_image(img: Image) -> void:
	_sw = img.get_width()
	_sh = img.get_height()
	var has_a := img.detect_alpha() != Image.ALPHA_NONE
	img.convert(Image.FORMAT_RGBA8)
	var d := img.get_data()
	var n := _sw * _sh
	_lum.resize(n)
	if has_a:
		_alpha.resize(n)
	var i := 0
	while i < n:
		var o := i * 4
		_lum[i] = (0.299 * d[o] + 0.587 * d[o + 1] + 0.114 * d[o + 2]) / 255.0
		if has_a:
			_alpha[i] = d[o + 3] / 255.0
		i += 1
	if has_a:  # alpha that is everywhere opaque is no alpha
		var all1 := true
		for v in _alpha:
			if v < 0.99:
				all1 = false
				break
		if all1:
			_alpha = PackedFloat32Array()


func _render_svg(gw: int, gh: int) -> void:
	var img := Image.new()
	var scale := maxf(float(gw) / _sw, float(gh) / _sh)
	if img.load_svg_from_string(_svg_text, scale) != OK:
		error = "SVG not rendered"
		return
	_take_image(img)


## `src` (w0 x h0) resampled to w x h, bilinear (area-averaged when it shrinks by more than 2 x).
static func _resampled(src: PackedFloat32Array, w0: int, h0: int, w: int, h: int) -> PackedFloat32Array:
	var out := PackedFloat32Array()
	out.resize(w * h)
	if w0 == w and h0 == h:
		return src
	var sx := float(w0) / w
	var sy := float(h0) / h
	var box_x := maxi(1, int(sx))
	var box_y := maxi(1, int(sy))
	for y in h:
		for x in w:
			if box_x > 1 or box_y > 1:  # shrink: mean over the covered source pixels
				var x0 := int(x * sx)
				var y0 := int(y * sy)
				var s := 0.0
				var c := 0
				for yy in range(y0, mini(y0 + box_y, h0)):
					for xx in range(x0, mini(x0 + box_x, w0)):
						s += src[yy * w0 + xx]
						c += 1
				out[y * w + x] = s / maxf(c, 1)
			else:
				var fx := (x + 0.5) * sx - 0.5
				var fy := (y + 0.5) * sy - 0.5
				var xa := clampi(floori(fx), 0, w0 - 1)
				var xb := clampi(xa + 1, 0, w0 - 1)
				var ya := clampi(floori(fy), 0, h0 - 1)
				var yb := clampi(ya + 1, 0, h0 - 1)
				var tx := clampf(fx - xa, 0.0, 1.0)
				var ty := clampf(fy - ya, 0.0, 1.0)
				out[y * w + x] = lerpf(lerpf(src[ya * w0 + xa], src[ya * w0 + xb], tx), lerpf(src[yb * w0 + xa], src[yb * w0 + xb], tx), ty)
	return out


# --- signed distance field ------------------------------------------------------------------

## Signed distance (m, negative inside) of a coverage raster (> 0.5 = inside); `px` = metres per pixel on each axis. The edge lies half a
## pixel from the nearest pixel centres (docs/research/ST_shape_stamps.md E3). An all-inside or all-outside raster gets +-1e4.
static func sdf_of(cov: PackedFloat32Array, w: int, h: int, px: Vector2) -> PackedFloat32Array:
	var n := w * h
	var f_out := PackedFloat32Array()  # 0 inside, INF outside -> distance to the nearest inside pixel
	var f_in := PackedFloat32Array()
	f_out.resize(n)
	f_in.resize(n)
	var inside := 0
	for i in n:
		if cov[i] > 0.5:
			f_out[i] = 0.0
			f_in[i] = 1e9
			inside += 1
		else:
			f_out[i] = 1e9
			f_in[i] = 0.0
	var out := PackedFloat32Array()
	out.resize(n)
	if inside == 0 or inside == n:
		out.fill(-1e4 if inside == n else 1e4)
		return out
	_edt2d(f_out, w, h, px)
	_edt2d(f_in, w, h, px)
	var half := 0.5 * minf(px.x, px.y)
	for i in n:
		out[i] = (sqrt(f_out[i]) - half) if cov[i] <= 0.5 else -(sqrt(f_in[i]) - half)
	return out


## In-place squared euclidean distance transform of `f` (0 at sources, big elsewhere); pixel spacing px.x / px.y.
static func _edt2d(f: PackedFloat32Array, w: int, h: int, px: Vector2) -> void:
	var col := PackedFloat32Array()
	col.resize(h)
	var row := PackedFloat32Array()
	row.resize(w)
	var v := PackedInt32Array()
	v.resize(maxi(w, h))
	var z := PackedFloat32Array()
	z.resize(maxi(w, h) + 1)
	for x in w:
		for y in h:
			col[y] = f[y * w + x]
		var r := _edt1d(col, h, px.y, v, z)
		for y in h:
			f[y * w + x] = r[y]
	for y in h:
		for x in w:
			row[x] = f[y * w + x]
		var r2 := _edt1d(row, w, px.x, v, z)
		for x in w:
			f[y * w + x] = r2[x]


## Felzenszwalb-Huttenlocher 1D lower envelope of parabolas f(q) + (s (p - q))^2.
static func _edt1d(f: PackedFloat32Array, n: int, s: float, v: PackedInt32Array, z: PackedFloat32Array) -> PackedFloat32Array:
	var d := PackedFloat32Array()
	d.resize(n)
	var k := 0
	v[0] = 0
	z[0] = -1e30
	z[1] = 1e30
	var s2 := s * s
	for q in range(1, n):
		var sv := ((f[q] + s2 * q * q) - (f[v[k]] + s2 * v[k] * v[k])) / (2.0 * s2 * (q - v[k]))
		while sv <= z[k]:
			k -= 1
			sv = ((f[q] + s2 * q * q) - (f[v[k]] + s2 * v[k] * v[k])) / (2.0 * s2 * (q - v[k]))
		k += 1
		v[k] = q
		z[k] = sv
		z[k + 1] = 1e30
	k = 0
	for q in n:
		while z[k + 1] < q:
			k += 1
		var dq := q - v[k]
		d[q] = s2 * dq * dq + f[v[k]]
	return d
