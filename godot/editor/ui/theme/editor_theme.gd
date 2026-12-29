class_name EditorTheme
extends RefCounted
## UI-0: the editor's one theme (docs/work-plans/ui-redesign.md §10). Colour TOKENS are the only colours UI code uses
## (`EditorTheme.color("warn")`, or `get_theme_color("warn", "Editor")` in a themed Control; a test forbids colour literals in ui/ outside the theme and map drawing); `build()` makes the Theme
## from them (14 px text, 24 px rows, 4 px radius) with a few type variations; `apply(window, scale)` sets it on the root window
## (every Control and sub-window below inherits it) and the Interface scale on every window.
##
## Type variations (Control.theme_type_variation):
##   FlatButton     a button without a frame until hovered (toolbar icons, header items)
##   ToolButton     a toggle icon button; pressed = accent background (modes, palette tools)
##   HeaderPanel    an opaque strip in the header colour (toolbar, viewport header, status bar)
##   SectionHeader  a collapsible section's title button in a panel (left aligned, bold-ish)
##   DimLabel       secondary text (13 px, `dim`)
##   SmallLabel     the smallest text (12 px, `dim`): status bar, tags
##   TitleLabel     a panel title (14 px, `text`, embolden)

const FONT := 14  ## base text
const FONT_SMALL := 13  ## secondary text
const FONT_MIN := 12  ## nothing is smaller (status bar, tags)
const ROW := 24  ## form row height
const RADIUS := 4
const MIN_WINDOW := Vector2i(1100, 650)  ## plan §8: the smallest supported main window, at 100 %
const AUTO := EditorPrefs.AUTO  ## the Interface scale "Auto": every window has the Windows scale of the monitor it is on

static var _wanted := 1.0  ## the Interface scale in force: a factor, or AUTO
static var _main_id := 0  ## the main window's instance id: icons are rasterised for its scale
static var monitor_scale := 0.0  ## tests: the Windows scale every monitor reports (0 = ask Windows)

## The colour tokens. dim and the state colours reach WCAG AA (>= 4.5:1) on panel and header (tests check it; error is #ee6a5f,
## a step lighter than the plan's #e85a50, which had 3.95:1 on the header).
const TOKENS := {
	"bg": Color("1e1f22"), "panel": Color("26282c"), "header": Color("2b2d31"), "border": Color("3a3d42"),
	"input": Color("1b1c1f"), "button": Color("34373c"), "hover": Color("3d4046"),
	"text": Color("d6d8db"), "dim": Color("9aa0a7"), "faint": Color("5d6168"),
	"accent": Color("4fa3ff"), "ok": Color("60d080"), "warn": Color("e8a050"), "error": Color("ee6a5f"), "live": Color("b48cff"),
}


## A token's colour (an unknown token is magenta and an error: a typo shows at once).
static func color(token: String, alpha: float = -1.0) -> Color:
	if not TOKENS.has(token):
		push_error("EditorTheme: no colour token '%s'" % token)
		return Color(1, 0, 1)
	var c: Color = TOKENS[token]
	if alpha >= 0.0:
		c.a = alpha
	return c


## WCAG contrast ratio of two colours (1..21).
## R3-b: the token of a problem severity (error ⓧ `error`, warning ⚠ `warn`, info ⓘ `dim`; plan §R3.1); its icon id is the severity.
static func severity_token(severity: String) -> String:
	return {"error": "error", "warning": "warn"}.get(severity, "dim")


static func contrast(a: Color, b: Color) -> float:
	var la := _luminance(a)
	var lb := _luminance(b)
	return (maxf(la, lb) + 0.05) / (minf(la, lb) + 0.05)


static func _luminance(c: Color) -> float:
	var ch := func(v: float) -> float: return v / 12.92 if v <= 0.03928 else pow((v + 0.055) / 1.055, 2.4)
	return 0.2126 * ch.call(c.r) + 0.7152 * ch.call(c.g) + 0.0722 * ch.call(c.b)


## Sets the theme on `win` (normally the root window: Controls and sub-windows below inherit it) and the Interface scale on it and
## on every window added later (pop-out property windows, dialogs, popups are separate OS windows and do not inherit the factor).
static func apply(win: Window, scale: float = 1.0) -> void:
	win.theme = build()
	set_scale(win, scale)
	var tree := win.get_tree()
	if tree != null and not tree.node_added.is_connected(_on_node_added):
		tree.node_added.connect(_on_node_added)


