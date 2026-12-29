class_name BrushPanel
extends VBoxContainer
## The **Tool** panel of the Terrain, Paint and Scatter modes (docs/brush-design.md §7, F1b; UI-4: docs/work-plans/ui-redesign.md §4.4,
## §4.7): the active brush tool's declaration rendered by the generic ToolPanel (header, help, its sets: the mode's Brush set + Flatten /
## Noise / the Stamp sets; UI-5: Paint's layer list, the selected layer and its notes; Scatter's set and the selected set's models and
## rules: BrushDataSets). One BrushTool per tool of BrushSets.TOOLS
## (Raise R, Smooth S, Flatten L, Noise N, Ramp A, Stamp K in Terrain; Paint B, Smooth S, Erase E, Pick layer I in Paint; Scatter B,
## Erase E in Scatter): each is an action with its key in its mode's context and an item of the tool palette. The panel owns the Brush,
## the channels, the stamp session and library; the tools and the brush map layer read them from it (one feature). Refusals and results
## are messages (ctx.messages); the cursor readout is the active tool's readout() in the status bar.

signal brush_changed
signal channel_changed(id: String)
## The height channel's source export finished (the relief and the readout can start).
signal source_ready
## A stroke was committed (one undo step): the world rect it touched. H2: the game camera looks there after the next Sync
## (GameFollow.look_at, LV); until that API exists nothing listens.
signal stroke_done(rect: Rect2)
## ST-3: the stamp library changed (an import, a drawn shape, a delete); the picker re-lists (the arg = the stamp to pick, "" = none).
signal stamps_changed(select_id: String)

const CFG := "user://editor_ui.cfg"
const KEYS := [
	["brush.smaller", "Brush smaller", [",", "["], "brush"],  # , . exist on every layout; [ ] by their place (Ü + on German)
	["brush.larger", "Brush larger", [".", "]"], "brush"],
	["brush.weaker", "Brush strength down", ["Shift+,", "Shift+["], "brush"],
	["brush.stronger", "Brush strength up", ["Shift+.", "Shift+]"], "brush"],
	["brush.harder", "Brush falloff down (harder edge)", ["Ctrl+,", "Ctrl+["], "brush"],
	["brush.softer", "Brush falloff up (softer edge)", ["Ctrl+.", "Ctrl+]"], "brush"],
	["stamp.commit", "Stamp: write the ghost into the ground (Shift+Enter keeps it)", [], "brush"],
	["stamp.cancel", "Stamp: take the ghost back", [], "brush"],
	["mouse.brush", "Brush: Ctrl+wheel size, Ctrl+Shift+wheel strength; Raise: Shift lowers, Ctrl smooths, Alt+click picks a height", ["Ctrl + wheel (brush tools)"], "mouse"],
]

var ctx: EditorContext
var brush := Brush.new()
var active := ""  ## the active channel's id (its options are shown)
var cfg_path := CFG
var tool: BrushTool  ## the active (else the last used) brush tool
var tools: Dictionary = {}  ## tool id -> BrushTool (made by install when the map has a tool manager)
var last_stroke := Rect2()  ## world rect of the last committed stroke (H2)
var layer: BrushLayer
var heightmap_dialog: HeightmapDialog  ## gap 2: import a heightmap, bake the sculpt into it
var stamp := StampSession.new()  ## ST-2: the stamp being placed (the Stamp tool's ghost: pending work, kept across tool switches)
var stamps: StampLibrary  ## ST-3: built-in, project and user stamps
var water: WaterLayer  ## WB (installed with the terrain features)
var _channels: Dictionary = {}  # id -> {title, channel: BrushChannel}
var _order: Array = []
var _layer_label: Label
var data_sets: BrushDataSets  ## UI-5: the Paint / Scatter tools' data sections (layers, the selected layer, sets, the selected set)
var tool_settings: ToolSettings  ## UI-3: the declared tool settings (ctx.tool_settings, else a file next to cfg_path)
var tool_panel: ToolPanel  ## UI-3: renders the active brush tool's declaration
var _exporting := false
var _last_info := ""


