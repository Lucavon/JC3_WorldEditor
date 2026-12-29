class_name Shell
extends VBoxContainer
## The editor's frame (A2; UI-1a/1b: docs/work-plans/ui-redesign.md §4). From the top: the menu bar, the main toolbar (an OverflowBar), a
## notice line, three columns (the mode panel | the centre | the right docks), the drawer (Output today), the status bar in three parts.
## The centre is the viewport header (an OverflowBar of view items), the tool palette strip on the map's left edge, the map, and under the
## map the drawer (Problems | Output, closed by default, resizable; UI-2). Messages (ctx.messages) are shown by the MessageCenter.
## Features never add nodes to this layout themselves; they register:
##   add_tab(slot, id, title, control, action, wrap, icon)  a panel in a dock slot ("mode", "right_top", "right_bottom", "drawer";
##                                                     the old names "left" and "bottom" still work); slots show a DockTabStrip
##   menus.add_item(path, text, cb, action)            a menu entry (ShellMenus)
##   bind_action(id, cb, opts) / add_action_item(...)  an action (ctx.actions: label, available() reason, checked()) and the menu /
##   add_action_button(...) / add_toolbar_item(...)    toolbar entries that run it; every surface shows the action's state and reason
##   add_view_item(group, action, icon, priority, visible_if) / add_view_control(...)   the viewport header ("left" / "right")
##   add_centre_view(id, control) / show_centre(id)     another view of the centre (UI-8b: the Game view next to the map; side by side)
##   add_page(id, control, opts) / show_centre(id) / close_page()   a centre view that takes the whole frame (the project list): the panels, the
##                                                      viewport header and the palette are away meanwhile, and so are the commands of the map
##   set_live(on)                                      the 2 px live line under the toolbar while a game is connected (UI-8b)
##   add_palette_item(action, icon, mode)              the tool palette strip (UI-4: the items of the current mode, ctx.modes)
##   set_tab_modes(id, modes)                          a mode-panel tab that only belongs to some modes (Assets: Objects; Tool: the brushes)
##   add_legend_provider(cb)                           rows of the Layers ▾ legend: cb() -> [[label, Color] or ["## title"]]
##   status_section("hints" | "message" | "state")     the three parts of the status bar
##   ctx.messages.post / set_problems / begin_job      messages, problems, long jobs (UI-2; `say()` is the legacy INFO shim)
## Slots without tabs are not shown. A slot with one tab shows no tab strip. The column widths are fixed (not content sized: tab contents
## scroll instead) and remembered in a user config file, so opening the model browser never widens a column. The mode panel collapses
## to a rail (T, view.mode_panel); Ctrl+Space (view.assets_drawer) opens it as a drawer over the map while collapsed.

signal tab_shown(id: String)
signal mode_panel_toggled(collapsed: bool)

const SLOTS := ["mode", "right_top", "right_bottom", "drawer"]
const SLOT_ALIASES := {"left": "mode", "bottom": "drawer"}  ## the A2 names, kept for callers and suites
const DEFAULT_LAYOUT_FILE := "user://editor_layout.cfg"
const DEFAULT_LEFT_W := 300
const DEFAULT_RIGHT_W := 320
const NARROW_RIGHT_W := 280  ## plan §8: the right dock's default below WIDE_W
const WIDE_W := 1400
const COMPACT_W := 1280  ## plan §8: below this (scaled pixels) the mode panel starts collapsed and the hints keep their first two
const MIN_COLUMN_W := 160
const RAIL_W := 44  ## the collapsed mode panel and the tool palette strip
const MIN_WINDOW := EditorTheme.MIN_WINDOW  ## plan §8: the smallest supported window (scaled pixels)
const LAYOUT_SETTLE_FRAMES := 3
const SETTLE_BUDGET := 90
const REFRESH_S := 0.25  ## how often toolbar buttons re-read their action's state (menus read it when they open)
const LAYERS_MENU := "@layers"  ## the Layers ▾ popover's menu path in ShellMenus
const DEFAULT_RIGHT_TOP := 0.45  ## Outliner share of the right column's height
const DEFAULT_DRAWER_H := 0.3  ## the drawer's share of the centre column's height (plan §4.9)

var ctx: EditorContext
var menus: ShellMenus
var menu_row: PanelContainer
var search: CommandSearch  ## UI-9: F3 / Ctrl+Shift+P, and the box at the menu bar's right end
var search_box: Button
var bar: OverflowBar  ## the main toolbar
var toolbar_row: PanelContainer
var live_line: ColorRect  ## UI-8b: 2 px, colour `live`, under the toolbar while a game is connected (plan §4.11)
var banner_row: HBoxContainer  ## a notice line under the toolbar (set_banner)
var banner_label: Label
var banner_button: Button
var _banner_action := Callable()
var view_header: PanelContainer  ## the viewport header strip
var header_bar: OverflowBar
var palette_strip: PanelContainer  ## the tool palette on the map's left edge
var palette: VBoxContainer
var layers_button: MenuButton  ## Layers ▾ in the viewport header
var status: Label  ## status bar, middle: the last message
var cursor_label: Label  ## status bar, right: the cursor readout
var hint_label: Label  ## status bar, left: the active tool's key hints
var status_row: PanelContainer
var message_center: MessageCenter  ## UI-2: status bar middle, toasts, progress cards, problem counts
var problems_panel: ProblemsPanel  ## UI-2: the drawer's Problems tab
## Where the column widths are kept; tests point this at a temp file before setup().
var layout_path := DEFAULT_LAYOUT_FILE

var _slots: Dictionary = {}  # slot -> TabContainer (its own tabs hidden: the pages)
var _boxes: Dictionary = {}  # slot -> VBoxContainer [DockTabStrip, TabContainer]
var _strips: Dictionary = {}  # slot -> DockTabStrip
var _tabs: Dictionary = {}  # id -> {slot, control, holder, title, action, icon}
var _hidden: Dictionary = {}  # slot -> true while the user hid it (e.g. the log)
var _action_items: Dictionary = {}  # action id -> {path, id}
var _action_buttons: Dictionary = {}  # action id -> [Button]
var _visible_if: Array = []  # [[Control, Callable]]: view items that exist only while their condition holds
var _legend_providers: Array = []
var _sections: Dictionary = {}  # "hints" | "message" | "state" -> HBoxContainer
var _split_left: HSplitContainer
var _split_right: HSplitContainer
var _right_col: VSplitContainer
var _centre_split: VSplitContainer  ## [the map row, the drawer]
var _centre_col: VBoxContainer  ## [viewport header, settings bar, centre split]
var _settings_holder: MarginContainer  ## around the settings bar, which decides its own visibility
var settings_bar: Control  ## UI-3 bar: the collapsed Tool panel under the viewport header (set_settings_bar)
var _drawer_close: Button
var _mode_col: HBoxContainer  ## [rail, the mode slot's box]
var _rail: VBoxContainer
var _drawer_panel: PanelContainer
var _centre_holder: Control
var _header_spacer: Control
var _centre_views: Dictionary = {}  ## UI-8b: id -> Control (the map is "map")
var _centre_current := "map"
var _pages: Dictionary = {}  ## the centre views that are pages: id -> {title, hints}
var _before_page := "map"  ## the centre view close_page goes back to
var _side_by_side := false
const SIDE_BY_SIDE_MIN := 1100.0  ## plan §4.11: map and game picture side by side only in a centre this wide
var _widths := {"left": DEFAULT_LEFT_W, "right": DEFAULT_RIGHT_W}
var _collapsed := false
var _drawer_open := false
var _right_top := DEFAULT_RIGHT_TOP
var _drawer_h := DEFAULT_DRAWER_H
var _settle := 0  ## frames the widths still have to be pushed towards `_widths`
var _budget := 0  ## upper bound of those frames
var _help: ShortcutsHelp
var _licenses: LicensesDialog
var _hint_base := ""
var _size_defaults := false  ## no saved layout yet: the first sized frame picks the defaults by the window's width (plan §8)
var _hint_providers: Array = []
var _first_hints: Array = []  ## the providers whose text goes in front of the tool's hints (add_hint_provider(cb, true))
var _refresh_t := 0.0
var _refresh_due := false


