class_name BrushLayer
extends MapLayer
## The sculpt's live relief over the E2 backdrop (docs/brush-design.md §3.6, §7): the tiles of the sculpt store that are on screen, drawn
## from the float source + deltas (HeightRelief, recomputed only where a stroke changed something, within a pixel budget per frame), and,
## while the brush tool is active, the hatched areas the build overrides (pads, road beds, edge fade from the last build's
## locked.png). Drawn just above the backdrop, under the grid, polygons and entities. M1: the painted ground of every visible paint
## layer in its colour (alpha = its share), 4 m per pixel, rebuilt only where a stroke changed it.
## PN: painted ground that changes nothing in the game (too steep, under water, a road: SurfaceChannel.blocked_at) gets slanted
## warning-coloured lines on top.
## OP-8: only the tiles in view are shaded and drawn, and each kind (relief, hatch, paint) keeps its textures in a TextureLru with a
## fixed cap, so texture memory and the cost of a frame follow the screen, not the sculpted area (docs/work-plans/optimization-plan.md).

const BUDGET := 20000  # relief pixels per frame (4 m pixels; a 128 m dab dirties ~4,000)
const HATCH_PER_FRAME := 4  # hatch tiles made per frame (~5 ms each)
const PAINT_PER_FRAME := 8  # paint overlay tiles rebuilt per frame (~2 ms each)
const PAINT_ALPHA := 0.6
const PAINT_RES := 128
const MASK_RES := 32  ## PN: cells per side of a tile's "nothing grows here" mask (16 m)
const MASK_MIN_PX := 64.0  ## no lines while a tile is smaller on screen (they would run into each other)
const MARK_MIN_SHARE := 13  ## painted this much (of 255) = the lines show; their strength does not follow the share, a light touch is as useless as a full one
const CAP_BYTES := 128 * 1048576  ## textures kept per kind (relief, hatch, paint): the least recently shown go first
const TILE_BYTES := HeightRelief.RES * HeightRelief.RES * 4  ## a relief or hatch tile, RGBA8 (64 KiB)
const PAINT_TILE_BYTES := PAINT_RES * PAINT_RES * 2  ## a paint tile, LA8 (32 KiB)
const HATCH_ENTRIES := 1 << 15  ## hatch tiles remembered, those without hatch included (they hold no texture)

var panel  ## the BrushPanel (untyped: the panel owns the channels)
var show_hatch := false  ## the brush tool turns it on while active
var relief: HeightRelief
var _tex := TextureLru.new(CAP_BYTES)  # Vector2i -> ImageTexture (relief)
var _hatch_tex := TextureLru.new(CAP_BYTES, HATCH_ENTRIES)  # Vector2i -> ImageTexture | null (no hatch in that tile)
var _store: TileStore
var _map: MapView
var _paint_tex := TextureLru.new(CAP_BYTES)  # Vector3i(paint layer number, i, j) -> ImageTexture (one cache, one cap, for every paint layer)
var _paint_dirty: Dictionary = {}  # same keys -> true
var _paint_no: Dictionary = {}  # paint layer id -> its number in the keys above
var _shown_memo: Dictionary = {}  # the relief tiles drawn last frame: {vis, near, n, tiles}; reused while the view and the images are the same
var _paint_stores: Dictionary = {}  # paint layer id -> TileStore (connected)
var _paint_keys: Dictionary = {}  # paint layer id -> {Vector2i: true}: the tiles that exist (read once, kept by the store's changes)
var _looks: Dictionary = {}
var _masks: Dictionary = {}  # PN: tile key (as _paint_tex) -> PackedByteArray MASK_RES^2 (1 = painted ground of this layer changes nothing there), empty = grows everywhere
var _mask_sig: Dictionary = {}  # paint layer id -> what its masks were made for (its limits, the height export)
var _ground_store: TileStore
var _sculpt_store: Sculpt3dStore


func _init(p_panel = null) -> void:
	id = "brush"
	z = 7
	panel = p_panel


func toggle_label() -> String:
	return "Sculpt relief"


