class_name WorldPicker
extends Control
## U1: the world map of the New project dialog. Shows the vanilla PDA map (MapBackdrop: build/backdrop/vanilla) with the 8 x 8 grid of
## 4096 m cells and the island's area as a rectangle of whole cells. Left click = centre the island there (its current size); left drag =
## draw the area (rounded outwards to whole cells); wheel = zoom; middle / right drag = pan. SH1b: the cells of the islands already there
## (mods installed in the game's editor profile, the user's own projects) are drawn hatched and labelled; `overlaps()` names them.

signal selection_changed(from_drag: bool)

const CELL := 4096.0
const WORLD_MIN := -16384.0
const WORLD := 32768.0
const GRID := 8
const MAX_CELLS := 4  ## per side: a 4 x 4 cell island is 16 km (the builder takes 8 x 8)
const DRAG_PX := 5.0

var backdrop: MapBackdrop
var center := Vector2.ZERO
var scale_px := 0.02
var cell := Vector2i(1, 6)  ## south-west cell of the selection (cell indices 0..7)
var cells := Vector2i(1, 1)
var warn := false
var fixed_cells := false  ## CP: the island keeps its size (a drag does not resize; a click moves it)
var hint := ""
## Islands already on the map: [{name, kind: "installed" | "project", cells: Array[Vector2i]}] (load_occupied).
var occupied: Array = []

var _press := Vector2.ZERO
var _press_world := Vector2.ZERO
var _dragging := false
var _pan := false
var _hover := Vector2.ZERO


func _init() -> void:
	custom_minimum_size = Vector2(560, 420)
	clip_contents = true
	focus_mode = Control.FOCUS_CLICK
	mouse_filter = Control.MOUSE_FILTER_STOP


func _ready() -> void:
	backdrop = MapBackdrop.new()
	add_child(backdrop)
	backdrop.view = self
	backdrop.show = {"pda": true, "hillshade": false, "roads": true}
	backdrop._load_cached()
	if backdrop._levels.is_empty() and DisplayServer.get_name() != "headless":
		backdrop.refresh()  # no vanilla cache yet: generate it in the background (python tools/editor/backdrop.py vanilla)
	resized.connect(fit)
	fit.call_deferred()


func has_backdrop() -> bool:
	return backdrop != null and not backdrop._levels.is_empty()


func fit() -> void:
	center = Vector2.ZERO
	scale_px = minf(size.x, size.y) / (WORLD * 1.04)
	queue_redraw()


# --- selection ------------------------------------------------------------------------------------

func set_selection(p_cell: Vector2i, p_cells: Vector2i) -> void:
	cells = Vector2i(clampi(p_cells.x, 1, MAX_CELLS), clampi(p_cells.y, 1, MAX_CELLS))
	cell = Vector2i(clampi(p_cell.x, 0, GRID - cells.x), clampi(p_cell.y, 0, GRID - cells.y))
	queue_redraw()


## Size changed in the dialog: keep the centre, snap to the new cell counts.
func set_cells_keep_centre(n: Vector2i) -> void:
	n = Vector2i(clampi(n.x, 1, MAX_CELLS), clampi(n.y, 1, MAX_CELLS))
	var c := Vector2(cell) + Vector2(cells) * 0.5
	set_selection(Vector2i(floori(c.x - n.x * 0.5 + 0.5), floori(c.y - n.y * 0.5 + 0.5)), n)


## World X/Z of the selection's south-west corner.
func origin() -> Vector2:
	return Vector2(WORLD_MIN + CELL * cell.x, WORLD_MIN + CELL * cell.y)


