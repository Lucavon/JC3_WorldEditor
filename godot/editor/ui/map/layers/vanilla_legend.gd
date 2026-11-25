class_name VanillaLegend
extends RefCounted
## VE3 helpers of the vanilla objects layer (ui/map/layers/vanilla_layer.gd), kept apart so the layer stays about drawing and
## clicking: the hovered dot's ring + name, the colour legend, the View > Map layers > Vanilla object kinds menu. Static and
## stateless: the layer owns `hovered`, `cats` and when to call these.

const HOVER := Color(1.0, 1.0, 1.0, 0.75)
const KINDS_MENU := "View/Map layers/Vanilla object kinds"
const LAYERS_KINDS_MENU := "@layers/Vanilla object kinds"  ## the same in the viewport header's Layers ▾ (Shell.LAYERS_MENU)


## The hovered object: a ring and its readable name on a dark tag.
static func draw_hover(map: MapView, rec: Dictionary) -> void:
	var at := map.world_to_screen(Vector2(rec["pos"].x, rec["pos"].z))
	map.draw_arc(at, 6.5, 0.0, TAU, 20, HOVER, 1.5)
	var font := ThemeDB.fallback_font
	var t := VanillaEdits.pretty_record(rec)
	var sz := font.get_string_size(t, HORIZONTAL_ALIGNMENT_LEFT, -1, 11)
	var p := at + Vector2(10, -10)
	map.draw_rect(Rect2(p - Vector2(3, 11), sz + Vector2(6, 4)), Color(0.08, 0.08, 0.1, 0.8))
	map.draw_string(font, p, t, HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color.WHITE)


## The legend rows of the categories drawn now (`cats`: id -> true; `colours`: id -> Color), for the Layers ▾ legend (UI-1b).
static func legend_rows(categories: Array, cats: Dictionary, colours: Dictionary) -> Array:
	var rows: Array = []
	for c: Dictionary in categories:
		if cats.has(str(c["id"])):
			rows.append([str(c.get("label", c["id"])), Color(colours.get(str(c["id"]), Color(Color.WHITE, 0.4)), 1.0)])
	return ([["## Vanilla objects"]] + rows) if not rows.is_empty() else []


## View > Map layers > Vanilla object kinds and the same in Layers ▾: one toggle action per category (view.vanilla_kind.<id>), so both
## menus show the same state; `set_category(id, on)` is called on a toggle.
static func add_kinds_menu(shell, categories: Array, cats: Dictionary, set_category: Callable) -> void:
	for c: Dictionary in categories:
		var cid := str(c["id"])
		var id := "view.vanilla_kind." + cid
		shell.bind_action(id, func() -> void: set_category.call(cid, not cats.has(cid)), {"label": str(c.get("label", cid)),
			"checked": func() -> bool: return cats.has(cid)})
		shell.add_action_item(KINDS_MENU, str(c.get("label", cid)), id)
		shell.add_action_item(LAYERS_KINDS_MENU, str(c.get("label", cid)), id)
