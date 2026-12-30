class_name MapGizmos
extends RefCounted
## Rotation ring (yaw) and height handle on the primary selected entity of the map view. Each drag changes one property through
## Document.set_property, merged for the drag's duration = one undo step (the SelectTool wraps a drag in a Document interaction).
## The handles sit at the entity's ANCHOR: its marker, or for a curve (road, rail, ...) a point ON the line: the point nearest the
## click that selected it, else its first point; never at the layer corner a curve's origin is.
## Terrain-bearing nodes (layers) have translation only (editor-architecture.md §3), so they get no ring; water boxes only
## turn in 90 degree steps (the engine's boxes are axis-aligned).
## SN: with SEVERAL entities selected there is one group ring at the selection centre (the mean of the selected roots' positions): dragging
## its handle turns every root about that centre, positions and headings together, as one undo step through MoveRules (layers and water boxes
## stay out). Shift snaps the turn to SNAP_DEG.
## GZ: a snap step set in the Gizmo menu / the game (GizmoSettings: ctx-wide, shared with the in-game gizmos) always applies, without Shift: the
## yaw ring turns in snap_rot steps, the height handle moves in snap_move steps.

const RING_R := 34.0
const LIFT_DX := 48.0
const HIT_PX := 9.0
const SNAP_DEG := 15.0
const LIFT_M_PER_PX := 0.25
const NO_YAW_KINDS := ["layer"]
const NO_LIFT_KINDS := ["layer", "building", "region", "province", "pad"]  # a building's / pad's y is ignored by the build

const NO_GROUP_KINDS := ["layer", "water_box"]

enum Drag { NONE, YAW, LIFT, GROUP }

var view  # MapView
var anchors: Dictionary = {}  # curve entity id -> world X/Z of its anchor (set by the SelectTool when a click picks the curve)
var mode := Drag.NONE
var _id := ""
var _lift_y0 := 0.0
var _lift_py0 := 0.0
var _lake: Array = []  ## the boxes whose level the height handle moves (a water box: the whole lake)
var group_angle := 0.0  ## degrees: where the group ring's handle sits (turned by the drag; back to 0 when the selection changes)
var _g_key := ""  ## the selection the group angle belongs to
var _g_start: Dictionary = {}  ## root id -> [world X/Z, yaw] at the press
var _b_points: Array = []  ## R3-c: a border's points at the press (its ring turns them, not a heading)
var _b_a0 := 0.0  ## the handle angle at the press (degrees)
var border_turn := 0.0  ## the running border turn (degrees; the ring's readout)
var _g_centre := Vector2.ZERO  ## world X/Z of the turn's centre
var _g_last := 0.0  ## the handle's last mouse angle
var _g_delta := 0.0  ## degrees turned since the press
var _g_base := 0.0  ## group_angle at the press
var _g_serial := 0
var _height_box: LineEdit  ## the typed-height box (edit_height), made on first use


func _init(p_view) -> void:
	view = p_view


## The shared gizmo settings (GameSelection's), null in a bare map.
func settings() -> GizmoSettings:
	var o = view.get("game_overlay")
	var gs = o.get("gs") if o != null else null
	return gs.settings if gs != null else null


## Rotation snap step in degrees: the shared setting, else SNAP_DEG while Shift is held, else 0.1 (free).
func rot_step(snap: bool) -> float:
	var st := settings()
	if st != null and st.snap_rot > 0.0:
		return st.snap_rot
	return SNAP_DEG if snap else 0.1


func lift_step(snap: bool) -> float:
	var st := settings()
	if st != null and st.snap_move > 0.0:
		return st.snap_move
	return 1.0 if snap else 0.05


func can_rotate(id: String) -> bool:
	var e: Entity = view.doc.get_entity(id)
	if e == null or not view.doc.has_pos(id) or NO_YAW_KINDS.has(e.kind):
		return false
	return Schemas.transform_of(Schemas.kind_of(e)).has("yaw") or BorderOps.is_border_kind(e.kind)  # R3-c: no ring without a heading


## Height is the middle component of a three-component pos (Vector3 / [x, y, z]).
func can_lift(id: String) -> bool:
	var e: Entity = view.doc.get_entity(id)
	if e == null or NO_LIFT_KINDS.has(e.kind):
		return false
	var p = e.props.get("pos")
	return p is Vector3 or (p is Array and p.size() == 3)


func height_of(id: String) -> float:
	var p = view.doc.get_entity(id).props.get("pos")
	return p.y if p is Vector3 else float(p[1])


