class_name StampSession
extends RefCounted
## A stamp being placed on the map (docs/research/ST_shape_stamps.md §3.1): the ghost. Pick a stamp, the ghost follows the cursor; a click
## drops it, then it can be dragged (body), scaled (corner / edge handles, from the centre; Shift keeps the aspect) and turned (ring
## handle; Shift = 15 degree steps). Enter or a double click commits it as ONE undo step, Shift+Enter commits and keeps the ghost, Esc
## takes the ghost back. The session only holds the placement and draws the ghost; the BrushTool feeds it the mouse and keys, the
## channels write the tiles (HeightChannel.place_stamp).

signal changed  ## the placement or a number changed (the panel refreshes its fields)
signal commit_requested(keep: bool)

const HANDLE_PX := 9.0
const ROT_OFFSET_PX := 30.0
const MAX_GHOST_NODES := 60000  ## weights above this are evaluated on a coarser lattice for the ghost
const MIN_SIZE := 2.0
const MAX_SIZE := 4096.0

var spec: StampField.Spec  ## null until a stamp is picked
var placed := false  ## the ghost was dropped (else it follows the cursor)
var hover := Vector2.ZERO
var has_hover := false
var keep_after_commit := false
var targets := {"height": true, "ground": false, "scatter": false}  ## channels a commit writes (ST-4)
var info := ""

var _drag := ""  # "" | "move" | "rot" | "c0".."c3" | "e0".."e3"
var _grab := Vector2.ZERO
var _tex: ImageTexture
var _tex_rect := Rect2()
var _dirty := true
var _pending_prepare := false
var _hc: HeightChannel


## A new stamp: the placement keeps the centre; size, feather, profile ... come from the stamp's defaults.
func set_asset(a: StampAsset, hc: HeightChannel) -> void:
	_hc = hc
	var keep_centre := spec.centre if spec != null else Vector2.ZERO
	var s := StampField.Spec.new()
	s.asset = a
	s.centre = keep_centre
	s.size = a.size_m
	var d: Dictionary = a.defaults
	s.mode = str(d.get("mode", "add"))
	s.feather = float(d.get("feather_m", 8.0))
	s.edge = float(d.get("edge", 0.0))
	s.core = float(d.get("core", 0.0))
	s.profile = str(d.get("profile", "smooth"))
	s.amount = float(d.get("amount_m", a.range_m if a.kind() == StampAsset.Kind.RELIEF else 10.0))
	s.target_kind = str(d.get("target", "median"))
	s.target_y = float(d.get("target_y", 0.0))
	s.only = str(d.get("only", ""))
	s.strength = float(d.get("strength", 1.0))
	spec = s
	a.prepare(s.size)
	_dirty = true
	changed.emit()


func has_stamp() -> bool:
	return spec != null


## Anything about the placement changed (the panel's fields call this).
func touch(prepare := false) -> void:
	_dirty = true
	if prepare and spec != null:
		spec.asset.prepare(spec.size)
	changed.emit()


func cancel() -> void:
	placed = false
	_drag = ""
	_dirty = true
	changed.emit()


## Uniform scale of the stamp (the `[` `]` keys).
func scale_by(f: float) -> void:
	if spec == null:
		return
	spec.size = (spec.size * f).clamp(Vector2(MIN_SIZE, MIN_SIZE), Vector2(MAX_SIZE, MAX_SIZE))
	touch(true)


func turn_by(deg: float) -> void:
	if spec == null:
		return
	spec.yaw = wrapf(spec.yaw + deg_to_rad(deg), -PI, PI)
	touch()


# --- input (the BrushTool calls these for the Stamp mode) -----------------------------------

## Mouse move; true when a drag is running (the event is consumed).
func motion(w: Vector2, shift: bool) -> bool:
	hover = w
	has_hover = true
	if spec == null:
		return false
	if _drag == "":
		if not placed:
			spec.centre = w
			_dirty = true
		return false
	_apply_drag(w, shift)
	_dirty = true
	changed.emit()
	return true


## Left press. `px` = the press in map pixels, `to_screen` converts world to map pixels. True = consumed.
func press(map, w: Vector2, px: Vector2, double: bool) -> bool:
	if spec == null:
		return false
	if double and placed:
		commit_requested.emit(false)
		return true
	if not placed:
		placed = true
		spec.centre = w
		_drag = "move"
		_grab = Vector2.ZERO
		_dirty = true
		changed.emit()
		return true
	var h := _hit(map, px, w)
	if h == "" or h == "body":
		if h == "":
			spec.centre = w
		_drag = "move"
		_grab = spec.centre - w
	else:
		_drag = h
	_dirty = true
	changed.emit()
	return true


func release() -> void:
	if _drag == "":
		return
	var was := _drag
	_drag = ""
	if was != "move" and was != "rot":
		spec.asset.prepare(spec.size)  # the exact distance field for the new size
	_dirty = true
	changed.emit()


