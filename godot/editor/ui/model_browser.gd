class_name ModelBrowser
extends VBoxContainer
## Searchable list of the vanilla models / presets a kind can place (E3; entries from ModelCatalog). Clicking an entry emits
## `chosen`; the palette then places it with the map tool (click on the map, repeat until Esc).
## Filters: words in the name or path, a category (first two folders), "vanilla template only" (prop: models vanilla places as
## a CRigidObject, so the prefab comes whole with its children), "base game only" (hide DLC models: a project using one needs
## that DLC). Shown per entry: vanilla uses, the bytes the build ships (kB), DLC.
## Previews (U2, model / building / plant / decal kinds): a thumbnail per entry (build/cache/previews, made by
## tools/editor/model_previews.py; missing ones are made in a background thread while the list shows a placeholder) and,
## under the list, the selected entry in 3D with its size (ModelPreview).
## UX review: entries show a readable name (ModelCatalog.pretty_name) with the file name as secondary text; destruction /
## debris pieces are hidden unless "pieces" is on or the search names them; "Window" moves the browser into its own window
## (list as an icon grid, preview beside it, remembered in user://editor_ui.cfg) and back. MB: in the editor it lives in its own
## dock tab (Models, left; the palette registers it); the window opens where it was last (position and size remembered) and is
## always clamped to the screen's usable area.

signal chosen(kind: String, preset: Dictionary, label: String)

const LIMIT := 400
const ICON := 48
const GRID_ICON := 112
const UI_CFG := "user://editor_ui.cfg"
const WINDOW_SIZE := ModelWindow.WINDOW_SIZE
const WINDOW_MIN := ModelWindow.WINDOW_MIN
const PIECE_WORDS := ["dest", "debris", "broken", "dmg", "damaged"]
const VEHICLE_WORDS := ["car", "cars", "vehicle", "truck", "jeep", "bus", "van", "bike", "motorbike", "tank", "boat", "heli", "helicopter",
	"plane", "suv", "pickup", "buggy", "tractor"]
const VEHICLE_NOTE := ("Vehicles are not props (the search finds wrecks and parts). Parked cars: Add > Parking lot. To test-drive: " +
	"right-click a road > Drive here (with the game running).")
const SEARCH_DEBOUNCE_S := 0.2  ## MB2: the list is rebuilt once typing pauses (rebuilding per key dropped typed characters)
const CHAOS_NOTE := "The game's own chaos objects, whole: they explode and give their points. Place them inside a settlement's border."
const BUILDING_NOTE := "Vanilla houses and churches, each cut out of its location with its walls, roof and yard. Single building parts: Static model."

var kind := ""
var project_dir := Callable()  ## S3D-X: () -> the open project's folder; its imported models list first (ModelCatalog.project_entries)
var title: Label
var search: LineEdit
var category: OptionButton
var templates_only: CheckBox
var base_only: CheckBox
var pieces: CheckBox
var window_btn: Button
var note: Label
var body: BoxContainer  # list + preview: stacked when docked, side by side in the window
var list: ItemList
var count_label: Label
var make_btn: Button
var preview: ModelPreview
var _entries: Array = []
var _shown: Array = []
var _thread: Thread
var messages: Messages  ## UI-2: the catalogue job's progress card (null: the button text only)
var _job := 0
var thumbs: ModelThumbs  ## the thumbnail job and icon cache (ui/model_thumbs.gd)
var _search_wait: Timer  ## MB2: restarted by every key in the search box; refresh() when it runs out (Enter: at once)
var window: Window  # the browser's own window while popped out (null = docked in the palette)
var _dock_parent: Node
var _dock_index := -1
var _dock_stub: Button
var _pref_applied := false
static var ui_cfg := UI_CFG  ## tests point this at a temp file
var opened_rect := Rect2i()  ## where the last pop-out was asked to open (an embedded headless window may be moved by Godot)
const RECENT_MAX := ModelPrefs.RECENT_MAX  ## PF: models remembered per kind (ModelPrefs)
var recent_row: HFlowContainer  ## PF: "Recent:" buttons of the models last picked for this kind


