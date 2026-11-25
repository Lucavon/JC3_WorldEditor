class_name Brush
extends RefCounted
## Brush settings and the pure maths every brush channel shares (docs/brush-design.md §2.1): a circle of `radius` m whose
## inner part (1 − falloff of the radius) has full weight and whose outer ring fades to 0 along `curve`; dabs every
## spacing × radius along the mouse path. No state of the document; channels read it during a stroke.

enum Shape { SMOOTH, LINEAR, SPHERE, TIP }

const CURVE_NAMES := ["smooth", "linear", "sphere", "tip"]
const MIN_RADIUS := 2.0  # m (a 4 m brush: the bake grid is 2 m): the bar and the keys stop here, a typed value may pass it (UF-1)
const MAX_RADIUS := 1024.0  # m (BR2: a 2 km brush; a dab costs ~16x the 512 m one: brush-design §2.3): as MIN_RADIUS

var radius := 32.0  ## m (BR2: a 64 m brush to start)
var strength := 0.5  ## 0..1
var falloff := 0.5  ## 0..1: the share of the radius that fades (0 = hard edge, 1 = fades from the centre)
var curve: Shape = Shape.SMOOTH
var spacing := 0.25  ## dab distance as a share of the radius

var _carry := 0.0  # path length since the last dab (dabs_along keeps the spacing across mouse events)


## Weight 0..1 of a point `d` m from the dab centre.
func weight(d: float) -> float:
	if d >= radius:
		return 0.0
	var inner := radius * (1.0 - falloff)
	if d <= inner:
		return 1.0
	return shape((d - inner) / (radius - inner), curve)


## The falloff shape: t = 0 at the inner edge (weight 1) .. 1 at the outer edge (weight 0).
static func shape(t: float, c: Shape) -> float:
	t = clampf(t, 0.0, 1.0)
	match c:
		Shape.LINEAR:
			return 1.0 - t
		Shape.SPHERE:
			return sqrt(1.0 - t * t)
		Shape.TIP:
			return (1.0 - t) * (1.0 - t)
		_:
			return 1.0 - t * t * (3.0 - 2.0 * t)


## Distance between dabs in m (never below 0.5 m).
func step() -> float:
	return maxf(0.5, spacing * radius)


## The first dab of a stroke (the press position) and the start of the spacing count.
func begin(at: Vector2) -> Array:
	_carry = 0.0
	return [at]


## Dab centres on the segment a → b (the mouse moved from a to b), spaced step() apart along the whole stroke.
func dabs_along(a: Vector2, b: Vector2) -> Array:
	var r := dabs_on_segment(a, b, step(), _carry)
	_carry = r[1]
	return r[0]


## Pure form of dabs_along: [dab centres, carry after the segment]; `carry` = path length since the last dab.
static func dabs_on_segment(a: Vector2, b: Vector2, step_m: float, carry: float) -> Array:
	var out: Array = []
	var seg := a.distance_to(b)
	if seg <= 0.0:
		return [out, carry]
	var t := step_m - carry  # distance along the segment of the next dab
	while t <= seg + 1e-6:
		out.append(a.lerp(b, t / seg))
		t += step_m
	return [out, seg - (t - step_m)]


## World rectangle a dab at `c` touches.
func dab_rect(c: Vector2) -> Rect2:
	return Rect2(c - Vector2(radius, radius), Vector2(2 * radius, 2 * radius))


## Tiles (i, j) of `tile_m` metres counted from `origin` that overlap the world rect (edges touching count: a node on the
## shared border belongs to the higher tile).
static func tiles_in(rect: Rect2, origin: Vector2, tile_m: float = 512.0) -> Array:
	var out: Array = []
	var i0 := floori((rect.position.x - origin.x) / tile_m)
	var j0 := floori((rect.position.y - origin.y) / tile_m)
	var i1 := floori((rect.end.x - origin.x) / tile_m)
	var j1 := floori((rect.end.y - origin.y) / tile_m)
	for j in range(j0, j1 + 1):
		for i in range(i0, i1 + 1):
			out.append(Vector2i(i, j))
	return out


## `[` / `]`: the radius by 25 % per step (steps < 0 = smaller), clamped to MIN_RADIUS..MAX_RADIUS.
func step_radius(steps: int) -> void:
	radius = clampf(radius * pow(1.25, steps), MIN_RADIUS, MAX_RADIUS)


## Shift+`[` / `]`: strength by 0.1 per step.
func step_strength(steps: int) -> void:
	strength = clampf(snappedf(strength + 0.1 * steps, 0.01), 0.0, 1.0)


## Ctrl+`[` / `]`: falloff by 0.1 per step.
func step_falloff(steps: int) -> void:
	falloff = clampf(snappedf(falloff + 0.1 * steps, 0.01), 0.0, 1.0)


## Settings as a dictionary (remembered per channel by the brush panel).
func to_dict() -> Dictionary:
	return {"radius": radius, "strength": strength, "falloff": falloff, "curve": CURVE_NAMES[curve], "spacing": spacing}


func from_dict(d: Dictionary) -> void:
	radius = maxf(float(d.get("radius", radius)), 0.005)
	strength = clampf(float(d.get("strength", strength)), 0.0, 1.0)
	falloff = clampf(float(d.get("falloff", falloff)), 0.0, 1.0)
	curve = maxi(0, CURVE_NAMES.find(str(d.get("curve", CURVE_NAMES[curve])))) as Shape
	spacing = clampf(float(d.get("spacing", spacing)), 0.05, 2.0)
