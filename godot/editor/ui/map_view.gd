class_name MapView
extends Control
## 2D world map: the camera (pan with middle / right drag, zoom with the wheel around the cursor, Home = fit the world, F = frame the
## selection), the list of MapLayers it draws (ui/map/layers/*) and hit-tests from the top, and the ToolManager whose active MapTool
## gets every other event (ui/map/tools/*). World X/Z in metres, -Z = north (up). It holds no feature code of its own: selection,
## moving, placing and drawing are tools, backdrop / grid / regions / entities / game are layers (docs/editor-architecture.md §12.3).

signal world_cursor(pos: Vector2)
signal open_properties_requested(id: String)
## UI-1b: a right click (press + release without dragging, MapClicks) at a map position: the map context menu.
signal context_requested(at: Vector2)

const WORLD_MIN := -16384.0  # the vanilla world (a bare map, tests); a project's own rectangle is `world`
const WORLD_MAX := 16384.0
const CELL := 4096.0  # one game cell
const MAX_SCALE := 4.0  # px per metre
const FRAME_MIN_M := 80.0  # F on one entity shows at least this many metres

var doc: Document
## The world the project builds for (project.json `world`; vanilla 32 km without one): fit, pan limit, canvas and grid follow it.
var world := WorldBounds.vanilla()
var center := Vector2.ZERO  # world X/Z at the view centre
var scale_px := 0.02  # px per metre
var cursor_world := Vector2.ZERO  ## world X/Z under the mouse (the last motion event)
var selection: Selection  ## ctx.selection (a bare map in a test makes its own)
## The primary selected entity ("" = none); setting it selects that one entity. Kept for callers that only read / set one id.
var selected: String:
	get:
		return selection.primary
	set(v):
		selection.set_single(v)
var build_dir := ""  ## the project's build folder (ground heights for previews); "" = none
var snap := Snapping.new()  ## SN: grid snap state (toolbar Snap, key G)
var shortcuts := Shortcuts.new()  ## the shared table (ctx.shortcuts); a bare map uses the defaults
var tools := ToolManager.new()
var select_tool := SelectTool.new()
## The active tool (never null: Select is the default).
var tool: MapTool:
	get:
		return tools.active
var gizmos: MapGizmos  ## yaw ring + height handle of the primary selection
var handles: ShapeHandles  ## point handles of a selected border
var boxes: BoxHandles  ## edge and corner handles of a selected box (water box, pad, ...)
var layers: Array[MapLayer] = []
var polygon_layer: PolygonLayer
var label_layer: LabelLayer
var detail_layer: DetailLayer
## E2: the backdrop node (PDA map, island hillshade, vanilla roads / places; owns its toggle bar), drawn by the BackdropLayer.
var backdrop: MapBackdrop
## L1d: the game link overlay (status chip, Follow / Editor mode, camera + player markers), drawn by the GameLayer.
var game_overlay: GameOverlay

var _pan := false
## UI-1b: the action model (ctx.actions); a map-context key that no tool used runs its action when one is bound (view.mode_panel, ...).
var actions: Actions
var _clicks := MapClicks.new()  # UI-1b: right click vs right drag


func setup(p_doc: Document, ctx: EditorContext = null) -> void:
	build_dir = str(ctx.project.get("build", "")) if ctx != null and ctx.project != null else ""
	doc = p_doc
	world = WorldBounds.of_doc(doc)
	if ctx != null and ctx.shortcuts != null:
		shortcuts = ctx.shortcuts
	selection = ctx.selection if ctx != null and ctx.selection != null else Selection.new()
	selection.bind(doc)
	if backdrop == null:
		backdrop = MapBackdrop.new()
		add_child(backdrop)
	backdrop.vanilla_world = world.is_vanilla()
	backdrop.setup(self, doc)
	if game_overlay == null:
		game_overlay = GameOverlay.new()
		add_child(game_overlay)
	game_overlay.setup(self, doc, ctx)
	gizmos = MapGizmos.new(self)
	handles = ShapeHandles.new(self)
	boxes = BoxHandles.new(self)
	polygon_layer = PolygonLayer.new()
	label_layer = LabelLayer.new()
	detail_layer = DetailLayer.new()
	for l: MapLayer in [WorldLayer.new(), BackdropLayer.new(), GridLayer.new(), detail_layer, polygon_layer, RoadLayer.new(), EntityLayer.new(),
			SelectionLayer.new(), GameLayer.new(), label_layer]:
		add_layer(l)
	tools.setup(self, select_tool)
	if ctx != null:
		ctx.tools = tools
	doc.bus.entity_added.connect(func(_i): queue_redraw())
	doc.bus.entity_changed.connect(func(_i, _p): queue_redraw())
	selection.changed.connect(func(_p, _i): queue_redraw())
	clip_contents = true
	focus_mode = Control.FOCUS_CLICK
	fit_world()