func setup(p_ctx: EditorContext) -> void:
	ctx = p_ctx
	ctx.shell = self
	if ctx.actions == null:
		ctx.actions = Actions.new(ctx.shortcuts)
	if ctx.messages == null:
		ctx.messages = Messages.new()
	if ctx.modes != null:
		ctx.modes.mode_changed.connect(apply_mode)
	if ctx.prefs != null:
		ctx.prefs.changed.connect(func(names: Array) -> void:
			if names.is_empty() or names.has("palette_names"):
				_apply_palette_names())
	ctx.actions.changed.connect(func() -> void: _refresh_due = true)
	ctx.actions.gate = _page_gate
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	add_theme_constant_override("separation", 0)
	if Engine.has_meta("jc3_layout_path"):  # drivers and tests start from their own (or no) saved layout
		layout_path = str(Engine.get_meta("jc3_layout_path"))
	_load_layout()
	_build()
	_settle = LAYOUT_SETTLE_FRAMES
	_budget = SETTLE_BUDGET
	bind_action("help.shortcuts", show_shortcuts)
	bind_action("help.licenses", show_licenses, {"label": "Licences...", "from_keys": false,
		"tooltip": "The licence of this editor, of the parts inside it and of the Godot engine it runs on",
		"keywords": ["license", "licenses", "licence", "copyright", "credits", "third-party", "about", "MIT", "legal"]})
	bind_action("view.mode_panel", toggle_mode_panel, {"label": "Mode panel", "icon": "panel_left",
		"tooltip": "Collapse the left panel to a rail (its tool settings go to a bar over the map) or open it again",
		"checked": func() -> bool: return not _collapsed})
	bind_action("view.assets_drawer", func() -> void: open_drawer("add"), {"label": "Assets drawer",
		"tooltip": "Open the Add panel over the map's left edge while the left panel is collapsed"})
	message_center = MessageCenter.new()
	message_center.name = "message_center"
	add_child(message_center)
	message_center.setup(self, ctx.messages, ctx.prefs)
	problems_panel = ProblemsPanel.new()
	problems_panel.setup(ctx.messages)
	problems_panel.fix_pressed.connect(message_center.run_fix)
	bind_action("build.show_problems", toggle_drawer_tab.bind("problems"), {"label": "Show Problems", "icon": "problems",
		"tooltip": "Show / hide the Problems: build issues, roads the build would refuse, water boxes in mid-air ...",
		"checked": func() -> bool: return is_slot_visible("drawer") and current_tab("drawer") == "problems"})
	add_tab("drawer", "problems", "Problems", problems_panel, "build.show_problems", false, "problems")
	set_slot_visible("drawer", false)
	message_center.refresh_counts()
	if _collapsed:
		set_mode_panel_collapsed.call_deferred(true)


func _strip(node_name: String, child: Control, parent: Node = self) -> PanelContainer:
	var p := PanelContainer.new()
	p.name = node_name
	p.theme_type_variation = "HeaderPanel"
	p.add_child(child)
	parent.add_child(p)
	return p