## The Interface scale (Edit > Preferences) of the main window `win` and every window below it: a factor, or AUTO.
static func set_scale(win: Window, scale: float) -> void:
	_wanted = scale
	_main_id = win.get_instance_id()
	_follow_monitor.call_deferred(_main_id)  # (a node cannot get a child while the scene is being added to it)
	rescale(win)


## Gives `win` and the windows below it the scale they should have now. The main window's scale is also the icons'.
static func rescale(win: Window) -> void:
	_scale_window(win, wanted_scale(win))
	if win.get_instance_id() == _main_id:
		EditorIcons.set_scale(win.content_scale_factor)
	for w: Window in win.find_children("*", "Window", true, false):  # (parents come before their children)
		_scale_window(w, wanted_scale(w))


## The scale `w` should have: the preference's factor; with AUTO that of its monitor. A menu, a tooltip and a window that is not shown
## yet have the scale of the window they belong to (they open on its monitor).
static func wanted_scale(w: Window) -> float:
	if _wanted > 0.0:
		return _wanted
	var owner_win := w.get_parent().get_window() if w.get_parent() != null else null
	if owner_win != null and (not w.visible or w.get_flag(Window.FLAG_POPUP) or w.is_embedded()):
		return owner_win.content_scale_factor
	return auto_scale(monitor_scale if monitor_scale > 0.0 else DisplayServer.screen_get_scale(w.current_screen), DisplayServer.screen_get_usable_rect(w.current_screen).size)


## AUTO on a monitor with Windows' scale `os_scale` and `usable` pixels beside the taskbar (0 = unknown): Windows' scale, but not so large
## that the smallest supported main window no longer fits (a small laptop screen at 175 %). Pure.
static func auto_scale(os_scale: float, usable: Vector2i) -> float:
	var fits := os_scale
	if usable.x > 0 and usable.y > 0:
		var room := Vector2(usable - TITLE_ROOM) / Vector2(MIN_WINDOW)
		fits = minf(room.x, room.y)
	return maxf(1.0, minf(os_scale, fits))


## A window's own sizes are screen pixels while its content is scaled: they change with the scale. A window that is on screen keeps its size
## (the user's); only its smallest size follows.
static func _scale_window(w: Window, scale: float, entering: bool = false) -> void:
	var ratio := scale / maxf(w.content_scale_factor, 0.01)
	if is_equal_approx(ratio, 1.0):
		return
	w.content_scale_factor = scale
	if w.get_flag(Window.FLAG_POPUP):  # fits itself to its content; a drop-down's row limit is a size
		w.max_size = Vector2i((Vector2(w.max_size) * ratio).round())
		return
	w.min_size = _on_screen(Vector2(w.min_size) * ratio, w)
	if entering or not w.visible:
		w.size = _on_screen(Vector2(w.size) * ratio, w)


## The size in screen pixels for a dialog laid out as `size` at 100 %, never larger than the screen `root` is on. For popup_centered(size) of
## the dialogs with a size of their own, and for a size set on a window that is already in the tree (one set before is scaled when it enters).
static func dialog_px(size: Vector2i, root: Window) -> Vector2i:
	return _on_screen(Vector2(size) * EditorIcons.scale, root)


const TITLE_ROOM := Vector2i(16, 48)  ## what a window's frame and title bar need of a screen


## `px` in whole pixels (rounded: cut off, a size would lose a pixel on every trip to another monitor and back), no larger than `win`'s screen.
static func _on_screen(px: Vector2, win: Window) -> Vector2i:
	var area := DisplayServer.screen_get_usable_rect(win.current_screen).size if win != null else Vector2i.ZERO
	var whole := Vector2i(px.round())
	return whole if area.x <= 0 or area.y <= 0 else whole.min(area - TITLE_ROOM)


static func _on_node_added(n: Node) -> void:
	if n is Window:
		_scale_window(n, wanted_scale(n), true)
		if not (n as Window).get_flag(Window.FLAG_POPUP):
			_follow_monitor.call_deferred(n.get_instance_id())


