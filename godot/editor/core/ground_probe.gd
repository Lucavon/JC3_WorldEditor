class_name GroundProbe
extends RefCounted
## WB: the ground height the editor knows at a world X/Z, for the status bar and the water box checks. World height (sea level
## 1024), NAN where it is unknown (outside the island layers, or no build and no height export yet). Sources, best first: the
## ground as sculpted now (SculptGround: source + unsaved strokes, when the layer has sculpt), the last build's baked heightmap
## (pads and road beds included), the pre-build export (HeightField.for_layer falls back to it). One per user (cached sources).

var ctx: EditorContext
var _sculpt := SculptGround.new()


func _init(p_ctx: EditorContext) -> void:
	ctx = p_ctx


## World height of the ground at w, NAN = unknown.
func height(w: Vector2) -> float:
	var doc := ctx.doc
	var layer := ""
	for l: String in doc.ids_of_kind("layer"):
		if Placement.is_island(doc, l) and Placement.layer_rect(doc, l).has_point(w):
			layer = l
			break
	if layer == "":
		return NAN
	_sculpt.build_dir = str(ctx.project.get("build", ""))
	_sculpt.project_dir = str(ctx.project.get("dir", ""))
	var s := _sculpt.height(doc, w)
	if not is_nan(s):
		return HeightField.SEA + s
	var hf := HeightField.for_layer(doc, layer, str(ctx.project.get("build", "")))
	if hf == null:
		return NAN
	var h := hf.height(w)
	return NAN if is_nan(h) else HeightField.SEA + h


## World heights of many points (NAN = unknown): what height() gives one by one. A layer is looked up once for all its points, and a
## baked heightmap too big to load is read for just those points (HeightField.heights). A layer with sculpt answers point by point
## (the sculpted ground is not in the baked field), its store looked up once.
func heights(pts: PackedVector2Array) -> PackedFloat64Array:
	var doc := ctx.doc
	var out := PackedFloat64Array()
	out.resize(pts.size())
	out.fill(NAN)
	var layers: Array = []  # [id, rect]
	for l: String in doc.ids_of_kind("layer"):
		if Placement.is_island(doc, l):
			layers.append([l, Placement.layer_rect(doc, l)])
	var groups: Dictionary = {}  # layer id -> indices into pts
	for i in pts.size():
		for lr: Array in layers:
			if (lr[1] as Rect2).has_point(pts[i]):
				if not groups.has(lr[0]):
					groups[lr[0]] = []
				(groups[lr[0]] as Array).append(i)
				break
	_sculpt.build_dir = str(ctx.project.get("build", ""))
	_sculpt.project_dir = str(ctx.project.get("dir", ""))
	for layer: String in groups:
		var idx: Array = groups[layer]
		var sub := PackedVector2Array()
		for i: int in idx:
			sub.append(pts[i])
		var hf := HeightField.for_layer(doc, layer, str(ctx.project.get("build", "")))
		var hs := _sculpt.heights(doc, layer, sub) if _sculpt.store_of(doc, layer) != null else PackedFloat64Array()
		if hs.is_empty():
			if hf == null:
				continue
			hs = hf.heights(sub)
		for k in idx.size():
			var h := hs[k] if not is_nan(hs[k]) or hf == null else hf.height(sub[k])  # past the sculpted ground: the baked one, as height()
			out[idx[k]] = HeightField.SEA + h  # NAN stays NAN
	return out


## The status bar's text for w: "ground 123.4 m" (above sea), "" when unknown.
func status(w: Vector2) -> String:
	var g := height(w)
	return "" if is_nan(g) else "ground %.1f m" % (g - HeightField.SEA)
