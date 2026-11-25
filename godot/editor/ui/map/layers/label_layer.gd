class_name LabelLayer
extends MapLayer
## Entity names on the map, drawn last. Other layers queue candidates during their draw (`queue`); this layer places them (priority
## first, hidden when every slot around the anchor is taken: LabelLayer / LabelLayout) and draws them on a faint backing.

const LABEL_PRIO := {"layer": 90, "province": 70, "region": 60, "building": 50, "landmark": 45, "restart_point": 45, "road": 40,
	"rail": 40, "sea_lane": 40, "patrol_path": 40, "air_spline": 40, "river": 40, "group": 35, "light": 25}

var queued: Array = []  ## candidates of the current frame (tests read it)


func _init() -> void:
	id = "labels"
	z = 90


func toggle_label() -> String:
	return "Names"


static func priority(kind: String) -> int:
	return LABEL_PRIO.get(kind, 10)


## Smallest zoom (px per metre) at which labels of this priority are offered to the declutter pass (the pass hides the rest).
static func min_scale(prio: int) -> float:
	if prio >= 40:
		return 0.0
	return 0.08 if prio >= 25 else 0.2


func queue(map: MapView, text: String, anchor: Vector2, prio: int, col: Color, font_size: int, mode: String) -> void:
	if not visible or not Rect2(Vector2(-200, -40), map.size + Vector2(400, 80)).has_point(anchor):
		return
	var sz := ThemeDB.fallback_font.get_string_size(text, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size)
	queued.append({"text": text, "anchor": anchor, "size": sz, "prio": prio, "color": col, "font_size": font_size, "mode": mode})


func draw(map: MapView) -> void:
	var font := ThemeDB.fallback_font
	for l: Dictionary in LabelLayout.place(queued, Rect2(Vector2.ZERO, map.size)):
		var r: Rect2 = l["rect"]
		map.draw_rect(r.grow(1.0), Color(0.08, 0.1, 0.12, 0.55))
		map.draw_string(font, r.position + Vector2(0, font.get_ascent(l["font_size"])), l["text"], HORIZONTAL_ALIGNMENT_LEFT, -1,
			l["font_size"], l["color"])
