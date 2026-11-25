class_name VanillaLayer
extends MapLayer
## VE slice 2 (docs/work-plans/editor-push-2026-10-22.md §2.5a, VE): the vanilla world's editable objects on the map, edited in place.
## Draws, once zoomed in past MIN_SCALE px/m, a faint dot per object of the shared vanilla index (ctx.vanilla_index, VX tiles,
## loaded on worker threads; made by a background job the first time) in its category's colour (statics, props, lights; View >
## Map layers > Vanilla objects). Edited objects are highlighted where vanilla has them: an amber ring, a line to where the edit
## moves them, a red cross for a delete. The Select tool asks it about a press that hit no entity (MapLayer hit / describe /
## activate): a CLICK on a dot only describes the object (status bar + an Edit / Delete box on the map, a white ring), the
## document is untouched; a DRAG from a dot makes its `edit` entity (VanillaEdits.create_edit, the Base edits layer on first use)
## and moves it, one undo step. Moving an edit's marker (any way: drag, Inspector, paste) keeps its offset / position in step
## through its MoveRules rule (VanillaEdits.move_commands, a model rule), so the build and the live move follow the marker.
## VE3: the dot under the mouse gets a ring and its readable name; several objects under the cursor: the box offers a
## "which one?" list and Alt+click cycles through them; a legend names the colours; View > Map layers > Vanilla object
## kinds switches categories on and off; names are readable ("Streetlight rural A (51x49 house)"), never raw targets.

const MIN_SCALE := 0.3  ## px per metre from which vanilla objects are drawn
const PICK_PX := 7.0
const DOT_PX := 3.0
const COLOURS := {"static": Color(0.75, 0.75, 0.8, 0.35), "prop": Color(0.55, 0.85, 1.0, 0.5), "light": Color(1.0, 0.9, 0.4, 0.6),
	"effect": Color(1.0, 0.5, 0.9, 0.45), "decal": Color(0.7, 1.0, 0.6, 0.4), "sound": Color(0.6, 0.6, 1.0, 0.4), "ao": Color(0.5, 0.5, 0.5, 0.3)}
const EDITED := Color(1.0, 0.7, 0.2, 0.95)
const DELETED := Color(1.0, 0.3, 0.25, 0.95)
const INDEX_RETRY_MS := 3000
const DESCRIBED := Color(1.0, 1.0, 1.0, 0.95)
const HOVER_MS := 40  ## the hovered dot is looked up at most this often
const STACK_M := 0.3  ## parts closer than this are one thing (a prefab's pieces): the shortest model name stands for them

var ctx: EditorContext
var cats: Dictionary = {}  ## category id -> true: drawn and clickable (default: the index's defaults)
var status := ""  ## why nothing is drawn ("", "zoom in", "making the vanilla object index...")
var _seg_cache: Dictionary = {}  # "tile|cat" -> [scale, PackedVector2Array of world segments]
var _origins: Dictionary = {}  # edit id -> [target, Vector3 vanilla position or null]
var _job_started := false
var described: Dictionary = {}  ## the record of the last clicked object ({} = none): ringed, the box's Edit / Delete act on it
var box: PanelContainer  ## the Edit / Delete box (made on the first click, a child of the map)
var _box_text: Label
var _box_which: OptionButton  ## "which one?": several objects under the click
var hovered: Dictionary = {}  ## the record under the mouse ({} = none)
var candidates_shown: Array = []  ## the records the last click found under the cursor, nearest first (the box's list)
var pick_index := 0  ## which of them is described
var force_cycle := false  ## tests: act as if Alt is held
var _map: MapView
var _hover_at := -1000000
var _hover_w := Vector2.ZERO
var _hover_timer := false
var _menu_done := false
var _next_try := 0


func _init(p_ctx: EditorContext = null) -> void:
	id = "vanilla"
	z = 35  # above the polygons, under the entities: our own markers stay on top
	ctx = p_ctx
	if ctx != null:
		ctx.doc.bus.entity_changed.connect(_on_changed)
		ctx.vanilla_index.tiles_loaded.connect(func(_n: Array) -> void: _seg_cache.clear())


func toggle_label() -> String:
	return "Vanilla objects"