## setup() plus the shortcut rows, the Tool tab of the brush modes, the brush tools (registered with the map's ToolManager, ctx.tools; each
## an action + palette item) and the relief / hatch map layer. main.gd calls `BrushPanel.new().install(ctx)` after the map is set up.
func install(p_ctx: EditorContext) -> void:
	setup(p_ctx)
	ctx.sculpt = self  # the sculpt service others use through the context (HousePads levels the ground under a dropped house)
	if ctx.shortcuts != null:
		for k: Array in KEYS:
			if not ctx.shortcuts.has_action(k[0]):
				ctx.shortcuts.register(k[0], k[1], k[2], k[3])
		for id: String in BrushSets.TOOLS:
			var t: Array = BrushSets.TOOLS[id]
			if not ctx.shortcuts.has_action("tool." + id):
				ctx.shortcuts.register("tool." + id, "%s tool" % BrushSets.DECL[id][0], [t[2]], t[0])
	if ctx.tools != null and ctx.tools.map != null:
		layer = BrushLayer.new(self)
		ctx.tools.map.add_layer(layer)
		for id: String in BrushSets.TOOLS:
			var bt := BrushTool.new(self, layer, id)
			tools[id] = bt
			ctx.tools.register(bt)
		tool = tools["raise"]
		tool_panel.setup(ctx, tool_settings)
		tool_panel.bind_tool(tool)
		(tools["stamp"] as BrushTool).stamp_sets[0].widget_opts = {"draw_shape": func() -> void:
				ctx.tools.set_tool(tools["stamp"])
				(tools["stamp"] as BrushTool).begin_shape_draw(),
			"post": post, "changed_signal": stamps_changed}
		ctx.tools.tool_changed.connect(func(_id: String) -> void:
			if ctx.tools.active is BrushTool and tools.values().has(ctx.tools.active):
				use_tool(ctx.tools.active))
	data_sets = BrushDataSets.new(self)
	for w: Array in [["stamp_library", "stamp_library_widget"], ["layer_list", "layer_list_widget"], ["scatter_set", "scatter_set_widget"],
			["scatter_models", "scatter_models_widget"], ["note", "note_widget"]]:
		InspectorWidgets.register(w[0], "res://ui/panels/%s.gd" % w[1])
	ShapeSection.register_once()  # SH1b: the island layer's Shape section in the Inspector (terrain features install here)
	CellPicker.ctx = ctx  # CP: the island layer's origin row picks its cell on the world map
	InspectorWidgets.register("cell_picker", "res://ui/cell_picker_widget.gd")
	water = WaterLayer.install(ctx)  # WB: water boxes on the map, their Inspector section, the level tool, ground in the status bar
	PadLayer.install(ctx)  # PAD: pads (flat rectangles without a building) on the map
	if ctx.shell != null:
		_install_shell()


