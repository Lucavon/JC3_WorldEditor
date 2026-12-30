class_name FinderPanel
extends VBoxContainer
## FO (docs/work-plans/editor-push-2026-10-22.md FO): the search of the Assets panel (UI-6; it was the Find tab). One search box over
##   Kinds and tools      the kinds of the Assets and the tools of every mode by label and keywords ("car park", "house", "beach"); a
##                        click starts adding that kind / picks that tool
##   Models               the model catalogue (props with a vanilla template, buildings) by readable name / path; favourites ★
##                        and the recent picks first; a click starts placing it (the palette's place tool), dragging it onto the
##                        map places one there
##   In this project      entities by name, kind or model; a click selects and frames it
##   Vanilla near the view  vanilla objects of the visible map (VX index) by model / class / place; a click centres the map
##                        on it and describes it (the vanilla layer's Edit / Delete box)
## DECISION (default taken): the Models tab stays the browser (previews, its own window); Find searches everything and hands a
## model over to the palette. Every word typed must match (as in the Models search); results refresh 0.2 s after typing stops.

signal status(text: String)

const LIMIT_MODELS := 30
const LIMIT_ENTITIES := 50
const LIMIT_VANILLA := 50
const LIMIT_PLACES := 12
const DEBOUNCE_S := 0.2
const MODEL_KINDS := ["chaos_object", "prop", "building"]

var ctx: EditorContext
var map: MapView
var palette: AssetsPanel
var search: LineEdit
var tree: Tree
var _wait: Timer
var _root: TreeItem
var _places: EarthPlaces  ## W5: the Earth place index of a project with its own world (loaded at the first search)


func setup(p_ctx: EditorContext, p_map: MapView, p_palette: AssetsPanel) -> void:
	ctx = p_ctx
	map = p_map
	palette = p_palette
	name = "Find"
	size_flags_vertical = Control.SIZE_EXPAND_FILL
	search = LineEdit.new()
	search.placeholder_text = "Find models, your objects, vanilla objects (Ctrl+F)"
	search.clear_button_enabled = true
	search.text_changed.connect(func(_t: String) -> void: _wait.start())
	search.text_submitted.connect(func(_t: String) -> void:
		_wait.stop()
		refresh())
	add_child(search)
	_wait = Timer.new()
	_wait.one_shot = true
	_wait.wait_time = DEBOUNCE_S
	_wait.timeout.connect(refresh)
	add_child(_wait)
	tree = Tree.new()
	tree.hide_root = true
	tree.columns = 2
	tree.set_column_expand(1, false)
	tree.set_column_custom_minimum_width(1, 28)
	tree.size_flags_vertical = Control.SIZE_EXPAND_FILL
	tree.custom_minimum_size.y = 200
	tree.item_activated.connect(func() -> void: activate(tree.get_selected()))
	tree.item_mouse_selected.connect(func(_p: Vector2, b: int) -> void:
		if b == MOUSE_BUTTON_LEFT:
			activate(tree.get_selected()))
	tree.button_clicked.connect(_on_star)
	tree.set_drag_forwarding(_drag_from_tree, Callable(), Callable())
	add_child(tree)
	if map != null:  # dropping a model from the results onto the map places one there
		map.add_drop_handler(_can_drop_on_map, _drop_on_map)
		tree_exiting.connect(func() -> void:
			if is_instance_valid(map):
				map.remove_drop_handler(_drop_on_map))
	refresh()


## Ctrl+F: the Assets' search box, text selected.
func focus() -> void:
	palette.focus()


# --- results ------------------------------------------------------------------------------------------

## Rebuilds the three sections for the current text (empty: favourites and recent models only).
func refresh() -> void:
	tree.clear()
	_root = tree.create_item()
	var text := search.text.strip_edges()
	if text != "":
		_fill_places(text)
		_fill_kinds(text)
	_fill_models(text)
	if text != "":
		_fill_entities(text)
		_fill_vanilla(text)
		if _root.get_child_count() == 0:  # nothing matched: say so, and what can be found (a blank panel says nothing)
			var h := tree.create_item(_root)
			h.set_text(0, places().empty_hint(text))
			h.set_autowrap_mode(0, TextServer.AUTOWRAP_WORD_SMART)
			h.set_selectable(0, false)
			h.set_selectable(1, false)
			h.set_custom_color(0, EditorTheme.color("dim"))
			h.set_metadata(0, {"type": "hint"})