## The relief of the panel's height channel (re-made when the channel moved to another layer / store).
func _relief() -> HeightRelief:
	var hc: HeightChannel = panel.channel("height") if panel != null else null
	if hc == null or hc.store == null:
		return null
	if relief == null or _store != hc.store:
		_store = hc.store
		relief = HeightRelief.new(hc)
		relief.mark_all()
		_tex.clear()
		_hatch_tex.clear()
		hc.store.changed.connect(func(_r: Rect2) -> void:
			if _map != null:
				_map.queue_redraw())
	return relief


## The store tiles (indices of the 512 m tiles) a world rectangle touches, inside a layer `extent` tiles wide; an empty rect when none.
static func visible_tiles(world: Rect2, origin: Vector2, extent: Vector2i) -> Rect2i:
	var lo := ((world.position - origin) / TileStore.TILE_M).floor()
	var hi := ((world.end - origin) / TileStore.TILE_M).floor()
	var a := Vector2i(maxi(int(lo.x), 0), maxi(int(lo.y), 0))
	var b := Vector2i(mini(int(hi.x), extent.x - 1), mini(int(hi.y), extent.y - 1))
	if b.x < a.x or b.y < a.y:
		return Rect2i()
	return Rect2i(a, b - a + Vector2i.ONE)


## A view of more tiles than a cache holds (`cap`) shades and draws the square of tiles around `near` that it does hold: the rest would only
## be made and dropped again every frame. `vis` itself when it fits.
static func nearest_window(vis: Rect2i, near: Vector2i, cap: int) -> Rect2i:
	if vis.get_area() <= cap:
		return vis
	var side := maxi(1, int(sqrt(float(cap))))
	var c := near.clamp(vis.position, vis.end - Vector2i.ONE)
	return Rect2i(c - Vector2i(side / 2, side / 2), Vector2i(side, side)).intersection(vis)


## The keys of `have` (a Dictionary keyed by tile) inside `vis`, through the smaller of the two sets; more than `cap` of them: the
## ones nearest `near`.
static func tiles_in(have: Dictionary, vis: Rect2i, near: Vector2i, cap: int) -> Array:
	var out: Array = []
	if have.size() <= vis.get_area():
		for t: Vector2i in have:
			if vis.has_point(t):
				out.append(t)
	else:
		for y in range(vis.position.y, vis.end.y):
			for x in range(vis.position.x, vis.end.x):
				if have.has(Vector2i(x, y)):
					out.append(Vector2i(x, y))
	if out.size() > cap:
		out.sort_custom(func(a: Vector2i, b: Vector2i) -> bool: return (a - near).length_squared() < (b - near).length_squared())
		out.resize(cap)
	return out


func _tile_near(wr: Rect2, origin: Vector2) -> Vector2i:
	var c := ((wr.get_center() - origin) / TileStore.TILE_M).floor()
	return Vector2i(int(c.x), int(c.y))


func draw(map: MapView) -> void:
	_map = map
	var r := _relief()
	if r == null:
		return
	r.channel.sync_origin()  # SH1b: an island moved on the map takes its sculpt relief and hatch along (both count from the origin)
	var st := r.channel.store
	var wr := MapBackdrop.view_world_rect(map.center, map.scale_px, map.size)
	var near := _tile_near(wr, st.origin)
	var vis := nearest_window(visible_tiles(wr, st.origin, _relief_extent(r)), near, _tex.cap_bytes / TILE_BYTES)
	if vis.has_area():
		for t: Vector2i in r.update(BUDGET, vis):
			if _tex.has(t):
				(_tex.peek(t) as ImageTexture).update(r.images[t])
		if r.pending(vis) > 0:
			redraw_next_frame(map)
		if _shown_memo.get("vis") != vis or _shown_memo.get("near") != near or int(_shown_memo.get("n", -1)) != r.images.size() or int(_shown_memo.get("cap", -1)) != _tex.cap_bytes:
			_shown_memo = {"vis": vis, "near": near, "n": r.images.size(), "cap": _tex.cap_bytes, "tiles": tiles_in(r.images, vis, near, _tex.cap_bytes / TILE_BYTES)}
		var base := map.world_to_screen(st.origin)
		var px := TileStore.TILE_M * map.scale_px
		for t: Vector2i in _shown_memo["tiles"]:
			var tex = _tex.use(t)
			if tex == null:
				var img = r.images.get(t)  # null: forgotten since the list was made
				if img == null:
					continue
				tex = ImageTexture.create_from_image(img)
				_tex.put(t, tex, TILE_BYTES)
			map.draw_texture_rect(tex, Rect2(base + Vector2(t) * px, Vector2(px, px)), false)
	_draw_paint(map, wr)
	if show_hatch and vis.has_area():
		_draw_hatch(map, r, wr)
	for t: Vector2i in _tex.trim():
		r.forget(t)  # the texture went: the image goes too, and is shaded again when the tile is shown
	_hatch_tex.trim()
	_paint_tex.trim()


