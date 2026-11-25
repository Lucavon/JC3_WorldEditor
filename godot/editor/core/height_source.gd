class_name HeightSource
extends RefCounted
## The float source heights of an island layer for the height brush (docs/brush-design.md §3.6): written by
## `tools/editor/heightsrc.py export` into `<build>/editor/<layer id>_{source,floor}.npy` + `.json` (Godot reads 16-bit PNGs
## as 8 bit). Both arrays are on the sculpt tiles' 2 m node grid over the layer's extent, **row 0 = Z min**, metres above sea:
## `source` = the layer's height before sculpt, clamp and fade; `floor` = the old ground the bake clamps and fades to.
## composite() = what the bake makes of source + a sculpt delta at a node (before shore remap, pads and corridors).

var origin := Vector2.ZERO  ## world X/Z of node (0, 0) = the layer origin
var cols := 0
var rows := 0
var source := PackedFloat32Array()
var floor_h := PackedFloat32Array()
var base := "seabed"  ## "seabed" or "vanilla"
var lower := false  ## terrain.lower: no clamp to the floor
var fade := 250.0  ## m of edge fade before the extent border
var limits := Vector2(-1152.0, 3200.0)  ## world height range above sea (deltas clamp to it)
var key := ""
var peak := NAN  ## m: the source's highest point (heightsrc.py export; NAN in old exports)


## Loads the export of one layer from `<build_dir>/editor/`, or null (no export yet / unreadable).
static func load_layer(build_dir: String, layer: String) -> HeightSource:
	var d := build_dir.path_join("editor")
	var meta = JSON.parse_string(FileAccess.get_file_as_string(d.path_join(layer + ".json"))) if FileAccess.file_exists(
		d.path_join(layer + ".json")) else null
	if not (meta is Dictionary) or str(meta.get("row0", "")) != "zmin":
		return null
	var s := HeightField.load_npy(d.path_join(layer + "_source.npy"))
	var f := HeightField.load_npy(d.path_join(layer + "_floor.npy"))
	if s == null or f == null or s.rows != int(meta["rows"]) or s.cols != int(meta["cols"]) or f.rows != s.rows or f.cols != s.cols:
		return null
	var hs := HeightSource.new()
	hs.origin = Document.xz(meta.get("origin", [0, 0]))
	hs.rows = s.rows
	hs.cols = s.cols
	hs.source = s.data
	hs.floor_h = f.data
	hs.base = str(meta.get("base", "seabed"))
	hs.lower = bool(meta.get("lower", false))
	hs.fade = float(meta.get("fade", 250.0))
	var lim: Array = meta.get("limits", [-1152.0, 3200.0])
	hs.limits = Vector2(float(lim[0]), float(lim[1]))
	hs.key = str(meta.get("key", ""))
	hs.peak = float(meta["peak"]) if meta.has("peak") else NAN
	return hs


func has_node(n: Vector2i) -> bool:
	return n.x >= 0 and n.y >= 0 and n.x < cols and n.y < rows


## Source height at a node (NAN outside the extent).
func source_at(n: Vector2i) -> float:
	return source[n.y * cols + n.x] if has_node(n) else NAN


func floor_at(n: Vector2i) -> float:
	return floor_h[n.y * cols + n.x] if has_node(n) else NAN


## Edge fade weight 0..1 at a node (0 on the extent border, 1 past `fade` m).
func fade_weight(n: Vector2i) -> float:
	if fade <= 0.0:
		return 1.0
	var e := minf(minf(n.x, cols - 1 - n.x), minf(n.y, rows - 1 - n.y)) * TileStore.STEP
	var t := clampf(e / fade, 0.0, 1.0)
	return t * t * (3.0 - 2.0 * t)


## The bake's height (m above sea) at a node with sculpt delta `d`, and whether the floor clamp decided it.
func composite(n: Vector2i, d: float) -> float:
	var s := source_at(n)
	var b := floor_at(n)
	var y := clampf(s + d, limits.x, limits.y)
	if base == "vanilla":
		return b + (y - b) * fade_weight(n)
	if not lower:
		y = maxf(y, b)
	return b + (y - b) * fade_weight(n)


## True where the floor clamp hides (part of) a delta: the source + delta lies below the old ground (seabed layers only).
func clamped(n: Vector2i, d: float) -> bool:
	return base != "vanilla" and not lower and source_at(n) + d < floor_at(n)