## What the shown height counts from: water says its level in metres above the sea (as everything else about it does), the rest its own pos.
func height_zero(id: String) -> float:
	if view.doc.get_entity(id).kind != "water_box":
		return 0.0
	return height_of(id) - (WaterCheck.surface(view.doc, id) - HeightField.SEA)


## World X/Z the handles of an entity are drawn at (see the class comment).
func anchor_world(id: String) -> Vector2:
	if Curves.is_curve(view.doc, id):
		var pts := Curves.world_points(view.doc, id)
		var a: Vector2 = anchors.get(id, pts[0])
		return a
	return view.doc.world_pos(id)


func anchor_screen(id: String) -> Vector2:
	return view.world_to_screen(anchor_world(id))


func yaw_handle(id: String) -> Vector2:
	var w: float = view.doc.world_xf(id)[1] + (border_turn if mode == Drag.YAW and id == _id and not _b_points.is_empty() else 0.0)
	var a := deg_to_rad(w)
	return anchor_screen(id) + Vector2(cos(a), -sin(a)) * RING_R


func lift_handle(id: String) -> Vector2:
	return anchor_screen(id) + Vector2(LIFT_DX, 0)


## The selected roots a group turn moves (positioned, not layers / water boxes); only offered for 2 or more.
func group_members() -> Array:
	var out: Array = []
	if view.selection.size() < 2:
		return out
	for id: String in view.selection.roots(view.doc):
		if can_rotate(id) and view.doc.get_entity(id).kind not in NO_GROUP_KINDS:
			out.append(id)
	return out if out.size() >= 2 else []


## World X/Z of the group's centre: the mean position of the members.
func group_centre(members: Array) -> Vector2:
	var c := Vector2.ZERO
	for id: String in members:
		c += view.doc.world_pos(id)
	return c / maxf(members.size(), 1)


func _sync_group_key() -> void:
	var key := ",".join(view.selection.ids)
	if key != _g_key:
		_g_key = key
		group_angle = 0.0


func group_handle() -> Vector2:
	_sync_group_key()
	var a := deg_to_rad(group_angle)
	return view.world_to_screen(group_centre(group_members())) + Vector2(cos(a), -sin(a)) * RING_R


## Mouse press on the group ring's handle. True = consumed.
func press_group(screen: Vector2) -> bool:
	var members := group_members()
	if members.is_empty() or group_handle().distance_to(screen) > HIT_PX:
		return false
	mode = Drag.GROUP
	_g_centre = group_centre(members)
	_g_start = {}
	for id: String in members:
		var ge: Entity = view.doc.get_entity(id)
		_g_start[id] = [view.doc.world_pos(id), float(ge.props.get("yaw", 0.0)),
			(ge.props.get("points", []) as Array).duplicate(true) if BorderOps.is_border_kind(ge.kind) else null]
	var d: Vector2 = screen - view.world_to_screen(_g_centre)
	_g_last = rad_to_deg(atan2(-d.y, d.x))
	_g_delta = 0.0
	_g_base = group_angle
	_g_serial += 1
	return true


## Mouse press: starts a drag when a handle of the primary selection is hit. True = consumed.
func press(screen: Vector2) -> bool:
	if view.selection.size() >= 2:
		return press_group(screen)
	var id: String = view.selection.primary
	if id == "" or not view.doc.has_entity(id) or not view.doc.has_pos(id):
		return false
	if can_rotate(id) and yaw_handle(id).distance_to(screen) <= HIT_PX:
		mode = Drag.YAW
		_id = id
		var e: Entity = view.doc.get_entity(id)
		_b_points = (e.props.get("points", []) as Array).duplicate(true) if BorderOps.is_border_kind(e.kind) else []
		var d: Vector2 = screen - anchor_screen(id)
		_b_a0 = rad_to_deg(atan2(-d.y, d.x))
		border_turn = 0.0
		return true
	if can_lift(id) and lift_handle(id).distance_to(screen) <= HIT_PX:
		mode = Drag.LIFT
		_id = id
		_lake = WaterFit.lake_of(view.doc, id)
		_lift_y0 = height_of(id)
		_lift_py0 = screen.y
		return true
	return false