func _build() -> void:
	menus = ShellMenus.new()
	menus.name = "menus"
	menus.setup(ctx.shortcuts, ctx.actions)
	var mrow := HBoxContainer.new()
	mrow.name = "menu_bar"
	mrow.add_child(menus)
	var gap := Control.new()
	gap.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	gap.mouse_filter = Control.MOUSE_FILTER_IGNORE
	mrow.add_child(gap)
	search_box = Button.new()  # UI-9: looks like a field, opens the command search (mockups 07 / 08)
	search_box.name = "search_box"
	search_box.icon = EditorIcons.icon("search", EditorIcons.SIZE_SMALL)
	search_box.alignment = HORIZONTAL_ALIGNMENT_LEFT
	search_box.custom_minimum_size.x = 220
	search_box.focus_mode = Control.FOCUS_NONE
	search_box.add_theme_stylebox_override("normal", EditorTheme.box(EditorTheme.color("bg"), EditorTheme.color("border"), 4, 8.0, 2.0))
	search_box.add_theme_stylebox_override("hover", EditorTheme.box(EditorTheme.color("bg"), EditorTheme.color("dim"), 4, 8.0, 2.0))
	search_box.add_theme_color_override("font_color", EditorTheme.color("dim"))
	search_box.pressed.connect(func() -> void: run_action("help.search"))
	mrow.add_child(search_box)
	menu_row = _strip("menu_row", mrow)
	search = CommandSearch.new()
	search_box.add_child(search)  # (the theme reaches a popup through its Control parent)
	search.setup(ctx.actions, menus)
	bind_action("help.search", search.open, {"label": "Search actions...", "icon": "search",
		"tooltip": "Every command, panel, mode and tool by its name or a keyword", "keywords": ["command", "palette", "find", "find action"]})
	add_action_item("Help", "Search actions...", "help.search")
	search_box.text = "Search actions  %s" % ctx.shortcuts.first_key("help.search")
	search_box.tooltip_text = ctx.actions.tooltip("help.search")

	bar = OverflowBar.new()
	bar.name = "toolbar"
	bar.actions = ctx.actions
	bar.custom_minimum_size.y = 32
	toolbar_row = _strip("toolbar_row", bar)
	live_line = ColorRect.new()
	live_line.name = "live_line"
	live_line.color = EditorTheme.color("live")
	live_line.custom_minimum_size.y = 2
	live_line.mouse_filter = Control.MOUSE_FILTER_IGNORE
	live_line.visible = false
	add_child(live_line)

	banner_row = HBoxContainer.new()
	banner_row.name = "banner_row"
	banner_row.visible = false
	add_child(banner_row)
	var lock := TextureRect.new()
	lock.texture = EditorIcons.icon("lock", EditorIcons.SIZE_SMALL, EditorTheme.color("warn"))
	lock.stretch_mode = TextureRect.STRETCH_KEEP_CENTERED
	banner_row.add_child(lock)
	banner_label = Label.new()
	banner_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	banner_label.clip_text = true
	banner_label.add_theme_color_override("font_color", EditorTheme.color("warn"))
	banner_row.add_child(banner_label)
	banner_button = Button.new()
	banner_button.pressed.connect(func() -> void:
		if _banner_action.is_valid():
			_banner_action.call())
	banner_row.add_child(banner_button)

	_split_left = HSplitContainer.new()
	_split_left.name = "columns"
	_split_left.size_flags_vertical = Control.SIZE_EXPAND_FILL
	add_child(_split_left)
	_mode_col = HBoxContainer.new()
	_mode_col.name = "mode_column"
	_mode_col.add_theme_constant_override("separation", 0)
	_split_left.add_child(_mode_col)
	_rail = VBoxContainer.new()
	_rail.name = "rail"
	_rail.custom_minimum_size.x = RAIL_W
	_rail.visible = false
	_mode_col.add_child(_rail)
	_new_slot("mode", _mode_col)
	_split_right = HSplitContainer.new()
	_split_right.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_split_left.add_child(_split_right)
	var centre_col := VBoxContainer.new()
	centre_col.name = "centre_column"
	centre_col.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	centre_col.add_theme_constant_override("separation", 0)
	_split_right.add_child(centre_col)
	header_bar = OverflowBar.new()
	header_bar.name = "view_header_bar"
	header_bar.actions = ctx.actions
	header_bar.custom_minimum_size.y = 28
	view_header = _strip("view_header", header_bar, centre_col)
	_header_spacer = header_bar.add_spacer()
	_centre_col = centre_col
	_settings_holder = MarginContainer.new()
	_settings_holder.name = "settings_holder"
	centre_col.add_child(_settings_holder)
	_centre_split = VSplitContainer.new()
	_centre_split.name = "centre_split"
	_centre_split.size_flags_vertical = Control.SIZE_EXPAND_FILL
	centre_col.add_child(_centre_split)
	var centre_row := HBoxContainer.new()
	centre_row.name = "centre_row"
	centre_row.size_flags_vertical = Control.SIZE_EXPAND_FILL
	centre_row.size_flags_stretch_ratio = 1.0 - _drawer_h
	centre_row.add_theme_constant_override("separation", 0)
	_centre_split.add_child(centre_row)
	palette = VBoxContainer.new()
	palette.name = "palette"
	palette.custom_minimum_size.x = RAIL_W - 8
	palette.add_theme_constant_override("separation", 2)
	palette_strip = _strip("palette_strip", palette, centre_row)
	palette_strip.visible = false  # shown once a tool registers
	_centre_holder = Control.new()
	_centre_holder.name = "centre"
	_centre_holder.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_centre_holder.clip_contents = true
	_centre_holder.resized.connect(_layout_centre)
	centre_row.add_child(_centre_holder)
	_drawer_panel = PanelContainer.new()
	_drawer_panel.name = "assets_drawer"
	_drawer_panel.visible = false
	_drawer_panel.z_index = 10
	_drawer_panel.set_anchors_preset(Control.PRESET_LEFT_WIDE)
	var dsb := EditorTheme.box(EditorTheme.color("panel"), EditorTheme.color("border"), 0, 0, 0)
	dsb.shadow_color = EditorTheme.color("bg", 0.6)
	dsb.shadow_size = 8
	_drawer_panel.add_theme_stylebox_override("panel", dsb)
	_right_col = VSplitContainer.new()
	_right_col.name = "right"
	_split_right.add_child(_right_col)
	_new_slot("right_top", _right_col)
	_new_slot("right_bottom", _right_col)
	(_boxes["right_top"] as Control).size_flags_stretch_ratio = _right_top
	(_boxes["right_bottom"] as Control).size_flags_stretch_ratio = 1.0 - _right_top
	_new_slot("drawer", _centre_split)
	(_boxes["drawer"] as Control).size_flags_stretch_ratio = _drawer_h
	(_boxes["drawer"] as Control).custom_minimum_size.y = 120
	_drawer_close = Button.new()
	_drawer_close.name = "drawer_close"
	_drawer_close.theme_type_variation = "FlatButton"
	_drawer_close.icon = EditorIcons.icon("arrow_down", EditorIcons.SIZE_SMALL)
	_drawer_close.tooltip_text = "Close the drawer (Esc); nothing in it is lost"
	_drawer_close.focus_mode = Control.FOCUS_NONE
	_drawer_close.pressed.connect(close_bottom_drawer)
	var dstrip: DockTabStrip = _strips["drawer"]
	var dbox: Control = _boxes["drawer"]
	var dhead := HBoxContainer.new()
	dhead.name = "drawer_head"
	dbox.add_child(dhead)
	dbox.move_child(dhead, 0)
	dbox.remove_child(dstrip)
	dstrip.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	dhead.add_child(dstrip)
	dhead.add_child(_drawer_close)
	for sp: SplitContainer in [_split_left, _split_right, _right_col, _centre_split]:
		sp.drag_ended.connect(_on_drag_ended)

	layers_button = MenuButton.new()
	layers_button.text = "Layers"
	layers_button.icon = EditorIcons.icon("layers", EditorIcons.SIZE_SMALL)
	layers_button.flat = true
	layers_button.tooltip_text = "Backdrop, map layers, legend, detail map"
	menus.register_popup(LAYERS_MENU, layers_button.get_popup())
	add_view_control("left", layers_button, 1)

	var sb := HBoxContainer.new()
	sb.add_theme_constant_override("separation", 12)
	status_row = _strip("status_row", sb)
	for id: String in ["hints", "message", "state"]:
		var sec := HBoxContainer.new()
		sec.name = id
		sec.add_theme_constant_override("separation", 8)
		sb.add_child(sec)
		_sections[id] = sec
	(_sections["message"] as Control).size_flags_horizontal = Control.SIZE_EXPAND_FILL
	(_sections["hints"] as Control).size_flags_horizontal = Control.SIZE_EXPAND_FILL  # hints and message share the width (hints first to clip)
	(_sections["hints"] as Control).size_flags_stretch_ratio = 1.2
	hint_label = Label.new()
	hint_label.theme_type_variation = "SmallLabel"
	hint_label.clip_text = true
	hint_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	hint_label.custom_minimum_size.x = 120
	hint_label.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	_sections["hints"].add_child(hint_label)
	status = Label.new()
	status.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	status.clip_text = true
	status.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	status.add_theme_font_size_override("font_size", EditorTheme.FONT_SMALL)
	_sections["message"].add_child(status)
	cursor_label = Label.new()
	cursor_label.theme_type_variation = "SmallLabel"
	cursor_label.text = "X: -  Z: -"
	cursor_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	_sections["state"].add_child(cursor_label)
	for s: String in SLOTS:
		_refresh_slot(s)


## A slot = a box [DockTabStrip, TabContainer whose own tab row stays hidden] added to `parent`.
func _new_slot(slot: String, parent: Node) -> void:
	var box := VBoxContainer.new()
	box.name = slot + "_box"
	box.add_theme_constant_override("separation", 0)
	box.size_flags_vertical = Control.SIZE_EXPAND_FILL
	box.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	var strip := DockTabStrip.new()
	strip.name = slot + "_tabs"
	strip.visible = false
	strip.tab_selected.connect(func(i: int) -> void:
		var shown := shown_tab_ids(slot)
		if i < shown.size():
			show_tab(shown[i]))
	box.add_child(strip)
	var tc := TabContainer.new()
	tc.name = slot
	tc.clip_contents = true
	tc.tabs_visible = false
	tc.size_flags_vertical = Control.SIZE_EXPAND_FILL
	tc.tab_changed.connect(func(_i: int) -> void:
		strip.select(maxi(shown_tab_ids(slot).find(current_tab(slot)), 0))
		_note_current(tc))
	box.add_child(tc)
	if slot == "mode":
		box.custom_minimum_size.x = MIN_COLUMN_W
	elif slot.begins_with("right"):
		box.custom_minimum_size.x = MIN_COLUMN_W
	parent.add_child(box)
	_slots[slot] = tc
	_boxes[slot] = box
	_strips[slot] = strip


static func slot_name(slot: String) -> String:
	return SLOT_ALIASES.get(slot, slot)


# --- the centre --------------------------------------------------------------------------------

## Puts the map (or whatever fills the middle) between the columns.
func set_centre(c: Control) -> void:
	c.set_anchors_preset(Control.PRESET_FULL_RECT)
	_centre_holder.add_child(c)
	_centre_holder.move_child(c, 0)
	_centre_views["map"] = c


## UI-8b: another view of the centre (the Game view): hidden until show_centre(id).
func add_centre_view(id: String, c: Control) -> void:
	c.set_anchors_preset(Control.PRESET_FULL_RECT)
	c.visible = false
	_centre_holder.add_child(c)
	_centre_holder.move_child(c, mini(1, _centre_holder.get_child_count() - 1))
	_centre_views[id] = c


