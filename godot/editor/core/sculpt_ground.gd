class_name SculptGround
extends RefCounted
## PH (docs/work-plans/editor-push-2026-10-22.md §2.5g): the ground as the sculpt brush has it now, for placing and moving things. The baked
## heightmap is the LAST BUILD's ground, so props placed on freshly sculpted (not yet built) land sank in or floated. Here:
## the layer's source heights (heightsrc.py export, HeightSource) + its sculpt deltas (the document's TileStore "sculpt",
## unsaved strokes included), composited like the bake does (HeightSource.composite, as HeightChannel.height_at; here bilinear between nodes).
## NAN when the layer has no sculpt (no store, no `sculpt/` folder) or no source export: callers keep the baked heightmap.
## ONE per editor (ctx.ground; placement tool, LiveObjects, Follow and Drive here share it: a layer's source export is large,
## 16 MB per cell): it caches each layer's source, reloaded only when the build directory changes; no static state.

var build_dir := ""  ## the project's build directory (its `editor/` export)
var project_dir := ""  ## the open project's folder: sculpt tiles saved since the last build load from it

var _src: Dictionary = {}  # layer id -> HeightSource or null
var _unsculpted: Dictionary = {}  # layer id -> msec it was found to have no sculpt folder (looked at again after a second: a probe asks thousands of times)
var _src_build := ""


## Takes the build / project folders from the editor's project paths (ctx.project: {dir, build, ...}).
func use_project(project: Dictionary) -> void:
	build_dir = str(project.get("build", ""))
	project_dir = str(project.get("dir", ""))


## Ground height in metres above sea at world X/Z, sculpt included; NAN = no sculpt here (use the baked heightmap).
func height(doc: Document, w: Vector2) -> float:
	var layer := Placement.layer_at(doc, w)
	return heights(doc, layer, PackedVector2Array([w]))[0] if layer != "" else NAN


## height() at many points of one layer (its store and source are looked up once).
func heights(doc: Document, layer: String, pts: PackedVector2Array) -> PackedFloat64Array:
	var out := PackedFloat64Array()
	out.resize(pts.size())
	out.fill(NAN)
	var st := store_of(doc, layer)
	var hs := _source(layer) if st != null else null
	if hs == null:
		return out
	st.origin = Document.xz(doc.get_entity(layer).props.get("origin", [0, 0]))  # as HeightChannel keeps it: the layer may have moved
	for i in pts.size():
		out[i] = _at(st, hs, pts[i])
	return out


static func _at(st: TileStore, hs: HeightSource, w: Vector2) -> float:
	var c := (w - st.origin) / TileStore.STEP  # bilinear between the 4 nodes around w (slopes stay smooth for tilt-to-slope)
	var n := Vector2i(floori(c.x), floori(c.y))
	var f := c - Vector2(n)
	var hs4: Array = []
	for d: Vector2i in [Vector2i(0, 0), Vector2i(1, 0), Vector2i(0, 1), Vector2i(1, 1)]:
		var m := n + d
		hs4.append(hs.composite(m, st.sample(m)) if hs.has_node(m) else NAN)
	if is_nan(hs4[0]) or is_nan(hs4[1]) or is_nan(hs4[2]) or is_nan(hs4[3]):
		var near := st.node_of(w)  # at the export's border: the nearest node
		return hs.composite(near, st.sample(near)) if hs.has_node(near) else NAN
	return lerpf(lerpf(hs4[0], hs4[1], f.x), lerpf(hs4[2], hs4[3], f.x), f.y)


## The layer's sculpt store: the document's (the brush made it, unsaved strokes in it), else one loaded from the project's
## `sculpt/` folder when there is one; null = this layer was never sculpted.
func store_of(doc: Document, layer: String) -> TileStore:
	var key := layer + "/sculpt"
	if doc.tiles.has(key):
		return doc.tiles[key]
	var ldir := str(doc.meta.get("layer_dirs", {}).get(layer, ""))
	if project_dir == "" or ldir == "":
		return null
	var now := Time.get_ticks_msec()
	if _unsculpted.has(layer) and now - int(_unsculpted[layer]) < 1000:
		return null
	if not DirAccess.dir_exists_absolute(project_dir.path_join("layers").path_join(ldir).path_join("sculpt")):
		_unsculpted[layer] = now
		return null
	_unsculpted.erase(layer)
	return TileStore.of(doc, layer, "sculpt", TileStore.Format.F32, project_dir)


func _source(layer: String) -> HeightSource:
	if build_dir != _src_build:
		_src.clear()
		_src_build = build_dir
	if not _src.has(layer):
		_src[layer] = HeightSource.load_layer(build_dir, layer) if build_dir != "" else null
	return _src[layer]