## Tiles along X and Z the height source covers (a tile is 256 nodes).
static func _relief_extent(r: HeightRelief) -> Vector2i:
	if r.channel.src == null:
		return Vector2i.ZERO
	return Vector2i(maxi(1, ceili((r.channel.src.cols - 1) / float(TileStore.TILE))), maxi(1, ceili((r.channel.src.rows - 1) / float(TileStore.TILE))))


## The tiles of the locked image's extent (hatch textures are made a few per frame).
func _extent_tiles(r: HeightRelief) -> Vector2i:
	var lk := r.channel.locked_image()
	if lk == null:
		return Vector2i.ZERO
	return Vector2i(ceili(lk.get_width() * r.channel.locked_mpp() / TileStore.TILE_M), ceili(lk.get_height() * r.channel.locked_mpp() / TileStore.TILE_M))


## The hatch of the locked areas in view (tiles made HATCH_PER_FRAME at a time; a tile with none is remembered as null).
func _draw_hatch(map: MapView, r: HeightRelief, wr: Rect2) -> void:
	var st := r.channel.store
	var limit := _hatch_tex.cap_bytes / TILE_BYTES
	var vis := nearest_window(visible_tiles(wr, st.origin, _extent_tiles(r)), _tile_near(wr, st.origin), limit)
	if not vis.has_area():
		return
	var made := 0
	var drawn := 0
	var base := map.world_to_screen(st.origin)
	var px := TileStore.TILE_M * map.scale_px
	for y in range(vis.position.y, vis.end.y):
		for x in range(vis.position.x, vis.end.x):
			if drawn >= limit:
				return  # more hatched tiles in view than the cache holds: the rest would only be made and dropped again every frame
			var t := Vector2i(x, y)
			var tex = _hatch_tex.use(t)
			if tex == null and not _hatch_tex.has(t):
				if made >= HATCH_PER_FRAME:
					redraw_next_frame(map)
					continue
				var h := r.hatch(t)
				tex = ImageTexture.create_from_image(h) if h != null else null
				_hatch_tex.put(t, tex, TILE_BYTES if h != null else 0)
				made += 1
			if tex != null:
				map.draw_texture_rect(tex, Rect2(base + Vector2(t) * px, Vector2(px, px)), false)
				drawn += 1


