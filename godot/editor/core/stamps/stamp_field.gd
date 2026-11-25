class_name StampField
extends RefCounted
## A placed stamp turned into weights on the 2 m node grid (docs/research/ST_shape_stamps.md §2.4, §2.5): `window(spec, origin, limit)`
## evaluates the stamp at every node its rotated rectangle (plus the feather) touches. Silhouette stamps give `profile(distance)` with the
## feather in metres; relief stamps give their grey value times a rectangle edge fade. The result is a plain window the channels apply
## (height: add / level / relief, paint: share, scatter: probability).

const PROFILES := ["smooth", "linear", "sphere", "tip", "plateau", "cliff", "terrace"]
const STEP := TileStore.STEP
const MIN_FEATHER := STEP  ## an edge softer than the node grid cannot exist: the feather is at least one node


## The placement of a stamp and the numbers that shape its weights (the session owns one; presets fill it from the stamp's `defaults`).
class Spec:
	extends RefCounted
	var asset: StampAsset
	var centre := Vector2.ZERO  ## world X/Z
	var yaw := 0.0  ## radians: stamp u axis = (cos, sin) in world X/Z
	var size := Vector2(40, 40)  ## m, width (u) x length (v)
	var feather := 8.0  ## m
	var edge := 0.0  ## 0 = the shape is the full-weight part and the feather lies outside; 1 = the feather lies inside; 0.5 centred
	var grow := 0.0  ## m: moves the edge outwards (+) / inwards (-)
	var core := 0.0  ## 0..1: share of the feather that stays at full weight
	var profile := "smooth"
	var strength := 1.0
	# height channel
	var mode := "add"  ## add | level | relief
	var amount := 10.0  ## m (add: height of the stamp; relief: metres of the full grey range; Shift = opposite sign via sign)
	var polarity := 1.0  ## -1 = the opposite (Shift)
	var target_kind := "median"  ## level: median | centre | picked | absolute
	var target_y := 0.0  ## level absolute / picked: m above sea
	var only := ""  ## level: "" | "cut" | "fill"

	func copy() -> Spec:
		var s := Spec.new()
		for p in get_property_list():
			if p["usage"] & PROPERTY_USAGE_SCRIPT_VARIABLE:
				s.set(p["name"], get(p["name"]))
		return s


## The falloff shape: u = 0 at the full-weight edge .. 1 at the far end, returns 1 .. 0.
static func profile(u: float, name: String, core := 0.0) -> float:
	u = clampf(u, 0.0, 1.0)
	if core > 0.0:
		u = clampf((u - core) / maxf(1.0 - core, 0.001), 0.0, 1.0)
	match name:
		"linear":
			return 1.0 - u
		"sphere":
			return sqrt(1.0 - u * u)
		"tip":
			return (1.0 - u) * (1.0 - u)
		"plateau":
			return 1.0 - smoothstep(0.35, 1.0, u)
		"cliff":
			return 1.0 - pow(u, 6.0) if u < 1.0 else 0.0
		"terrace":
			var n := 4.0
			var st := floorf((1.0 - u) * n) / n
			var fr := (1.0 - u) * n - floorf((1.0 - u) * n)
			return clampf(st + smoothstep(0.55, 1.0, fr) / n, 0.0, 1.0)
		_:
			return 1.0 - u * u * (3.0 - 2.0 * u)