func _install_shell() -> void:
	var shell = ctx.shell
	shell.add_tab("mode", "brush", "Tool", self, "", true, "settings")
	shell.set_tab_modes("brush", ["terrain", "paint", "scatter"])
	for id: String in tools:
		var t: BrushTool = tools[id]
		shell.bind_action("tool." + id, ctx.tools.set_tool.bind(t), {"label": t.title(), "icon": t.icon(), "tooltip": t.help(),
			"keywords": t.keywords(), "checked": func() -> bool: return ctx.tools.active == t, "pending": t.pending})
		shell.add_palette_item("tool." + id, t.icon(), t.mode)
	shell.bind_action("terrain.reset_sculpt", _ask_reset_sculpt, {"label": "Reset sculpt...",
		"tooltip": "Throw away every sculpt stroke of this island (the base shape stays). One undo step.",
		"available": func() -> String: return "This project is frozen (read-only): work on a copy" if ctx.doc.frozen else (
			"" if island_layer() != "" else "No island layer to sculpt")})
	heightmap_dialog = HeightmapDialog.new()  # gap 2: Tools > Import heightmap... / Bake sculpt into heightmap...
	add_child(heightmap_dialog)
	heightmap_dialog.setup(ctx, self)
	shell.bind_action("terrain.import_heightmap", heightmap_dialog.open_import, {"label": "Import heightmap...",
		"tooltip": "Use an image (black = low, white = high) or a .npy as the island's heightmap: resampled to its grid, saved as a new file, one undo step",
		"keywords": ["heightmap", "image", "png", "tif", "import", "terrain", "dem"], "available": func() -> String: return heightmap_dialog.unavailable(false)})
	shell.bind_action("terrain.bake_sculpt", heightmap_dialog.ask_bake, {"label": "Bake sculpt into heightmap...",
		"tooltip": "Add every sculpt stroke to the heightmap (a new file) and clear the strokes: one undo step",
		"keywords": ["heightmap", "sculpt", "bake", "flatten", "terrain"], "available": func() -> String: return heightmap_dialog.unavailable(true)})
	var has_stamp := func() -> String: return "" if stamp.has_stamp() else "Pick a stamp first (Stamp tool, K)"
	var placed := func() -> String: return "" if stamp.has_stamp() and stamp.placed else "Nothing placed: move the mouse over the map and click"
	var st: BrushTool = tools.get("stamp")
	shell.bind_action("stamp.commit", func() -> void: st.stamp_commit(false), {"label": "Commit", "icon": "success",
		"tooltip": "Write the stamp into the ground: one undo step (Enter; Shift+Enter keeps the ghost)", "available": placed})
	shell.bind_action("stamp.cancel", func() -> void: stamp.cancel(), {"label": "Cancel", "icon": "close",
		"tooltip": "Take the ghost back (Esc)", "available": placed})
	shell.bind_action("stamp.fit_selection", func() -> void:
		ctx.tools.set_tool(st)
		StampActions.fit_selection(self), {"label": "Fit to selection",
		"tooltip": "Level the ground under the selected building-sized object: a flat pad stamp sized to its footprint (+3 m), ready to commit"})
	shell.bind_action("stamp.make_pad", func() -> void: StampActions.make_pad(self), {"label": "Make this a Pad",
		"tooltip": "Turn the ghost into a Pad entity (Add > Pad): flat ground that stays editable, clears trees, can be asphalt or gravel",
		"available": func() -> String:
			if not stamp.has_stamp():
				return has_stamp.call()
			return "" if stamp.spec.mode == "level" and StampActions.pad_shape(stamp.spec) != "" else "Only a Level stamp of the rectangle, rounded, round or hexagon shape"})
	shell.menus.add_separator("Tools")
	for a: String in ["stamp.commit", "stamp.cancel", "stamp.fit_selection", "stamp.make_pad"]:
		shell.add_action_item("Tools/Stamp", ctx.actions.label(a), a)
	shell.add_action_item("Tools", "Reset sculpt...", "terrain.reset_sculpt")
	shell.add_action_item("Tools", "Import heightmap...", "terrain.import_heightmap")
	shell.add_action_item("Tools", "Bake sculpt into heightmap...", "terrain.bake_sculpt")
	shell.add_legend_provider(func() -> Array:  # the hatched areas the build overrides (shown while a Terrain tool is active)
		if layer == null or not layer.show_hatch:
			return []
		return [["## Set by the build (hatched)"], ["Building pads", Color(HeightRelief.HATCH[1], 1.0)],
			["Road and rail beds", Color(HeightRelief.HATCH[2], 1.0)], ["Edge fade", Color(HeightRelief.HATCH[4], 1.0)]])


func setup(p_ctx: EditorContext) -> void:
	ctx = p_ctx
	name = "BrushPanel"
	tool_settings = ctx.tool_settings if ctx.tool_settings != null else ToolSettings.new(cfg_path.get_base_dir().path_join("tool_settings.cfg"), cfg_path)
	stamps = StampLibrary.new(str(ctx.project.get("dir", "")) if ctx.project is Dictionary else "")
	stamp.commit_requested.connect(func(keep: bool) -> void:
		var st: BrushTool = tools.get("stamp")
		if st != null:
			st.stamp_commit(keep))
	_build()
	register_channel("height", "Sculpt", HeightChannel.new())
	register_channel("ground", "Paint", SurfaceChannel.new())  # M1 / V1: the paint layers (look and vegetation are the layer's)
	(channel("ground") as SurfaceChannel).ground = channel("height") as HeightChannel


# --- tools and channels ------------------------------------------------------------------------

## A brush tool became active: its channel, its declaration in the ToolPanel.
func use_tool(t: BrushTool) -> void:
	tool = t
	if active != t.channel_id:
		set_active(t.channel_id)
	if tool_panel.tool != t:
		tool_panel.bind_tool(t)
	prepare()


func tool_of(id: String) -> BrushTool:
	return tools.get(id)


## A channel the brush tools paint with ("height", "ground", "scatter"; the Scatter feature registers its own).
func register_channel(id: String, title: String, channel: BrushChannel, _unused: Callable = Callable()) -> void:
	_channels[id] = {"title": title, "channel": channel}
	_order.append(id)
	if active == "":
		set_active(id)


func channel(id: String = "") -> BrushChannel:
	var c = _channels.get(id if id != "" else active)
	return c["channel"] if c != null else null


func channel_ids() -> Array:
	return _order.duplicate()