## The selection with `world` (metres) as its centre: whole cells, as near as the grid allows, inside the world.
## The islands already on the map: every mod of the game's `editor` profile (its cells as Play's conflict check reads them,
## PlayFlow.mod_cells) and every island layer of the projects in `projects_dir` (origin + terrain.cells). A project that is also
## installed is listed once, as installed. `skip` = a project name to leave out (the one being edited).
static func load_occupied(game_dir: String, projects_dir: String, skip: String = "") -> Array:
	var out: Array = []
	var seen := {}
	var pf := game_dir.path_join("special-mods/profiles/editor.json")
	if FileAccess.file_exists(pf):
		var prof = JSON.parse_string(FileAccess.get_file_as_string(pf))
		for m in (prof.get("mods", []) if prof is Dictionary else []):
			var cs: Array = []
			for c in PlayFlow.mod_cells(game_dir.path_join("special-mods").path_join(str(m))):
				var p := str(c).split("_")
				if p.size() == 3:
					cs.append(Vector2i(int(p[1]), int(p[2])))
			if not cs.is_empty() and str(m) != skip:
				out.append({"name": str(m), "kind": "installed", "cells": cs})
				seen[str(m)] = true
	if projects_dir != "" and DirAccess.dir_exists_absolute(projects_dir):
		for d: String in DirAccess.get_directories_at(projects_dir):
			if not d.ends_with(".jc3proj"):
				continue
			var pj = JSON.parse_string(FileAccess.get_file_as_string(projects_dir.path_join(d).path_join("project.json")))
			if not (pj is Dictionary):
				continue
			var nm := str(pj.get("name", d.get_basename()))
			if seen.has(nm) or nm == skip:
				continue
			var cs: Array = []
			for ld in pj.get("layers", []):
				var lj = JSON.parse_string(FileAccess.get_file_as_string(projects_dir.path_join(d).path_join("layers").path_join(str(ld)).path_join("layer.json")))
				if not (lj is Dictionary) or str(lj.get("kind", "")) != "island" or not bool(lj.get("enabled", true)):
					continue
				var o: Array = lj.get("origin", [0, 0])
				var c0 := Vector2i(int((float(o[0]) - WORLD_MIN) / CELL), int((float(o[1]) - WORLD_MIN) / CELL))
				var n = (lj.get("terrain", {}) as Dictionary).get("cells", [1, 1])
				for ix in int(n[0]):
					for iz in int(n[1]):
						cs.append(c0 + Vector2i(ix, iz))
			if not cs.is_empty():
				out.append({"name": nm, "kind": "project", "cells": cs})
	return out


## The occupied islands' name labels placed without overlaps (LabelLayout): each with its `rect`.
static func label_rects(cands: Array, bounds: Rect2) -> Array:
	return LabelLayout.place(cands, bounds)


## Names of the occupied islands that share a cell with the area (cell = south-west, n = size), "installed" ones first.
func overlaps(c: Vector2i, n: Vector2i) -> Array:
	var out: Array = []
	for kind in ["installed", "project"]:
		for o: Dictionary in occupied:
			if o["kind"] != kind:
				continue
			for oc: Vector2i in o["cells"]:
				if oc.x >= c.x and oc.y >= c.y and oc.x < c.x + n.x and oc.y < c.y + n.y:
					out.append(o["name"] + (" (installed)" if kind == "installed" else ""))
					break
	return out


static func cell_for_centre(world: Vector2, n: Vector2i) -> Vector2i:
	var f := (world - Vector2(WORLD_MIN, WORLD_MIN)) / CELL
	return Vector2i(clampi(floori(f.x - n.x * 0.5 + 0.5), 0, GRID - n.x), clampi(floori(f.y - n.y * 0.5 + 0.5), 0, GRID - n.y))


## {cell, cells} of a dragged rectangle (world corners): rounded outwards to whole cells, 1..MAX_CELLS per side.
static func cells_for_rect(a: Vector2, b: Vector2) -> Dictionary:
	var lo := Vector2(minf(a.x, b.x), minf(a.y, b.y))
	var hi := Vector2(maxf(a.x, b.x), maxf(a.y, b.y))
	var x0 := clampi(floori((lo.x - WORLD_MIN) / CELL), 0, GRID - 1)
	var z0 := clampi(floori((lo.y - WORLD_MIN) / CELL), 0, GRID - 1)
	var x1 := clampi(ceili((hi.x - WORLD_MIN) / CELL), x0 + 1, GRID)
	var z1 := clampi(ceili((hi.y - WORLD_MIN) / CELL), z0 + 1, GRID)
	var n := Vector2i(mini(x1 - x0, MAX_CELLS), mini(z1 - z0, MAX_CELLS))
	return {"cell": Vector2i(x0, z0), "cells": n}


# --- view -----------------------------------------------------------------------------------------

func world_to_screen(w: Vector2) -> Vector2:
	return (w - center) * scale_px + size * 0.5


func screen_to_world(p: Vector2) -> Vector2:
	return (p - size * 0.5) / scale_px + center


func _gui_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var e := event as InputEventMouseButton
		if e.button_index == MOUSE_BUTTON_WHEEL_UP or e.button_index == MOUSE_BUTTON_WHEEL_DOWN:
			var before := screen_to_world(e.position)
			scale_px = clampf(scale_px * (1.2 if e.button_index == MOUSE_BUTTON_WHEEL_UP else 1.0 / 1.2), 0.004, 0.4)
			center += before - screen_to_world(e.position)
			queue_redraw()
		elif e.button_index == MOUSE_BUTTON_LEFT:
			if e.pressed:
				_press = e.position
				_press_world = screen_to_world(e.position)
				_dragging = false
				grab_focus()
			else:
				if not _dragging:
					set_selection(cell_for_centre(_press_world, cells), cells)
					selection_changed.emit(false)
				_dragging = false
		elif e.button_index == MOUSE_BUTTON_MIDDLE or e.button_index == MOUSE_BUTTON_RIGHT:
			_pan = e.pressed
	elif event is InputEventMouseMotion:
		var m := event as InputEventMouseMotion
		_hover = screen_to_world(m.position)
		if _pan:
			center -= m.relative / scale_px
		elif (m.button_mask & MOUSE_BUTTON_MASK_LEFT) != 0 and not fixed_cells:
			if _dragging or m.position.distance_to(_press) > DRAG_PX:
				_dragging = true
				var r := cells_for_rect(_press_world, screen_to_world(m.position))
				set_selection(r["cell"], r["cells"])
				selection_changed.emit(true)
		queue_redraw()