## The window with this instance id (it may be gone by now) looks for another monitor from now on.
static func _follow_monitor(id: int) -> void:
	var w := instance_from_id(id) as Window
	if w != null and not w.is_queued_for_deletion() and w.get_node_or_null(NodePath(ScaleFollower.NODE_NAME)) == null:
		w.add_child(ScaleFollower.new(), false, Node.INTERNAL_MODE_BACK)


# --- the Theme ------------------------------------------------------------------------------------

static func box(bg: Color, border: Color = Color(0, 0, 0, 0), radius: int = RADIUS, pad_x: float = 8.0, pad_y: float = 4.0,
		border_w: int = 1) -> StyleBoxFlat:
	var sb := StyleBoxFlat.new()
	sb.bg_color = bg
	if border.a > 0.0:
		sb.border_color = border
		sb.set_border_width_all(border_w)
	sb.set_corner_radius_all(radius)
	sb.content_margin_left = pad_x
	sb.content_margin_right = pad_x
	sb.content_margin_top = pad_y
	sb.content_margin_bottom = pad_y
	sb.anti_aliasing = radius > 0
	return sb


static func empty(pad_x: float = 0.0, pad_y: float = 0.0) -> StyleBoxEmpty:
	var sb := StyleBoxEmpty.new()
	sb.content_margin_left = pad_x
	sb.content_margin_right = pad_x
	sb.content_margin_top = pad_y
	sb.content_margin_bottom = pad_y
	return sb


static func line(col: Color, thickness: int = 1, vertical: bool = false) -> StyleBoxLine:
	var sb := StyleBoxLine.new()
	sb.color = col
	sb.thickness = thickness
	sb.vertical = vertical
	return sb


