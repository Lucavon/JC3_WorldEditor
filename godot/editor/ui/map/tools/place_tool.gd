class_name PlaceTool
extends PlacementTool
## Places one entity of `kind` (+ the browser's preset) per left click: one undo step per entity, the new one selected; repeats until
## Esc (or Stop). Wheel, middle and right drag stay the map's (zoom / pan). Curves and borders are the DrawCurveTool's.
## PF (placement feel): R / Shift+R (and Shift+wheel, where the map passes it on) turn the ghost by ROTATE_STEP before placing,
## and what is placed gets that yaw; `tilt_to_slope` lays props / statics / lights / groups onto the ground's slope; a road
## obstacle snaps onto the nearest road (mid-edge, turned along it); place_at_game() puts one where the game's crosshair points.

const ROTATE_STEP := 15.0  ## degrees per R / wheel notch

var yaw := 0.0  ## PF: the ghost's yaw (degrees, the entity's own yaw); starts at the preset's
var tilt_to_slope := false  ## PF: lay TILT_KINDS onto the ground's slope
var random_yaw := false  ## PF: each one gets a random yaw (rows of crates, rocks that should not all face one way)
var grid := 0.0  ## PF: snap the click to a grid of this many metres (0 = off), in the layer's frame
var prefabs: PrefabService  ## S3D-F: kind "prefab": the service that places a copy (set by the Assets panel)
var _rng := RandomNumberGenerator.new()


func _init() -> void:
	id = "place"


## Compatibility name of PlacementTool.make (the palette and the tests start tools with it).
static func place(p_doc: Document, p_kind: String, p_preset: Dictionary = {}, p_label: String = "", p_polygon: bool = false) -> PlacementTool:
	var t := PlacementTool.make(p_doc, p_kind, p_preset, p_label, p_polygon)
	if t is PlaceTool:
		(t as PlaceTool).yaw = float(p_preset.get("yaw", 0.0))
	return t


func hint() -> String:
	return "Placing %s: click the map to add one (repeat), R / Shift+R turn it (%d°), Esc = stop" % [label, roundi(yaw)]


func input(map: MapView, event: InputEvent) -> bool:
	if event is InputEventMouseMotion:
		cursor = map.screen_to_world(event.position)
		has_cursor = true
		map.queue_redraw()
		return false  # the map still pans and reports the cursor
	if event is InputEventMouseButton and event.pressed and event.shift_pressed and event.button_index in [MOUSE_BUTTON_WHEEL_UP, MOUSE_BUTTON_WHEEL_DOWN]:
		turn(map, ROTATE_STEP if event.button_index == MOUSE_BUTTON_WHEEL_UP else -ROTATE_STEP)
		return true
	if event is InputEventMouseButton and event.button_index == MOUSE_BUTTON_LEFT:
		if not event.pressed:
			return true
		map.grab_focus()
		if not event.double_click:
			place_at(map, map.screen_to_world(event.position))
		return true
	if event is InputEventKey and event.pressed:
		if map.shortcuts.matches("place.cancel", event):
			end()
			return true
		if map.shortcuts.matches("place.rotate", event):
			turn(map, ROTATE_STEP)
			return true
		if map.shortcuts.matches("place.rotate_back", event):
			turn(map, -ROTATE_STEP)
			return true
	return false


## PF: turns the ghost (and what the next click places) by `deg`.
func turn(map: MapView, deg: float) -> void:
	yaw = fposmod(yaw + deg, 360.0)
	status_changed.emit()  # the status line says the heading (no text on the map)
	map.queue_redraw()


## PF: the world point on the placement grid (`grid` m in the frame of the layer under w; 0 = w itself).
func snap(w: Vector2) -> Vector2:
	if grid <= 0.0:
		return w
	var layer := Placement.layer_at(doc, w)
	var xf: Array = doc.world_xf(layer) if layer != "" else [Vector2.ZERO, 0.0]
	var l := Document.rot(w - xf[0], -float(xf[1]))
	l = (l / grid).round() * grid
	return xf[0] + Document.rot(l, float(xf[1]))


