class_name TextureLru
extends RefCounted
## OP-8: a texture cache with a fixed cap. The map's sculpt relief, hatch and paint textures were made for every tile and never
## dropped (worst case 1 GB per kind on a 65 km world); now a layer keeps them here, draws the tiles it shows, and the least recently
## used ones go once the cap is passed. A dropped texture is made again from the image or the store when its tile is shown again,
## which is cheap. The cap is a fixed number of bytes (no VRAM detection: it is a scheduling input, never an output), the same on every machine.
## Use is a stamp (a counter), not a reordering: a draw touches thousands of tiles per frame at a far zoom, and the order is only
## needed when the cap is passed.

var cap_bytes := 0  ## bytes of textures kept (a tile's size is given on put)
var cap_entries := 1 << 30  ## entries kept: bounds the entries that hold no texture (a tile without hatch is remembered as null)
var evicted := 0  ## entries dropped so far

var _items: Dictionary = {}  # key -> texture (or null)
var _sizes: Dictionary = {}  # key -> bytes
var _stamp: Dictionary = {}  # key -> the tick of its last use / put
var _tick := 0
var _bytes := 0


func _init(p_cap_bytes: int, p_cap_entries: int = 1 << 30) -> void:
	cap_bytes = p_cap_bytes
	cap_entries = p_cap_entries


func has(key) -> bool:
	return _items.has(key)


## The texture of `key` (null when none, also for a remembered "no texture"); it counts as just used.
func use(key):
	var tex = _items.get(key)
	if tex != null or _items.has(key):
		_tick += 1
		_stamp[key] = _tick
	return tex


## Peeks without counting as a use.
func peek(key):
	return _items.get(key)


func put(key, tex, bytes: int) -> void:
	if _items.has(key):
		_bytes -= int(_sizes[key])
	_items[key] = tex
	_sizes[key] = bytes
	_bytes += bytes
	_tick += 1
	_stamp[key] = _tick


## Drops the least recently used entries until both caps hold; returns their keys. A caller that shows at most what the cap holds
## (BrushLayer draws no more tiles than fit) never loses a tile it drew this frame.
func trim() -> Array:
	var gone: Array = []
	if _bytes <= cap_bytes and _items.size() <= cap_entries:
		return gone
	var keys := _items.keys()
	keys.sort_custom(func(a, b) -> bool: return int(_stamp[a]) < int(_stamp[b]))
	for key in keys:
		if _bytes <= cap_bytes and _items.size() <= cap_entries:
			break
		_bytes -= int(_sizes[key])
		_items.erase(key)
		_sizes.erase(key)
		_stamp.erase(key)
		gone.append(key)
		evicted += 1
	return gone


func erase(key) -> void:
	if _items.has(key):
		_bytes -= int(_sizes[key])
		_items.erase(key)
		_sizes.erase(key)
		_stamp.erase(key)


func clear() -> void:
	_items.clear()
	_sizes.clear()
	_stamp.clear()
	_bytes = 0


func size() -> int:
	return _items.size()


func bytes() -> int:
	return _bytes


## The keys, least recently used first.
func keys() -> Array:
	var ks := _items.keys()
	ks.sort_custom(func(a, b) -> bool: return int(_stamp[a]) < int(_stamp[b]))
	return ks