func _index_ready() -> bool:
	var vi := ctx.vanilla_index
	if vi.is_ready():
		return true
	var now := Time.get_ticks_msec()
	if now < _next_try:
		return false
	_next_try = now + INDEX_RETRY_MS
	if vi.load_manifest():
		if cats.is_empty():
			cats = vi.default_categories()
		return true
	if not _job_started and ctx.runner != null:
		var a := VanillaIndex.command()
		_job_started = ctx.runner.start([BuildRunner.py_job("Vanilla object index", a[0], Array(a.slice(1)))])
	status = "making the vanilla object index (once, a few seconds)..."
	return false


# --- drawing -----------------------------------------------------------------------------------

func draw(map: MapView) -> void:
	if ctx == null:
		return
	if _map != map:
		_map = map
		map.world_cursor.connect(_on_cursor)
	if map.scale_px < MIN_SCALE:
		status = "zoom in to see vanilla objects"
		_draw_edits(map)
		return
	if not _index_ready():
		return
	status = ""
	var vi := ctx.vanilla_index
	var wr := MapBackdrop.view_world_rect(map.center, map.scale_px, map.size)
	vi.request(wr)
	vi.poll()
	map.draw_set_transform_matrix(MapBackdrop.world_xform(map.center, map.scale_px, map.size))
	var w := DOT_PX / map.scale_px
	for n: String in vi.tiles_in(wr):
		var cols := vi.tile_columns(n)
		if cols.is_empty():
			continue
		for c: Dictionary in vi.categories:
			var cat := str(c["id"])
			if not cats.has(cat):
				continue
			var segs := _segments(n, cat, cols, map.scale_px)
			if not segs.is_empty():
				map.draw_multiline(segs, COLOURS.get(cat, Color(1, 1, 1, 0.4)), w)
	map.draw_set_transform_matrix(Transform2D.IDENTITY)
	_draw_edits(map)
	if not described.is_empty():
		map.draw_arc(map.world_to_screen(Vector2(described["pos"].x, described["pos"].z)), 9.0, 0.0, TAU, 24, DESCRIBED, 2.0)
	if not hovered.is_empty():
		_draw_hover(map)
	_draw_legend(map)
	_ensure_menu()


## World-space segments (a dot = a segment DOT_PX long at the current zoom) of one tile's objects of one category; cached per zoom.
func _segments(tile: String, cat: String, cols: Dictionary, scale: float) -> PackedVector2Array:
	var key := tile + "|" + cat
	var hit = _seg_cache.get(key)
	if hit != null and is_equal_approx(hit[0], scale):
		return hit[1]
	var vi := ctx.vanilla_index
	var xz: PackedVector2Array = cols["xz"]
	var cls: PackedInt32Array = cols["cls"]
	var bits: PackedInt32Array = cols["bits"]
	var ci := -1
	for i in vi.categories.size():
		if str(vi.categories[i]["id"]) == cat:
			ci = i
	var d := Vector2(DOT_PX / scale, 0.0)
	var out := PackedVector2Array()
	for i in int(cols["n"]):
		if vi.category_index(cls[i]) != ci or ((bits[i] >> 8) & VanillaIndex.FLAG_TWIN) != 0:
			continue  # near-detail twins sit under their far shell: one dot per building
		out.append(xz[i] - d * 0.5)
		out.append(xz[i] + d * 0.5)
	_seg_cache[key] = [scale, out]
	return out


## Edited vanilla objects: a ring where vanilla has them, a line to the edit's marker if it moves them, a cross for a delete.
func _draw_edits(map: MapView) -> void:
	var doc := ctx.doc
	for id_: String in doc.ids_of_kind("edit"):
		var o = _origin_of(id_)
		if not (o is Vector3):
			continue
		var at := map.world_to_screen(Vector2(o.x, o.z))
		if not Rect2(Vector2(-20, -20), map.size + Vector2(40, 40)).has_point(at):
			continue
		var e: Entity = doc.get_entity(id_)
		if str(e.props.get("op", "move")) == "delete":
			map.draw_line(at + Vector2(-6, -6), at + Vector2(6, 6), DELETED, 2.0)
			map.draw_line(at + Vector2(-6, 6), at + Vector2(6, -6), DELETED, 2.0)
			continue
		map.draw_arc(at, 7.0, 0.0, TAU, 20, EDITED, 1.5)
		var to := map.world_to_screen(doc.world_pos(id_))
		if to.distance_to(at) > 3.0:
			map.draw_dashed_line(at, to, EDITED, 1.2, 4.0)