## The weights of the placed stamp over the nodes it touches. `origin` = world X/Z of node (0, 0); `limit` = node counts (columns, rows)
## the store has (nodes at or past it are left out); `stride` > 1 evaluates every stride-th node only (the ghost of a big stamp).
## Returns {"n0": Vector2i first node, "size": Vector2i nodes (columns, rows), "w": PackedFloat32Array row-major, "stride": int} or {} when
## the stamp touches no node.
static func window(spec: Spec, origin: Vector2, limit: Vector2i, stride := 1) -> Dictionary:
	var a := spec.asset
	var feather := maxf(spec.feather, MIN_FEATHER)
	var half := spec.size * 0.5
	var reach := half.length() + feather + absf(spec.grow) + STEP
	var c := (spec.centre - origin) / STEP
	var rn := reach / STEP
	var n0 := Vector2i(maxi(0, ceili(c.x - rn)), maxi(0, ceili(c.y - rn)))
	var n1 := Vector2i(mini(limit.x - 1, floori(c.x + rn)), mini(limit.y - 1, floori(c.y + rn)))
	if n0.x > n1.x or n0.y > n1.y:
		return {}
	var cols := (n1.x - n0.x) / stride + 1
	var rows := (n1.y - n0.y) / stride + 1
	var w := PackedFloat32Array()
	w.resize(cols * rows)
	var ca := cos(spec.yaw)
	var sa := sin(spec.yaw)
	var silhouette := a.kind() == StampAsset.Kind.SILHOUETTE
	var analytic_radial := a.source_type() == "radial"
	var any := false
	for r in rows:
		var wz := origin.y + (n0.y + r * stride) * STEP - spec.centre.y
		for q in cols:
			var wx := origin.x + (n0.x + q * stride) * STEP - spec.centre.x
			var p := Vector2(wx * ca + wz * sa, -wx * sa + wz * ca)  # world offset -> stamp space (inverse rotation)
			var val := 0.0
			if silhouette:
				var d := a.sdf_at(p, spec.size) - spec.grow
				var u := (d + feather * spec.edge) / feather
				if u < 1.0:
					val = profile(u, spec.profile, spec.core) if u > 0.0 else 1.0
			else:
				var g := a.value_at(p, spec.size)
				if g != 0.0:
					var e := 1.0
					if not analytic_radial:
						var dr := StampAsset.box_sdf(p, spec.size)
						e = 0.0 if dr > 0.0 else (smoothstep(0.0, feather, -dr) if spec.feather > 0.0 else 1.0)
					val = g * e
			if val != 0.0:
				any = true
			w[r * cols + q] = val
	if not any:
		return {}
	return {"n0": n0, "size": Vector2i(cols, rows), "w": w, "stride": stride}


## Median of `heights` (the ground inside the shape: the level target of the PAD rule). NAN for none.
static func median(heights: PackedFloat32Array) -> float:
	if heights.is_empty():
		return NAN
	var s := heights.duplicate()
	s.sort()
	return s[s.size() / 2]


## A small preview of a stamp: size x size greyscale-with-tint image of its default weights, for the picker.
static func thumbnail(a: StampAsset, px := 64) -> Image:
	var spec := Spec.new()
	spec.asset = a
	var nat := a.size_m
	var fit := maxf(nat.x, nat.y)
	spec.size = nat / fit * 0.82  # unit space: the stamp fills ~82 % of the thumbnail, the feather needs the rest
	var d: Dictionary = a.defaults
	var f := float(d.get("feather_m", 8.0)) / fit  # the feather as a share of the long side
	spec.feather = f
	spec.edge = float(d.get("edge", 0.0))
	spec.core = float(d.get("core", 0.0))
	spec.profile = str(d.get("profile", "smooth"))
	spec.grow = 0.0
	a.prepare(spec.size)
	var img := Image.create(px, px, false, Image.FORMAT_RGBA8)
	var silhouette := a.kind() == StampAsset.Kind.SILHOUETTE
	for y in px:
		for x in px:
			var p := Vector2((x + 0.5) / px - 0.5, (y + 0.5) / px - 0.5)
			var v := 0.0
			if silhouette:
				var dd := a.sdf_at(p, spec.size)
				var u := (dd + spec.feather * spec.edge) / maxf(spec.feather, 0.01)
				v = 1.0 if u <= 0.0 else (profile(u, spec.profile, spec.core) if u < 1.0 else 0.0)
			else:
				v = a.value_at(p, spec.size)
				if a.source_type() != "radial" and StampAsset.box_sdf(p, spec.size) > 0.0:
					v = 0.0
			var g := clampf(0.18 + 0.78 * absf(v), 0.0, 1.0)
			var col := Color(g * 0.55, g * 0.85, g * 0.6) if v >= 0.0 else Color(g * 0.9, g * 0.5, g * 0.45)
			img.set_pixel(x, y, Color(0.12, 0.13, 0.15) if absf(v) < 0.002 else col)
	return img
