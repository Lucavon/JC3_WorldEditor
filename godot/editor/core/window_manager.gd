class_name WindowManager
extends Node
## Registry over Godot's scene tree (not a replacement for it).
## - key = kind + target; one window per key (re-open focuses it)
## - owner = parent node: Godot frees children with the owner; we also unregister depth-first
## - a window whose target entity is removed closes (undo never reopens it)
## - Ctrl+Z / Ctrl+Y(Shift+Z) go to the focused window's undo scope
## Features never add_child() a window themselves; they call open() / open_properties().

signal window_opened(key: String)
signal window_closed(key: String)

const SHELL := "shell"
const PROPERTY_KIND := "properties"

var doc: Document
var shell: Node  # parent of ownerless windows
## R3-g: the editor context (untyped: core names no ui class) the pop-up Inspectors share; null in the registry's own tests.
var ctx
var _remembered: Dictionary = {}  # kind -> the last position a window of that kind was closed at (this session)
var focused_key: String = ""
## Which keys undo / redo (edit.undo, edit.redo); the shell hands over the shared table, a bare manager uses the defaults.
var shortcuts := Shortcuts.new()

# key -> {win: Window, kind, target, owner (key or SHELL), scope: Callable}
var _windows: Dictionary = {}


func setup(p_doc: Document, p_shell: Node) -> void:
	doc = p_doc
	shell = p_shell
	doc.bus.entity_removed.connect(_on_entity_removed)


static func key_of(kind: String, target: String) -> String:
	return "%s:%s" % [kind, target]


# --- queries ---------------------------------------------------------------------------------

func has_window(key: String) -> bool:
	return _windows.has(key)


func window_of(key: String) -> Window:
	return _windows[key]["win"] if _windows.has(key) else null


func keys() -> Array:
	return _windows.keys()


func owned_by(key: String) -> Array:
	var out: Array = []
	for k in _windows:
		if _windows[k]["owner"] == key:
			out.append(k)
	return out


# --- open / close ----------------------------------------------------------------------------

## Opens (or focuses) the window for kind+target. `builder` is called once as builder.call() -> Window
## when the key is new. owner_key = SHELL or the key of a registered window.
func open(kind: String, target: String, owner_key: String, builder: Callable, scope: Callable = Callable()) -> Window:
	var key := key_of(kind, target)
	if _windows.has(key):
		focus(key)
		return _windows[key]["win"]
	var parent: Node = shell
	if owner_key != SHELL:
		if not _windows.has(owner_key):
			push_error("WindowManager.open: owner %s is not open" % owner_key)
			return null
		parent = _windows[owner_key]["win"]
	var win: Window = builder.call()
	if win == null:
		return null
	_windows[key] = {"win": win, "kind": kind, "target": target, "owner": owner_key, "scope": scope}
	win.close_requested.connect(close.bind(key))
	win.focus_entered.connect(note_focus.bind(key))
	win.window_input.connect(_on_window_input.bind(key))
	win.tree_exited.connect(_forget.bind(key, win))
	_place(win, parent, owner_key)
	parent.add_child(win)
	win.show()
	window_opened.emit(key)
	focus(key)
	return win


func open_properties(target: String, owner_key: String = SHELL) -> Window:
	if not doc.has_entity(target):
		return null
	var builder := func() -> Window:
		var w := PropertyWindow.new()
		w.setup(doc, EntitySource.new(doc, target), ctx)
		return w
	return open(PROPERTY_KIND, target, owner_key, builder, func() -> String:
		return doc.scope_of(target) if doc.has_entity(target) else "")


## Registers a window that already exists (the main window) so it takes part in focus/undo routing.
func register_shell(win: Window, scope: Callable) -> void:
	_windows[SHELL] = {"win": win, "kind": SHELL, "target": "", "owner": "", "scope": scope}
	win.focus_entered.connect(note_focus.bind(SHELL))
	win.window_input.connect(_on_window_input.bind(SHELL))
	focused_key = SHELL


## Closes the window and everything it owns, depth-first. Safe on unknown keys.
func close(key: String) -> void:
	if not _windows.has(key) or key == SHELL:
		return
	for child in owned_by(key):
		close(child)
	var win: Window = _windows[key]["win"]
	if is_instance_valid(win):
		_remembered[_windows[key]["kind"]] = win.position
	_windows.erase(key)
	if focused_key == key:
		focused_key = SHELL if _windows.has(SHELL) else ""
	window_closed.emit(key)
	if is_instance_valid(win):
		win.queue_free()