## Where vanilla has an edit's object (VX record of its target; null while that tile is not loaded). Cached per target.
func _origin_of(edit_id: String):
	var t := str(ctx.doc.get_entity(edit_id).props.get("target", ""))
	var c = _origins.get(edit_id)
	if c != null and c[0] == t and c[1] != null:
		return c[1]
	var p := VanillaIndex.parse_target(t)
	var pos = null
	if not p.is_empty() and ctx.vanilla_index.is_ready():
		var rec := ctx.vanilla_index.find_id(str(p["loc"]), int(p["src"]), int(p["oid"]))
		if not rec.is_empty():
			pos = rec["pos"]
		else:
			var w := VanillaEdits._v3(ctx.doc.get_entity(edit_id).props.get("pos"))
			ctx.vanilla_index.request(Rect2(Vector2(w.x, w.z) - Vector2(30, 30), Vector2(60, 60)))
	_origins[edit_id] = [t, pos]
	return pos


# --- hit test / click --------------------------------------------------------------------------

## The vanilla object under a screen point ({} = none): the nearest drawn one within PICK_PX.
func object_at(map: MapView, screen: Vector2, load: bool = true) -> Dictionary:
	if ctx == null or not visible or map.scale_px < MIN_SCALE or not ctx.vanilla_index.is_ready():
		return {}
	var best := ctx.vanilla_index.nearest(map.screen_to_world(screen), PICK_PX / map.scale_px, cats, load)
	if best.is_empty():
		return best
	# a prefab's parts stand on one spot (a street lamp: base, pole pieces, lantern): take its main model, the shortest name
	# (streetlight_rural_a before streetlight_rural_a_pole3), so the edit is named after the whole thing
	var at := Vector2(best["pos"].x, best["pos"].z)
	for e: Dictionary in ctx.vanilla_index.objects_in(Rect2(at - Vector2(0.3, 0.3), Vector2(0.6, 0.6)), {str(best["category"]): true}, 64):
		var m := str(e["model"]).get_file()
		if m != "" and m.length() < str(best["model"]).get_file().length():
			best = e
	return best


## VE3: every object (prefab stacks merged: the shortest model name) within PICK_PX of a screen point, nearest first.
func candidates(map: MapView, screen: Vector2) -> Array:
	if ctx == null or not visible or map.scale_px < MIN_SCALE or not ctx.vanilla_index.is_ready():
		return []
	var w := map.screen_to_world(screen)
	var r := PICK_PX / map.scale_px
	var vi := ctx.vanilla_index
	var area := Rect2(w - Vector2(r, r), Vector2(r, r) * 2.0)
	for n: String in vi.tiles_in(area):
		vi.load_now(n)
	var stacks: Dictionary = {}  # "x|z|category" on the STACK_M grid -> record
	for e: Dictionary in vi.objects_in(area, cats, 512):
		var at := Vector2(e["pos"].x, e["pos"].z)
		if at.distance_to(w) > r:
			continue
		var key := "%d|%d|%s" % [roundi(at.x / STACK_M), roundi(at.y / STACK_M), str(e["category"])]
		var have: Dictionary = stacks.get(key, {})
		var m := str(e["model"]).get_file()
		if have.is_empty() or (m != "" and m.length() < str(have["model"]).get_file().length()):
			stacks[key] = e
	var out: Array = stacks.values()
	out.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		return Vector2(a["pos"].x, a["pos"].z).distance_squared_to(w) < Vector2(b["pos"].x, b["pos"].z).distance_squared_to(w))
	return out


func hit(map: MapView, screen: Vector2) -> String:
	var rec := object_at(map, screen)
	return "" if rec.is_empty() else VanillaEdits.pretty_record(rec, false)


## A click: says what the object is and offers Edit / Delete (the box). Several objects there: a "which one?" list, and a
## click again with Alt held takes the next one. Never changes the document.
func describe(map: MapView, screen: Vector2) -> String:
	var cands := candidates(map, screen)
	if cands.is_empty():
		described = {}
		candidates_shown = []
		if box != null:
			box.visible = false
		map.queue_redraw()
		return ""
	var same := cands.size() == candidates_shown.size() and _targets(cands) == _targets(candidates_shown)
	pick_index = (pick_index + 1) % cands.size() if same and (force_cycle or Input.is_key_pressed(KEY_ALT)) else 0
	candidates_shown = cands
	return _describe_pick(map)


