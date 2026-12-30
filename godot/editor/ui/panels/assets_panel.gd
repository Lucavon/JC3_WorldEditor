class_name AssetsPanel
extends VBoxContainer
## The **Assets** panel of Objects mode (E3 Add palette + MB model browser + FO Find, merged in UI-6: docs/work-plans/ui-redesign.md §4.7):
##   search (Ctrl+F)    one box over kinds and tools (with their keywords: "car park", "house", "beach"), models, this project's objects
##                      and vanilla objects near the view (FinderPanel's results); empty = the home page
##   home               favourite models, then the 36 kinds as a dense two-column list (icon + label) in the six groups (collapsible,
##                      remembered); a kind can be dragged onto the map (one is placed there)
##   model page         a kind that places a vanilla model opens the model grid in the same panel (breadcrumb "Assets › Building",
##                      back arrow; ModelBrowser with its thumbnails, filters, preview, window pop-out)
##   tool section       the active Objects tool's declared sections (Select: Transform; Place: what is placed + Placement; Draw;
##                      Bridge: the candidates) through the generic ToolPanel, with its buttons (Change model, Along a curve...,
##                      At the game's crosshair)
## A point kind is placed by clicking the map (repeat until Esc); a curve / border kind is drawn point by point. Every add is one undo
## step in its layer's scope; the new entity is selected. Landmark: added at once to the selected building. Messages go to ctx.messages.

signal status(text: String)  ## legacy (tests without an EditorContext listen here; with one the messages go to ctx.messages)

const PLACE_KEYS := [["place.rotate", "Turn what is being placed (15°)", ["R"], "place"],
	["place.rotate_back", "Turn what is being placed back (15°)", ["Shift+R"], "place"]]
const GRIDS := [0.0, 1.0, 2.0, 5.0, 10.0]
## The Place / Draw tools' Placement set (plan §5.3): a ToolProps, so it is remembered and shown like any tool setting.
const PLACE_DEFS := [
	{"name": "tilt", "type": "bool", "label": "Tilt to slope", "default": false,
	 "tooltip": "Props, statics, lights and groups lean with the ground they stand on (else they stand upright)"},
	{"name": "random_turn", "type": "bool", "label": "Random turn", "default": false, "tooltip": "Each one placed gets a random direction (else the ghost's, R / Shift+R)"},
	{"name": "grid", "type": "enum", "label": "Grid", "default": 0.0, "tooltip": "Clicks snap to a grid in the island's frame (rows of fence posts, containers side by side)",
	 "options": [{"value": 0.0, "label": "Off"}, {"value": 1.0, "label": "1 m"}, {"value": 2.0, "label": "2 m"}, {"value": 5.0, "label": "5 m"}, {"value": 10.0, "label": "10 m"}]},
	{"name": "outline", "type": "enum", "label": "Area", "default": "outline", "style": "segmented",
	 "tooltip": "Draw the area as a polygon (click its corners; the first one / Enter closes it), or click once for a round area (radius in the properties)",
	 "options": [{"value": "outline", "label": "Draw the outline"}, {"value": "round", "label": "Round area"}]},
]

var doc: Document
var map: MapView
var build_dir := ""
var browser: ModelBrowser
var thumb_batch := ModelThumbBatch.new()  ## gap 7: Tools > Make all thumbnails
var finder: FinderPanel  ## FO: the search (with an EditorContext)
var search: LineEdit  ## the panel's search box (the finder's, moved to the top)
var buttons: Dictionary = {}  # kind -> its Button in the kind list
var home: VBoxContainer
var groups: Dictionary = {}  # group title -> its GridContainer
var fav_row: HFlowContainer
var model_page: VBoxContainer
var prefab_page: VBoxContainer  ## S3D-F: the Prefabs page (PrefabBrowser)
var prefab_browser: PrefabBrowser
var prefab_actions: PrefabActions
var crumb: Label
var tool_panel: ToolPanel  ## the active Objects tool's sections (with an EditorContext)
var split: VSplitContainer  ## pages (home / results / models) above, the tool's sections below; each scrolls on its own (with an EditorContext)
var tool_scroll: ScrollContainer
var place_props: ToolProps
var asset_note: CallbackProps
var along_dialog: AlongCurveDialog
var page := "home"  ## "home" | "models" | "prefabs" | "results"
var _kind := ""
var _shell
var _placing: Array = []  ## [kind, preset, label] of the model being placed ([] = none)
var _ctx: EditorContext
var _tool: PlacementTool  ## the placement tool this panel started (null = none)
var _starting := false