## Registers a layer; they are drawn in `z` order (low first) and asked for hits from the top.
func add_layer(l: MapLayer) -> void:
	layers.append(l)
	layers.sort_custom(func(a: MapLayer, b: MapLayer) -> bool: return a.z < b.z)
	queue_redraw()


func layer(id: String) -> MapLayer:
	for l in layers:
		if l.id == id:
			return l
	return null


## Switches the active tool (null = Select).
func set_tool(t: MapTool) -> void:
	tools.set_tool(t)


# --- camera ----------------------------------------------------------------------------------

func fit_world() -> void:
	center = world.rect.get_center()
	scale_px = clampf(minf(size.x, size.y) / world.rect.size.x * 0.95, min_scale(), MAX_SCALE)
	queue_redraw()


## Zooms to a world rectangle (X/Z).
func focus_rect(r: Rect2) -> void:
	center = r.get_center()
	scale_px = clampf(minf(size.x / r.size.x, size.y / r.size.y) * 0.9, min_scale(), MAX_SCALE)
	queue_redraw()


## F: zoom to the selection (its markers and curve points, at least FRAME_MIN_M wide). False when nothing is selected.
func frame_selection() -> bool:
	var r := selection_rect()
	if r.size == Vector2(-1, -1):
		return false
	focus_rect(r)
	return true


## World rectangle around the selected entities (a size of (-1, -1) = nothing positioned is selected): their markers and curve points,
## padded 10 %, at least FRAME_MIN_M wide.
func selection_rect() -> Rect2:
	var r := Rect2()
	var first := true
	for id_: String in selection.ids:
		if not doc.has_entity(id_):
			continue
		var pts := Curves.world_points(doc, id_)
		if pts.is_empty() and doc.has_pos(id_):
			pts = PackedVector2Array([doc.world_pos(id_)])
		for p in pts:
			r = Rect2(p, Vector2.ZERO) if first else r.expand(p)
			first = false
	if first:
		return Rect2(Vector2.ZERO, Vector2(-1, -1))
	r = r.grow(r.size.length() * 0.1)
	var pad := Vector2(maxf(0.0, FRAME_MIN_M - r.size.x), maxf(0.0, FRAME_MIN_M - r.size.y)) * 0.5
	return r.grow_individual(pad.x, pad.y, pad.x, pad.y)


func min_scale() -> float:
	return minf(size.x, size.y) / world.rect.size.x * 0.25 if size.x > 0 else 0.001


func world_to_screen(w: Vector2) -> Vector2:
	return (w - center) * scale_px + size * 0.5


func screen_to_world(s: Vector2) -> Vector2:
	return (s - size * 0.5) / scale_px + center


## Scope used for Ctrl+Z while the map window is focused: that of the selection, else the first layer (A3 removes scopes).
func undo_scope() -> String:
	if selected != "" and doc.has_entity(selected):
		return doc.scope_of(selected)
	var layers_ := doc.ids_of_kind("layer")
	return doc.scope_of(layers_[0]) if not layers_.is_empty() else "project"


func _notification(what: int) -> void:
	if what == NOTIFICATION_RESIZED and doc != null:
		queue_redraw()


# --- hit test --------------------------------------------------------------------------------

## {id, layer}: the entity the topmost layer finds at a screen point ({"id": "", "layer": null} = nothing).
func pick_hit(screen: Vector2) -> Dictionary:
	for i in range(layers.size() - 1, -1, -1):
		var l := layers[i]
		if l.visible:
			var hit := l.pick(self, screen)
			if hit != "":
				return {"id": hit, "layer": l}
	return {"id": "", "layer": null}