## Keys while the Stamp mode is active; true = consumed.
func key(e: InputEventKey) -> bool:
	if spec == null:
		return false
	match e.keycode:
		KEY_ENTER, KEY_KP_ENTER:
			if placed:
				commit_requested.emit(e.shift_pressed or keep_after_commit)
				return true
		KEY_ESCAPE:
			if placed or _drag != "":
				cancel()
				return true
		KEY_Q:
			turn_by(-1.0 if e.shift_pressed else -15.0)
			return true
		KEY_E:
			turn_by(1.0 if e.shift_pressed else 15.0)
			return true
	return false


func dragging() -> bool:
	return _drag != ""


func _apply_drag(w: Vector2, shift: bool) -> void:
	match _drag:
		"move":
			spec.centre = w + _grab
		"rot":
			var d := w - spec.centre
			if d.length() > 0.01:
				var a := atan2(d.y, d.x) + PI * 0.5
				if shift:
					a = snappedf(a, deg_to_rad(15.0))
				spec.yaw = wrapf(a, -PI, PI)
		_:
			var q := _to_local(w)
			var half := spec.size * 0.5
			var ns := spec.size
			if _drag.begins_with("c"):
				ns = Vector2(absf(q.x), absf(q.y)) * 2.0
				if shift:
					var f := maxf(absf(q.x) / half.x, absf(q.y) / half.y)
					ns = spec.size * f
			elif _drag in ["e0", "e1"]:
				ns.x = absf(q.x) * 2.0
			else:
				ns.y = absf(q.y) * 2.0
			spec.size = ns.clamp(Vector2(MIN_SIZE, MIN_SIZE), Vector2(MAX_SIZE, MAX_SIZE))


func _to_local(w: Vector2) -> Vector2:
	var d := w - spec.centre
	var c := cos(spec.yaw)
	var s := sin(spec.yaw)
	return Vector2(d.x * c + d.y * s, -d.x * s + d.y * c)


func _to_world(p: Vector2) -> Vector2:
	var c := cos(spec.yaw)
	var s := sin(spec.yaw)
	return spec.centre + Vector2(p.x * c - p.y * s, p.x * s + p.y * c)


## The handle under map pixel `px` ("c0".."c3" corners, "e0".."e3" edges, "rot", "body", "" = none).
func _hit(map, px: Vector2, w: Vector2) -> String:
	for hname: String in _handles(map):
		if (_handles(map)[hname] as Vector2).distance_to(px) <= HANDLE_PX:
			return hname
	var q := _to_local(w)
	return "body" if absf(q.x) <= spec.size.x * 0.5 and absf(q.y) <= spec.size.y * 0.5 else ""


## Handle positions in map pixels.
func _handles(map) -> Dictionary:
	var h := spec.size * 0.5
	var out := {}
	var cs := [Vector2(-h.x, -h.y), Vector2(h.x, -h.y), Vector2(h.x, h.y), Vector2(-h.x, h.y)]
	for i in 4:
		out["c%d" % i] = map.world_to_screen(_to_world(cs[i]))
	var es := [Vector2(-h.x, 0), Vector2(h.x, 0), Vector2(0, -h.y), Vector2(0, h.y)]
	for i in 4:
		out["e%d" % i] = map.world_to_screen(_to_world(es[i]))
	var top: Vector2 = map.world_to_screen(_to_world(Vector2(0, -h.y)))
	var cen: Vector2 = map.world_to_screen(spec.centre)
	var dir := (top - cen).normalized() if top.distance_to(cen) > 1.0 else Vector2.UP
	out["rot"] = top + dir * ROT_OFFSET_PX
	return out


# --- commit ------------------------------------------------------------------------------------

## The stamp as one undo step (null when it touches nothing). The heights come from `hc`.
func commit_height(hc: HeightChannel) -> Command:
	if spec == null or hc == null:
		return null
	spec.asset.prepare(spec.size)
	if spec.target_kind == "picked":
		spec.target_y = hc.flatten_target if not is_nan(hc.flatten_target) else spec.target_y
	return hc.place_stamp(spec)


## After a commit: the ghost goes (or stays for the next one with `keep`).
func committed(keep: bool) -> void:
	if not keep:
		placed = false
	_drag = ""
	_dirty = true
	changed.emit()


# --- ghost -----------------------------------------------------------------------------------