## M1: the painted ground of the visible paint layers (SurfaceChannel's stores), the tiles in view only.
func _draw_paint(map: MapView, wr: Rect2) -> void:
	var sc = panel.channel("ground") if panel != null else null
	if sc == null or sc.layer == "":
		return
	if _looks.is_empty():
		_looks = SurfaceChannel.looks()
	var made := 0
	var masked := 0
	var px := TileStore.TILE_M * map.scale_px
	var marks := px >= MASK_MIN_PX
	var limit := _paint_tex.cap_bytes / (PAINT_TILE_BYTES * (2 if marks else 1))  # (a tile and its lines)
	var mark_col := EditorTheme.color("warn", 0.9 if show_hatch else 0.45)
	var cells: Vector2 = Placement.layer_cells(sc._doc, sc.layer)
	var extent := Vector2i(roundi(cells.x * Placement.CELL / TileStore.TILE_M), roundi(cells.y * Placement.CELL / TileStore.TILE_M))
	for pid: String in sc.paint_layers():
		var e: Entity = sc._doc.get_entity(pid)
		if e == null or not bool(e.props.get("visible", true)):
			continue
		var st: TileStore = sc.store_of(pid)
		if _paint_stores.get(pid) != st:
			_paint_stores[pid] = st
			var have := {}
			for t: Vector2i in st.keys():
				have[t] = true
			_paint_keys[pid] = have
			st.changed.connect(func(r: Rect2) -> void: _paint_mark(pid, st, r))
		var near := _tile_near(wr, st.origin)
		var vis := nearest_window(visible_tiles(wr, st.origin, extent), near, limit)
		if not vis.has_area():
			continue
		if not _paint_no.has(pid):
			_paint_no[pid] = _paint_no.size()
		var no: int = _paint_no[pid]
		var col := Color(SurfaceChannel.color_of(sc._doc, pid, _looks), PAINT_ALPHA)
		var base := map.world_to_screen(st.origin)
		_check_masks(sc, pid, no)
		for t: Vector2i in tiles_in(_paint_keys[pid], vis, near, limit):
			var key := Vector3i(no, t.x, t.y)
			if _paint_dirty.has(key) or not _paint_tex.has(key):
				if made >= PAINT_PER_FRAME:
					redraw_next_frame(map)
				else:
					_paint_tex.put(key, _paint_texture(st, t, _paint_tex.peek(key)), PAINT_TILE_BYTES)
					_paint_dirty.erase(key)
					made += 1
			var at := Rect2(base + Vector2(t) * px, Vector2(px, px))
			var tex = _paint_tex.use(key)
			if tex != null:
				map.draw_texture_rect(tex, at, false, col)
			if not marks:
				continue
			if not _masks.has(key):
				if masked >= 1:  # ~10 ms each: one per frame, the paint shows meanwhile
					redraw_next_frame(map)
					continue
				_masks[key] = _mask(sc, pid, st, t)
				masked += 1
				if not (_masks[key] as PackedByteArray).is_empty():
					_paint_dirty[_mark_key(key)] = true
			var mask: PackedByteArray = _masks[key]
			if mask.is_empty():
				continue
			var mk := _mark_key(key)
			if _paint_dirty.has(mk) or not _paint_tex.has(mk):
				if made >= PAINT_PER_FRAME:
					redraw_next_frame(map)
				else:
					_paint_tex.put(mk, _paint_texture(st, t, _paint_tex.peek(mk), mask), PAINT_TILE_BYTES)
					_paint_dirty.erase(mk)
					made += 1
			var lines = _paint_tex.use(mk)
			if lines != null:
				map.draw_texture_rect(lines, at, false, mark_col)


## The cache key of a paint tile's lines (beside the tile's own: one cache, one cap).
static func _mark_key(key: Vector3i) -> Vector3i:
	return Vector3i(-1 - key.x, key.y, key.z)


func _paint_mark(pid: String, st: TileStore, r: Rect2) -> void:
	if not _paint_no.has(pid):
		_paint_no[pid] = _paint_no.size()
	for t: Vector2i in Brush.tiles_in(r, st.origin):
		var key := Vector3i(_paint_no[pid], t.x, t.y)
		_paint_dirty[key] = true
		if not (_masks.get(key, PackedByteArray()) as PackedByteArray).is_empty():
			_paint_dirty[_mark_key(key)] = true
		if _paint_keys.has(pid):
			(_paint_keys[pid] as Dictionary)[t] = true
	if _map != null:
		_map.queue_redraw()