func setup(p_doc: Document, p_map: MapView, p_build_dir: String, ctx: EditorContext = null) -> void:
	doc = p_doc
	map = p_map
	build_dir = p_build_dir
	_shell = ctx.shell if ctx != null else null
	_ctx = ctx
	name = "Assets"
	add_theme_constant_override("separation", 6)
	var sc: Shortcuts = ctx.shortcuts if ctx != null and ctx.shortcuts != null else p_map.shortcuts
	if sc != null:
		for k: Array in PLACE_KEYS:
			if not sc.has_action(k[0]):
				sc.register(k[0], k[1], k[2], k[3])
	place_props = ctx.tool_settings.set_of("place", "Placement", PLACE_DEFS) if ctx != null and ctx.tool_settings != null else ToolProps.new("place", "Placement", PLACE_DEFS)
	place_props.changed.connect(_on_place_props)
	asset_note = CallbackProps.new("place.asset", "Placing", [{"name": "what", "type": "string", "label": "What", "widget": "note", "readonly": true}],
		func(_n: String) -> Variant: return _what())
	var head := HBoxContainer.new()
	head.name = "head"
	add_child(head)
	browser = ModelBrowser.new()
	browser.project_dir = func() -> String: return str(ctx.project.get("dir", "")) if ctx != null else ""  # S3D-X: Project models
	browser.messages = ctx.messages if ctx != null else null
	browser.chosen.connect(_on_chosen)
	_build_home()
	_build_model_page()
	if _shell != null:
		finder = FinderPanel.new()  # FO: one search over kinds, models, this project and vanilla near the view
		finder.setup(ctx, map, self)
		finder.status.connect(_say)
		finder.visible = false
		add_child(finder)
		search = finder.search
		finder.remove_child(search)
		search.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		search.placeholder_text = ("Search places, kinds, tools, models, objects (Ctrl+F)" if not WorldBounds.of_doc(p_doc).is_vanilla()
			else "Search kinds, tools, models, objects (Ctrl+F)")  # W5: a project with its own world also finds its places
		search.text_changed.connect(func(_t: String) -> void: _show_page())
		head.add_child(search)
		if ctx.shortcuts != null and not ctx.shortcuts.has_action("find.focus"):
			ctx.shortcuts.register("find.focus", "Search the Assets (kinds, tools, models, objects)", ["Ctrl+F"], "global")
		_shell.bind_action("find.focus", focus, {"label": "Search the Assets", "keywords": ["find", "search", "assets"]})
		_shell.bind_action("tools.make_catalogue", browser.make_catalogue, {"label": "Make the model catalogue",
			"tooltip": "List every vanilla model with its preview (about 25 s, once; build/cache/model_catalog.json)", "keywords": ["models", "thumbnails"]})
		_shell.add_action_item("Tools", "Make the model catalogue", "tools.make_catalogue")
		_shell.bind_action("tools.make_thumbnails", func() -> void: thumb_batch.start(ctx.messages if ctx != null else null), {"label": "Make all thumbnails",
			"tooltip": "Render a preview of every vanilla model now (about a minute, a progress card shows it). The browser makes the ones you look at by itself; this makes them all",
			"keywords": ["thumbnails", "previews", "models", "icons", "batch"], "available": func() -> String: return thumb_batch.unavailable()})
		_shell.add_action_item("Tools", "Make all thumbnails", "tools.make_thumbnails")
		_shell.bind_action("edit.align_to_curve", align_selection, {"label": "Align to curve",
			"tooltip": "Turn the selected objects along their nearest road / rail / path",
			"available": func() -> String: return "" if not map.selection.is_empty() else "Nothing is selected"})
		_shell.add_action_item("Edit", "Align to curve", "edit.align_to_curve")
		_bind_place_actions()
		_register_add_menu()
		_install_prefabs(ctx)
		ScatterFeature.install(ctx)  # S1: the Scatter mode's channel (UI-5: its settings are declared sections)
		BridgeLayer.install(ctx)  # B1c: the bridge layer + Inspector section (Add > Bridge starts BridgeTool)
		PopulationSection.register_once()  # X1: the Inspector section of the population kinds
		SettlementSection.register_once()  # G4: settlement summary + the prop's Chaos object block
		ChaosSection.register_once()
		InspectorWidgets.register("bridge_candidates", "res://ui/panels/bridge_candidates_widget.gd")
		InspectorWidgets.register("note", "res://ui/panels/note_widget.gd")
	var more := MenuButton.new()
	more.flat = true
	more.icon = EditorIcons.icon("more", EditorIcons.SIZE_SMALL)
	more.tooltip_text = "Make the model catalogue, collapse the groups, handbook"
	more.about_to_popup.connect(func() -> void:
		var pm := more.get_popup()
		pm.clear()
		pm.add_item("Make the model catalogue (~25 s)", 0)
		pm.add_item("Collapse all groups", 1)
		pm.add_item("Expand all groups", 2)
		pm.add_item("Handbook: adding things", 3))
	more.get_popup().id_pressed.connect(_on_more)
	head.add_child(more)
	if ctx != null:
		tool_panel = ToolPanel.new()  # the active Objects tool's sections (Select's Transform, Place's Placement, the Bridge list)
		tool_panel.name = "tool_section"
		tool_panel.setup(ctx, ctx.tool_settings)
		tool_panel.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		_build_split(head)
		map.tools.tool_changed.connect(func(_id: String) -> void: _bind_tool())
		_bind_tool()
		map.add_drop_handler(_can_drop_kind, _drop_kind)
	map.selection.changed.connect(func(_p: String, _i: Array) -> void:
		if _ctx != null and _ctx.actions != null:
			_ctx.actions.notify())
	_show_page()