func motion(screen: Vector2, snap: bool) -> void:
	if mode == Drag.GROUP:
		_turn_group(screen, snap)
		return
	if mode == Drag.NONE or not view.doc.has_entity(_id):
		return
	if mode == Drag.YAW and not _b_points.is_empty():  # R3-c: a border kind turns its points about the origin (no stored heading)
		var d: Vector2 = screen - anchor_screen(_id)
		border_turn = snappedf(wrapf(rad_to_deg(atan2(-d.y, d.x)) - _b_a0, -180.0, 180.0), rot_step(snap))
		var e := Entity.new()
		e.props = {"points": _b_points}
		view.doc.set_property(_id, "points", BorderOps.turned_points(e, border_turn))
	elif mode == Drag.YAW:
		view.doc.set_property(_id, "yaw", yaw_for(_id, screen, snap))
	elif not _lake.is_empty():
		WaterFit.set_level(view.doc, _lake, WaterCheck.surface(view.doc, _id) + lift_for(screen.y, snap) - height_of(_id))
	else:
		MoveRules.move(view.doc, _id, with_height(_id, lift_for(screen.y, snap)))  # a height change is a move: kinds with a rule see it


## The end of a drag, still inside its undo step: a lake that follows its basin gets the shape of its new level.
func finish_drag() -> void:
	if mode == Drag.LIFT and not _lake.is_empty():
		_refit(_id)


func _refit(id: String) -> void:
	var wl := view.layer("water") as WaterLayer
	if wl == null or wl.probe == null:
		return
	var res := WaterFit.refit(view.doc, id, wl.probe.heights)
	if not res.is_empty() and not res["ok"]:  # said at the water: its shape stays as it was
		MapCallout.refuse(view, view.doc.world_pos(id), WaterFit.describe(res))


func release() -> void:
	_lake = []
	_b_points = []
	mode = Drag.NONE
	_id = ""
	_g_start = {}


## Turns every member about the group centre to the handle's new angle (from the press state each time: no drift).
func _turn_group(screen: Vector2, snap: bool) -> void:
	var d: Vector2 = screen - view.world_to_screen(_g_centre)
	var a := rad_to_deg(atan2(-d.y, d.x))
	_g_delta += wrapf(a - _g_last, -180.0, 180.0)
	_g_last = a
	var turn := snappedf(_g_delta, rot_step(snap))
	group_angle = _g_base + turn
	var cmds: Array = []
	for id: String in _g_start:
		if not view.doc.has_entity(id):
			continue
		var st: Array = _g_start[id]
		var w: Vector2 = _g_centre + Document.rot((st[0] as Vector2) - _g_centre, turn)
		cmds.append_array(MoveRules.commands_for(view.doc, id, view.doc.local_from_world(id, w), false))
		if st[2] is Array:  # R3-c: a border turns its points (no stored heading)
			var be := Entity.new()
			be.props = {"points": st[2]}
			cmds.append(Commands.SetProperty.new(id, "points", BorderOps.turned_points(be, turn), false))
		else:
			cmds.append(Commands.SetProperty.new(id, "yaw", wrapf(float(st[1]) + turn, -180.0, 180.0), false))
	view.doc.execute_batch(cmds, "Turn %d objects" % _g_start.size(), "gturn:%d" % _g_serial)


## The degrees the running (or last) group turn has turned.
func group_turn() -> float:
	return snappedf(_g_delta, 0.1)


## The local yaw (degrees, -180..180; water boxes 0/90/180/270) that makes the entity face the screen point.
func yaw_for(id: String, screen: Vector2, snap: bool) -> float:
	var d: Vector2 = screen - anchor_screen(id)
	var world_yaw := rad_to_deg(atan2(-d.y, d.x))
	var e: Entity = view.doc.get_entity(id)
	var parent_yaw: float = view.doc.world_xf(e.parent)[1] if e.parent != "" else 0.0
	var local := world_yaw - parent_yaw
	if e.kind == "water_box":
		return float(posmod(int(roundf(local / 90.0)) * 90, 360))
	local = snappedf(local, rot_step(snap))
	return wrapf(local, -180.0, 180.0)


func lift_for(screen_y: float, snap: bool) -> float:
	var y := _lift_y0 + (_lift_py0 - screen_y) * LIFT_M_PER_PX
	return snappedf(y, lift_step(snap))


## The entity's pos with only the height replaced (same representation).
func with_height(id: String, y: float):
	var p = view.doc.get_entity(id).props["pos"]
	if p is Vector3:
		return Vector3(p.x, y, p.z)
	return [p[0], y, p[2]]


## The screen rectangle of the "y 1.23" readout beside the height handle (empty when the primary has no height handle).
func height_readout_rect() -> Rect2:
	var id: String = view.selection.primary
	if view.selection.size() != 1 or id == "" or not view.doc.has_entity(id) or not view.doc.has_pos(id) or not can_lift(id):
		return Rect2()
	return Rect2(lift_handle(id) + Vector2(6, -10), Vector2(64, 16))