## Shows one centre view ("map" or an added one); unknown ids show the map.
func show_centre(id: String) -> void:
	if not _centre_views.has(id):
		id = "map"
	var was := page() != ""
	if _pages.has(id) and not was:
		_before_page = _centre_current
		close_drawer()
	_centre_current = id
	_layout_centre()
	if was != (page() != ""):
		_layout_page()
	ctx.actions.notify()


## A centre view that has nothing to show any more (the Game view without its game): the map takes its place, now or after the page.
func leave_centre(id: String) -> void:
	if _before_page == id:
		_before_page = "map"
	if _centre_current == id:
		show_centre("map")


func centre_view() -> String:
	return _centre_current


# --- pages: a centre view that takes the whole frame -------------------------------------------------

## Kinds of commands (the part of an id before the dot) that work while a page covers the map, and single ones besides them.
const PAGE_AREAS := ["file", "project", "help", "build", "game", "window"]
const PAGE_ACTIONS := ["edit.preferences", "edit.key_bindings", "view.map_view", "view.game_view", "view.3d_view", "view.reset_layout"]


## opts: title (for "Close <title> first"), hints (Callable () -> String: the status bar's left part).
func add_page(id: String, c: Control, opts: Dictionary = {}) -> void:
	add_centre_view(id, c)
	_pages[id] = {"title": str(opts.get("title", id)), "hints": opts.get("hints", func() -> String: return "")}


## The page shown now ("" = none).
func page() -> String:
	return _centre_current if _pages.has(_centre_current) else ""


## Back to what the centre showed before the page.
func close_page() -> void:
	if page() != "":
		show_centre(_before_page if not _pages.has(_before_page) else "map")


## What surrounds the map is there only without a page. The columns keep their widths, the bars their own idea of whether they show.
func _layout_page() -> void:
	var free := page() == ""
	_mode_col.visible = free
	view_header.visible = free
	_settings_holder.visible = free
	palette_strip.visible = free and palette.get_child_count() > 0
	_layout_right()
	refresh_hints()
	if free:  # the window may have another size than when the columns went away
		_settle = LAYOUT_SETTLE_FRAMES
		_budget = SETTLE_BUDGET


func _layout_right() -> void:
	_right_col.visible = page() == "" and ((_boxes["right_top"] as Control).visible or (_boxes["right_bottom"] as Control).visible)


func _page_gate(id: String) -> String:
	if page() == "" or PAGE_AREAS.has(id.get_slice(".", 0)) or PAGE_ACTIONS.has(id):
		return ""
	return "Works on the map: close %s first (Esc)" % _pages[page()]["title"]


## Map and the other view side by side (only while the centre is at least SIDE_BY_SIDE_MIN wide; otherwise one at a time).
func set_side_by_side(on: bool) -> void:
	_side_by_side = on
	_layout_centre()
	ctx.actions.notify()


## The user's choice (View > Side by side), whether or not the centre is wide enough now.
func side_by_side_wanted() -> bool:
	return _side_by_side


func is_side_by_side() -> bool:
	return _side_by_side and _centre_current != "map" and page() == "" and can_side_by_side()


func can_side_by_side() -> bool:
	return _centre_holder.size.x >= SIDE_BY_SIDE_MIN


func _layout_centre() -> void:
	var both := is_side_by_side()
	for id: String in _centre_views:
		var c: Control = _centre_views[id]
		if not is_instance_valid(c):
			continue
		var shown := id == _centre_current or (both and id == "map")
		c.visible = shown
		c.anchor_left = 0.5 if both and id != "map" else 0.0
		c.anchor_right = 0.5 if both and id == "map" else 1.0
		c.offset_left = 0.0
		c.offset_right = 0.0


## UI-8b: the 2 px live line under the toolbar (a game is connected).
func set_live(on: bool) -> void:
	live_line.visible = on


## A view item in the viewport header (plan §4.5): a flat icon button that runs `action` (pressed while its action is checked).
## `group` "left" (before the gap) or "right"; `visible_if` (optional) decides when it exists (e.g. only while the game is connected).
func add_view_item(group: String, action: String, icon: String, priority: int = 5, visible_if: Callable = Callable()) -> Button:
	var b := Button.new()
	b.theme_type_variation = "FlatButton"
	b.icon = EditorIcons.icon(icon, EditorIcons.SIZE)
	b.focus_mode = Control.FOCUS_NONE
	b.pressed.connect(run_action.bind(action))
	add_view_control(group, b, priority, action, visible_if)
	if not _action_buttons.has(action):
		_action_buttons[action] = []
	(_action_buttons[action] as Array).append(b)
	_refresh_button(b, action)
	return b


## Any control into the viewport header (a ▾ menu, a label).
func add_view_control(group: String, c: Control, priority: int = 5, action: String = "", visible_if: Callable = Callable()) -> Control:
	header_bar.add_item(c, priority, action)
	header_bar.move_child(c, _header_spacer.get_index() if group == "left" else header_bar.get_child_count() - 1)
	if visible_if.is_valid():
		_visible_if.append([c, visible_if])
		c.visible = bool(visible_if.call())
	return c


## A tool in the palette strip on the map's left edge: a toggle icon that runs `action`, pressed while the action is checked (the active
## tool), greyed with the reason when it is not available. Tooltip "Name (key) — help" from the action.
func add_palette_item(action: String, icon: String, mode: String = "") -> Button:
	var b := Button.new()
	b.theme_type_variation = "ToolButton"
	b.icon = EditorIcons.icon(icon, EditorIcons.SIZE)
	b.toggle_mode = true
	b.focus_mode = Control.FOCUS_NONE
	b.custom_minimum_size = Vector2(RAIL_W - 10, RAIL_W - 12)
	b.icon_alignment = HORIZONTAL_ALIGNMENT_CENTER
	b.set_meta("action", action)
	b.set_meta("mode", mode)
	b.visible = mode == "" or ctx.modes == null or ctx.modes.current == mode
	var dot := Label.new()  # UI-4: the tool holds pending work (a stamp ghost)
	dot.name = "pending"
	dot.text = "●"
	dot.theme_type_variation = "SmallLabel"
	dot.add_theme_color_override("font_color", EditorTheme.color("warn"))
	dot.set_anchors_preset(Control.PRESET_TOP_RIGHT)
	dot.offset_left = -12.0
	dot.offset_top = -4.0
	dot.mouse_filter = Control.MOUSE_FILTER_IGNORE
	dot.visible = false
	b.add_child(dot)
	b.pressed.connect(func() -> void:
		run_action(action)
		_refresh_button(b, action))
	palette.add_child(b)
	palette_strip.visible = page() == ""
	_apply_palette_names()
	if not _action_buttons.has(action):
		_action_buttons[action] = []
	(_action_buttons[action] as Array).append(b)
	_refresh_button(b, action)
	return b


## The action ids of the palette items of a mode (in palette order; "" = the items shown in every mode).
func palette_actions(mode: String) -> Array:
	var out: Array = []
	for b in palette.get_children():
		if str(b.get_meta("mode", "")) == mode:
			out.append(str(b.get_meta("action", "")))
	return out


## UI-4: the mode changed: the palette lists its tools, the mode panel its tabs.
func apply_mode(mode: String) -> void:
	for b in palette.get_children():
		var m := str(b.get_meta("mode", ""))
		(b as Control).visible = m == "" or m == mode
	for id: String in _tabs:
		var modes: Array = _tabs[id].get("modes", [])
		if not modes.is_empty():
			_set_mode_hidden(id, not modes.has(mode))
	_rebuild_rail()
	refresh_surfaces()