func _on_more(i: int) -> void:
	if i == 0:
		browser.make_catalogue()
	elif i == 1 or i == 2:
		for g: String in groups:
			_set_group_open(g, i == 2)
	elif i == 3 and _shell != null:
		_shell.run_action("help.handbook")


func _say(text: String, level: int = Messages.INFO) -> void:
	if _ctx != null and _ctx.messages != null:
		_ctx.messages.post(level, text)
	status.emit(text)


## Ctrl+F: the Assets (Objects mode) and its search box, text selected.
func focus() -> void:
	if _shell != null:
		_shell.show_tab("add")
	if search != null:
		search.grab_focus()
		search.select_all()


# --- the home page: favourites and the kinds ----------------------------------------------------------

func _build_home() -> void:
	home = VBoxContainer.new()
	home.name = "home"
	home.add_theme_constant_override("separation", 2)
	add_child(home)
	fav_row = HFlowContainer.new()
	fav_row.name = "favourites"
	home.add_child(fav_row)
	for sect: Array in Placement.SECTIONS:
		var kinds: Array = sect[1].filter(func(k): return Placement.kind_available(k))
		if kinds.is_empty():
			continue
		var title: String = str(sect[0]).replace(" (draw)", "")
		var hb := Button.new()
		hb.theme_type_variation = "SectionHeader"
		hb.toggle_mode = true
		hb.alignment = HORIZONTAL_ALIGNMENT_LEFT
		hb.text = title
		home.add_child(hb)
		var grid := GridContainer.new()
		grid.columns = 2
		grid.add_theme_constant_override("h_separation", 2)
		grid.add_theme_constant_override("v_separation", 0)
		home.add_child(grid)
		groups[title] = grid
		hb.set_meta("grid", grid)
		hb.toggled.connect(func(on: bool) -> void: _set_group_open(title, on))
		for k: String in kinds:
			var b := Button.new()
			b.theme_type_variation = "FlatButton"
			b.toggle_mode = true
			b.alignment = HORIZONTAL_ALIGNMENT_LEFT
			b.clip_text = true
			b.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
			b.size_flags_horizontal = Control.SIZE_EXPAND_FILL
			b.custom_minimum_size.x = 60
			b.icon = EditorIcons.icon(EditorIcons.kind_icon(k), EditorIcons.SIZE_SMALL)
			b.expand_icon = false
			b.text = short_label(k)
			b.tooltip_text = "%s\n%s\n(drag onto the map to place one there)" % [Placement.entry_label(k), Placement.entry_tooltip(k).get_slice(". ", 0)]
			b.pressed.connect(start.bind(k))
			b.set_drag_forwarding(func(_at: Vector2) -> Variant:
				var l := Label.new()
				l.text = Placement.entry_label(k)
				b.set_drag_preview(l)
				return {"assets_kind": k}, Callable(), Callable())
			grid.add_child(b)
			buttons[k] = b
		_set_group_open(title, _ctx == null or _ctx.tool_settings == null or _ctx.tool_settings.section_open("assets." + title, true))
	_fill_favourites()