## Describes candidates_shown[pick_index]: the box (with the list when there are several), the status bar, the ring.
func _describe_pick(map: MapView) -> String:
	var rec: Dictionary = candidates_shown[pick_index]
	described = rec
	var have := VanillaEdits.existing_edit(ctx.doc, str(rec["target"]))
	var text := "%s · %s%s" % [VanillaEdits.pretty_record(rec), str(rec.get("class", "")),
		(" · edited (%s)" % ctx.doc.display_name(have)) if have != "" else ""]
	_show_box(map, text, have != "")
	if ctx.shell != null:
		var more := " (%d of %d here: Alt+click for the next)" % [pick_index + 1, candidates_shown.size()] if candidates_shown.size() > 1 else ""
		ctx.shell.say("Vanilla %s%s: drag it to move it, or Edit / Delete" % [text, more])
	map.queue_redraw()
	return text


static func _targets(recs: Array) -> Array:
	return recs.map(func(r: Dictionary) -> String: return str(r["target"]))


# --- hover, legend, kinds menu (VE3; drawing in VanillaLegend) -----------------------------------

## At most one lookup per HOVER_MS; the newest position of a throttled burst is looked up when the interval ends (the
## mouse usually stops inside a burst: the hover must show where it stopped).
func _on_cursor(w: Vector2) -> void:
	_hover_w = w
	if _map == null or _hover_timer:
		return
	var wait := HOVER_MS - (Time.get_ticks_msec() - _hover_at)
	if wait > 0:
		_hover_timer = true
		(Engine.get_main_loop() as SceneTree).create_timer(wait / 1000.0).timeout.connect(func() -> void:
			_hover_timer = false
			_hover_now())
		return
	_hover_now()


func _hover_now() -> void:
	_hover_at = Time.get_ticks_msec()
	if _map == null or not is_instance_valid(_map):
		return
	var rec := object_at(_map, _map.world_to_screen(_hover_w), false)  # loaded tiles only: hovering never reads files
	if str(rec.get("target", "")) != str(hovered.get("target", "")):
		hovered = rec
		_map.queue_redraw()


func _draw_hover(map: MapView) -> void:
	VanillaLegend.draw_hover(map, hovered)


## UI-1b: the colour legend lives in the viewport header's Layers ▾ > Legend (registered once with the shell), not over the map.
func _draw_legend(_map: MapView) -> void:
	if _legend_done or ctx.shell == null:
		return
	_legend_done = true
	ctx.shell.add_legend_provider(func() -> Array:
		if not visible or status != "" or not ctx.vanilla_index.is_ready():
			return []
		return VanillaLegend.legend_rows(ctx.vanilla_index.categories, cats, COLOURS))


var _legend_done := false


func _ensure_menu() -> void:
	if _menu_done or ctx.shell == null or not ctx.vanilla_index.is_ready():
		return
	_menu_done = true
	VanillaLegend.add_kinds_menu(ctx.shell, ctx.vanilla_index.categories, cats, set_category)


## Switches a category on or off (the kinds menu; tests).
func set_category(cid: String, on: bool) -> void:
	if on:
		cats[cid] = true
	else:
		cats.erase(cid)
	hovered = {}
	if _map != null:
		_map.queue_redraw()


## A drag from a dot: the object's edit (made now, or the existing one), which the Select tool's drag then moves.
func activate(map: MapView, screen: Vector2) -> String:
	var rec := object_at(map, screen)
	if rec.is_empty():
		return ""
	return edit_record(rec)


## The edit of a vanilla object record (made if missing; one undo step; existing one reused). op "delete": the edit deletes it
## (an existing edit is switched to delete). Returns the edit's id.
func edit_record(rec: Dictionary, op: String = "move") -> String:
	var res := {"action": "edit", "target": str(rec["target"]), "loc": str(rec["location"]), "record": rec, "pos": rec["pos"],
		"cls": str(rec["class"]), "target_kind": "static" if int(rec["src"]) != VanillaIndex.SRC_BLO else "object",
		"oid": "%012x" % int(rec["oid"])}
	var r := VanillaEdits.create_edit(ctx.doc, res, rec["pos"], op)
	if r["reused"] and op == "delete" and str(ctx.doc.get_entity(r["edit"]).props.get("op", "move")) != "delete":
		ctx.doc.set_property(r["edit"], "op", "delete")
	return r["edit"]