## A mode-panel tab that belongs only to these modes (hidden in the others; showing it switches to its first mode).
func set_tab_modes(id: String, modes: Array) -> void:
	if not _tabs.has(id):
		return
	_tabs[id]["modes"] = modes.duplicate()
	if ctx.modes != null:
		_set_mode_hidden(id, not modes.has(ctx.modes.current))


func _set_mode_hidden(id: String, hidden: bool) -> void:
	if bool(_tabs[id].get("mode_hidden", false)) == hidden:
		return
	_tabs[id]["mode_hidden"] = hidden
	var slot: String = _tabs[id]["slot"]
	var tc: TabContainer = _slots[slot]
	tc.set_tab_hidden(tc.get_tab_idx_from_control(_tabs[id]["holder"]), is_tab_hidden(id))
	(_strips[slot] as DockTabStrip).set_tabs([], 0)
	_keep_current_shown(slot)
	_refresh_slot(slot)


## Edit > Preferences > "Show tool names": the palette gets labels (about 118 px wide).
func _apply_palette_names() -> void:
	var on := ctx.prefs != null and bool(ctx.prefs.get_value("palette_names"))
	palette.custom_minimum_size.x = 110.0 if on else RAIL_W - 8
	for b in palette.get_children():
		var bt := b as Button
		bt.text = ctx.actions.label(str(bt.get_meta("action", ""))) if on else ""
		bt.alignment = HORIZONTAL_ALIGNMENT_LEFT if on else HORIZONTAL_ALIGNMENT_CENTER
		bt.icon_alignment = HORIZONTAL_ALIGNMENT_LEFT if on else HORIZONTAL_ALIGNMENT_CENTER


## Rows of the Layers ▾ legend: `cb()` returns [[label, Color], ...]; a row ["## Title"] starts a titled group. Asked each time it opens.
func add_legend_provider(cb: Callable) -> void:
	_legend_providers.append(cb)


## Adds the Legend submenu to Layers ▾ at this point of the menu (the wiring calls it after the layer switches).
func add_layers_legend() -> void:
	if menus.has_menu(LAYERS_MENU + "/Legend"):
		return
	var legend := menus.popup(LAYERS_MENU + "/Legend")
	legend.about_to_popup.connect(_fill_legend.bind(legend))


func _fill_legend(pm: PopupMenu) -> void:
	pm.clear()
	for cb: Callable in _legend_providers:
		if not cb.is_valid():
			continue
		for row: Array in cb.call():
			if row.size() == 1 and str(row[0]).begins_with("## "):
				pm.add_separator(str(row[0]).substr(3))
				continue
			pm.add_icon_item(_swatch(row[1]), str(row[0]))
			pm.set_item_disabled(pm.item_count - 1, true)
	if pm.item_count == 0:
		pm.add_item("Nothing on the map needs a legend now")
		pm.set_item_disabled(0, true)


static func _swatch(c: Color) -> Texture2D:
	var img := Image.create(14, 14, false, Image.FORMAT_RGBA8)
	img.fill(Color(c, 1.0))
	return ImageTexture.create_from_image(img)


# --- the mode panel: rail and drawer ---------------------------------------------------------------

func is_mode_panel_collapsed() -> bool:
	return _collapsed


func toggle_mode_panel() -> void:
	set_mode_panel_collapsed(not _collapsed)


## Collapses the mode panel to the 44 px rail (or opens it again). Remembered with the layout.
func set_mode_panel_collapsed(on: bool) -> void:
	if _drawer_open:
		close_drawer()
	_collapsed = on
	_rail.visible = on
	(_boxes["mode"] as Control).visible = not on and (_slots["mode"] as TabContainer).get_tab_count() > 0 and not _hidden.has("mode")
	_split_left.collapsed = on
	_mode_col.custom_minimum_size.x = RAIL_W if on else 0
	_rebuild_rail()
	if not on:
		set_dock_width("left", int(_widths["left"]))
	save_layout()
	mode_panel_toggled.emit(on)
	refresh_surfaces()


func _rebuild_rail() -> void:
	for c in _rail.get_children():
		_rail.remove_child(c)
		c.queue_free()
	if not _collapsed:
		return
	var open := Button.new()
	open.theme_type_variation = "ToolButton"
	open.icon = EditorIcons.icon("panel_left")
	open.tooltip_text = ctx.actions.tooltip("view.mode_panel")
	open.pressed.connect(func() -> void: set_mode_panel_collapsed(false))
	_rail.add_child(open)
	_rail.add_child(HSeparator.new())
	for id: String in shown_tab_ids("mode"):
		var b := Button.new()
		b.theme_type_variation = "ToolButton"
		b.icon = EditorIcons.icon(str(_tabs[id]["icon"]))
		b.tooltip_text = str(_tabs[id]["title"]) + " (opens over the map; Esc closes)"
		b.pressed.connect(open_drawer.bind(id))
		_rail.add_child(b)


func is_drawer_open() -> bool:
	return _drawer_open


## Shows a mode-slot tab over the map's left edge while the panel is collapsed (UE's Content Drawer); with the panel open it just shows
## the tab. Esc or a click on the map closes it.
func open_drawer(id: String) -> void:
	if not _collapsed:
		show_tab(id)
		return
	var box: Control = _boxes["mode"]
	if not _drawer_open:
		_mode_col.remove_child(box)
		_drawer_panel.add_child(box)
		if _drawer_panel.get_parent() == null:
			_centre_holder.add_child(_drawer_panel)
		_drawer_panel.offset_right = float(_widths["left"])
		box.visible = true
		_drawer_panel.visible = true
		_drawer_open = true
	show_tab(id)


func close_drawer() -> void:
	if not _drawer_open:
		return
	var box: Control = _boxes["mode"]
	_drawer_panel.remove_child(box)
	_mode_col.add_child(box)
	_drawer_panel.visible = false
	_drawer_open = false
	box.visible = not _collapsed


func _input(event: InputEvent) -> void:
	if event is InputEventKey and event.pressed and event.keycode == KEY_ESCAPE and is_slot_visible("drawer"):
		var f := get_viewport().gui_get_focus_owner()
		if f != null and (_boxes["drawer"] as Control).is_ancestor_of(f):
			close_bottom_drawer()
			get_viewport().set_input_as_handled()
			return
	if not _drawer_open:
		return
	if event is InputEventKey and event.pressed and event.keycode == KEY_ESCAPE:
		close_drawer()
		get_viewport().set_input_as_handled()
	elif event is InputEventMouseButton and event.pressed and not _drawer_panel.get_global_rect().has_point(event.position) \
			and _centre_holder.get_global_rect().has_point(event.position):
		close_drawer()


# --- the status bar ------------------------------------------------------------------------------

## A part of the status bar: "hints" (left: the tool's keys), "message" (middle: last message, tool status, running job), "state" (right:
## cursor readout, snap, problem counts). Features add their small controls into it.
func status_section(id: String) -> HBoxContainer:
	return _sections.get(id)


## The left part: the active tool's key hints ("Drag flatten · Alt+click pick height · Esc cancel").
func set_hints(text: String) -> void:
	_hint_base = text
	if page() != "":
		hint_label.text = str((_pages[page()]["hints"] as Callable).call())
		hint_label.tooltip_text = hint_label.text
		return
	var shown := text
	if size.x > 0.0 and size.x < COMPACT_W:  # plan §8: a narrow window keeps the first two hints
		shown = " · ".join(Array(text.split(" · ")).slice(0, 2))
	var parts: Array = [shown] if shown != "" else []
	for cb: Callable in _hint_providers:
		if cb.is_valid():
			var extra := str(cb.call())
			if extra != "":
				if _first_hints.has(cb):  # (what you do NOW, e.g. sculpting in the game: ahead of the map tool's keys, which the narrow bar would cut)
					parts.push_front(extra)
				else:
					parts.append(extra)
	hint_label.text = " · ".join(parts)
	hint_label.tooltip_text = hint_label.text


