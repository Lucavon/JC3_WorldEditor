class_name DetailMap
extends RefCounted
## What a build resolved per unit (F7): manifest.json "detail" = {project, layer, base, zones, units: {dial: {"XX_ZZ": value}},
## sizes: {dial: metres} (optional)}. Unit key "XX_ZZ" = the unit's column / row on the world grid of its size, origin at the
## world's south-west corner (-16384, -16384): x0 = -16384 + XX * size. For the map's detail overlay.

const WORLD_MIN := -16384.0  ## the vanilla world's corner: `origin` unless the project has a world of its own
## Unit size until the manifest carries "sizes" (requested from F7): a LOD n patch is 512 * 2^(n - 9) m, everything else
## (LOD 9 patches, navmesh tiles) 512 m. Remove once every manifest has "sizes".
const STUB_BASE := 512.0

var units: Dictionary = {}
var sizes: Dictionary = {}
var base: Dictionary = {}
var path := ""
var origin := Vector2(WORLD_MIN, WORLD_MIN)  ## the world's north-west corner (WorldBounds.rect.position): Europe's keys count from (-27648, -39936)


## Reads `manifest_path`; false when it is missing or has no detail block (then the overlay offers nothing).
func load_manifest(manifest_path: String) -> bool:
	path = manifest_path
	units = {}
	if not FileAccess.file_exists(manifest_path):
		return false
	var m = JSON.parse_string(FileAccess.get_file_as_string(manifest_path))
	if not (m is Dictionary) or not (m.get("detail") is Dictionary):
		return false
	return use(m["detail"])


func use(detail: Dictionary) -> bool:
	units = detail.get("units", {})
	sizes = detail.get("sizes", {})
	base = detail.get("base", {})
	return not units.is_empty()


func dials() -> Array:
	var d := units.keys()
	d.sort()
	return d


func unit_size(dial: String) -> float:
	if sizes.has(dial):
		return float(sizes[dial])
	var i := dial.find("lod")
	if i >= 0 and dial.substr(i + 3).is_valid_int():
		return STUB_BASE * pow(2.0, int(dial.substr(i + 3)) - 9)
	return STUB_BASE


## [{rect: Rect2 (world X/Z), value, key}] of one dial.
func cells(dial: String) -> Array:
	var out: Array = []
	var s := unit_size(dial)
	var u: Dictionary = units.get(dial, {})
	for key: String in u:
		var parts := key.split("_")
		if parts.size() != 2 or not parts[0].is_valid_int() or not parts[1].is_valid_int():
			continue
		out.append({"rect": Rect2(origin.x + int(parts[0]) * s, origin.y + int(parts[1]) * s, s, s), "value": u[key], "key": key})
	return out


## Distinct values of a dial, sorted (numbers ascending, else by text), for the colour ramp and the legend.
func values(dial: String) -> Array:
	var seen: Array = []
	for v in units.get(dial, {}).values():
		if not seen.has(v):
			seen.append(v)
	seen.sort_custom(func(a, b) -> bool:
		return float(a) < float(b) if (a is int or a is float) and (b is int or b is float) else str(a) < str(b))
	return seen


## Colour of value v of a dial: blue (first of the sorted values) .. orange (last).
func colour(dial: String, v) -> Color:
	var vs := values(dial)
	var t := 0.0 if vs.size() < 2 else float(vs.find(v)) / float(vs.size() - 1)
	return Color(0.25, 0.5, 1.0).lerp(Color(1.0, 0.55, 0.2), t)