func _set_group_open(title: String, on: bool) -> void:
	var grid: GridContainer = groups.get(title)
	if grid == null:
		return
	grid.visible = on
	for c in home.get_children():
		if c is Button and c.has_meta("grid") and c.get_meta("grid") == grid:
			(c as Button).set_pressed_no_signal(on)
			(c as Button).icon = EditorIcons.icon("arrow_down" if on else "arrow_right", EditorIcons.SIZE_SMALL)
	if _ctx != null and _ctx.tool_settings != null:
		_ctx.tool_settings.set_section_open("assets." + title, on)


## The favourite models as a row of buttons above the kinds (★ in the model grid and the search results adds one).
func _fill_favourites() -> void:
	for c in fav_row.get_children():
		fav_row.remove_child(c)
		c.queue_free()
	for k: String in FinderPanel.MODEL_KINDS:
		for r in ModelPrefs.favourites(k):
			if not (r is Dictionary):
				continue
			var b := Button.new()
			b.theme_type_variation = "FlatButton"
			b.icon = EditorIcons.icon("favourite", EditorIcons.SIZE_SMALL, EditorTheme.color("warn"))
			var stem := str(r["label"]).substr(str(r["label"]).find(" ") + 1)
			b.text = ModelCatalog.pretty_name(stem.get_file().get_basename()) if not k in ModelCatalog.NAMED else stem
			b.tooltip_text = "Place %s (a favourite)" % r["label"]
			var preset: Dictionary = r.get("preset", {})
			var lab := str(r["label"])
			b.pressed.connect(func() -> void: _on_chosen(k, preset, lab))
			fav_row.add_child(b)
	fav_row.visible = fav_row.get_child_count() > 0


## Kinds / tools whose label or keywords match every word of `text` (the search's first group): [[kind or action id, label]].
func matching_kinds(text: String) -> Array:
	var out: Array = []
	var words := text.to_lower().split(" ", false)
	for k: String in buttons:
		var hay := (Placement.entry_label(k) + " " + " ".join(Placement.KEYWORDS.get(k, []))).to_lower()
		if not words.is_empty() and Array(words).all(func(w: String) -> bool: return hay.contains(w)):
			out.append(["kind:" + k, Placement.entry_label(k)])
	if _ctx != null and _ctx.actions != null and _shell != null:
		for m: Dictionary in EditorModes.MODES:
			for act: String in _shell.palette_actions(str(m["id"])):
				var hay := (_ctx.actions.label(act) + " " + " ".join(_ctx.actions.keywords(act))).to_lower()
				if not words.is_empty() and Array(words).all(func(w: String) -> bool: return hay.contains(w)):
					out.append(["action:" + act, "%s tool (%s mode)" % [_ctx.actions.label(act), m["label"]]])
	return out


# --- pages ---------------------------------------------------------------------------------------------

func _build_model_page() -> void:
	model_page = VBoxContainer.new()
	model_page.name = "model_page"
	model_page.size_flags_vertical = Control.SIZE_EXPAND_FILL
	add_child(model_page)
	var row := HBoxContainer.new()
	model_page.add_child(row)
	var back := Button.new()
	back.theme_type_variation = "FlatButton"
	back.icon = EditorIcons.icon("back", EditorIcons.SIZE_SMALL)
	back.tooltip_text = "Back to the Assets"
	back.pressed.connect(func() -> void: show_home())
	row.add_child(back)
	crumb = Label.new()
	crumb.theme_type_variation = "TitleLabel"
	crumb.clip_text = true
	crumb.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	crumb.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	row.add_child(crumb)
	browser.size_flags_vertical = Control.SIZE_EXPAND_FILL
	model_page.add_child(browser)