func draw(map, hc: HeightChannel) -> void:
	if spec == null or hc == null or hc.store == null:
		return
	hc.sync_origin()
	if _dirty:
		_dirty = false
		_refresh(hc)
	if _tex != null:
		map.draw_texture_rect(_tex, Rect2(map.world_to_screen(_tex_rect.position), _tex_rect.size * map.scale_px), false)
	var hs := _handles(map)
	var h := spec.size * 0.5
	var col := Color(1, 1, 1, 0.95) if placed else Color(1, 1, 1, 0.55)
	var cs := [Vector2(-h.x, -h.y), Vector2(h.x, -h.y), Vector2(h.x, h.y), Vector2(-h.x, h.y)]
	for i in 4:
		map.draw_line(map.world_to_screen(_to_world(cs[i])), map.world_to_screen(_to_world(cs[(i + 1) % 4])), col, 1.3, true)
	map.draw_line(map.world_to_screen(spec.centre) - Vector2(5, 0), map.world_to_screen(spec.centre) + Vector2(5, 0), col)
	map.draw_line(map.world_to_screen(spec.centre) - Vector2(0, 5), map.world_to_screen(spec.centre) + Vector2(0, 5), col)
	if placed:
		for k: String in hs:
			var p: Vector2 = hs[k]
			if k == "rot":
				map.draw_line(map.world_to_screen(_to_world(Vector2(0, -h.y))), p, col, 1.0)
				map.draw_circle(p, 5.5, Color(0.25, 0.7, 1.0))
				map.draw_arc(p, 5.5, 0, TAU, 16, Color.WHITE, 1.2)
			else:
				map.draw_rect(Rect2(p - Vector2(4, 4), Vector2(8, 8)), Color(1, 1, 1))
				map.draw_rect(Rect2(p - Vector2(4, 4), Vector2(8, 8)), Color(0.1, 0.1, 0.1), false, 1.0)


## Lambert shade (-0.5..0.5 around flat) of heights `h` (row-major, width `w`) at (q, r): light from the north-west, 2 m nodes.
static func _shade(h: PackedFloat32Array, w: int, q: int, r: int) -> float:
	var i := r * w + q
	var gx := (h[i + 1] - h[i - 1]) / (2.0 * TileStore.STEP)
	var gz := (h[i + w] - h[i - w]) / (2.0 * TileStore.STEP)
	return clampf(0.5 * (-gx - gz) / sqrt(1.0 + gx * gx + gz * gz) * 1.2, -0.5, 0.5)


## Re-evaluates the weights for the ghost's overlay texture and the info line.
func _refresh(hc: HeightChannel) -> void:
	var lim := hc._limit_nodes
	var est := (spec.size.length() + spec.feather * 2.0) / TileStore.STEP
	var stride := maxi(1, ceili(sqrt(est * est / MAX_GHOST_NODES)))
	var win := StampField.window(spec, hc.store.origin, lim, stride)
	if win.is_empty():
		_tex = null
		info = "%d × %d m · outside the island" % [roundi(spec.size.x), roundi(spec.size.y)]
		return
	var sz: Vector2i = win["size"]
	var w: PackedFloat32Array = win["w"]
	var n0: Vector2i = win["n0"]
	var img := Image.create(sz.x, sz.y, false, Image.FORMAT_RGBA8)
	var up := Color(0.25, 0.85, 0.45) if spec.mode != "level" else Color(0.3, 0.6, 1.0)
	var dn := Color(0.95, 0.4, 0.3)
	var neg := spec.mode == "add" and spec.amount * spec.polarity < 0.0
	var hs: Array = hc.stamp_heights(spec, win) if stride == 1 and sz.x * sz.y <= MAX_GHOST_NODES else []  # the ground before / after: a hillshade
	for r in sz.y:
		for q in sz.x:
			var v := w[r * sz.x + q]
			var shade := 0.0
			if not hs.is_empty() and r > 0 and q > 0 and r < sz.y - 1 and q < sz.x - 1:
				shade = _shade(hs[1], sz.x, q, r) - _shade(hs[0], sz.x, q, r)
			if v != 0.0 or absf(shade) > 0.02:
				var c := dn if (neg != (v < 0.0)) else up
				c.a = clampf(absf(v), 0.0, 1.0) * (0.3 if not hs.is_empty() else 0.6)
				if absf(shade) > 0.02:  # lit / shadowed slopes the stamp makes: white / black over the tint
					var sh := Color(1, 1, 1) if shade > 0.0 else Color(0, 0, 0)
					var a := clampf(absf(shade) * 1.6, 0.0, 0.6)
					c = c.lerp(sh, a / maxf(a + c.a, 0.001)) if c.a > 0.0 else sh
					c.a = clampf(c.a + a, 0.0, 0.8)
				img.set_pixel(q, r, c)
	_tex = ImageTexture.create_from_image(img)
	var st := TileStore.STEP * stride
	_tex_rect = Rect2(hc.store.origin + Vector2(n0) * TileStore.STEP - Vector2(st, st) * 0.5, Vector2(sz) * st)
	var t := "%d × %d m · %d°" % [roundi(spec.size.x), roundi(spec.size.y), roundi(rad_to_deg(spec.yaw))]
	if spec.mode == "level" and stride == 1:
		var target := hc.stamp_target(spec, win)
		var cur := hc.height_at(spec.centre)
		if not is_nan(cur):
			var d := target - cur
			t += " · level %.1f m (%+.1f m at the centre, bank ~%d°)" % [target, d, roundi(rad_to_deg(atan(1.5 * absf(d) / maxf(spec.feather, 1.0))))]
	elif spec.mode == "add":
		var a := spec.amount * spec.polarity
		t += " · %+.1f m, edge ~%d°" % [a, roundi(rad_to_deg(atan(1.5 * absf(a) / maxf(spec.feather, 1.0))))] if spec.feather > 0.0 else " · %+.1f m" % a
	if stride > 1:
		t += " (preview coarse)"
	info = t
