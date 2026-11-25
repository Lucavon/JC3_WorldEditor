class_name GizmoSettings
extends RefCounted
## GZ: the gizmo settings the game (in-game gizmos, `gizmo mode|space|snap`) and the map (ui/map/gizmos.gd) share: active gizmo, world / local space
## and the three snap steps (0 = off). GameSelection is the only code that sends them to the game and that applies the game's `gizmo` events;
## MapGizmos reads the snap steps (a configured snap also applies to the yaw ring and the height handle without Shift). `changed(key)` fires
## once per real change, whoever made it.

signal changed(key: String)

const MODES := ["move", "rotate", "scale"]
const SPACES := ["world", "local"]
## Snap levels of a gizmo drag with a modifier held (ingame-gizmos.md §8.1): Shift, Ctrl (fine), Ctrl+Shift (coarse); [metres, degrees, scale step].
const LEVELS := ["shift", "ctrl", "ctrl_shift"]
const LEVEL_DEFAULTS := {"shift": [1.0, 15.0, 0.1], "ctrl": [0.1, 5.0, 0.01], "ctrl_shift": [10.0, 45.0, 0.5]}

var mode := "move"
var space := "world"
var snap_move := 0.0  ## metres
var snap_rot := 0.0  ## degrees
var snap_scale := 0.0  ## scale step
var levels: Dictionary = LEVEL_DEFAULTS.duplicate(true)  ## level name -> [metres, degrees, scale step]


func set_mode(v: String) -> bool:
	if not (v in MODES) or v == mode:
		return false
	mode = v
	changed.emit("mode")
	return true


func set_space(v: String) -> bool:
	if not (v in SPACES) or v == space:
		return false
	space = v
	changed.emit("space")
	return true


func set_snap(move_m: float, rot_deg: float, scale_step: float) -> bool:
	move_m = maxf(move_m, 0.0)
	rot_deg = maxf(rot_deg, 0.0)
	scale_step = maxf(scale_step, 0.0)
	if is_equal_approx(move_m, snap_move) and is_equal_approx(rot_deg, snap_rot) and is_equal_approx(scale_step, snap_scale):
		return false
	snap_move = move_m
	snap_rot = rot_deg
	snap_scale = scale_step
	changed.emit("snap")
	return true


func set_level(level: String, move_m: float, rot_deg: float, scale_step: float) -> bool:
	if not (level in LEVELS):
		return false
	var v := [maxf(move_m, 0.0), maxf(rot_deg, 0.0), maxf(scale_step, 0.0)]
	if levels[level] == v:
		return false
	levels[level] = v
	changed.emit("level")
	return true


## `gizmo snap LEVEL MOVE ROT SCALE` (an extension of `gizmo snap MOVE ROT SCALE`, which is the always-on snap).
func level_line(level: String) -> String:
	var v: Array = levels[level]
	return "gizmo snap %s %s %s %s" % [level, _n(v[0]), _n(v[1]), _n(v[2])]


func snap_on() -> bool:
	return snap_move > 0.0 or snap_rot > 0.0 or snap_scale > 0.0


## The `gizmo snap` line.
func snap_line() -> String:
	return "gizmo snap %s %s %s" % [_n(snap_move), _n(snap_rot), _n(snap_scale)]


static func _n(v: float) -> String:
	return str(snappedf(v, 0.001))


func next_mode() -> String:
	return MODES[(MODES.find(mode) + 1) % MODES.size()]


func load_from(cf: ConfigFile) -> void:
	mode = str(cf.get_value("gizmo", "mode", mode)) if str(cf.get_value("gizmo", "mode", mode)) in MODES else "move"
	space = str(cf.get_value("gizmo", "space", space)) if str(cf.get_value("gizmo", "space", space)) in SPACES else "world"
	snap_move = maxf(float(cf.get_value("gizmo", "snap_move", 0.0)), 0.0)
	snap_rot = maxf(float(cf.get_value("gizmo", "snap_rot", 0.0)), 0.0)
	snap_scale = maxf(float(cf.get_value("gizmo", "snap_scale", 0.0)), 0.0)
	for lv: String in LEVELS:
		var d: Array = LEVEL_DEFAULTS[lv]
		levels[lv] = [maxf(float(cf.get_value("gizmo", lv + "_move", d[0])), 0.0), maxf(float(cf.get_value("gizmo", lv + "_rot", d[1])), 0.0),
			maxf(float(cf.get_value("gizmo", lv + "_scale", d[2])), 0.0)]


func save_to(cf: ConfigFile) -> void:
	cf.set_value("gizmo", "mode", mode)
	cf.set_value("gizmo", "space", space)
	cf.set_value("gizmo", "snap_move", snap_move)
	cf.set_value("gizmo", "snap_rot", snap_rot)
	cf.set_value("gizmo", "snap_scale", snap_scale)
	for lv: String in LEVELS:
		cf.set_value("gizmo", lv + "_move", levels[lv][0])
		cf.set_value("gizmo", lv + "_rot", levels[lv][1])
		cf.set_value("gizmo", lv + "_scale", levels[lv][2])