## S3D-F: the prefab service, its actions (Edit / File menu) and the Prefabs page of this panel.
func _install_prefabs(ctx: EditorContext) -> void:
	if ctx.prefabs == null:
		ctx.prefabs = PrefabService.new(ctx)
		ctx.prefabs.open_project.call_deferred()  # copies get the parts their prefab says (a project edited by hand, a prefab file that changed)
	prefab_page = VBoxContainer.new()
	prefab_page.name = "prefab_page"
	prefab_page.size_flags_vertical = Control.SIZE_EXPAND_FILL
	prefab_page.visible = false
	add_child(prefab_page)
	var row := HBoxContainer.new()
	prefab_page.add_child(row)
	var back := Button.new()
	back.theme_type_variation = "FlatButton"
	back.icon = EditorIcons.icon("back", EditorIcons.SIZE_SMALL)
	back.tooltip_text = "Back to the Assets"
	back.pressed.connect(func() -> void: show_home())
	row.add_child(back)
	var title := Label.new()
	title.theme_type_variation = "TitleLabel"
	title.text = "Assets › Prefab"
	title.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	row.add_child(title)
	prefab_browser = PrefabBrowser.new()
	prefab_browser.size_flags_vertical = Control.SIZE_EXPAND_FILL
	prefab_page.add_child(prefab_browser)
	prefab_actions = PrefabActions.new()
	add_child(prefab_actions)
	prefab_browser.setup(ctx, ctx.prefabs)
	prefab_actions.setup(ctx, ctx.prefabs, _shell, prefab_browser)
	prefab_browser.chosen.connect(_on_prefab_chosen)


func show_prefabs() -> void:
	if prefab_page == null:
		_say("Prefabs need the full editor window", Messages.WARNING)
		return
	map.set_tool(null)
	page = "prefabs"
	if search != null and search.text != "":
		search.text = ""
	if _shell != null and _shell.is_mode_panel_collapsed():
		_shell.open_drawer("add")
	_show_page()
	prefab_browser.refresh()


func _on_prefab_chosen(item: Dictionary) -> void:
	_activate("prefab", {"_file": item["path"], "_size": item["size_m"], "_layout": item["layout"], "prefab": item["id"]}, str(item["name"]))


func show_home() -> void:
	page = "home"
	_show_page()


func _show_page() -> void:
	var searching := search != null and search.text.strip_edges() != ""
	if searching:
		page = "results"
	elif page == "results":
		page = "home"
	home.visible = page == "home"
	model_page.visible = page == "models"
	if prefab_page != null:
		prefab_page.visible = page == "prefabs"
	if finder != null:
		finder.visible = page == "results"
		if searching:
			finder.refresh()
	if page == "home":
		_fill_favourites()
	if split != null:  # the kind list scrolls as a page; the results and the model grid fill it and scroll their own lists
		var ps: ScrollContainer = split.get_child(0)
		ps.vertical_scroll_mode = ScrollContainer.SCROLL_MODE_AUTO if page == "home" else ScrollContainer.SCROLL_MODE_DISABLED
		ps.scroll_vertical = 0


## Button text: the schema label up to its first bracket ("Prop (vanilla CRigidObject)" -> "Prop").
static func short_label(kind: String) -> String:
	return Placement.entry_label(kind) if Placement.ENTRIES.has(kind) else Schemas.short_label(kind)


## UI-1a: Add > <group> > <kind>: one action per kind (add.<kind>), the same as its row here.
func _register_add_menu() -> void:
	for sect: Array in Placement.SECTIONS:
		var group: String = str(sect[0]).replace(" (draw)", "")
		for k: String in sect[1].filter(func(kk): return Placement.kind_available(kk)):
			var id := "add." + k
			_shell.bind_action(id, func() -> void:
				_shell.show_tab("add")
				start(k), {"label": Placement.entry_label(k), "tooltip": Placement.entry_tooltip(k), "keywords": Placement.KEYWORDS.get(k, [])})
			_shell.add_action_item("Add/" + group, Placement.entry_label(k), id)


# --- placing -------------------------------------------------------------------------------------------

