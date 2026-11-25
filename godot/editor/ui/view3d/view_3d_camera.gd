class_name View3DCamera
extends RefCounted
## S3D-V: the 3D view's camera as numbers (pure enough to test): a pivot, a distance, yaw and pitch in the GAME's convention
## (yaw 0 = north = -Z, 90 = east = +X; pitch < 0 looks down; degrees), so "Camera from game" / "Go to in game" copy them as they are.
## Orbit = turn around the pivot; fly = move the eye (the pivot moves with it); dolly = change the distance towards a point.

const MIN_DIST := 2.0
const MAX_DIST := 60000.0
const PITCH_MIN := -89.0
const PITCH_MAX := 89.0
const FOV := 60.0  ## the view's own vertical FOV (Camera from game takes the game's; Home gives this back)

var pivot := Vector3(0, 1100, 0)
var dist := 600.0
var yaw := 0.0
var pitch := -35.0
var fov := FOV


## Unit forward vector (where the camera looks).
func forward() -> Vector3:
	var a := deg_to_rad(yaw)
	var p := deg_to_rad(pitch)
	return Vector3(sin(a) * cos(p), sin(p), -cos(a) * cos(p))


func right() -> Vector3:
	var a := deg_to_rad(yaw)
	return Vector3(cos(a), 0.0, sin(a))


func eye() -> Vector3:
	return pivot - forward() * dist


## Godot's transform for a Camera3D (looks along its -Z).
func transform() -> Transform3D:
	var b := Basis.from_euler(Vector3(deg_to_rad(pitch), -deg_to_rad(yaw), 0.0), EULER_ORDER_YXZ)
	return Transform3D(b, eye())


func orbit(d_yaw: float, d_pitch: float) -> void:
	yaw = fposmod(yaw + d_yaw, 360.0)
	pitch = clampf(pitch + d_pitch, PITCH_MIN, PITCH_MAX)


## Turns the camera in place (fly look): the eye stays, the pivot moves.
func look(d_yaw: float, d_pitch: float) -> void:
	var e := eye()
	orbit(d_yaw, d_pitch)
	pivot = e + forward() * dist


## Pans the pivot in the view plane by screen fractions (dx, dy of the view's height).
func pan(dx: float, dy: float) -> void:
	var up := right().cross(forward()).normalized()
	var k := dist * tan(deg_to_rad(fov) * 0.5) * 2.0
	pivot += (-right() * dx + up * dy) * k


## Wheel: move the eye `steps` notches towards `target` (a ground hit under the cursor; else the pivot). Positive = closer.
func dolly(steps: float, target: Variant = null) -> void:
	var f := pow(0.85, steps)
	var nd := clampf(dist * f, MIN_DIST, MAX_DIST)
	if target is Vector3:
		var e := eye()
		var t: Vector3 = target
		var ne := t + (e - t) * (nd / dist)  # the eye slides along the line to the target, the view direction stays
		pivot = ne + forward() * nd
	dist = nd


## Fly: move the eye by `v` in camera axes (x right, y up (world), z forward) metres.
func fly(v: Vector3) -> void:
	pivot += right() * v.x + Vector3.UP * v.y + forward() * v.z


## Frames a box: pivot at its centre, distance so it fills about 70 % of the view.
func frame(box: AABB) -> void:
	pivot = box.get_center()
	var r := maxf(box.size.length() * 0.5, 4.0)
	dist = clampf(r / tan(deg_to_rad(fov) * 0.35), MIN_DIST, MAX_DIST)


## Eye position + game yaw / pitch (Camera from game): the pivot goes `dist` ahead.
func set_eye(p: Vector3, p_yaw: float, p_pitch: float) -> void:
	yaw = fposmod(p_yaw, 360.0)
	pitch = clampf(p_pitch, PITCH_MIN, PITCH_MAX)
	dist = clampf(dist, 50.0, 400.0)
	pivot = p + forward() * dist


func pose() -> Dictionary:
	return {"pos": eye(), "yaw": yaw, "pitch": pitch}