## PN: drops the masks of paint layer `pid` when its limits or the height export changed, and those a sculpt stroke reached.
func _check_masks(sc: SurfaceChannel, pid: String, no: int) -> void:
	var g := sc.ground
	if g != null and g.store != _ground_store:
		_ground_store = g.store
		if _ground_store != null:
			_ground_store.changed.connect(func(r: Rect2) -> void:
				var hit := {}
				for t: Vector2i in Brush.tiles_in(r, g.store.origin):
					hit[t] = true
				_drop_masks(func(k: Vector3i) -> bool: return hit.has(Vector2i(k.y, k.z))))
	var rock: Sculpt3dStore = sc._doc.sculpt3d.get(sc.layer)
	if rock != _sculpt_store:
		_sculpt_store = rock
		_drop_masks(func(_k: Vector3i) -> bool: return true)
		if rock != null:
			var origin := sc.store_of(pid).origin
			rock.changed.connect(func(r: Rect2) -> void:
				var hit := {}
				for t: Vector2i in Brush.tiles_in(r.grow(Sculpt3dStore.CELL), origin):
					hit[t] = true
				_drop_masks(func(k: Vector3i) -> bool: return hit.has(Vector2i(k.y, k.z))))
	var sig := "%s|%s|%s" % [SurfaceChannel.limit_of(sc._doc, pid, "slope", _looks), SurfaceChannel.limit_of(sc._doc, pid, "height", _looks),
		g.src.get_instance_id() if g != null and g.src != null else 0]
	if _mask_sig.get(pid) != sig:
		_mask_sig[pid] = sig
		_drop_masks(func(k: Vector3i) -> bool: return k.x == no)


func _drop_masks(which: Callable) -> void:
	for k: Vector3i in _masks.keys():
		if which.call(k):
			_masks.erase(k)


func _mask(sc: SurfaceChannel, pid: String, st: TileStore, t: Vector2i) -> PackedByteArray:
	var out := PackedByteArray()
	out.resize(MASK_RES * MASK_RES)
	var any := false
	var m := TileStore.TILE_M / MASK_RES
	var o := st.origin + Vector2(t) * TileStore.TILE_M + Vector2(m, m) / 2.0
	for r in MASK_RES:
		for c in MASK_RES:
			if not sc.blocked_at(o + Vector2(c, r) * m, pid, _looks).is_empty():
				out[r * MASK_RES + c] = 1
				any = true
	return out if any else PackedByteArray()


## A tile's shares as a white image whose alpha is the share (the draw modulates it with the layer's colour). With a
## `mask`: only slanted lines over what is painted where the mask says that nothing grows.
static func _paint_texture(st: TileStore, t: Vector2i, old, mask := PackedByteArray()) -> ImageTexture:
	var data = st.get_tile(t)
	var img := Image.create(PAINT_RES, PAINT_RES, false, Image.FORMAT_LA8)
	if data != null:
		var buf := PackedByteArray()
		buf.resize(PAINT_RES * PAINT_RES * 2)
		var step := TileStore.TILE / PAINT_RES
		var per := PAINT_RES / MASK_RES
		for r in PAINT_RES:
			var row := r * step * TileStore.TILE
			for c in PAINT_RES:
				var k := (r * PAINT_RES + c) * 2
				buf[k] = 255
				if mask.is_empty():
					buf[k + 1] = data[row + c * step]
				elif (r + c) % 16 < 4 and mask[(r / per) * MASK_RES + c / per] == 1 and data[row + c * step] >= MARK_MIN_SHARE:
					buf[k + 1] = 255
		img = Image.create_from_data(PAINT_RES, PAINT_RES, false, Image.FORMAT_LA8, buf)
	if old is ImageTexture:
		(old as ImageTexture).update(img)
		return old
	return ImageTexture.create_from_image(img)


## Locked areas changed (a new build): the hatch is read again on the next draw.
func reload_hatch() -> void:
	_hatch_tex.clear()
	if relief != null:
		relief = null


## Textures held now, by kind (tests, the driver's numbers): {relief, hatch, paint} in bytes.
func texture_bytes() -> Dictionary:
	return {"relief": _tex.bytes(), "hatch": _hatch_tex.bytes(), "paint": _paint_tex.bytes()}