## Starts adding a kind: the model page for model kinds (the tool starts once a model is picked, at once with the schema default where
## there is one), else the map tool directly.
func start(kind: String) -> void:
	_kind = kind
	if kind == "prefab":
		show_prefabs()
		return
	for k in buttons:
		(buttons[k] as Button).set_pressed_no_signal(k == kind)
	if kind == "landmark" and doc.has_entity(map.selected) and doc.get_entity(map.selected).kind == "building":
		_add_landmark()  # on the selected building at once; without one the place tool runs (R3: placed, then marked for its building)
		return
	var key: String = Placement.BROWSER_KEY.get(kind, "")
	if key != "":
		browser.show_kind(kind)
		if _shell != null and _shell.is_mode_panel_collapsed():
			_shell.open_drawer("add")  # UI-10: the model grid must be on screen (the Assets drawer over the map's left edge)
		page = "models"
		crumb.text = "Assets › " + short_label(kind)
		crumb.tooltip_text = Placement.entry_label(kind)
		if search != null and search.text != "":
			search.text = ""
		_show_page()
		var d := Schemas.prop_def(Placement.kind_of(kind), key)
		if d.has("default") and d["default"] != null:
			_activate(kind, {key: d["default"]}, "%s %s" % [kind, str(d["default"]).get_file().get_basename()])
		else:
			map.set_tool(null)
			_say("%s: pick a model in the grid, then click the map" % short_label(kind))
		return
	_activate(kind, {}, short_label(kind), Placement.has_polygon_mode(kind) and str(place_props.value_or_default("outline")) == "outline")


func _on_chosen(kind: String, preset: Dictionary, label: String) -> void:
	_activate(kind, preset, label.substr(label.find(" ") + 1) if Placement.ENTRIES.has(kind) else label)


func _activate(kind: String, preset: Dictionary, label: String, polygon: bool = false) -> void:
	_starting = true
	_kind = kind
	_placing = [Placement.kind_of(kind), preset, label] if not preset.is_empty() else []
	var t: PlacementTool = PlacementTool.for_kind(doc, kind, preset, label, polygon, _ctx)
	_tool = t
	var dc := _draw_choices(kind)
	if dc != null:  # the road type etc. chosen before drawing (a browser preset's own values win)
		t.preset = preset.duplicate()
		for d: Dictionary in dc.schema():
			if not t.preset.has(d["name"]):
				t.preset[d["name"]] = dc.value_or_default(d["name"])
	_push_props()
	t.sets = _sets_for(t)
	t.buttons = _buttons_for(t)
	t.build_dir = build_dir
	t.project_dir = str(_ctx.project.get("dir", "")) if _ctx != null else ""
	if t is PlaceTool:
		(t as PlaceTool).prefabs = _ctx.prefabs if _ctx != null else null  # S3D-F: kind prefab places a copy through the service
	if _ctx != null:
		t.sculpt = _ctx.ground  # PH: the shared lookup (no reload of the source export per Add)
	t.message.connect(func(s: String) -> void: _say(s))
	t.finished.connect(_on_tool_finished.bind(t))
	map.set_tool(t)
	map.grab_focus()
	asset_note.notify()
	_starting = false
	_say(t.hint())


## The tool's sections: what is placed, and the Placement settings that apply to this kind (SetRef `hide` for the others).
func _sets_for(t: PlacementTool) -> Array:
	var out: Array = [{"set": asset_note}]
	var hide: Array = []
	if not (t.kind in Placement.TILT_KINDS) or not (t is PlaceTool):
		hide.append("tilt")
	if not (t is PlaceTool):
		hide.append_array(["random_turn", "grid"])
	if not Placement.has_polygon_mode(t.kind):
		hide.append("outline")
	if hide.size() < PLACE_DEFS.size():
		out.append({"set": place_props, "hide": hide})
	var dc := _draw_choices(t.kind)
	if dc != null:
		out.append({"set": dc})
	return out


## The "New road" (rail, sea lane ...) section: Placement.DRAW_CHOICES as tool settings; an edit goes into the running tool's preset.
func _draw_choices(kind: String) -> ToolProps:
	if not Placement.DRAW_CHOICES.has(kind) or _ctx == null or _ctx.tool_settings == null:
		return null
	var sid := "draw." + kind
	var fresh := _ctx.tool_settings.get_set(sid) == null
	var tp := _ctx.tool_settings.set_of(sid, "New " + short_label(kind).to_lower(), Placement.draw_choice_defs(kind))
	if fresh:
		tp.changed.connect(func(names: Array) -> void:
			if _tool != null and map.tool == _tool and _tool.kind == kind:
				for d: Dictionary in tp.schema():
					if names.is_empty() or names.has(d["name"]):
						_tool.preset[d["name"]] = tp.value_or_default(d["name"]))
	return tp