## The active tool's channel (tests call it too).
func set_active(id: String) -> void:
	if not _channels.has(id):
		return
	active = id
	channel_changed.emit(id)


## The active (else the last used) brush tool becomes the map's tool.
func activate() -> void:
	if ctx.tools != null and tool != null:
		ctx.tools.set_tool(tool)


# --- the island layer and its source ---------------------------------------------------------

## The island layer the brush works on: the selection's layer when it is an island, else the first enabled island layer.
func island_layer() -> String:
	var doc := ctx.doc
	var sel: String = str(ctx.selection.primary) if ctx.selection != null and "primary" in ctx.selection else ""
	if sel != "" and doc.has_entity(sel):
		var l := doc.layer_of(sel) if doc.get_entity(sel).kind != "layer" else sel
		if _is_island(l):
			return l
	for l: String in doc.ids_of_kind("layer"):
		if _is_island(l):
			return l
	return ""


func _is_island(l: String) -> bool:
	var e: Entity = ctx.doc.get_entity(l)
	return e != null and str(e.props.get("kind", "")) == "island" and bool(e.props.get("enabled", true))


## Sets the height channel up for the island layer (tiles, source export, locked areas); starts `heightsrc.py export` in the
## background when the export is missing. False (and a warning) without an island layer.
func prepare() -> bool:
	var l := island_layer()
	var hc := channel("height") as HeightChannel
	if l == "" or hc == null:
		post(Messages.WARNING, "No island layer to sculpt or paint: add one (File > New project makes an island)")
		return false
	_layer_label.text = "Island: " + ctx.doc.display_name(l)
	var pdir := str(ctx.project.get("dir", ""))
	if stamps.project_dir != pdir:  # ST-3: the project's own stamps
		stamps.project_dir = pdir
		stamps.reload()
		stamps_changed.emit("")
	if hc.layer != l or hc.store == null:
		hc.setup(ctx.doc, l, str(ctx.project.get("dir", "")), str(ctx.project.get("build", "")))
	if hc.src == null:
		export_source()
	var sc := channel("ground") as SurfaceChannel
	if sc != null and (sc.layer != l or sc._doc != ctx.doc):
		sc.setup(ctx.doc, l, str(ctx.project.get("dir", "")))
		if data_sets != null:
			data_sets._changed()
	return true


## `heightsrc.py export` as a background job; on success the height channel reloads its source (source_ready).
func export_source() -> void:
	var dir := str(ctx.project.get("dir", ""))
	if _exporting or dir == "" or ctx.runner == null:
		return
	var job := BuildRunner.py_job("height source", "tools/editor/heightsrc.py", ["export", dir, "--out",
		str(ctx.project.get("build", "")), "--json"])
	job["quiet"] = true
	job["soft"] = true
	var mid := [0]  # UI-2: a progress card; a failure is a problem of source "terrain" until the next export reads
	job["after"] = func(j: Dictionary) -> Variant:
		_exporting = false
		var hc := channel("height") as HeightChannel
		var fail := ""
		if int(j.get("exit", 1)) == 0 and hc != null and hc.layer != "":
			hc.setup(ctx.doc, hc.layer, dir, str(ctx.project.get("build", "")))
			if hc.src == null:
				fail = "The island's height export is unreadable"
			source_ready.emit()
		else:
			fail = "Could not read the island's heights"
		if ctx.messages != null:
			ctx.messages.set_problems("terrain", [{"severity": "error", "text": fail + ": the relief and the brush values are off",
				"action": {"label": "Try again", "call": export_source}}] if fail != "" else [])
			ctx.messages.end_job(mid[0], Messages.ERROR if fail != "" else Messages.SUCCESS, fail if fail != "" else "Heights loaded: the relief follows the brush")
		return null
	if ctx.runner.start([job]):
		_exporting = true
		if ctx.messages != null:
			mid[0] = ctx.messages.begin_job("Reading the island's heights", {"output": false})


# --- brush settings --------------------------------------------------------------------------

## The active tool's mode's declared Brush set (UI-3; null before install made the tools). Edits go here, `brush` follows it.
func brush_props() -> ToolProps:
	return tool.brush_props() if tool != null else null


## Runs a `brush.*` key action through the active brush tool's sets (UI-3: the first SetRef that declares it owns it); false when unused.
func run_key(action: String) -> bool:
	return tool != null and tool.run_set_key(action)


