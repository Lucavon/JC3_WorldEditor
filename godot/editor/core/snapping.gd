class_name Snapping
extends RefCounted
## SN: grid snapping. An instance is the map's snap state (on / step, `changed` when either does); the statics are the arithmetic of the snapped moves
## and transform keys, applied by the SelectTool. World X/Z in metres, north = -Z; yaw in degrees.

signal changed

const STEPS := [0.5, 1.0, 2.0, 5.0, 10.0, 25.0]  ## the grid steps the toolbar offers (m)
const DEFAULT_STEP := 1.0
const YAW_STEP := 15.0  ## degrees
const NUDGE_BIG := 10.0  ## Shift + arrow = this many steps


var on := false  ## moves land on the grid; yaw turns snap to YAW_STEP unless Shift
var step := DEFAULT_STEP  ## grid step in metres
var borders := true  ## UF-7: a drawn or dragged border point lands on a neighbouring border (Alt = not this time)


## Grid on / off (and optionally a new step): the toolbar and the G key both call this.
func set_grid(p_on: bool, p_step: float = -1.0) -> void:
	on = p_on
	if p_step > 0.0:
		step = p_step
	changed.emit()


static func snap_value(v: float, grid: float) -> float:
	return snappedf(v, grid) if grid > 0.0 else v


static func snap_world(p: Vector2, grid: float) -> Vector2:
	return Vector2(snap_value(p.x, grid), snap_value(p.y, grid))


## A drag of a group or one entity: where `origin + delta` lands when the grid is on. The drag is snapped by the ANCHOR's end position (the
## entity under the mouse), so the others keep their layout around it.
static func snap_drag(origin: Vector2, delta: Vector2, grid: float, on: bool) -> Vector2:
	if not on:
		return delta
	return snap_world(origin + delta, grid) - origin


## The nudge for an arrow key in world metres (Up = north = -Z); `grid` is the grid step (1 m when the grid is off), Shift = NUDGE_BIG steps.
static func nudge_delta(keycode: int, big: bool, grid: float) -> Vector2:
	var d := Vector2.ZERO
	match keycode:
		KEY_UP:
			d = Vector2(0, -1)
		KEY_DOWN:
			d = Vector2(0, 1)
		KEY_LEFT:
			d = Vector2(-1, 0)
		KEY_RIGHT:
			d = Vector2(1, 0)
	return d * grid * (NUDGE_BIG if big else 1.0)


## The yaw snap of a rotate drag: the grid being on makes snapping the default and Shift frees it; with the grid off Shift snaps (the old rule).
static func yaw_snaps(grid_on: bool, shift: bool) -> bool:
	return shift != grid_on
