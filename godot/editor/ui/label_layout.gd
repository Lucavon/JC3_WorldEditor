class_name LabelLayout
extends RefCounted
## Map label declutter: labels are placed highest priority first; each tries a few slots around its anchor and is hidden when
## every slot overlaps an already placed label (or leaves the view). Pure geometry, no drawing (MapView draws the result).

const MAX_LABELS := 400  # candidates considered per frame
const PAD := 2.0
const SIDE_GAP := 8.0


## cands: [{text, anchor: Vector2 (screen), size: Vector2 (text box), prio: int, mode: "side" | "centre", ...}] (extra keys are
## passed through). Returns the placed ones, each with `rect: Rect2` (the text box, top-left origin), best priority first.
static func place(cands: Array, bounds: Rect2) -> Array:
	var sorted := cands.duplicate()
	sorted.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		if a["prio"] != b["prio"]:
			return a["prio"] > b["prio"]
		return str(a["text"]) < str(b["text"]))
	if sorted.size() > MAX_LABELS:
		sorted.resize(MAX_LABELS)
	var placed: Array = []
	var taken: Array = []  # Rect2, padded
	for c: Dictionary in sorted:
		var sz: Vector2 = c["size"]
		for r: Rect2 in _slots(c["anchor"], sz, c.get("mode", "side")):
			if not bounds.encloses(r):
				continue
			var hit := false
			for t: Rect2 in taken:
				if t.intersects(r):
					hit = true
					break
			if hit:
				continue
			taken.append(r.grow(PAD))
			var out: Dictionary = c.duplicate()
			out["rect"] = r
			placed.append(out)
			break
	return placed


static func _slots(a: Vector2, s: Vector2, mode: String) -> Array:
	if mode == "centre":
		return [Rect2(a - s * 0.5, s), Rect2(a + Vector2(-s.x * 0.5, s.y * 0.5 + 2), s), Rect2(a + Vector2(-s.x * 0.5, -s.y * 1.5 - 2), s)]
	return [
		Rect2(a + Vector2(SIDE_GAP, -s.y - 2), s),
		Rect2(a + Vector2(SIDE_GAP, 3), s),
		Rect2(a + Vector2(-SIDE_GAP - s.x, -s.y - 2), s),
		Rect2(a + Vector2(-SIDE_GAP - s.x, 3), s),
	]
