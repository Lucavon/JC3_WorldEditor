class_name VanillaLand
extends RefCounted
## U1: how much of vanilla's land lies inside a rectangle of LOD 12 cells, from the game's global heightfield (512 x 512 f32 world Y,
## 64 m nodes, row = Z; extracted/terrain/terrain/global_heightfield.rawc). Land = a node more than 1 m above sea. Used by the New project
## dialog to warn (not block) when a new island would overwrite vanilla land. The same numbers as `new_project.py overlap`.

const CELL := 4096.0
const WORLD_MIN := -16384.0
const NODE := 64.0
const SIDE := 512
const SEA_Y := 1024.0

static var _field := PackedFloat32Array()
static var _tried := false


static func path() -> String:
	return Paths.workspace().path_join("extracted/terrain/terrain/global_heightfield.rawc")


## Loads the heightfield once (1 MB). False when it is not there (the dialog then says it cannot check).
static func available() -> bool:
	if _field.size() == SIDE * SIDE:
		return true
	if _tried:
		return false
	_tried = true
	var p := path()
	if not FileAccess.file_exists(p):
		return false
	var f := FileAccess.get_file_as_bytes(p).to_float32_array()
	if f.size() != SIDE * SIDE:
		return false
	_field = f
	return true


## Vanilla ground (m above sea, 0 at sea) at world X/Z from the 64 m global heightfield, bilinear (same as `new_project.py ghf_height`):
## a few m off on flat ground, tens of m in hilly towns. NAN when the file is not there.
static func height(w: Vector2) -> float:
	if not available():
		return NAN
	var u := clampf((w.x - WORLD_MIN) / NODE - 0.5, 0.0, SIDE - 1.0)
	var v := clampf((w.y - WORLD_MIN) / NODE - 0.5, 0.0, SIDE - 1.0)
	var i0 := mini(int(u), SIDE - 2)
	var j0 := mini(int(v), SIDE - 2)
	var fu := u - i0
	var fv := v - j0
	var top := _field[j0 * SIDE + i0] * (1.0 - fu) + _field[j0 * SIDE + i0 + 1] * fu
	var bot := _field[(j0 + 1) * SIDE + i0] * (1.0 - fu) + _field[(j0 + 1) * SIDE + i0 + 1] * fu
	return maxf(top * (1.0 - fv) + bot * fv - SEA_Y, 0.0)


## {known, land_km2, area_km2, percent} of the nx x nz cells whose south-west corner is world (x, z).
static func overlap(x: float, z: float, nx: int, nz: int) -> Dictionary:
	var area := float(nx * nz) * CELL * CELL
	if not available():
		return {"known": false, "land_km2": 0.0, "area_km2": area / 1.0e6, "percent": 0.0}
	var i0 := int(roundf((x - WORLD_MIN) / NODE))
	var i1 := int(roundf((x + nx * CELL - WORLD_MIN) / NODE))
	var j0 := int(roundf((z - WORLD_MIN) / NODE))
	var j1 := int(roundf((z + nz * CELL - WORLD_MIN) / NODE))
	var land := 0
	for j in range(maxi(j0, 0), mini(j1, SIDE)):
		for i in range(maxi(i0, 0), mini(i1, SIDE)):
			if _field[j * SIDE + i] > SEA_Y + 1.0:
				land += 1
	var land_m2 := float(land) * NODE * NODE
	return {"known": true, "land_km2": land_m2 / 1.0e6, "area_km2": area / 1.0e6, "percent": 100.0 * land_m2 / area}


## The warning line for an overlap result, "" when there is nothing to warn about.
static func warning(o: Dictionary) -> String:
	if not o.get("known", false):
		return "Cannot check for vanilla land (extracted/terrain/.../global_heightfield.rawc is missing)."
	if float(o["land_km2"]) < 0.05:
		return ""
	return "Warning: %.1f km² (%.0f %%) of this area is vanilla land. The new island replaces it there." % [o["land_km2"], o["percent"]]
