class_name Sculpt3dLayer
extends MapLayer
## S3D-E: where the 3D sculpt is, on the map. Every island layer's Sculpt3dStore gives the grid cells (16 m) its log touched; they are drawn as a
## tinted, diagonally hatched area with an outline round it, and one label per layer ("3D sculpt · 12 strokes · 0.6 ha") when the area is big enough on
## screen. A tunnel shows as its path, not as the box round it (the editor stores the stroke's path with the record). View > Map layers > "3D sculpt".
## The tool that clears a region draws its own rectangle (Sculpt3dRegionTool); this layer only shows what is there.

const LINE := Color(0.92, 0.55, 1.0, 0.95)
const FILL := Color(0.8, 0.4, 1.0, 0.16)  ## mixed / reshaped only
const HATCH := Color(0.92, 0.55, 1.0, 0.55)
const ADD_FILL := Color(1.0, 0.62, 0.25, 0.2)  ## only material added (extrude, inflate): ledges, overhangs
const ADD_HATCH := Color(1.0, 0.7, 0.35, 0.6)
const DIG_FILL := Color(0.3, 0.75, 1.0, 0.2)  ## only material removed (dig, tunnel): caves, bores
const DIG_HATCH := Color(0.45, 0.82, 1.0, 0.6)
const MAX_CELLS_DRAWN := 12000
const MAX_HATCH_LINES := 40000
const MIN_FILL_PX := 2.5
const MIN_HATCH_PX := 7.0
const HATCH_SPACING_PX := 9.0
const LABEL_MIN_PX := 60.0


func _init() -> void:
	id = "sculpt3d"
	z = 34  # over the pads and water boxes, under the entity markers


func toggle_label() -> String:
	return "3D sculpt"


func draw(map: MapView) -> void:
	var view := Rect2(Vector2.ZERO, map.size).grow(40)
	for lid: String in map.doc.sculpt3d:
		var st: Sculpt3dStore = map.doc.sculpt3d[lid]
		var cs := st.cells()
		if cs.is_empty():
			continue
		var cell_px := (map.world_to_screen(Vector2(Sculpt3dStore.CELL, 0.0)) - map.world_to_screen(Vector2.ZERO)).length()
		var hatch := {ADD_HATCH: PackedVector2Array(), DIG_HATCH: PackedVector2Array(), HATCH: PackedVector2Array()}
		var drawn := 0
		if cell_px >= MIN_FILL_PX:
			var n := clampi(int(cell_px / HATCH_SPACING_PX), 1, 8) if cell_px >= MIN_HATCH_PX else 0
			for c: Vector2i in cs:
				var r := Rect2(map.world_to_screen(Vector2(c) * Sculpt3dStore.CELL), Vector2(cell_px, cell_px))
				if not view.intersects(r):
					continue
				drawn += 1
				if drawn > MAX_CELLS_DRAWN:
					break
				var bits := int(cs[c])
				var only_add := bits == Sculpt3dStore.ADDS
				var only_dig := bits == Sculpt3dStore.DIGS
				map.draw_rect(r, ADD_FILL if only_add else DIG_FILL if only_dig else FILL)
				var lines: PackedVector2Array = hatch[ADD_HATCH if only_add else DIG_HATCH if only_dig else HATCH]
				if n > 0 and lines.size() < MAX_HATCH_LINES * 2:
					var step := cell_px / n
					for j in range(1, 2 * n):  # "/" lines x + y = k inside the cell: the same phase in every cell, so they run on across neighbours
						var k := j * step
						if k < cell_px:
							lines.append_array([r.position + Vector2(0.0, k), r.position + Vector2(k, 0.0)])
						else:
							lines.append_array([r.position + Vector2(k - cell_px, cell_px), r.position + Vector2(cell_px, k - cell_px)])
					hatch[ADD_HATCH if only_add else DIG_HATCH if only_dig else HATCH] = lines
			for col: Color in hatch:
				if not (hatch[col] as PackedVector2Array).is_empty():
					map.draw_multiline(hatch[col], col, 1.0)
		var edges := st.edges()
		var out := PackedVector2Array()
		for i in range(0, edges.size(), 2):
			var a := map.world_to_screen(edges[i])
			var b := map.world_to_screen(edges[i + 1])
			if view.has_point(a) or view.has_point(b):
				out.append_array([a, b])
		if not out.is_empty():
			map.draw_multiline(out, LINE, 1.5)
		var bb := st.bounds()
		if bb != Rect2():
			var top_left := map.world_to_screen(bb.position)
			var size_px := bb.size * (cell_px / Sculpt3dStore.CELL)
			if maxf(size_px.x, size_px.y) >= LABEL_MIN_PX and view.has_point(top_left + Vector2(size_px.x * 0.5, 0.0)):
				map.label_layer.queue(map, "%s · %d stroke%s · %s" % [_name(map, lid), st.count(), "" if st.count() == 1 else "s", _area(st.area_m2())],
					top_left + Vector2(size_px.x * 0.5, -8.0), 220, LINE, 12, "centre")


static func _name(map: MapView, lid: String) -> String:
	return "3D sculpt" if map.doc.sculpt3d.size() <= 1 else "3D sculpt of %s" % map.doc.display_name(lid)


static func _area(m2: float) -> String:
	return "%.0f m²" % m2 if m2 < 10000.0 else "%.1f ha" % (m2 / 10000.0)



## The legend rows (Layers ▾ > Legend) while the layer is on and something is sculpted.
func legend_rows(doc: Document) -> Array:
	if not visible or doc.sculpt3d.is_empty():
		return []
	for st: Sculpt3dStore in doc.sculpt3d.values():
		if not st.is_empty():
			return [["## 3D sculpt"], ["Material added (extrude, inflate)", ADD_HATCH], ["Material removed (dig, tunnel)", DIG_HATCH], ["Reshaped or mixed", LINE]]
	return []