func _buttons_for(t: PlacementTool) -> Array:
	var out: Array = []
	if Placement.BROWSER_KEY.get(t.kind, "") != "":
		out.append("place.change_model")
	if t is PlaceTool:
		out.append_array(["place.along_curve", "place.at_crosshair"])
	return out


func _what() -> String:
	if _tool == null or map == null or map.tool != _tool:
		return "Nothing: pick a kind above (or search)"
	return "%s (%s)" % [_tool.label, Placement.entry_label(_kind if Placement.ENTRIES.has(_kind) else _tool.kind)]


## The Placement settings into the running tool (an outline / round change restarts it the other way).
func _push_props() -> void:
	if _tool is PlaceTool:
		var pt := _tool as PlaceTool
		pt.tilt_to_slope = bool(place_props.value_or_default("tilt"))
		pt.random_yaw = bool(place_props.value_or_default("random_turn"))
		pt.grid = float(place_props.value_or_default("grid"))
		pt.status_changed.emit()


func _on_place_props(names: Array) -> void:
	if _starting:
		return
	if (names.is_empty() or names.has("outline")) and _tool != null and map.tool == _tool and Placement.has_polygon_mode(_kind):
		var poly := str(place_props.value_or_default("outline")) == "outline"
		if (_tool is DrawCurveTool) != poly:
			start(_kind)  # restart with the other way of adding
			return
	_push_props()


func _on_tool_finished(t: PlacementTool) -> void:
	if not map.tools.is_default() and map.tool != t:
		return  # replaced by another tool
	for k in buttons:
		(buttons[k] as Button).set_pressed_no_signal(false)
	_placing = []
	_tool = null
	asset_note.notify()


func stop() -> void:
	if not map.tools.is_default():
		map.tools.reset()


func _add_landmark() -> void:
	var t := PlaceTool.place(doc, "landmark", {"of": map.selected}, "landmark")
	t.message.connect(func(s: String) -> void: _say(s))
	var w := doc.world_pos(map.selected) if map.selected != "" and doc.has_entity(map.selected) else Vector2.ZERO
	t.place_at(map, w)
	for k in buttons:
		(buttons[k] as Button).set_pressed_no_signal(false)


## The search stays on top; below it the pages and the tool's sections share the height (a splitter between them), each
## scrolling on its own, so the settings of what is being placed are on screen however long the kind list is. The panel is
## added unwrapped (main: its own scrolling).
func _build_split(head: Control) -> void:
	var pages := VBoxContainer.new()
	pages.name = "pages"
	pages.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	pages.size_flags_vertical = Control.SIZE_EXPAND_FILL
	for c in get_children():
		if c is Control and c != head:
			c.reparent(pages)
	var top := ScrollContainer.new()
	top.name = "pages_scroll"
	top.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	top.size_flags_vertical = Control.SIZE_EXPAND_FILL
	top.add_child(pages)
	split = VSplitContainer.new()
	split.name = "split"
	split.size_flags_vertical = Control.SIZE_EXPAND_FILL
	add_child(split)
	split.add_child(top)
	tool_scroll = ScrollContainer.new()
	tool_scroll.name = "tool_scroll"
	tool_scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	tool_scroll.size_flags_vertical = Control.SIZE_EXPAND_FILL
	tool_scroll.size_flags_stretch_ratio = 0.8
	tool_scroll.add_child(tool_panel)
	split.add_child(tool_scroll)


## The Objects tool's sections under the Assets: Select's Transform, a placing tool's own.
func _bind_tool() -> void:
	if tool_panel == null:
		return
	var t: MapTool = map.tools.active
	tool_panel.visible = not t.property_sets().is_empty()  # (the Assets show only in Objects mode: its tools are the ones bound here)
	tool_scroll.visible = tool_panel.visible
	if tool_panel.tool != t:
		tool_panel.bind_tool(t)
	if not t.sets_changed.is_connected(_bind_tool):  # its sets can come and go (a set added later)
		t.sets_changed.connect(_bind_tool)


# --- drag a kind onto the map ------------------------------------------------------------------------

func _can_drop_kind(_at: Vector2, data) -> bool:
	return data is Dictionary and data.has("assets_kind")


## A kind dropped on the map: one placed there (a model kind without a default opens its model page instead).
func _drop_kind(at: Vector2, data) -> void:
	var k := str(data["assets_kind"])
	start(k)
	if map.tool is PlaceTool and (map.tool as PlaceTool).kind == Placement.kind_of(k):
		(map.tool as PlaceTool).place_at(map, map.screen_to_world(at))