func _show_box(map: MapView, text: String, edited: bool) -> void:
	if box == null:
		box = PanelContainer.new()
		box.name = "VanillaObjectBox"
		var row := HBoxContainer.new()
		box.add_child(row)
		_box_text = Label.new()
		_box_text.clip_text = true
		_box_text.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		_box_text.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		row.add_child(_box_text)
		_box_which = OptionButton.new()
		_box_which.name = "BoxWhich"
		_box_which.tooltip_text = "Several objects are here: pick the one you mean (or Alt+click on the map for the next)"
		_box_which.item_selected.connect(func(i: int) -> void:
			pick_index = i
			_describe_pick(map))
		row.add_child(_box_which)
		for b: Array in [["Edit", "Make this object's edit in Base edits and select it (then drag it, or change it in the Inspector)",
				func() -> void: _on_box("move", map)], ["Delete", "Remove this object from the game (an edit with op delete; Ctrl+Z undoes it)",
				func() -> void: _on_box("delete", map)],
				["Whole location", "Move the whole location this object belongs to (every building piece, its collision and objects): an edit "
					+ "of the location in Base edits, turned about this point; the running game follows at once",
				func() -> void: _on_box_location(map)], ["×", "Close", func() -> void: _close_box(map)]]:
			var btn := Button.new()
			btn.text = b[0]
			btn.tooltip_text = b[1]
			btn.name = "Box" + ("Close" if b[0] == "×" else str(b[0]).replace(" ", ""))
			btn.pressed.connect(b[2])
			row.add_child(btn)
		map.add_child(box)
	_box_text.text = text
	_box_which.clear()
	for i in candidates_shown.size():
		_box_which.add_item("%d. %s" % [i + 1, VanillaEdits.pretty_record(candidates_shown[i], false)])
	_box_which.visible = candidates_shown.size() > 1
	if _box_which.visible:
		_box_which.select(pick_index)
	(box.get_child(0).get_node("BoxEdit") as Button).text = "Select edit" if edited else "Edit"
	box.visible = true
	_box_text.tooltip_text = text
	var want := _box_text.get_theme_font("font").get_string_size(text, HORIZONTAL_ALIGNMENT_LEFT, -1,
		_box_text.get_theme_font_size("font_size")).x + 4.0
	_box_text.custom_minimum_size.x = want
	box.reset_size()
	if box.size.x > map.size.x - 16.0:  # long names: the text is cut (full in its tooltip), the buttons stay visible
		_box_text.custom_minimum_size.x = maxf(80.0, want - (box.size.x - (map.size.x - 16.0)))
		box.reset_size()
	box.position = Vector2(8, map.size.y - box.size.y - 8)


## The box's Edit / Delete: the edit (one undo step), selected. Then the box closes.
func _on_box(op: String, map: MapView) -> void:
	if described.is_empty():
		return
	var id_ := edit_record(described, op)
	map.selection.set_single(id_)
	if ctx.shell != null:
		ctx.shell.say(("Deleting vanilla %s (Ctrl+Z undoes it)" if op == "delete" else "Editing vanilla %s: drag it or change it in the Inspector") % VanillaEdits.pretty_record(described))
	_close_box(map)


## SL-B3: the box's Whole location: the location edit (pivot = the described object), selected. Then the box closes.
func _on_box_location(map: MapView) -> void:
	if described.is_empty() or str(described.get("location", "")) == "":
		return
	var r := VanillaEdits.create_location_edit(ctx.doc, str(described["location"]), described["pos"])
	map.selection.set_single(r["edit"])
	if ctx.shell != null:
		ctx.shell.say("Moving the whole vanilla location %s: drag the marker or turn it (the game follows; Play / Sync builds it)"
			% str(described["location"]).get_file())
	_close_box(map)


func _close_box(map: MapView) -> void:
	described = {}
	if box != null:
		box.visible = false
	map.queue_redraw()


# --- edits changed ------------------------------------------------------------------------------

func _on_changed(id_: String, props: Array) -> void:
	if props.has("target") and ctx.doc.has_entity(id_) and ctx.doc.get_entity(id_).kind == "edit":
		_origins.erase(id_)