static func build() -> Theme:
	var t := Theme.new()
	t.default_font_size = FONT
	var c := TOKENS
	var text: Color = c["text"]
	var dim: Color = c["dim"]
	var faint: Color = c["faint"]
	var accent: Color = c["accent"]
	var accent_bg := Color(accent, 0.28)
	var focus := box(Color(0, 0, 0, 0), Color(accent, 0.8), RADIUS)
	focus.draw_center = false
	for tok: String in TOKENS:  # the tokens as theme colours of type "Editor": get_theme_color("warn", "Editor") inside any themed Control
		t.set_color(tok, "Editor", TOKENS[tok])

	# text
	for ty: String in ["Label", "RichTextLabel"]:
		t.set_color("font_color", ty, text)
	t.set_color("default_color", "RichTextLabel", text)
	t.set_color("font_shadow_color", "Label", Color(0, 0, 0, 0))

	# buttons
	for ty: String in ["Button", "MenuButton", "OptionButton", "CheckBox", "CheckButton", "LinkButton", "ColorPickerButton"]:
		t.set_color("font_color", ty, text)
		t.set_color("font_hover_color", ty, Color.WHITE)
		t.set_color("font_pressed_color", ty, Color.WHITE)
		t.set_color("font_hover_pressed_color", ty, Color.WHITE)
		t.set_color("font_focus_color", ty, text)
		t.set_color("font_disabled_color", ty, faint)
		t.set_color("icon_normal_color", ty, text)
		t.set_color("icon_hover_color", ty, Color.WHITE)
		t.set_color("icon_pressed_color", ty, Color.WHITE)
		t.set_color("icon_hover_pressed_color", ty, Color.WHITE)
		t.set_color("icon_focus_color", ty, text)
		t.set_color("icon_disabled_color", ty, faint)
		t.set_constant("h_separation", ty, 6)
	for ty: String in ["Button", "OptionButton", "ColorPickerButton"]:
		t.set_stylebox("normal", ty, box(c["button"], c["border"], RADIUS, 8, 3))
		t.set_stylebox("hover", ty, box(c["hover"], c["border"], RADIUS, 8, 3))
		t.set_stylebox("pressed", ty, box(accent_bg, Color(accent, 0.7), RADIUS, 8, 3))
		t.set_stylebox("hover_pressed", ty, box(Color(accent, 0.36), Color(accent, 0.8), RADIUS, 8, 3))
		t.set_stylebox("disabled", ty, box(Color(c["button"], 0.5), Color(c["border"], 0.6), RADIUS, 8, 3))
		t.set_stylebox("focus", ty, focus)
	t.set_constant("arrow_margin", "OptionButton", 6)
	# menu bar buttons and check widgets: no frame until hovered
	for ty: String in ["MenuButton", "CheckBox", "CheckButton", "LinkButton"]:
		t.set_stylebox("normal", ty, empty(6, 3))
		t.set_stylebox("pressed", ty, box(c["hover"], Color(0, 0, 0, 0), RADIUS, 6, 3) if ty == "MenuButton" else empty(6, 3))
		t.set_stylebox("hover", ty, box(c["hover"], Color(0, 0, 0, 0), RADIUS, 6, 3) if ty == "MenuButton" else empty(6, 3))
		t.set_stylebox("hover_pressed", ty, box(c["hover"], Color(0, 0, 0, 0), RADIUS, 6, 3) if ty == "MenuButton" else empty(6, 3))
		t.set_stylebox("disabled", ty, empty(6, 3))
		t.set_stylebox("focus", ty, focus)
	t.set_color("font_color", "CheckBox", text)

	# variations
	t.set_type_variation("FlatButton", "Button")
	t.set_stylebox("normal", "FlatButton", empty(6, 3))
	t.set_stylebox("hover", "FlatButton", box(c["hover"], Color(0, 0, 0, 0), RADIUS, 6, 3))
	t.set_stylebox("pressed", "FlatButton", box(accent_bg, Color(0, 0, 0, 0), RADIUS, 6, 3))
	t.set_stylebox("hover_pressed", "FlatButton", box(Color(accent, 0.36), Color(0, 0, 0, 0), RADIUS, 6, 3))
	t.set_stylebox("disabled", "FlatButton", empty(6, 3))
	t.set_type_variation("AccentButton", "Button")  # R3-b: the primary choice of a block (the first fix, the picker's Choose)
	var deep := Color(accent).darkened(0.45)  # white text on it passes 4.5:1
	t.set_stylebox("normal", "AccentButton", box(deep, Color(accent, 0.8), RADIUS, 8, 3))
	t.set_stylebox("hover", "AccentButton", box(deep.lightened(0.1), accent, RADIUS, 8, 3))
	t.set_stylebox("pressed", "AccentButton", box(deep.darkened(0.15), accent, RADIUS, 8, 3))
	t.set_color("font_color", "AccentButton", Color.WHITE)
	t.set_color("font_hover_color", "AccentButton", Color.WHITE)
	t.set_type_variation("ToolButton", "Button")
	t.set_stylebox("normal", "ToolButton", empty(6, 4))
	t.set_stylebox("hover", "ToolButton", box(c["hover"], Color(0, 0, 0, 0), RADIUS, 6, 4))
	t.set_stylebox("pressed", "ToolButton", box(accent_bg, Color(accent, 0.75), RADIUS, 6, 4))
	t.set_stylebox("hover_pressed", "ToolButton", box(Color(accent, 0.36), Color(accent, 0.85), RADIUS, 6, 4))
	t.set_stylebox("disabled", "ToolButton", empty(6, 4))
	t.set_type_variation("SectionHeader", "Button")
	t.set_stylebox("normal", "SectionHeader", empty(2, 4))
	t.set_stylebox("hover", "SectionHeader", empty(2, 4))
	t.set_stylebox("pressed", "SectionHeader", empty(2, 4))
	t.set_stylebox("hover_pressed", "SectionHeader", empty(2, 4))
	t.set_stylebox("focus", "SectionHeader", empty())
	t.set_type_variation("DimLabel", "Label")
	t.set_color("font_color", "DimLabel", dim)
	t.set_font_size("font_size", "DimLabel", FONT_SMALL)
	t.set_type_variation("SmallLabel", "Label")
	t.set_color("font_color", "SmallLabel", dim)
	t.set_font_size("font_size", "SmallLabel", FONT_MIN)
	t.set_type_variation("TitleLabel", "Label")
	var title_font := FontVariation.new()
	title_font.base_font = ThemeDB.fallback_font
	title_font.variation_embolden = 0.6
	t.set_font("font", "TitleLabel", title_font)
	t.set_font("font", "SectionHeader", title_font)
	t.set_type_variation("HeaderPanel", "PanelContainer")
	var hp := box(c["header"], Color(0, 0, 0, 0), 0, 6, 2)
	hp.border_color = c["border"]
	hp.border_width_bottom = 1
	t.set_stylebox("panel", "HeaderPanel", hp)

	# panels and windows
	t.set_stylebox("panel", "Panel", box(c["panel"], Color(0, 0, 0, 0), 0, 0, 0))
	t.set_stylebox("panel", "PanelContainer", box(c["panel"], Color(0, 0, 0, 0), 0, 0, 0))
	t.set_stylebox("panel", "PopupPanel", box(c["header"], c["border"], RADIUS, 8, 8))
	t.set_stylebox("panel", "PopupDialog", box(c["panel"], c["border"], 0, 8, 8))
	t.set_stylebox("panel", "AcceptDialog", box(c["panel"], Color(0, 0, 0, 0), 0, 10, 10))
	t.set_stylebox("embedded_border", "Window", box(c["panel"], c["border"], RADIUS, 4, 4))
	t.set_color("title_color", "Window", text)
	t.set_stylebox("panel", "TooltipPanel", box(c["header"], c["border"], RADIUS, 8, 5))
	t.set_color("font_color", "TooltipLabel", text)
	t.set_font_size("font_size", "TooltipLabel", FONT_SMALL)
	t.set_stylebox("panel", "ScrollContainer", empty())
	t.set_stylebox("separator", "HSeparator", line(c["border"]))
	t.set_stylebox("separator", "VSeparator", line(c["border"], 1, true))
	t.set_constant("separation", "HSeparator", 9)
	t.set_constant("separation", "VSeparator", 9)
	t.set_constant("separation", "HSplitContainer", 4)
	t.set_constant("separation", "VSplitContainer", 4)
	t.set_constant("separation", "HBoxContainer", 4)
	t.set_constant("separation", "VBoxContainer", 4)

	# popup menus (the menu bar, ▾ menus, context menus)
	t.set_stylebox("panel", "PopupMenu", box(c["header"], c["border"], RADIUS, 4, 4))
	t.set_stylebox("hover", "PopupMenu", box(accent_bg, Color(0, 0, 0, 0), 3, 6, 2))
	t.set_stylebox("separator", "PopupMenu", line(c["border"]))
	t.set_stylebox("labeled_separator_left", "PopupMenu", line(c["border"]))
	t.set_stylebox("labeled_separator_right", "PopupMenu", line(c["border"]))
	t.set_color("font_color", "PopupMenu", text)
	t.set_color("font_hover_color", "PopupMenu", Color.WHITE)
	t.set_color("font_disabled_color", "PopupMenu", faint)
	t.set_color("font_accelerator_color", "PopupMenu", dim)
	t.set_color("font_separator_color", "PopupMenu", dim)
	t.set_constant("v_separation", "PopupMenu", 6)
	t.set_constant("h_separation", "PopupMenu", 8)
	t.set_constant("item_start_padding", "PopupMenu", 8)
	t.set_constant("item_end_padding", "PopupMenu", 8)

	# text fields
	for ty: String in ["LineEdit", "TextEdit", "CodeEdit"]:
		t.set_stylebox("normal", ty, box(c["input"], c["border"], RADIUS, 6, 3))
		t.set_stylebox("focus", ty, box(c["input"], accent, RADIUS, 6, 3))
		t.set_stylebox("read_only", ty, box(Color(c["input"], 0.6), Color(c["border"], 0.6), RADIUS, 6, 3))
		t.set_color("font_color", ty, text)
		t.set_color("font_placeholder_color", ty, faint)
		t.set_color("font_uneditable_color", ty, dim)
		t.set_color("font_readonly_color", ty, dim)
		t.set_color("caret_color", ty, text)
		t.set_color("selection_color", ty, accent_bg)
		t.set_color("font_selected_color", ty, Color.WHITE)

	# tabs (dock tab strips until UI-1b's DockTabStrip)
	for ty: String in ["TabContainer", "TabBar"]:
		t.set_stylebox("tab_selected", ty, _tab(c["panel"], accent))
		t.set_stylebox("tab_unselected", ty, _tab(c["header"], Color(0, 0, 0, 0)))
		t.set_stylebox("tab_hovered", ty, _tab(c["hover"], Color(0, 0, 0, 0)))
		t.set_stylebox("tab_disabled", ty, _tab(c["header"], Color(0, 0, 0, 0)))
		t.set_stylebox("tab_focus", ty, empty())
		t.set_color("font_selected_color", ty, Color.WHITE)
		t.set_color("font_unselected_color", ty, dim)
		t.set_color("font_hovered_color", ty, text)
		t.set_color("font_disabled_color", ty, faint)
	t.set_stylebox("panel", "TabContainer", box(c["panel"], Color(0, 0, 0, 0), 0, 6, 6))
	t.set_stylebox("tabbar_background", "TabContainer", box(c["header"], Color(0, 0, 0, 0), 0, 0, 0))

	# trees and lists
	for ty: String in ["Tree", "ItemList"]:
		t.set_stylebox("panel", ty, box(c["panel"], Color(0, 0, 0, 0), 0, 4, 4))
		t.set_stylebox("focus", ty, empty())
		t.set_stylebox("selected", ty, box(accent_bg, Color(0, 0, 0, 0), 3, 4, 1))
		t.set_stylebox("selected_focus", ty, box(Color(accent, 0.36), Color(0, 0, 0, 0), 3, 4, 1))
		t.set_stylebox("cursor", ty, empty())
		t.set_stylebox("cursor_unfocused", ty, empty())
		t.set_stylebox("hovered", ty, box(Color(c["hover"], 0.7), Color(0, 0, 0, 0), 3, 4, 1))
		t.set_color("font_color", ty, text)
		t.set_color("font_selected_color", ty, Color.WHITE)
		t.set_color("guide_color", ty, Color(c["border"], 0.6))
	t.set_stylebox("title_button_normal", "Tree", box(c["header"], Color(0, 0, 0, 0), 0, 4, 2))
	t.set_stylebox("title_button_hover", "Tree", box(c["hover"], Color(0, 0, 0, 0), 0, 4, 2))
	t.set_stylebox("title_button_pressed", "Tree", box(c["hover"], Color(0, 0, 0, 0), 0, 4, 2))
	t.set_color("relationship_line_color", "Tree", Color(c["border"], 0.8))
	t.set_constant("v_separation", "Tree", 2)
	t.set_constant("v_separation", "ItemList", 2)

	# sliders, progress, scroll bars
	t.set_stylebox("slider", "HSlider", box(c["input"], c["border"], 2, 0, 2))
	t.set_stylebox("grabber_area", "HSlider", box(Color(accent, 0.75), Color(0, 0, 0, 0), 2, 0, 2))
	t.set_stylebox("grabber_area_highlight", "HSlider", box(accent, Color(0, 0, 0, 0), 2, 0, 2))
	t.set_stylebox("background", "ProgressBar", box(c["input"], c["border"], RADIUS, 0, 0))
	t.set_stylebox("fill", "ProgressBar", box(accent, Color(0, 0, 0, 0), RADIUS, 0, 0))
	t.set_color("font_color", "ProgressBar", text)
	for ty: String in ["VScrollBar", "HScrollBar"]:
		t.set_stylebox("scroll", ty, empty(4, 4))
		t.set_stylebox("scroll_focus", ty, empty(4, 4))
		t.set_stylebox("grabber", ty, box(Color(c["hover"]), Color(0, 0, 0, 0), 4, 4, 4))
		t.set_stylebox("grabber_highlight", ty, box(Color(c["faint"]), Color(0, 0, 0, 0), 4, 4, 4))
		t.set_stylebox("grabber_pressed", ty, box(Color(c["dim"], 0.6), Color(0, 0, 0, 0), 4, 4, 4))
	return t


static func _tab(bg: Color, top: Color) -> StyleBoxFlat:
	var sb := box(bg, Color(0, 0, 0, 0), 0, 10, 4)
	sb.corner_radius_top_left = RADIUS
	sb.corner_radius_top_right = RADIUS
	if top.a > 0.0:
		sb.border_color = top
		sb.border_width_top = 2
	return sb