func _section(title: String, n: int) -> TreeItem:
	var s := tree.create_item(_root)
	s.set_text(0, "%s (%d)" % [title, n])
	s.set_selectable(0, false)
	s.set_selectable(1, false)
	s.set_custom_color(0, EditorTheme.color("dim"))
	return s


## The Earth place index of this project's world (empty for a vanilla-world project): loaded at the first search.
func places() -> EarthPlaces:
	if _places == null:
		_places = EarthPlaces.for_doc(ctx.doc) if ctx != null and ctx.doc != null else EarthPlaces.new()
	return _places


## W5: places of the project's world by name in any of the data's 11 languages (Paris, Roma, Moskau, France), and "X, Z" typed as numbers.
## Metadata: {type: "location", rec} / {type: "xz", pos}.
func _fill_places(text: String) -> void:
	var rows: Array = []
	var at = EarthPlaces.parse_xz(text)
	if at != null:
		rows.append({"type": "xz", "pos": at})
	for r: Dictionary in places().search(text, LIMIT_PLACES):
		rows.append({"type": "location", "rec": r})
	if rows.is_empty():
		return
	var s := _section("Places: click to go there", rows.size())
	for m: Dictionary in rows:
		var it := tree.create_item(s)
		if m["type"] == "xz":
			it.set_text(0, "Go to X %s, Z %s" % [str(snappedf((m["pos"] as Vector2).x, 0.1)), str(snappedf((m["pos"] as Vector2).y, 0.1))])
			it.set_tooltip_text(0, "The map moves to this world point")
		else:
			var r: Dictionary = m["rec"]
			it.set_text(0, "%s  [%s]" % [r["name"], EarthPlaces.describe(r)])
			it.set_tooltip_text(0, "%s: X %.0f, Z %.0f" % [r["name"], r["x"], r["z"]])
		it.set_metadata(0, m)


## The vanilla objects belong to the vanilla world only: a project with a world of its own (Europe) lists none.
static func shows_vanilla(doc: Document) -> bool:
	return WorldBounds.of_doc(doc).is_vanilla()


## Kinds and tools by label and keywords (UI-6). Metadata: {type: "kind", kind} / {type: "action", action}.
func _fill_kinds(text: String) -> void:
	var rows: Array = palette.matching_kinds(text) if palette != null else []
	if rows.is_empty():
		return
	var s := _section("Kinds and tools", rows.size())
	for r: Array in rows:
		var it := tree.create_item(s)
		var key: String = r[0]
		it.set_text(0, str(r[1]))
		if key.begins_with("kind:"):
			it.set_icon(0, EditorIcons.icon(EditorIcons.kind_icon(key.substr(5)), EditorIcons.SIZE_SMALL))
			it.set_metadata(0, {"type": "kind", "kind": key.substr(5)})
			it.set_tooltip_text(0, "Add: %s (click)" % r[1])
		else:
			it.set_metadata(0, {"type": "action", "action": key.substr(7)})
			it.set_tooltip_text(0, ctx.actions.tooltip(key.substr(7)) if ctx != null and ctx.actions != null else str(r[1]))