## Why the ground cannot be painted here, whoever asks (the map's tools, the game's Paint tool: GamePaint); "" = it can.
func paint_refusal() -> String:
	var l := island_layer()
	if l == "":
		return "No island to work on: File > New project makes one"
	if str(ctx.doc.get_prop(l, "terrain.base")) == "vanilla":
		return "Painting works on new islands; a vanilla-base layer keeps the game's own ground (not yet)"
	return ""


## Ends the running stroke of a channel, drawn over the world rect `rect`: ONE undo step. False = it changed nothing.
func commit_stroke(ch: BrushChannel, rect: Rect2) -> bool:
	var cmd: Command = ch.end_stroke()
	if cmd != null and ctx.doc.frozen:
		cmd.undo(ctx.doc)  # frozen meanwhile: no undo step may be missing for a changed ground
		cmd = null
	if cmd == null:
		return false
	ctx.doc.execute(cmd)
	note_stroke(rect)
	return true


## The tool committed a stroke over `rect` (world).
func note_stroke(rect: Rect2) -> void:
	last_stroke = rect
	stroke_done.emit(rect)


## UI-2: a message of the brush feature (refusals = WARNING with their fix; results = INFO).
func post(level: int, text: String, opts: Dictionary = {}) -> void:
	_last_info = text
	if ctx != null and ctx.messages != null:
		ctx.messages.post(level, text, opts)


## Legacy (the Paint / Scatter options, until UI-5): an INFO message (the info line it used to fill is gone).
func set_info(text: String) -> void:
	post(Messages.INFO, text)


## The last message of the brush feature (tests).
func info() -> String:
	return _last_info


# --- layout ----------------------------------------------------------------------------------

func _build() -> void:
	add_theme_constant_override("separation", 6)
	tool_panel = ToolPanel.new()  # UI-3: the active brush tool's declared sets (bound by install / use_tool)
	add_child(tool_panel)
	_layer_label = Label.new()
	_layer_label.theme_type_variation = "DimLabel"
	add_child(_layer_label)


## "Reset sculpt...": asks, then clears every sculpt tile in ONE undo step.
func _ask_reset_sculpt() -> void:
	var hc := channel("height") as HeightChannel
	if hc == null or not prepare() or ctx.doc.frozen:
		post(Messages.WARNING, "Nothing to reset (or the project is frozen: work on a copy)")
		return
	var d := ConfirmationDialog.new()
	d.dialog_text = "Throw away all sculpting on this island? The base shape stays; Undo brings it back."
	d.confirmed.connect(func() -> void:
		var cmd := hc.reset_sculpt()
		if cmd == null:
			post(Messages.INFO, "Nothing was sculpted")
		else:
			ctx.doc.execute(cmd)
			post(Messages.INFO, "Sculpt reset (Undo brings it back)")
		d.queue_free())
	d.canceled.connect(d.queue_free)
	add_child(d)
	d.popup_centered()


# --- the Paint channel (M1, V1): the layers are BrushDataSets' sections ---------------------------

## 1-9 from the tool: select a paint layer by its place in the list.
func select_ground_layer(i: int) -> bool:
	var sc := channel("ground") as SurfaceChannel
	var ls := sc.paint_layers() if sc != null else []
	if i < 0 or i >= ls.size():
		return false
	data_sets.select_layer(ls[i])
	post(Messages.INFO, "Paint layer: " + ctx.doc.display_name(ls[i]))
	return true


## All looks a paint layer can have: the Tool panel opens (from its rail too) with the list of them down.
func show_looks() -> void:
	ctx.shell.set_mode_panel_collapsed(false)
	ctx.shell.show_tab("brush")
	await get_tree().process_frame  # the panel gets its place first: the list opens under it
	await get_tree().process_frame
	var list := find_child("layer_list", true, false)
	if list != null and (list.look as OptionButton).is_visible_in_tree():
		(list.look as OptionButton).show_popup()


## Alt+click / Pick layer: the layer just picked is the selected one.
func show_ground_layer() -> void:
	var sc := channel("ground") as SurfaceChannel
	if data_sets != null:
		data_sets.paint_layers.notify()
		data_sets._changed()
	post(Messages.INFO, "Paint layer: " + (ctx.doc.display_name(sc.active) if sc.active != "" else "none here"))


## Flatten target after Alt+click: it is the Flatten set's height (the ToolPanel shows it).
func show_flatten_target(h: float) -> void:
	if tool_settings != null:
		BrushSets.flatten(tool_settings).apply("height", h)
	post(Messages.INFO, "Flatten height: %.1f m" % h)