func _init() -> void:
	size_flags_vertical = Control.SIZE_EXPAND_FILL
	title = Label.new()
	title.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	title.clip_text = true  # A2: the dock column is fixed-width: long texts clip instead of widening it
	title.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	title.mouse_filter = Control.MOUSE_FILTER_PASS
	var head := HBoxContainer.new()
	head.add_child(title)
	window_btn = Button.new()
	window_btn.text = "Window"
	window_btn.tooltip_text = "Open the browser in its own window: a grid of thumbnails with the 3D preview beside it (again = dock it back)"
	window_btn.pressed.connect(func() -> void: set_windowed(window == null))
	head.add_child(window_btn)
	add_child(head)
	note = Label.new()
	note.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	note.add_theme_font_size_override("font_size", EditorTheme.FONT_MIN)
	note.add_theme_color_override("font_color", EditorTheme.color("dim"))  # UI-10: information, not a warning
	note.custom_minimum_size.x = 200
	note.visible = false
	add_child(note)
	recent_row = HFlowContainer.new()
	recent_row.name = "Recent"
	add_child(recent_row)
	search = LineEdit.new()
	search.placeholder_text = "Search name or path (several words: all must match)"
	search.clear_button_enabled = true
	search.text_changed.connect(func(_t): _search_wait.start())
	search.text_submitted.connect(func(_t):
		_search_wait.stop()
		refresh())
	add_child(search)
	_search_wait = Timer.new()
	_search_wait.one_shot = true
	_search_wait.wait_time = SEARCH_DEBOUNCE_S
	_search_wait.timeout.connect(refresh)
	add_child(_search_wait)
	var row := HBoxContainer.new()
	add_child(row)
	category = OptionButton.new()
	category.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	category.clip_text = true
	category.fit_to_longest_item = false
	category.item_selected.connect(func(_i): refresh())
	row.add_child(category)
	templates_only = CheckBox.new()
	templates_only.text = "Vanilla"
	templates_only.tooltip_text = "Only models vanilla places as a CRigidObject: the prop is copied from that template with all its children (lights, effects, sounds)"
	templates_only.button_pressed = true
	templates_only.toggled.connect(func(_b): refresh())
	row.add_child(templates_only)
	base_only = CheckBox.new()
	base_only.text = "No DLC"
	base_only.tooltip_text = "Hide models that exist only in DLC archives (a project that uses one needs that DLC installed)"
	base_only.toggled.connect(func(_b): refresh())
	row.add_child(base_only)
	pieces = CheckBox.new()
	pieces.text = "Pieces"
	pieces.tooltip_text = "Also list destruction / debris pieces (_dest1, _debris_02 ...): the broken parts vanilla spawns when an object is destroyed. Hidden by default; a search for \"dest\" or \"debris\" lists them anyway"
	pieces.toggled.connect(func(_b): refresh())
	row.add_child(pieces)
	body = BoxContainer.new()
	body.vertical = true
	body.size_flags_vertical = Control.SIZE_EXPAND_FILL
	add_child(body)
	list = ItemList.new()
	list.size_flags_vertical = Control.SIZE_EXPAND_FILL
	list.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	list.custom_minimum_size.y = 160
	list.fixed_icon_size = Vector2i(ICON, ICON)
	list.item_selected.connect(_on_item)
	body.add_child(list)
	preview = ModelPreview.new()
	body.add_child(preview)
	thumbs = ModelThumbs.new()
	thumbs.icon_ready.connect(func(row: int, tex: Texture2D) -> void:
		if row < list.item_count:
			list.set_item_icon(row, tex))
	add_child(thumbs)
	count_label = Label.new()
	count_label.add_theme_font_size_override("font_size", EditorTheme.FONT_MIN)
	add_child(count_label)
	make_btn = Button.new()
	make_btn.text = "Make the model catalogue (~25 s)"
	make_btn.tooltip_text = "python tools/editor/model_catalog.py ensure -> build/cache/model_catalog.json"
	make_btn.pressed.connect(make_catalogue)
	make_btn.visible = false
	add_child(make_btn)


func show_kind(p_kind: String) -> void:
	if not _pref_applied:
		_pref_applied = true
		if windowed_pref() and get_parent() != null:
			set_windowed(true, false)
	if p_kind != kind:
		search.text = ""  # a search for one kind's models means nothing for another's
	kind = p_kind
	title.text = "%s: pick a model" % AssetsPanel.short_label(kind)
	title.tooltip_text = "%s: pick a model or preset, then click the map" % Placement.entry_label(kind)
	templates_only.visible = kind == "prop"
	base_only.visible = kind in ["prop", "static"]
	pieces.visible = kind in ["prop", "static"]
	note.text = str({"building": BUILDING_NOTE, "chaos_object": CHAOS_NOTE}.get(kind, ""))
	note.visible = note.text != ""
	_entries = ModelCatalog.project_entries(kind, str(project_dir.call()) if project_dir.is_valid() else "") + ModelCatalog.entries(kind)
	refresh_recent()
	preview.clear()
	make_btn.visible = kind in ["prop", "static", "building"] and not ModelCatalog.available()
	category.clear()
	category.add_item("All categories")
	for c: String in ModelCatalog.categories(_entries):
		category.add_item(c)
	refresh()
	reveal(list)


func current_category() -> String:
	return "" if category.selected <= 0 else category.get_item_text(category.selected)