func pick(screen: Vector2) -> String:
	return pick_hit(screen)["id"]


# --- drag and drop ---------------------------------------------------------------------------
# Godot gives a Control ONE drop target; features that accept drops on the map (the Find tab's models, ...) register in MapDrops instead.

var drops := MapDrops.new()


## `can_drop(at_position: Vector2, data) -> bool` and `drop(at_position: Vector2, data)`: the first handler whose can_drop says yes gets the drop.
func add_drop_handler(can_drop: Callable, drop: Callable) -> void:
	drops.add(can_drop, drop)


func remove_drop_handler(drop: Callable) -> void:
	drops.remove(drop)


func _can_drop_data(at_position: Vector2, data: Variant) -> bool:
	return drops.handler_for(at_position, data).is_valid()


func _drop_data(at_position: Vector2, data: Variant) -> void:
	var h := drops.handler_for(at_position, data)
	if h.is_valid():
		h.call(at_position, data)


# --- input -----------------------------------------------------------------------------------
# Navigation always belongs to the map; everything else goes to the active tool.

func _gui_input(event: InputEvent) -> void:
	if event is InputEventMouseMotion:
		cursor_world = screen_to_world(event.position)
		world_cursor.emit(cursor_world)
		if game_overlay != null and game_overlay.map_input(self, event): accept_event(); return  # LD-b: dragging the game camera
		if _pan:
			_clicks.feed(event)
			center -= event.relative / scale_px
			_clamp_center()
			queue_redraw()
			return
	elif event is InputEventMouseButton:
		if event.pressed:
			MapClicks.close_popups(self)  # a menu left open (a layer / kinds menu) never stays over the map once you click it
		if game_overlay != null and game_overlay.map_input(self, event): accept_event(); return  # LD-b: camera drag, Alt+click cursor, middle double click
		if (event.shift_pressed or event.ctrl_pressed) and event.button_index in [MOUSE_BUTTON_WHEEL_UP, MOUSE_BUTTON_WHEEL_DOWN] and tools.input(event):
			accept_event()  # Shift / Ctrl+wheel belong to the active tool when it wants them (turn a placement, brush size); otherwise they zoom
			return
		match event.button_index:
			MOUSE_BUTTON_WHEEL_UP:
				_zoom_at(event.position, 1.2)
				return
			MOUSE_BUTTON_WHEEL_DOWN:
				_zoom_at(event.position, 1.0 / 1.2)
				return
			MOUSE_BUTTON_MIDDLE, MOUSE_BUTTON_RIGHT:
				_pan = event.pressed
				if _clicks.feed(event):
					context_requested.emit(event.position)
				return
	elif event is InputEventKey and event.pressed and not event.echo:
		if shortcuts.matches("view.fit_world", event):
			fit_world()
			accept_event()
			return
		if shortcuts.matches("view.frame_selection", event):
			frame_selection()
			accept_event()
			return
	if tools.input(event):
		accept_event()
		return
	if actions != null and event is InputEventKey and event.pressed and not event.echo:
		var act := shortcuts.action_for(event, ([tools.modes.current] if tools.modes != null else []) + shortcuts.active_contexts() + [Shortcuts.MAP])  # UI-4: the mode's keys win
		if act != "" and actions.has_handler(act) and actions.from_keys(act) and actions.run(act):
			accept_event()


func _zoom_at(screen: Vector2, factor: float) -> void:
	var before := screen_to_world(screen)
	scale_px = clampf(scale_px * factor, min_scale(), MAX_SCALE)
	center += before - screen_to_world(screen)
	_clamp_center()
	queue_redraw()


func _clamp_center() -> void:
	center = center.clamp(world.rect.position, world.rect.end)


# --- drawing ---------------------------------------------------------------------------------

func _draw() -> void:
	if doc == null:
		return
	label_layer.queued = []  # layers queue their names during this pass; the label layer places them last
	for l in layers:
		if l.visible:
			l.draw(self)
	tools.active.draw(self)
