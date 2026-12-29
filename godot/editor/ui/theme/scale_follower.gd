class_name ScaleFollower
extends Node
## Keeps its window at the Interface scale of the monitor it is on (the "Auto" preference): moved to a monitor with another Windows scale, the
## window changes size of text and controls at once. EditorTheme gives every window that is not a menu one, as an internal child. Godot has no
## "screen changed" signal, so it looks when the window moved, changed size, was shown or got the focus (never on a timer).

const NODE_NAME := "scale_follower"

var _pending := false


func _init() -> void:
	name = NODE_NAME


func _ready() -> void:
	var w := get_window()
	for s: Signal in [w.size_changed, w.visibility_changed, w.focus_entered, w.dpi_changed]:
		s.connect(_look_later)
	_look_later()


func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_POSITION_CHANGED:
		_look_later()


## Once per frame at most, and not inside the window's own resize / move callback.
func _look_later() -> void:
	if not _pending:
		_pending = true
		_look.call_deferred()


func _look() -> void:
	_pending = false
	if not is_inside_tree():
		return
	var w := get_window()
	if not is_equal_approx(w.content_scale_factor, EditorTheme.wanted_scale(w)):
		EditorTheme.rescale(w)