func refresh() -> void:
	list.clear()
	thumbs.clear()
	_shown = ModelCatalog.filter(_entries, search.text, current_category(), kind == "prop" and templates_only.button_pressed,
		base_only.visible and base_only.button_pressed, LIMIT, hiding_pieces())
	var grid := window != null
	for e: Dictionary in _shown:
		var info: PackedStringArray = []
		if int(e.get("n", 0)) > 0:
			info.append("%d uses" % int(e["n"]))
		if int(e.get("kb", 0)) > 0:
			info.append("%d kB" % int(e["kb"]))
		if str(e.get("dlc", "")) != "":
			info.append("DLC " + str(e["dlc"]))
		if kind == "prop" and int(e.get("n", 0)) == 0 and not e.get("col", true):
			info.append("hull")
		var lab := str(e["label"])
		# readable name first, the file name as secondary text (buildings already have readable labels)
		var nice := lab if kind in ModelCatalog.NAMED else ModelCatalog.pretty_name(lab)
		var text := nice
		if not grid and not kind in ModelCatalog.NAMED:
			text = "%s   (%s)" % [nice, ", ".join(PackedStringArray([lab]) + info)]
		var i := list.add_item(text)
		var tip := PackedStringArray([nice, str(e.get("v", ""))])
		if kind in ModelCatalog.NAMED:
			tip.append(str(e.get("detail", e.get("cat", ""))))
		elif not info.is_empty():
			tip.append(", ".join(info))
		list.set_item_tooltip(i, "\n".join(tip))
		var key := ModelCatalog.preview_key(kind, e)
		if key != "":
			if ModelCatalog.has_thumb(key):
				list.set_item_icon(i, load_png(ModelCatalog.preview_file(key, ".png")))
			else:
				list.set_item_icon(i, placeholder())
				thumbs.watch(i, key)
	if kind == "prop":  # DV: a search for a vehicle says where vehicles come from
		note.text = VEHICLE_NOTE if is_vehicle_search(search.text) else ""
		note.visible = note.text != ""
	count_label.text = "%d shown%s of %d" % [_shown.size(), " (first %d)" % LIMIT if _shown.size() >= LIMIT else "", _entries.size()]
	thumbs.request()


## DV: does a search ask for a vehicle ("old car", "jeep")?
static func is_vehicle_search(text: String) -> bool:
	for w: String in text.to_lower().split(" ", false):
		if w in VEHICLE_WORDS:
			return true
	return false


# --- PF: recent models per kind --------------------------------------------------------------------

## Puts a pick at the front of its kind's recent list (ModelPrefs) and shows it.
func remember(p_kind: String, preset: Dictionary, lab: String) -> void:
	ModelPrefs.remember(p_kind, preset, lab)
	if p_kind == kind:
		refresh_recent()


## The "Recent:" row for the current kind: a click picks that model again at once.
func refresh_recent() -> void:
	for c in recent_row.get_children():
		recent_row.remove_child(c)
		c.queue_free()
	var list := ModelPrefs.recent(kind)
	recent_row.visible = not list.is_empty()
	if list.is_empty():
		return
	var l := Label.new()
	l.text = "Recent:"
	l.theme_type_variation = "DimLabel"
	recent_row.add_child(l)
	for r: Dictionary in list:
		var lab := str(r.get("label", ""))
		var b := Button.new()
		var stem := lab.substr(lab.find(" ") + 1) if lab.find(" ") >= 0 else lab
		b.text = ModelCatalog.pretty_name(stem.get_file().get_basename()) if not kind in ModelCatalog.NAMED else stem
		b.tooltip_text = lab
		b.clip_text = true
		b.custom_minimum_size.x = 60
		var preset: Dictionary = r.get("preset", {})
		b.pressed.connect(func() -> void:
			remember(kind, preset, lab)
			chosen.emit(kind, preset, lab))
		recent_row.add_child(b)


## Selects the first entry whose value is v (tests, re-opening the browser); true when found.
func choose_value(v) -> bool:
	for i in _shown.size():
		if str(_shown[i]["v"]) == str(v):
			list.select(i)
			_on_item(i)
			return true
	return false


func _on_item(i: int) -> void:
	if i < 0 or i >= _shown.size():
		return
	var e: Dictionary = _shown[i]
	var lab := str(e["label"])
	preview.show_entry(ModelCatalog.preview_key(kind, e), "%s   %s" % [lab, e["detail"]] if e.has("detail") else lab if kind == "building" else "%s   %s" % [ModelCatalog.pretty_name(lab), lab],
		kind in ["prop", "chaos_object"] and int(e.get("n", 0)) > 0)
	if preview.visible and window == null:
		reveal(preview)
	var lab2 := ModelCatalog.pick_label(kind, e)
	remember(kind, ModelCatalog.preset_of(kind, e), lab2)
	chosen.emit(kind, ModelCatalog.preset_of(kind, e), lab2)


