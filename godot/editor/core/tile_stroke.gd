class_name TileStroke
extends Command
## One brush stroke = one undo step (docs/brush-design.md §2.1-§2.2): the before / after bytes of every tile the stroke
## changed, zstd-compressed, written back through TileStore.set_raw. The stroke is already applied when the command is made
## (the dabs wrote the tiles while dragging), so the first do() rewrites the same bytes. Scope = the island layer's.

var store: TileStore
var layer := ""
var parts: Array = []  # [[tile Vector2i, before {size, z} | null, after {size, z} | null, TileStore], ...]
var _cost := 0


## store + layer + the store's end_stroke() parts. A part may name its own store as a 4th entry (a paint stroke changes the
## painted layer and scales the others down: several stores, one undo step).
func _init(p_store: TileStore, p_layer: String, raw_parts: Array, p_label: String = "Sculpt stroke") -> void:
	store = p_store
	layer = p_layer
	label = p_label
	for p: Array in raw_parts:
		var b = _pack(p[1])
		var a = _pack(p[2])
		parts.append([p[0], b, a, p[3] if p.size() > 3 else store])
		_cost += (0 if b == null else (b["z"] as PackedByteArray).size()) + (0 if a == null else (a["z"] as PackedByteArray).size())


func _compute_scope(doc: Document) -> String:
	return doc.scope_of(layer)


func do(_doc: Document) -> void:
	for p: Array in parts:
		(p[3] as TileStore).set_raw(p[0], _unpack(p[2]))


func undo(_doc: Document) -> void:
	for p: Array in parts:
		(p[3] as TileStore).set_raw(p[0], _unpack(p[1]))


## Memory the step holds (compressed tile bytes), for the history's cap (A3).
func cost_bytes() -> int:
	return _cost


## Tiles the stroke changed.
func tiles() -> Array:
	return parts.map(func(p: Array) -> Vector2i: return p[0])


static func _pack(bytes):
	if bytes == null:
		return null
	return {"size": (bytes as PackedByteArray).size(), "z": (bytes as PackedByteArray).compress(FileAccess.COMPRESSION_ZSTD)}


static func _unpack(p):
	if p == null:
		return null
	return (p["z"] as PackedByteArray).decompress(int(p["size"]), FileAccess.COMPRESSION_ZSTD)