## Plan §8: the defaults of a first start by the width in scaled pixels: below COMPACT_W the mode panel starts collapsed (rail + settings
## bar; Ctrl+Space opens Assets as a drawer), below WIDE_W the right dock is NARROW_RIGHT_W wide. A saved layout wins over both.
func apply_size_defaults(w: float) -> void:
	if w < WIDE_W:
		set_dock_width("right", NARROW_RIGHT_W)
	if w < COMPACT_W and not _collapsed:
		set_mode_panel_collapsed(true)
	refresh_hints()


## UI-8b: a Callable () -> String whose text follows the tool's hints ("Tab game view" while a game is connected); refresh_hints() after
## its state changed.
func add_hint_provider(cb: Callable, first := false) -> void:
	_hint_providers.append(cb)
	if first:
		_first_hints.append(cb)
	refresh_hints()


func refresh_hints() -> void:
	set_hints(_hint_base)


# --- dock tabs -----------------------------------------------------------------------------------

## Registers a panel as a tab of a dock slot. `action` = a Shortcuts action id that shows the tab (its row must exist in the
## table; the key is shown in the Window menu). `wrap` puts the control in a ScrollContainer so its own minimum size can never
## widen the column (leave it for panels with their own scrolling, like the log). `icon` = its tab's icon when the strip is narrow.
func add_tab(slot: String, id: String, title: String, control: Control, action: String = "", wrap: bool = true, icon: String = "panels") -> void:
	slot = slot_name(slot)
	if not _slots.has(slot):
		push_error("Shell.add_tab: unknown slot %s" % slot)
		return
	if _tabs.has(id):
		push_error("Shell.add_tab: duplicate tab id %s" % id)
		return
	var holder: Control = control
	if wrap:
		var sc := ScrollContainer.new()
		sc.name = id
		sc.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_AUTO  # (plan §7: panels are built not to need it; DISABLED would let a wide row widen the column)
		sc.vertical_scroll_mode = ScrollContainer.SCROLL_MODE_AUTO
		control.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		control.size_flags_vertical = Control.SIZE_EXPAND_FILL
		sc.add_child(control)
		holder = sc
	else:
		holder.name = id
	var tc: TabContainer = _slots[slot]
	tc.add_child(holder)
	tc.set_tab_title(tc.get_tab_count() - 1, title)
	_tabs[id] = {"slot": slot, "control": control, "holder": holder, "title": title, "action": action, "icon": icon}
	var act := action if action != "" else "window." + id
	if action != "" and (ctx.shortcuts == null or not ctx.shortcuts.has_action(action)):
		push_warning("Shell.add_tab: action %s is not in the shortcut table" % action)
	if not ctx.actions.has_handler(act):
		ctx.actions.define(act, title, show_tab.bind(id), {"tooltip": "Show the %s panel" % title, "icon": icon})
	add_action_item("Window", title, act)
	_refresh_slot(slot)
	if slot == "mode":
		_rebuild_rail()


func has_tab(id: String) -> bool:
	return _tabs.has(id)


## Ids of the tabs in a slot, in tab order.
func tab_ids(slot: String) -> Array:
	var out: Array = []
	var tc: TabContainer = _slots[slot_name(slot)]
	for i in tc.get_tab_count():
		for id: String in _tabs:
			if _tabs[id]["holder"] == tc.get_tab_control(i):
				out.append(id)
	return out


## The control a tab was registered with (not its scroll wrapper).
func tab_control(id: String) -> Control:
	return _tabs[id]["control"] if _tabs.has(id) else null


## The id of the tab showing in a slot ("" = none).
func current_tab(slot: String) -> String:
	var tc: TabContainer = _slots[slot_name(slot)]
	var h := tc.get_current_tab_control()
	for id: String in _tabs:
		if _tabs[id]["holder"] == h:
			return id
	return ""


## Brings a tab to the front (and shows its slot if the user hid it).
func show_tab(id: String) -> void:
	if not _tabs.has(id) or bool(_tabs[id].get("hidden", false)):
		return
	if bool(_tabs[id].get("mode_hidden", false)):  # a tab of another mode: go to its mode (Assets -> Objects)
		var modes: Array = _tabs[id].get("modes", [])
		if ctx.modes == null or modes.is_empty():
			return
		ctx.modes.set_mode(str(modes[0]))
	var t: Dictionary = _tabs[id]
	var tc: TabContainer = _slots[t["slot"]]
	_hidden.erase(t["slot"])
	tc.current_tab = tc.get_tab_idx_from_control(t["holder"])
	_refresh_slot(t["slot"])
	tab_shown.emit(id)


## The page container of a slot (its own tab row is hidden; the strip is tab_strip()).
func slot_node(slot: String) -> TabContainer:
	return _slots[slot_name(slot)]


## The DockTabStrip of a slot (shown when the slot has two or more tabs).
func tab_strip(slot: String) -> DockTabStrip:
	return _strips[slot_name(slot)]


## Shows or hides a whole slot (the Log button). A slot without tabs stays hidden either way.
func set_slot_visible(slot: String, on: bool) -> void:
	slot = slot_name(slot)
	if on:
		_hidden.erase(slot)
	else:
		_hidden[slot] = true
	_refresh_slot(slot)


func is_slot_visible(slot: String) -> bool:
	slot = slot_name(slot)
	return (_boxes[slot] as Control).visible and (_boxes[slot] as Control).is_inside_tree()


## Ids of the tabs a slot shows (tab order, hidden ones left out: set_tab_hidden, set_tab_modes).
func shown_tab_ids(slot: String) -> Array:
	return tab_ids(slot).filter(func(id: String) -> bool: return not is_tab_hidden(id))


## Hides a tab or shows it again: a panel that only exists in some states, like the Live view while no game is connected. Its Window
## menu item stays, greyed with `reason`. A hidden current tab hands the slot to the next shown one.
func set_tab_hidden(id: String, hidden: bool, reason: String = "") -> void:
	if not _tabs.has(id) or bool(_tabs[id].get("hidden", false)) == hidden:
		return
	_tabs[id]["hidden"] = hidden
	var act: String = _tabs[id]["action"] if str(_tabs[id]["action"]) != "" else "window." + id
	var why := reason if reason != "" else "Not available now"
	ctx.actions.define(act, "", Callable(), {"available": func() -> String: return why if bool(_tabs[id].get("hidden", false)) else ""})
	var slot: String = _tabs[id]["slot"]
	var tc: TabContainer = _slots[slot]
	tc.set_tab_hidden(tc.get_tab_idx_from_control(_tabs[id]["holder"]), hidden)
	(_strips[slot] as DockTabStrip).set_tabs([], 0)  # forces a rebuild without / with it
	_keep_current_shown(slot)
	_refresh_slot(slot)


## The slot's current tab is one it shows (hiding the current tab hands the slot to the first shown one).
func _keep_current_shown(slot: String) -> void:
	var tc: TabContainer = _slots[slot]
	var cur := current_tab(slot)
	var shown := shown_tab_ids(slot)
	if (cur == "" or is_tab_hidden(cur)) and not shown.is_empty():
		tc.current_tab = tc.get_tab_idx_from_control(_tabs[shown[0]]["holder"])


func is_tab_hidden(id: String) -> bool:
	return _tabs.has(id) and (bool(_tabs[id].get("hidden", false)) or bool(_tabs[id].get("mode_hidden", false)))