func focus(key: String) -> void:
	if not _windows.has(key):
		return
	var win: Window = _windows[key]["win"]
	note_focus(key)
	if win.is_inside_tree():
		win.grab_focus()


func note_focus(key: String) -> void:
	if _windows.has(key):
		focused_key = key


# --- undo routing ----------------------------------------------------------------------------

func scope_of_focused() -> String:
	if not _windows.has(focused_key):
		return ""
	var c: Callable = _windows[focused_key]["scope"]
	return c.call() if c.is_valid() else ""


func undo_focused() -> bool:
	var s := scope_of_focused()
	return s != "" and doc.undo(s)


func redo_focused() -> bool:
	var s := scope_of_focused()
	return s != "" and doc.redo(s)


func _on_window_input(event: InputEvent, key: String) -> void:
	if not (event is InputEventKey) or not event.pressed or event.echo or not event.is_command_or_control_pressed():
		return
	note_focus(key)
	if _windows.has(key) and owns_text_undo((_windows[key]["win"] as Window).gui_get_focus_owner()):
		return  # a text field being edited keeps Ctrl+Z / Ctrl+Y for its own text undo
	var handled := false
	var shut: bool = ctx != null and ctx.actions != null and ctx.actions.gated("edit.undo") != ""  # a page covers the map: nothing changes unseen
	if shortcuts.matches("edit.undo", event):
		if not shut:
			undo_focused()
		handled = true
	elif shortcuts.matches("edit.redo", event):
		if not shut:
			redo_focused()
		handled = true
	if handled and _windows.has(key):
		(_windows[key]["win"] as Window).set_input_as_handled()


## A free-text field (a name, a JSON list, a note) undoes its own text; a number field (a SpinBox's line) does not: its value is a
## document edit and Ctrl+Z means the document's undo.
static func owns_text_undo(c: Control) -> bool:
	if c == null:
		return false
	if c is TextEdit:
		return (c as TextEdit).editable
	if c is LineEdit:
		return (c as LineEdit).editable and not (c.get_parent() is SpinBox)
	return false


# --- internals -------------------------------------------------------------------------------

func _on_entity_removed(id: String) -> void:
	for key in _windows.keys():
		if _windows[key]["target"] == id:
			close(key)


## A window freed outside close() (e.g. its owner was freed directly): drop it from the registry.
func _forget(key: String, win: Window) -> void:
	if _windows.has(key) and _windows[key]["win"] == win:
		for child in owned_by(key):
			close(child)
		_windows.erase(key)
		if focused_key == key:
			focused_key = SHELL if _windows.has(SHELL) else ""
		window_closed.emit(key)


## New windows go to the right of their siblings, near the owner.
## A new window: beside its owner window; a pop-up Inspector of the shell: where the last one was closed, else beside the right dock
## (the main window's right edge minus the dock, R3-g: so it does not cover the map's middle where the selection usually is);
## further ones open side by side to its left so several stay visible.
func _place(win: Window, parent: Node, owner_key: String) -> void:
	var base := Vector2i(80, 80)
	if parent is Window:
		base = (parent as Window).position + Vector2i(40, 60)
	var kind := ""
	for k in _windows:
		if _windows[k]["win"] == win:
			kind = _windows[k]["kind"]
	if owner_key == SHELL and kind == PROPERTY_KIND and shell is Node and (shell as Node).is_inside_tree():
		var main_win := (shell as Node).get_window()
		var ui_scale := main_win.content_scale_factor if main_win != null else 1.0
		var sz := Vector2i(Vector2(win.size) * ui_scale)  # in screen pixels (the window gets its Interface scale when it enters the tree)
		if _remembered.has(kind):
			base = _remembered[kind]
		elif main_win != null:
			base = main_win.position + Vector2i(maxi(0, main_win.size.x - sz.x - int(356 * ui_scale)), int(96 * ui_scale))
		var x := base.x
		for k in owned_by(owner_key):  # side by side, leftwards (towards the map), so every open one stays visible
			var other: Window = _windows[k]["win"]
			if _windows[k]["kind"] == kind and other != win and Rect2i(other.position, other.size).intersects(Rect2i(Vector2i(x, base.y), sz)):
				x = mini(x, other.position.x - sz.x - 8)
		win.position = Vector2i(x, base.y)
		return
	var x := base.x
	for k in owned_by(owner_key):
		var w: Window = _windows[k]["win"]
		x = maxi(x, w.position.x + w.size.x + 8)
	win.position = Vector2i(x, base.y)