# --- the place tool's buttons ---------------------------------------------------------------------------

func _bind_place_actions() -> void:
	_shell.bind_action("place.change_model", func() -> void:
		if _tool != null:
			start(_kind if Placement.kind_of(_kind) == _tool.kind else _tool.kind), {"label": "Change model", "icon": "mode_objects", "tooltip": "Pick another model for what you are placing (the model grid)",
		"available": func() -> String: return "" if _tool != null and Placement.BROWSER_KEY.get(_tool.kind, "") != "" else "Not placing a model"})
	_shell.bind_action("place.along_curve", open_along, {"label": "Along a curve...", "icon": "curve",
		"tooltip": "Place this model along the selected road / rail / path: spacing or count, one or both sides, facing (one undo step, a new group)",
		"available": along_reason})
	_shell.bind_action("place.at_crosshair", place_at_crosshair, {"label": "At the game's crosshair", "icon": "pick_game",
		"tooltip": "Place one where the running game's crosshair points",
		"available": func() -> String:
			if not (_tool is PlaceTool):
				return "Not placing anything"
			return "" if _ctx != null and _ctx.link != null and _ctx.link.state == GameLink.CONNECTED else "Needs the game: start it with ▶ Play"})


## PF: asks the game what its crosshair points at (through GamePick, the one `pick` sender) and places one there.
func place_at_crosshair() -> void:
	if not (_tool is PlaceTool) or map.tool != _tool:
		return
	var gp = _ctx.game_pick if _ctx != null else null
	var t := _tool as PlaceTool
	if gp == null or not gp.pick_point(func(p) -> void:
			if p == null:
				_say("The game's crosshair points at nothing (sky?): aim at the ground and try again", Messages.WARNING)
			elif map.tool == t:
				t.place_at(map, Vector2(p.x, p.z))):
		_say("At the game's crosshair needs the game: start it with ▶ Play (the editor link on)", Messages.WARNING)


## AC: why "Along a curve..." cannot run now ("" = it can: a model is being placed and a curve is selected).
func along_reason() -> String:
	if _placing.is_empty():
		return "Place a model first (pick one in the grid)"
	var c := map.selection.primary
	return "" if c != "" and doc.has_entity(c) and Curves.is_curve(doc, c) else "Select a road, rail or path (Outliner)"


## Is the Placement setting `name` shown for the running tool (its SetRef does not hide it)? (tests, the panel)
func place_row_shown(name: String) -> bool:
	if _tool == null or map.tool != _tool:
		return false
	for ref: Dictionary in _tool.property_sets():
		if ref.get("set") == place_props:
			return not (ref.get("hide", []) as Array).has(name)
	return false


## AC: opens the Along-curve dialog for the model being placed and the selected curve.
func open_along() -> void:
	var c := map.selection.primary
	if _placing.is_empty() or not doc.has_entity(c) or not Curves.is_curve(doc, c):
		return
	if along_dialog == null:
		along_dialog = AlongCurveDialog.new()
		along_dialog.confirmed.connect(_place_along)
		add_child(along_dialog)
	along_dialog.set_meta("curve", c)
	var cv := AlongCurve.curve_of(doc, c)
	along_dialog.open_for("%s along %s" % [str(_placing[2]), doc.display_name(c)], Placement.length_of(Array(cv["pts"]), cv["closed"]))


func _place_along() -> void:
	var c := str(along_dialog.get_meta("curve", ""))
	if _placing.is_empty() or not doc.has_entity(c):
		return
	var r := AlongCurve.place(doc, c, str(_placing[0]), _placing[1], along_dialog.options())
	if r.is_empty():
		_say("Nothing placed: the line is shorter than the insets", Messages.WARNING)
		return
	map.selection.set_single(r["group"])
	_say("Added %d along %s, in the group %s (one Ctrl+Z removes them)" % [r["count"], doc.display_name(c), doc.display_name(r["group"])])


## Edit > Align to curve: the selected objects face along their nearest curve (within 60 m).
func align_selection() -> void:
	var n := AlongCurve.align(doc, map.selection.ids.duplicate())
	if n > 0:
		_say("Aligned %d to the nearest curve" % n)
	else:
		_say("Align to curve: select objects near a road, rail or path (within 60 m)", Messages.WARNING)