func _draw() -> void:
	draw_rect(Rect2(Vector2.ZERO, size), Color(0.05, 0.09, 0.12))
	if backdrop != null:
		backdrop.draw_below(self)
	var font := ThemeDB.fallback_font
	# grid of the 8 x 8 cells, with indices once they are big enough
	var tl := world_to_screen(Vector2(WORLD_MIN, WORLD_MIN))
	var px := CELL * scale_px
	for i in GRID + 1:
		var a := tl.x + i * px
		var b := tl.y + i * px
		draw_line(Vector2(a, tl.y), Vector2(a, tl.y + GRID * px), Color(0.5, 0.7, 1.0, 0.35), 1.0)
		draw_line(Vector2(tl.x, b), Vector2(tl.x + GRID * px, b), Color(0.5, 0.7, 1.0, 0.35), 1.0)
	if px >= 60.0:
		for ix in GRID:
			for iz in GRID:
				draw_string(font, tl + Vector2(ix, iz) * px + Vector2(4, 14), "%d %d" % [ix, iz], HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color(0.7, 0.85, 1.0, 0.55))
	# islands already there: hatched cells (installed: amber, projects: blue), one label per island (laid out below)
	var cands: Array = []
	for occ: Dictionary in occupied:
		var oc := Color(1.0, 0.75, 0.3) if occ["kind"] == "installed" else Color(0.55, 0.75, 1.0)
		for c: Vector2i in occ["cells"]:
			var cr := Rect2(tl + Vector2(c) * px, Vector2(px, px))
			draw_rect(cr, Color(oc, 0.12))
			for k in range(1, 8):
				var t := k / 8.0
				draw_line(cr.position + Vector2(cr.size.x * t, 0), cr.position + Vector2(0, cr.size.y * t), Color(oc, 0.35), 1.0)
			draw_rect(cr, Color(oc, 0.7), false, 1.0)
		var lo := Vector2(1e9, 1e9)
		var hi := Vector2(-1e9, -1e9)
		for c: Vector2i in occ["cells"]:
			lo = lo.min(Vector2(c))
			hi = hi.max(Vector2(c) + Vector2.ONE)
		var text := str(occ["name"])
		cands.append({"text": text, "anchor": tl + (lo + hi) * 0.5 * px, "size": font.get_string_size(text, HORIZONTAL_ALIGNMENT_LEFT, -1, 12),
			"prio": 2 if occ["kind"] == "installed" else 1, "mode": "centre", "color": oc})
	# SH1b follow-up: overlapping islands' names never print over each other (LabelLayout: a few slots each, else hidden)
	for lab: Dictionary in label_rects(cands, Rect2(Vector2.ZERO, size)):
		var r: Rect2 = lab["rect"]
		draw_rect(r.grow(2), Color(0, 0, 0, 0.6))
		draw_string(font, r.position + Vector2(0, r.size.y - 3), lab["text"], HORIZONTAL_ALIGNMENT_LEFT, -1, 12, Color(lab["color"], 0.95))
	# the selection
	var o := world_to_screen(origin())
	var r := Rect2(o, Vector2(cells) * px)
	var col := Color(1.0, 0.45, 0.35) if warn else Color(0.45, 0.95, 0.55)
	draw_rect(r, Color(col, 0.22))
	draw_rect(r, col, false, 2.0)
	if not has_backdrop():
		draw_string(font, Vector2(10, size.y - 10), "Map backdrop is being generated (first time only)...", HORIZONTAL_ALIGNMENT_LEFT, -1, 12, Color(1, 1, 1, 0.7))
	draw_string(font, Vector2(10, 18), "X %.0f  Z %.0f" % [_hover.x, _hover.y], HORIZONTAL_ALIGNMENT_LEFT, -1, 12, Color(1, 1, 1, 0.75))
	if hint != "":
		draw_string(font, Vector2(10, 34), hint, HORIZONTAL_ALIGNMENT_LEFT, -1, 12, Color(1, 0.85, 0.6, 0.95))