## Opens a small text box on the height readout; Enter sets the typed height (one undo step), Esc / leaving closes it. True = opened.
func edit_height() -> bool:
	var r := height_readout_rect()
	if r.size == Vector2.ZERO:
		return false
	var id: String = view.selection.primary
	if _height_box == null:
		_height_box = LineEdit.new()
		_height_box.name = "height_entry"
		_height_box.visible = false
		_height_box.custom_minimum_size.x = 70
		_height_box.text_submitted.connect(_height_typed)
		_height_box.focus_exited.connect(func() -> void: _height_box.visible = false)
		view.add_child(_height_box)
	_height_box.set_meta("id", id)
	_height_box.text = "%.2f" % (height_of(id) - height_zero(id))
	_height_box.position = r.position - Vector2(2, 4)
	_height_box.size = Vector2(76, 26)
	_height_box.visible = true
	_height_box.grab_focus()
	_height_box.select_all()
	return true


func _height_typed(text: String) -> void:
	var id: String = _height_box.get_meta("id", "")
	_height_box.visible = false
	view.grab_focus()
	if text.strip_edges().is_valid_float() and view.doc.has_entity(id) and can_lift(id):
		var y := text.strip_edges().to_float()
		if view.doc.get_entity(id).kind == "water_box":
			view.doc.begin_interaction("Set the water level of %s" % view.doc.display_name(id))
			WaterFit.set_level(view.doc, WaterFit.lake_of(view.doc, id), HeightField.SEA + y)
			_refit(id)
			view.doc.end_interaction()
		else:
			view.doc.set_property(id, "pos", with_height(id, y), false)
		view.queue_redraw()


func draw(canvas: CanvasItem) -> void:
	var members := group_members()
	if not members.is_empty():
		_draw_group(canvas, members)
		return
	var id: String = view.selection.primary
	if id == "" or not view.doc.has_entity(id) or not view.doc.has_pos(id):
		return
	var p: Vector2 = anchor_screen(id)
	var font := ThemeDB.fallback_font
	if can_rotate(id):
		canvas.draw_arc(p, RING_R, 0.0, TAU, 40, Color(1, 1, 1, 0.35), 1.5)
		var h := yaw_handle(id)
		canvas.draw_line(p, h, Color(1, 1, 1, 0.35), 1.0)
		canvas.draw_circle(h, 5.0, Color("ffd060") if mode == Drag.YAW else Color.WHITE)
		var deg := border_turn if mode == Drag.YAW and BorderOps.is_border_kind(view.doc.get_entity(id).kind) else float(view.doc.get_entity(id).props.get("yaw", 0.0))
		canvas.draw_string(font, h + Vector2(7, -5), ("%+.0f°" if BorderOps.is_border_kind(view.doc.get_entity(id).kind) else "%.0f°") % deg,
			HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color(1, 1, 0.8, 0.9))
	if can_lift(id):
		var l := lift_handle(id)
		canvas.draw_line(l + Vector2(0, -9), l + Vector2(0, 9), Color(1, 1, 1, 0.6), 1.5)
		var col := Color("ffd060") if mode == Drag.LIFT else Color.WHITE
		canvas.draw_colored_polygon(PackedVector2Array([l + Vector2(0, -10), l + Vector2(-5, -4), l + Vector2(5, -4)]), col)
		canvas.draw_colored_polygon(PackedVector2Array([l + Vector2(0, 10), l + Vector2(-5, 4), l + Vector2(5, 4)]), col)
		canvas.draw_string(font, l + Vector2(8, 4), ("%.1f m" if height_zero(id) != 0.0 else "y %.2f") % (height_of(id) - height_zero(id)), HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color(1, 1, 0.8, 0.9))


func _draw_group(canvas: CanvasItem, members: Array) -> void:
	var c: Vector2 = view.world_to_screen(group_centre(members))
	var font := ThemeDB.fallback_font
	canvas.draw_arc(c, RING_R, 0.0, TAU, 40, Color("60e0ff", 0.45), 1.5)
	canvas.draw_line(c - Vector2(5, 0), c + Vector2(5, 0), Color("60e0ff"), 1.5)
	canvas.draw_line(c - Vector2(0, 5), c + Vector2(0, 5), Color("60e0ff"), 1.5)
	var h := group_handle()
	canvas.draw_line(c, h, Color("60e0ff", 0.45), 1.0)
	canvas.draw_circle(h, 5.0, Color("ffd060") if mode == Drag.GROUP else Color("60e0ff"))
	var text := "%d objects" % members.size() if mode != Drag.GROUP else "%d objects, %+.0f°" % [members.size(), _g_delta]
	canvas.draw_string(font, h + Vector2(7, -5), text, HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color(1, 1, 0.8, 0.9))