func _refresh_slot(slot: String) -> void:
	var tc: TabContainer = _slots[slot]
	var box: Control = _boxes[slot]
	var shown := shown_tab_ids(slot)
	var n := shown.size()
	box.visible = n > 0 and not _hidden.has(slot) and not (slot == "mode" and _collapsed and not _drawer_open)
	var strip: DockTabStrip = _strips[slot]
	strip.visible = n > 1
	var tabs: Array = []
	for id: String in shown:
		tabs.append({"title": _tabs[id]["title"], "icon": _tabs[id]["icon"], "badge": _tabs[id].get("badge", "")})
	var cur := maxi(shown.find(current_tab(slot)), 0)
	if tabs.size() != strip._tabs.size():
		strip.set_tabs(tabs, cur)
	else:
		strip.select(cur)
	if slot.begins_with("right"):
		_layout_right()


func _note_current(tc: TabContainer) -> void:
	var slot := ""
	for s: String in _slots:
		if _slots[s] == tc:
			slot = s
	var id := current_tab(slot)
	if id != "":
		tab_shown.emit(id)


# --- actions: ctx.actions holds them; keys, menus and toolbar buttons run them ------------------------

## Binds an action's handler. `opts`: a Dictionary {available: Callable -> "" | reason, checked: Callable -> bool, label, icon, tooltip,
## keywords, from_keys}, or (A2 form) a bool = from_keys. from_keys false = the key itself is handled elsewhere (undo / redo: the
## WindowManager sees the key first, in whichever window it is pressed, and the shell must not run it a second time); menus and buttons
## still run the action.
func bind_action(action: String, cb: Callable, opts: Variant = {}) -> void:
	var o: Dictionary = {"from_keys": opts} if opts is bool else (opts as Dictionary).duplicate()
	var label := str(o.get("label", ""))
	o.erase("label")
	if not o.has("from_keys"):
		o["from_keys"] = true
	ctx.actions.define(action, label, cb, o)


func has_action_handler(action: String) -> bool:
	return ctx.actions.has_handler(action)


## Runs an action's handler; false when nothing is bound or it is not available now.
func run_action(action: String) -> bool:
	return ctx.actions.run(action)


## A menu item that runs an action (and shows its key, its check mark, its disabled reason).
func add_action_item(path: String, text: String, action: String) -> void:
	if text != "" and ctx.actions.label(action) == action:
		ctx.actions.define(action, text, Callable())
	_action_items[path + "|" + action] = {"path": path, "id": menus.add_item(path, text, run_action.bind(action), action), "action": action}


## A toolbar button that runs an action; `index` = position in the toolbar (-1 = end). `icon` = an EditorIcons id (then the text is the
## label the overflow bar may drop). `priority` = its overflow priority (1 = stays longest).
func add_action_button(text: String, action: String, tooltip: String = "", index: int = -1, icon: String = "", priority: int = 5) -> Button:
	var b := Button.new()
	b.text = text
	b.theme_type_variation = "FlatButton"
	if icon != "":
		b.icon = EditorIcons.icon(icon)
	if tooltip != "":
		ctx.actions.define(action, "", Callable(), {"tooltip": tooltip})
	b.pressed.connect(run_action.bind(action))
	add_toolbar_item(b, priority, action)
	if index >= 0:
		bar.move_child(b, index)
	if not _action_buttons.has(action):
		_action_buttons[action] = []
	(_action_buttons[action] as Array).append(b)
	_refresh_button(b, action)
	return b


## Any control into the main toolbar with its overflow priority and (optional) action.
## `visible_if` (optional) decides when the item exists (UI-8b: the violet game group only while a game is connected).
func add_toolbar_item(c: Control, priority: int = 5, action: String = "", visible_if: Callable = Callable()) -> Control:
	bar.add_item(c, priority, action)
	if visible_if.is_valid():
		_visible_if.append([c, visible_if])
		c.visible = bool(visible_if.call())
	return c


## A button a feature made itself (the mode switch) that shows an action's state: pressed while checked, greyed with the reason.
func register_action_button(action: String, b: Button) -> void:
	if not _action_buttons.has(action):
		_action_buttons[action] = []
	(_action_buttons[action] as Array).append(b)
	_refresh_button(b, action)


func action_button(action: String) -> Button:
	var l: Array = _action_buttons.get(action, [])
	return l[0] if not l.is_empty() else null


## Changes the text of an action's menu items ("Undo Move 3 objects in Test island"); the key stays shown.
func set_action_text(action: String, text: String) -> void:
	ctx.actions.set_label(action, text)
	for k: String in _action_items:
		var it: Dictionary = _action_items[k]
		if it["action"] == action:
			menus.set_text(it["path"], it["id"], text)


## A2 form of availability: a fixed on / off (without a reason). New code passes `available` to bind_action instead.
func set_action_enabled(action: String, enabled: bool) -> void:
	ctx.actions.define(action, "", Callable(), {"available": func() -> bool: return enabled})
	refresh_surfaces()


## Toolbar / header / palette buttons and menu items re-read their action (disabled + reason tooltip, pressed state of toggles); view
## items with a condition appear or go.
func refresh_surfaces() -> void:
	_refresh_due = false
	for act: String in _action_buttons:
		for b: Button in _action_buttons[act]:
			if is_instance_valid(b):
				_refresh_button(b, act)
	for k: String in _action_items:
		var it: Dictionary = _action_items[k]
		menus.set_disabled(it["path"], it["id"], not ctx.actions.available(it["action"])["ok"])
	for vi: Array in _visible_if:
		if is_instance_valid(vi[0]):
			(vi[0] as Control).visible = bool((vi[1] as Callable).call())


func _refresh_button(b: Button, act: String) -> void:
	var a: Dictionary = ctx.actions.available(act)
	b.disabled = not a["ok"]
	b.tooltip_text = ctx.actions.tooltip(act)
	var dot := b.get_node_or_null("pending")
	if dot != null:
		var p := ctx.actions.pending(act)
		(dot as Control).visible = p
		if p:
			b.tooltip_text += "\n(holds unfinished work: Esc in the tool discards it)"
	if ctx.actions.is_toggle(act):
		b.toggle_mode = true
		b.set_pressed_no_signal(ctx.actions.checked(act))
	elif b.toggle_mode:
		b.set_pressed_no_signal(false)


## Key dispatch for "global" actions: keys the focused control did not use (a text field keeps its own Ctrl+Z / Ctrl+C / Delete).
func _unhandled_key_input(event: InputEvent) -> void:
	if not (event is InputEventKey) or not event.pressed or event.echo:
		return
	var act: String = ctx.shortcuts.action_for(event, ctx.shortcuts.active_contexts() + [Shortcuts.GLOBAL])
	if act != "" and ctx.actions.from_keys(act) and run_action(act):
		get_viewport().set_input_as_handled()


## Legacy shim (UI-2): an INFO message. New code posts through ctx.messages with an explicit level (guideline §4); no new say() calls.
func say(text: String) -> void:
	ctx.messages.post(Messages.INFO, text)


## The active tool's status() line (the status bar middle shows it while no newer message is up).
func set_tool_status(text: String) -> void:
	message_center.set_tool_status(text)


## UI-3 bar: the strip under the viewport header that shows the active tool's settings while the mode panel is collapsed (plan §4.6). The
## control decides its own visibility (it follows `mode_panel_toggled`); the shell only gives it its place.
func set_settings_bar(c: Control) -> void:
	settings_bar = c
	_settings_holder.add_child(c)


## Where toasts and progress cards stack (the map's area: right of the palette, under the header, over the drawer).
func toast_parent() -> Control:
	return _centre_holder


# --- the bottom drawer: Problems | Output ----------------------------------------------------------

