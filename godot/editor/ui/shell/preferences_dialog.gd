class_name PreferencesDialog
extends AcceptDialog
## Edit > Preferences: a generic PropertyPanel over ctx.prefs (EditorPrefs, a non-document source). Changes apply at once (no OK
## needed); the window only closes. A button opens the keyboard shortcuts page.

var panel: PropertyPanel


func setup(prefs: EditorPrefs, open_keys: Callable = Callable()) -> void:
	title = "Preferences"
	ok_button_text = "Close"
	min_size = Vector2i(420, 180)
	var v := VBoxContainer.new()
	add_child(v)
	panel = PropertyPanel.new()
	panel.setup(null, prefs)
	v.add_child(panel)
	if open_keys.is_valid():
		var b := Button.new()
		b.text = "Keyboard shortcuts..."
		b.tooltip_text = "See and change the key of any action"
		b.pressed.connect(open_keys)
		v.add_child(b)