func make_catalogue() -> void:
	if _thread != null:
		return
	DialogReason.set_greyed(make_btn, "The catalogue is being made")
	make_btn.text = "Making the model catalogue ..."
	if messages != null:
		_job = messages.begin_job("Make the model catalogue", {"output": false, "step": "reading the game's model lists (~25 s)"})
	_thread = Thread.new()
	_thread.start(func() -> void:
		ModelCatalog.ensure()
		_catalogue_done.call_deferred())


func _catalogue_done() -> void:
	_thread.wait_to_finish()
	_thread = null
	DialogReason.set_greyed(make_btn, "")
	make_btn.text = "Make the model catalogue (~25 s)"
	if messages != null and _job != 0:
		if ModelCatalog.available():
			messages.end_job(_job, Messages.SUCCESS, "Model catalogue ready: previews and lists of every vanilla model")
		else:
			messages.end_job(_job, Messages.ERROR, "The model catalogue could not be made: the game files could not be read")
		_job = 0
	show_kind(kind)


## True when destruction pieces are left out: "pieces" off and the search does not name them.
func hiding_pieces() -> bool:
	if not pieces.visible or pieces.button_pressed:
		return false
	var t := search.text.to_lower()
	for w: String in PIECE_WORDS:
		if t.contains(w):
			return false
	return true


# --- own window ------------------------------------------------------------------------------------

## Moves the browser into its own window (true) or back into the palette (false); remembered for the next start.
func set_windowed(on: bool, remember: bool = true) -> void:
	ModelWindow.set_windowed(self, on, remember)


## The remembered placement (palette or own window); the palette's first show_kind applies it.
static func windowed_pref() -> bool:
	return ModelWindow.windowed_pref()


static func window_rect(saved: Rect2i, usable: Rect2i) -> Rect2i:
	return ModelWindow.window_rect(saved, usable)


static func saved_window_rect() -> Rect2i:
	return ModelWindow.saved_window_rect()


func usable_rect() -> Rect2i:
	return ModelWindow.usable_rect(self)


func _save_window_rect() -> void:
	ModelWindow.save_rect(self)


func _apply_layout() -> void:
	var grid := window != null
	window_btn.text = "Dock" if grid else "Window"
	body.vertical = not grid
	list.max_columns = 0 if grid else 1
	list.icon_mode = ItemList.ICON_MODE_TOP if grid else ItemList.ICON_MODE_LEFT
	list.fixed_icon_size = Vector2i(GRID_ICON, GRID_ICON) if grid else Vector2i(ICON, ICON)
	list.fixed_column_width = GRID_ICON + 52 if grid else 0
	list.max_text_lines = 2 if grid else 1
	list.same_column_width = grid
	preview.custom_minimum_size.x = 380 if grid else 0
	preview.set_view_height(460 if grid else ModelPreview.VIEW_H)


func _notification(what: int) -> void:
	if what == NOTIFICATION_VISIBILITY_CHANGED:
		if window != null:  # the palette shows / hides the browser per kind: the window follows
			window.visible = visible
		if _dock_stub != null:
			_dock_stub.visible = visible
	elif what == NOTIFICATION_PREDELETE and window != null and is_instance_valid(window):
		window.queue_free()
	elif what == NOTIFICATION_EXIT_TREE and window != null and is_instance_valid(window):
		_save_window_rect()  # the editor closes with the browser popped out: keep where it was


## Scrolls the enclosing ScrollContainer (the palette's) so that c is on screen (after the next layout pass).
func reveal(c: Control) -> void:
	var p := get_parent()
	while p != null and not p is ScrollContainer:
		p = p.get_parent()
	if p != null:
		(func() -> void:
			await get_tree().process_frame
			if is_instance_valid(c) and c.is_inside_tree() and is_instance_valid(p) and (p as Node).is_ancestor_of(c):  # (popped out: not any more)
				var sc := p as ScrollContainer
				var x := sc.scroll_horizontal
				sc.ensure_control_visible(c)
				sc.scroll_horizontal = x).call_deferred()  # A2: the dock column is narrower than the browser: reveal scrolls vertically only


# --- thumbnails (ModelThumbs) ---------------------------------------------------------------------

static func clear_icons() -> void:
	ModelThumbs.clear_icons()


static func load_png(path: String) -> Texture2D:
	return ModelThumbs.load_png(path)


static func placeholder() -> Texture2D:
	return ModelThumbs.placeholder()


## True while thumbnails are being made in the background.
func thumbs_busy() -> bool:
	return thumbs.busy()


## Number of shown entries still waiting for their thumbnail.
func thumbs_waiting() -> int:
	return thumbs.waiting()


func _exit_tree() -> void:
	if _thread != null:
		_thread.wait_to_finish()