## Shows the drawer on tab `id`, or closes it when it already shows that tab (Build > Show Problems / Show Output).
func toggle_drawer_tab(id: String) -> void:
	if is_slot_visible("drawer") and current_tab("drawer") == id:
		close_bottom_drawer()
	else:
		show_tab(id)


func close_bottom_drawer() -> void:
	set_slot_visible("drawer", false)
	refresh_surfaces()


## R3-b: a tab's problem badge: the worst severity's icon before the title and the count ("Inspector (2)"); "" clears it.
func set_tab_badge(id: String, severity: String, count: int) -> void:
	if not _tabs.has(id) or (str(_tabs[id].get("badge", "")) == severity and int(_tabs[id].get("badge_n", 0)) == count):
		return
	_tabs[id]["badge"] = severity
	_tabs[id]["badge_n"] = count
	var base: String = _tabs[id].get("base_title", _tabs[id]["title"])
	_tabs[id]["base_title"] = base
	set_tab_title(id, base if severity == "" else "%s (%d)" % [base, count])
	(_strips[_tabs[id]["slot"]] as DockTabStrip).set_tabs([], 0)
	_refresh_slot(_tabs[id]["slot"])


func tab_badge(id: String) -> String:
	return str(_tabs[id].get("badge", "")) if _tabs.has(id) else ""


## A tab's title changes ("Problems (3)").
func set_tab_title(id: String, title: String) -> void:
	if not _tabs.has(id) or _tabs[id]["title"] == title:
		return
	var slot: String = _tabs[id]["slot"]
	_tabs[id]["title"] = title
	var tc: TabContainer = _slots[slot]
	tc.set_tab_title(tc.get_tab_idx_from_control(_tabs[id]["holder"]), title)
	(_strips[slot] as DockTabStrip).set_tabs([], 0)  # forces a rebuild with the new title
	_refresh_slot(slot)


## A notice line under the toolbar with an optional button ("" text hides the line), e.g. "This project is frozen" + "Save as copy...".
func set_banner(text: String, button_text: String = "", action: Callable = Callable()) -> void:
	banner_row.visible = text != ""
	banner_label.text = text
	banner_button.text = button_text
	banner_button.visible = button_text != ""
	_banner_action = action


func show_shortcuts() -> void:
	if _help == null:
		_help = ShortcutsHelp.new()
		add_child(_help)
	_help.show_for(ctx.shortcuts)


## Help > Licences (the same texts the setup wizard shows on its last page: Licenses.entries).
func show_licenses() -> void:
	if _licenses == null:
		_licenses = LicensesDialog.new()
		add_child(_licenses)
	_licenses.show_for()


# --- column widths: fixed, remembered ------------------------------------------------------------

func dock_width(which: String) -> int:
	var c: Control = _mode_col if which == "left" else _right_col
	return int(c.size.x)


## Sets a column width (px): "left" or "right". Applied over the next frames (the split container needs a layout pass first).
func set_dock_width(which: String, w: int) -> void:
	_widths[which] = maxi(w, MIN_COLUMN_W)
	_settle = LAYOUT_SETTLE_FRAMES
	_budget = SETTLE_BUDGET


func _process(dt: float) -> void:
	if _size_defaults and size.x > 0.0:
		_size_defaults = false
		apply_size_defaults(size.x)
	_refresh_t += dt
	if _refresh_due or _refresh_t >= REFRESH_S:
		_refresh_t = 0.0
		refresh_surfaces()
	if _settle <= 0:
		return
	_budget -= 1
	var moved := false
	if not _collapsed:
		moved = _apply_width(_split_left, _mode_col, int(_widths["left"]), 1.0)
	moved = _apply_width(_split_right, _right_col, int(_widths["right"]), -1.0) or moved
	# settled = a pass that had nothing to move, for LAYOUT_SETTLE_FRAMES frames in a row (sizes arrive a frame after a change)
	_settle = LAYOUT_SETTLE_FRAMES if moved else _settle - 1
	if _budget <= 0:
		_settle = 0


## The offset moves the divider linearly, so the missing width is added to it (sign: +1 for the first child, -1 for the second).
## Returns true when it moved something; a column that is hidden or not laid out yet is skipped but counts as "not done".
func _apply_width(split: SplitContainer, child: Control, want: int, sign_: float) -> bool:
	if not child.visible:
		return false
	if child.size.x <= 0.0:
		return true
	var miss := float(want) - child.size.x
	if absf(miss) < 1.0:
		return false
	var before := split.split_offset
	split.split_offset += int(roundf(miss * sign_))
	split.clamp_split_offset()  # a window too small for the wanted width must not store an offset it cannot show
	return split.split_offset != before


func _on_drag_ended() -> void:
	if _mode_col.visible and not _collapsed:
		_widths["left"] = int(_mode_col.size.x)
	if _right_col.visible:
		_widths["right"] = int(_right_col.size.x)
		var h := _right_col.size.y
		if h > 0.0 and (_boxes["right_top"] as Control).visible and (_boxes["right_bottom"] as Control).visible:
			_right_top = clampf((_boxes["right_top"] as Control).size.y / h, 0.15, 0.85)
	var ch := _centre_split.size.y
	if ch > 0.0 and is_slot_visible("drawer"):
		_drawer_h = clampf((_boxes["drawer"] as Control).size.y / ch, 0.1, 0.8)
	save_layout()


func save_layout() -> void:
	var cfg := ConfigFile.new()
	cfg.set_value("dock", "left_w", int(_widths["left"]))
	cfg.set_value("dock", "right_w", int(_widths["right"]))
	cfg.set_value("dock", "mode_collapsed", _collapsed)
	cfg.set_value("dock", "right_top", _right_top)
	cfg.set_value("dock", "drawer_h", _drawer_h)
	cfg.save(layout_path)


func _load_layout() -> void:
	var cfg := ConfigFile.new()
	if cfg.load(layout_path) != OK:
		_size_defaults = true
		return
	_widths["left"] = clampi(int(cfg.get_value("dock", "left_w", DEFAULT_LEFT_W)), MIN_COLUMN_W, 900)
	_widths["right"] = clampi(int(cfg.get_value("dock", "right_w", DEFAULT_RIGHT_W)), MIN_COLUMN_W, 900)
	_collapsed = bool(cfg.get_value("dock", "mode_collapsed", false))
	_right_top = clampf(float(cfg.get_value("dock", "right_top", DEFAULT_RIGHT_TOP)), 0.15, 0.85)
	_drawer_h = clampf(float(cfg.get_value("dock", "drawer_h", DEFAULT_DRAWER_H)), 0.1, 0.8)


## Window > Reset layout: default widths and heights, the mode panel open, forgets the saved ones.
func reset_layout() -> void:
	DirAccess.remove_absolute(ProjectSettings.globalize_path(layout_path))
	if _collapsed:
		set_mode_panel_collapsed(false)
	_right_top = DEFAULT_RIGHT_TOP
	_right_col.split_offset = 0
	(_boxes["right_top"] as Control).size_flags_stretch_ratio = _right_top
	(_boxes["right_bottom"] as Control).size_flags_stretch_ratio = 1.0 - _right_top
	_drawer_h = DEFAULT_DRAWER_H
	_centre_split.split_offset = 0
	(_boxes["drawer"] as Control).size_flags_stretch_ratio = _drawer_h
	(_centre_split.get_child(0) as Control).size_flags_stretch_ratio = 1.0 - _drawer_h
	set_dock_width("left", DEFAULT_LEFT_W)
	set_dock_width("right", DEFAULT_RIGHT_W)
	DirAccess.remove_absolute(ProjectSettings.globalize_path(layout_path))