## Models: favourites + recent (always), then catalogue matches. Metadata: {type: "model", kind, preset, label}.
func _fill_models(text: String) -> void:
	var rows: Array = []
	var seen := {}
	for k: String in MODEL_KINDS:
		var recent: Array = ModelPrefs.recent(k)
		for r in ModelPrefs.favourites(k) + recent:
			if r is Dictionary and not seen.has(str(r["label"])) and _matches(str(r["label"]), text):
				seen[str(r["label"])] = true
				rows.append({"kind": k, "preset": r.get("preset", {}), "label": str(r["label"])})
	if text != "":
		for k: String in MODEL_KINDS:
			for e: Dictionary in ModelCatalog.filter(ModelCatalog.entries(k), text, "", k == "prop", false, LIMIT_MODELS, true):
				var lab := ModelCatalog.pick_label(k, e)
				if not seen.has(lab):
					seen[lab] = true
					rows.append({"kind": k, "preset": ModelCatalog.preset_of(k, e), "label": lab, "n": int(e.get("n", 0))})
	if rows.is_empty():
		return
	var s := _section("Models: click to place, drag onto the map" if text != "" else "Favourite and recent models", rows.size())
	for r: Dictionary in rows.slice(0, LIMIT_MODELS + 16):
		var it := tree.create_item(s)
		var stem := str(r["label"]).substr(str(r["label"]).find(" ") + 1)
		it.set_text(0, ModelCatalog.pretty_name(stem.get_file().get_basename()) if not r["kind"] in ModelCatalog.NAMED else (stem if r["kind"] == "building" else stem + " (chaos object)"))
		it.set_tooltip_text(0, "%s\n%s%s" % [r["label"], "used %d times in vanilla" % r["n"] if r.has("n") and int(r["n"]) > 0 else "",
			"" if r["kind"] != "building" else "a vanilla building to clone"])
		r["type"] = "model"
		it.set_metadata(0, r)
		var fav := ModelPrefs.is_favourite(str(r["kind"]), str(r["label"]))
		it.add_button(1, _star_icon(fav), 0, false, "Unstar" if fav else "Star: always listed here")


## The project's entities whose name, kind label or model matches. Metadata: {type: "entity", id}.
func _fill_entities(text: String) -> void:
	var doc := ctx.doc
	var rows: Array = []
	for id: String in doc.entities:
		var e: Entity = doc.get_entity(id)
		if e.kind == "layer":
			continue
		var hay := "%s %s %s %s %s" % [doc.display_name(id), e.kind, Schemas.kind_label(e.kind), str(e.props.get("asset", "")),
			str(e.props.get("source", e.props.get("target", "")))]
		if _matches(hay, text):
			rows.append(id)
			if rows.size() >= LIMIT_ENTITIES:
				break
	if rows.is_empty():
		return
	var s := _section("In this project: click to select", rows.size())
	for id: String in rows:
		var it := tree.create_item(s)
		it.set_text(0, "%s  [%s]" % [doc.display_name(id), Schemas.short_label(doc.get_entity(id).kind)])
		it.set_metadata(0, {"type": "entity", "id": id})


## Vanilla objects of the visible map (loaded tiles; the rest load for the next search). Metadata: {type: "vanilla", rec}.
func _fill_vanilla(text: String) -> void:
	var vi := ctx.vanilla_index
	if map == null or not vi.is_ready() or not shows_vanilla(ctx.doc):
		return
	var view := MapBackdrop.view_world_rect(map.center, map.scale_px, map.size)
	if view.size.x > 4096.0:  # zoomed far out: the area around the centre only
		view = Rect2(map.center - Vector2(2048, 2048), Vector2(4096, 4096))
	var rows: Array = []
	var seen := {}
	for r: Dictionary in vi.objects_in(view, {}, 20000):
		var hay := "%s %s %s %s" % [str(r["model"]).get_file(), VanillaEdits.pretty_record(r), str(r["class"]), str(r["location"]).get_file()]
		var key := "%s|%d|%d" % [str(r["model"]), roundi(r["pos"].x), roundi(r["pos"].z)]  # prefab pieces on one spot: once
		if not seen.has(key) and _matches(hay, text):
			seen[key] = true
			rows.append(r)
	rows.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		return Vector2(a["pos"].x, a["pos"].z).distance_squared_to(map.center) < Vector2(b["pos"].x, b["pos"].z).distance_squared_to(map.center))
	if rows.is_empty():
		return
	var s := _section("Vanilla near the view: click to show", rows.size())
	for r: Dictionary in rows.slice(0, LIMIT_VANILLA):
		var it := tree.create_item(s)
		it.set_text(0, VanillaEdits.pretty_record(r))
		it.set_tooltip_text(0, "%s · %s" % [str(r["class"]), str(r["model"])])
		it.set_metadata(0, {"type": "vanilla", "rec": r})


static func _matches(hay: String, text: String) -> bool:
	var h := hay.to_lower()
	for w in text.to_lower().split(" ", false):
		if h.find(w) < 0:
			return false
	return true


