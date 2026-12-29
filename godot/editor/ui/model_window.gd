class_name ModelWindow
extends RefCounted
## The model browser's own window (split out of ui/model_browser.gd): pop it out of the palette and dock it back, remember
## placement and rect in user://editor_ui.cfg (ModelBrowser.ui_cfg), keep the rect inside the screen's usable area. The state
## (window, dock stub, opened rect) stays on the browser; everything here is static and takes it.

const WINDOW_SIZE := Vector2i(1000, 720)
const WINDOW_MIN := Vector2i(560, 420)


## Moves the browser into its own window (true) or back into the palette (false); remembered for the next start.
static func set_windowed(b: ModelBrowser, on: bool, remember: bool = true) -> void:
	if on == (b.window != null) or (on and b.get_parent() == null):
		return
	if on:
		var remembered := saved_window_rect()  # read first: adding the window to the tree can resize it (and save)
		b._dock_parent = b.get_parent()
		b._dock_index = b.get_index()
		b._dock_stub = Button.new()
		b._dock_stub.text = "Model browser is in its own window: dock it back"
		b._dock_stub.pressed.connect(func() -> void: set_windowed(b, false))
		b._dock_stub.visible = b.visible
		b.window = Window.new()
		b.window.title = "Model browser"
		b.window.size = WINDOW_SIZE
		b.window.min_size = WINDOW_MIN
		b.window.wrap_controls = false
		b.window.close_requested.connect(func() -> void: set_windowed(b, false))
		var bg := PanelContainer.new()
		bg.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
		b.window.add_child(bg)
		var margin := MarginContainer.new()
		for side in ["left", "right", "top", "bottom"]:
			margin.add_theme_constant_override("margin_" + side, 8)
		bg.add_child(margin)
		b._dock_parent.remove_child(b)
		b._dock_parent.add_child(b._dock_stub)
		b._dock_parent.move_child(b._dock_stub, b._dock_index)
		margin.add_child(b)
		b._dock_parent.get_tree().root.add_child(b.window)
		b.window.visible = b.visible
		if b.is_inside_tree():
			var r := window_rect(remembered, usable_rect(b), b.window.content_scale_factor)
			b.opened_rect = r
			b.window.size = r.size
			b.window.position = r.position
			b.window.popup(r)
			b.window.visible = b.visible
		b.window.size_changed.connect(func() -> void: save_rect(b))
	else:
		save_rect(b)
		var w := b.window
		b.window = null
		b.get_parent().remove_child(b)
		b._dock_parent.add_child(b)
		b._dock_parent.move_child(b, b._dock_index)
		b._dock_stub.queue_free()
		b._dock_stub = null
		w.queue_free()
	b._apply_layout()
	if remember:
		var cfg := ConfigFile.new()
		cfg.load(ModelBrowser.ui_cfg)
		cfg.set_value("model_browser", "windowed", on)
		cfg.save(ModelBrowser.ui_cfg)
	if b.kind != "":
		b.refresh()


## The remembered placement (palette or own window); the palette's first show_kind applies it.
static func windowed_pref() -> bool:
	var cfg := ConfigFile.new()
	return cfg.load(ModelBrowser.ui_cfg) == OK and bool(cfg.get_value("model_browser", "windowed", false))


## Where the popped-out window goes: the remembered rect (else WINDOW_SIZE centred), moved and shrunk to lie fully inside
## `usable` (the screen minus the taskbar; Rect2i() or smaller than WINDOW_MIN = unknown, e.g. headless: left as it is). Rects are screen
## pixels, `scale` is the Interface scale the two sizes are multiplied by. Pure.
static func window_rect(saved: Rect2i, usable: Rect2i, scale: float = 1.0) -> Rect2i:
	var r := saved
	var smallest := Vector2i(Vector2(WINDOW_MIN) * scale)
	if r.size.x < smallest.x or r.size.y < smallest.y:
		var fresh := Vector2i(Vector2(WINDOW_SIZE) * scale)
		r = Rect2i(usable.position + (usable.size - fresh) / 2, fresh) if usable.has_area() else Rect2i(Vector2i.ZERO, fresh)
	if usable.size.x < WINDOW_MIN.x or usable.size.y < WINDOW_MIN.y:
		return r  # unknown or a headless 64 px viewport: nothing sensible to clamp to
	var sz := Vector2i(mini(r.size.x, usable.size.x), mini(r.size.y, usable.size.y))
	var p := Vector2i(clampi(r.position.x, usable.position.x, usable.end.x - sz.x), clampi(r.position.y, usable.position.y, usable.end.y - sz.y))
	return Rect2i(p, sz)


## The remembered window rect (Rect2i() when none).
static func saved_window_rect() -> Rect2i:
	var cfg := ConfigFile.new()
	if cfg.load(ModelBrowser.ui_cfg) != OK:
		return Rect2i()
	var v = cfg.get_value("model_browser", "window_rect", null)
	return v if v is Rect2i else Rect2i()


## The area the window may use: the main window's screen without the taskbar for an OS window; the main viewport when
## sub-windows are embedded.
static func usable_rect(b: ModelBrowser) -> Rect2i:
	if not b.is_inside_tree():
		return Rect2i()
	if b.get_tree().root.gui_embed_subwindows:
		return Rect2i(Vector2i.ZERO, b.get_tree().root.size)
	return DisplayServer.screen_get_usable_rect(DisplayServer.window_get_current_screen())


static func save_rect(b: ModelBrowser) -> void:
	if b.window == null or not b.window.visible:
		return
	var cfg := ConfigFile.new()
	cfg.load(ModelBrowser.ui_cfg)
	cfg.set_value("model_browser", "window_rect", Rect2i(b.window.position, b.window.size))
	cfg.save(ModelBrowser.ui_cfg)