## One entity at world point w (one undo step); "" when it cannot go there.
func place_at(map: MapView, w: Vector2) -> String:
	var at := snap(w)
	var place_yaw := snappedf(_rng.randf_range(0.0, 360.0), 0.1) if random_yaw else yaw
	var road_y := NAN
	if kind == "road_obstacle":  # PF: onto the nearest road, mid-edge, along it
		var r := Placement.snap_to_road(doc, w)
		if not r.is_empty():
			at = r["pos"]
			place_yaw = float(r["yaw"])
			road_y = float(r["y"]) - HeightField.SEA if not is_nan(float(r["y"])) else NAN
	var parent := Placement.parent_for(doc, kind, at, map.selection.primary)
	if parent == "":
		MapCallout.refuse(map, at, "Cannot add %s: %s" % [label, Placement.why(kind)])
		return ""
	if kind == "prefab":
		return _place_prefab(map, at, place_yaw, parent)
	var lp := Placement.local_pos(doc, kind, parent, at, road_y if not is_nan(road_y) else ground(at))
	var props := Placement.new_props(doc, kind, doc.layer_of(parent), lp, preset)
	var pyaw := float(doc.world_xf(parent)[1])
	props["yaw"] = snappedf(fposmod(place_yaw - (pyaw if kind == "road_obstacle" else 0.0), 360.0), 0.01)
	if tilt_to_slope and kind in Placement.TILT_KINDS:
		var tr := Placement.slope_tilt(ground, at, float(props["yaw"]) + pyaw)
		if tr != Vector2.ZERO:
			props["tilt"] = tr.x
			props["roll"] = tr.y
	doc.begin_interaction("Add %s" % label)
	var id_ := doc.add_entity(kind, parent, props)
	var more := _fill_basin(map, id_, at) if kind == "water_box" else ""
	doc.end_interaction()
	map.selection.set_single(id_)
	added.emit(id_)
	message.emit("Added %s %s%s (Ctrl+Z on the map undoes it)" % [kind, props["name"], more])
	MapCallout.after_place(map, at, id_)  # R3: placed but marked (a landmark without its building): the problem and its fixes, here
	return id_


## A new water box fills the hollow it was clicked into; on open ground it stays the plain box.
func _fill_basin(map: MapView, id_: String, at: Vector2) -> String:
	var wl := map.layer("water") as WaterLayer
	if wl == null or wl.probe == null:
		return ""
	return ". " + WaterFit.describe(WaterFit.fill(doc, id_, wl.probe.heights, at))


## S3D-F: a copy of the picked prefab (its parts come with it: one undo step).
func _place_prefab(map: MapView, at: Vector2, place_yaw: float, parent: String) -> String:
	var file := str(preset.get("_file", ""))
	if prefabs == null or file == "":
		MapCallout.refuse(map, at, "Pick a prefab in the Assets first")
		return ""
	var id_ := prefabs.place(file, at, place_yaw, parent)
	if id_ == "":
		MapCallout.refuse(map, at, "Cannot place %s: %s" % [label, prefabs.last_error])
		return ""
	map.selection.set_single(id_)
	added.emit(id_)
	message.emit("Placed prefab %s (Ctrl+Z on the map undoes it)" % label)
	return id_


## S3D-F: the ghost of a prefab: its size as a frame and its parts as dots, turned like the copy will be.
func _draw_prefab(map: MapView, col: Color) -> void:
	var at := snap(cursor)
	var size: Array = preset.get("_size", [10.0, 10.0])
	var half := Vector2(float(size[0]), float(size[1])) / 2.0
	var corners := PackedVector2Array()
	for c: Vector2 in [Vector2(-half.x, -half.y), Vector2(half.x, -half.y), Vector2(half.x, half.y), Vector2(-half.x, half.y), Vector2(-half.x, -half.y)]:
		corners.append(map.world_to_screen(at + Document.rot(c, yaw)))
	map.draw_polyline(corners, col, 1.5)
	for p: Array in preset.get("_layout", []):
		var kind_col := PrefabPreview.colour_of(str(p[0]))
		if kind_col.a > 0.0:
			map.draw_circle(map.world_to_screen(at + Document.rot(Vector2(float(p[1]), float(p[2])), yaw)), 3.0, kind_col)
	var fwd := Document.rot(Vector2(1, 0), yaw)
	var sp := map.world_to_screen(at)
	map.draw_line(sp, sp + fwd * 22.0, col, 2.0)


func draw(map: MapView) -> void:
	var col := Color("ffd060")
	if kind == "prefab" and has_cursor:
		_draw_prefab(map, col)
		return
	if has_cursor:
		var sp := map.world_to_screen(snap(cursor))
		# U2: the model's footprint under the cursor (preview bounds, the ghost's yaw)
		Footprint.draw(map, Footprint.to_screen(map, Footprint.world_points(Footprint.preset_key(kind, preset), snap(cursor), yaw)), col)
		map.draw_arc(sp, 7.0, 0.0, TAU, 20, col, 2.0)
		map.draw_line(sp + Vector2(-11, 0), sp + Vector2(11, 0), col, 1.0)
		map.draw_line(sp + Vector2(0, -11), sp + Vector2(0, 11), col, 1.0)
		var fwd := Document.rot(Vector2(1, 0), yaw)  # PF: which way it will face (local +X)
		map.draw_line(sp, sp + fwd * 22.0, col, 2.0)


# --- the declaration (UI-3; its Placement set and Asset card arrive with the Assets panel, UI-6) -------------

func title() -> String:
	return "Place"


func icon() -> String:
	return "tool_place"


func help() -> String:
	return "Click into a hollow: the water fills it." if kind == "water_box" else "Click the map to place one (repeat); R turns it."


func key_hints(_mods: Dictionary) -> Array:
	return [["Click", "place"], ["R / Shift+R", "turn %d°" % roundi(ROTATE_STEP)], ["Esc", "stop"], ["Right drag", "pan"]]


func status() -> String:
	return "Placing %s · heading %d°%s" % [label, roundi(yaw), " · random turn" if random_yaw else ""]