# --- actions ------------------------------------------------------------------------------------------

## A result clicked: place the model / select the entity / show the vanilla object.
func activate(it: TreeItem) -> void:
	if it == null or not (it.get_metadata(0) is Dictionary):
		return
	var m: Dictionary = it.get_metadata(0)
	match str(m.get("type", "")):
		"kind":
			palette.start(str(m["kind"]))
		"action":
			if ctx != null and ctx.actions != null:
				ctx.actions.run(str(m["action"]))
		"model":
			palette._on_chosen(str(m["kind"]), m["preset"], str(m["label"]))
			palette.browser.remember(str(m["kind"]), m["preset"], str(m["label"]))
			status.emit("Placing %s: click the map (R turns it, Esc stops)" % it.get_text(0))
			if map != null:
				map.grab_focus()
		"entity":
			ctx.selection.set_single(str(m["id"]))
			if map != null:
				map.frame_selection()
			status.emit("Selected %s" % ctx.doc.display_name(str(m["id"])))
		"location":
			var pr: Dictionary = m["rec"]
			if map != null:
				map.focus_rect(EarthPlaces.view_rect(pr))
				map.grab_focus()
			status.emit("%s, %s: X %.0f, Z %.0f" % [pr["name"], EarthPlaces.describe(pr), pr["x"], pr["z"]])
		"xz":
			var p: Vector2 = m["pos"]
			if map != null:
				map.focus_rect(Rect2(p - Vector2(300, 300), Vector2(600, 600)))
				map.grab_focus()
			status.emit("Moved the map to X %.0f, Z %.0f" % [p.x, p.y])
		"vanilla":
			var r: Dictionary = m["rec"]
			var at := Vector2(r["pos"].x, r["pos"].z)
			map.focus_rect(Rect2(at - Vector2(40, 40), Vector2(80, 80)))
			var vl = map.layer("vanilla")
			if vl != null and vl.has_method("describe"):
				vl.describe(map, map.world_to_screen(at))


func _on_star(it: TreeItem, _col: int, _id: int, _b: int) -> void:
	var m = it.get_metadata(0)
	if not (m is Dictionary) or str(m.get("type", "")) != "model":
		return
	var on := not ModelPrefs.is_favourite(str(m["kind"]), str(m["label"]))
	ModelPrefs.set_favourite(str(m["kind"]), str(m["label"]), m["preset"], on)
	status.emit(("Starred %s: always listed in Find" if on else "Unstarred %s") % it.get_text(0))
	refresh()


func _star_icon(on: bool) -> Texture2D:
	var img := Image.create(14, 14, false, Image.FORMAT_RGBA8)
	img.fill(Color.TRANSPARENT)
	var c := EditorTheme.color("warn") if on else EditorTheme.color("faint")
	for y in 14:
		for x in 14:
			var p := Vector2(x - 6.5, y - 6.5)
			var a := atan2(p.y, p.x) + PI / 2.0
			var r := 6.5 * (0.5 + 0.5 * absf(cos(2.5 * a)))  # a 5-pointed star outline, filled
			if p.length() <= r:
				img.set_pixel(x, y, c)
	return ImageTexture.create_from_image(img)


# --- drag a model onto the map --------------------------------------------------------------------------

func _drag_from_tree(at: Vector2):
	var it := tree.get_item_at_position(at)
	if it == null or not (it.get_metadata(0) is Dictionary) or str(it.get_metadata(0).get("type", "")) != "model":
		return null
	var l := Label.new()
	l.text = it.get_text(0)
	tree.set_drag_preview(l)
	return {"finder_model": it.get_metadata(0)}


func _can_drop_on_map(_at: Vector2, data) -> bool:
	return data is Dictionary and data.has("finder_model")


## A model dropped on the map: one placed there (the place tool stays on for more clicks).
func _drop_on_map(at: Vector2, data) -> void:
	var m: Dictionary = data["finder_model"]
	palette._on_chosen(str(m["kind"]), m["preset"], str(m["label"]))
	palette.browser.remember(str(m["kind"]), m["preset"], str(m["label"]))
	if map.tool is PlaceTool:
		(map.tool as PlaceTool).place_at(map, map.screen_to_world(at))
