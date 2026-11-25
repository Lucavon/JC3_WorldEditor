class_name PrefabPreview
extends RefCounted
## A prefab drawn as a plan: its `layout` ([[kind, x, z, yaw], ...] in the prefab frame, written by tools/editor/prefab.py) as small
## marks, buildings largest. Used for the picker thumbnails and the ghost under the cursor while placing.

const COLOURS := {"building": Color("ffb454"), "prefab": Color("7fd18b"), "light": Color("ffe27a"), "prop": Color("8fb4ff"), "static": Color("b9a0ff"),
	"plant": Color("5fbf6f"), "decal": Color("c9c9c9"), "group": Color("00000000")}
const SIZES := {"building": 14, "prefab": 10, "static": 8, "prop": 7, "light": 6, "plant": 6}


static func colour_of(kind: String) -> Color:
	return COLOURS.get(kind, Color("a0a0a8"))


static func size_of(kind: String) -> int:
	return int(SIZES.get(kind, 3))


## The plan as a square image `px` wide; the longest extent of the layout fills it.
static func image(item: Dictionary, px: int = 64) -> Image:
	var img := Image.create(px, px, false, Image.FORMAT_RGBA8)
	img.fill(Color(0.13, 0.14, 0.16, 1.0))
	var lay: Array = item.get("layout", [])
	var ext := 4.0
	for p: Array in lay:
		ext = maxf(ext, maxf(absf(float(p[1])), absf(float(p[2]))))
	ext *= 1.15
	var half := px / 2.0
	var scale := (half - 4.0) / ext
	for p: Array in lay:
		var kind := str(p[0])
		var col := colour_of(kind)
		if col.a == 0.0:
			continue
		var s := maxi(2, roundi(size_of(kind) * px / 64.0))
		var x := roundi(half + float(p[1]) * scale) - s / 2
		var y := roundi(half + float(p[2]) * scale) - s / 2
		img.fill_rect(Rect2i(clampi(x, 0, px - s), clampi(y, 0, px - s), s, s), col)
	return img
