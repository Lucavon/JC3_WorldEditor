class_name MapBackdrop
extends Node
## E2 map backdrop, drawn by MapView._draw under everything else (draw_below), so it pans and zooms with the map. Three layers,
## each with a toggle in a small bar at the map's top-left (remembered in user://backdrop.cfg):
##   Map    the game's own PDA map (world_map + zoom1..3 tiles), the level picked by zoom, tiles loaded on worker threads
##   Relief hillshade + height tint + coastline of each island layer's heightmap, at the layer's live origin
##   Roads  vanilla road / rail graph edges (faint lines), province / region borders, settlement points (labels when zoomed in)
## Images and JSON come from tools/editor/backdrop.py (build/backdrop/, keyed by input hashes): run in the background on project
## load and when a layer's terrain settings change (the live, maybe unsaved values are passed with --layers). Every image there
## has row 0 = world Z min (north = up on this map), column 0 = X min, so it is drawn unflipped into its world rect.

const WORLD_MIN := -16384.0
const WORLD_SIZE := 32768.0
const BUSY_SHOW_MS := 300  # S1: work that outlasts this shows the badge and the busy cursor on the map
const MAX_TILES := 192  # cached PDA tile textures (512² RGB8 ~ 0.75 MB each)
const TEXEL_PX := 1.25  # a PDA level is fine enough while one of its texels covers at most this many screen pixels
const ROADS_FINE_SCALE := 0.05  # px per metre from which the 1.5 m road polylines replace the 16 m ones
const PLACE_DOT_SCALE := 0.015
const PLACE_LABEL_SCALE := 0.12  # settlement names only from here (about 8 m per pixel)
const ROAD_COLOURS := {"road": Color(1.0, 0.9, 0.72, 0.34), "major": Color(1.0, 0.86, 0.55, 0.5), "rail": Color(0.95, 0.55, 0.42, 0.55)}
const TOGGLES := [["pda", "Map", "Vanilla PDA map"], ["hillshade", "Relief", "Hillshade of the project's island heightmaps"],
	["roads", "Roads", "Vanilla roads, rails, province borders and settlements"]]

## UI-1b: what the backdrop is doing ("Generating the relief ...", ""); main shows it in the status bar.
signal status_changed(text: String)

var view: Control  # the MapView (duck-typed: center, scale_px, size, screen_to_world)
var doc: Document
var project_path := ""
var show := {"pda": true, "hillshade": true, "roads": true}
## False in a project with its own world (Europe): the PDA map, the vanilla roads, borders and settlements describe the vanilla world, not
## this one (their names would sit over Europe), so they are not drawn there and their toggles are greyed with the reason (main.gd).
var vanilla_world := true
var status := ""

var _levels: Array = []  # [{name, tiles, px, mpp, dir}] coarse to fine
var _tiles: Dictionary = {}  # "level/row_col" -> {tex, used}
var _loading: Dictionary = {}  # same keys, while a worker loads the PNG
var _loaded: Array = []  # [key, Image] from the workers
var _mutex := Mutex.new()
var _islands: Dictionary = {}  # layer id -> {key, size: Vector2, tex: [ImageTexture full, 1/4, 1/16]}
var _roads: Dictionary = {}  # class -> {"fine": PackedVector2Array pairs, "coarse": ...}
var _borders: Array = []  # [[PackedVector2Array closed loop, is_region]]
var _places: Array = []  # [{name, pos: Vector2}]
var _tile_tasks: Array = []  ## WorkerThreadPool ids of the tile loads: _exit_tree waits for them (a task still running at exit crashed the engine)
var _thread: Thread
var _rerun := false
var _debounce: Timer
var _frame := 0
var _busy_since := -1  ## S1: msec when the current background work began (-1 = idle); shown on the map after BUSY_SHOW_MS
var _busy_text := ""
var _busy_overlay: Control  ## S1: the "working" badge + busy cursor over the map (mouse PASS: the map still gets every event)
var _island_imgs: Array = []  ## [lid, key, size, [Image full, 1/4, 1/16]] decoded by a worker, textures are made in _process
var _island_task := -1  ## WorkerThreadPool id of the island decode (-1 none)
var _island_pending := 0  ## decodes started and not yet turned into textures


# --- pure helpers (tests) --------------------------------------------------------------------

## World rect of PDA tile (row, col) of a level with `tiles` tiles per side (row = Z from the north edge, i = row·n + col).
static func tile_rect(tiles: int, row: int, col: int) -> Rect2:
	var ts := WORLD_SIZE / tiles
	return Rect2(WORLD_MIN + col * ts, WORLD_MIN + row * ts, ts, ts)


## (row, col) of the tile holding world X/Z, clamped to the map.
static func tile_of(tiles: int, w: Vector2) -> Vector2i:
	var ts := WORLD_SIZE / tiles
	return Vector2i(clampi(floori((w.y - WORLD_MIN) / ts), 0, tiles - 1), clampi(floori((w.x - WORLD_MIN) / ts), 0, tiles - 1))


## The game's file index of that tile: textures/ui/zoomN/<i>.ddsc.
static func tile_index(tiles: int, w: Vector2) -> int:
	var t := tile_of(tiles, w)
	return t.x * tiles + t.y


## Index into levels (coarse -> fine) of the coarsest one whose texel is at most TEXEL_PX screen pixels; the finest otherwise.
static func pick_level(levels: Array, scale_px: float) -> int:
	for i in levels.size():
		if float(levels[i]["mpp"]) * scale_px <= TEXEL_PX:
			return i
	return levels.size() - 1


## [Vector2i(row, col)] of the tiles a world rect touches.
static func visible_tiles(tiles: int, r: Rect2) -> Array:
	var out: Array = []
	var a := tile_of(tiles, r.position)
	var b := tile_of(tiles, r.end)
	for row in range(a.x, b.x + 1):
		for col in range(a.y, b.y + 1):
			out.append(Vector2i(row, col))
	return out


## Flat [x0, z0, x1, z1, ...] polyline -> segment pairs for draw_multiline (appended to out).
static func append_pairs(out: PackedVector2Array, flat: Array) -> void:
	for i in range(0, flat.size() - 3, 2):
		out.append(Vector2(flat[i], flat[i + 1]))
		out.append(Vector2(flat[i + 2], flat[i + 3]))


## The world rect a view shows (pan/zoom state of a MapView-like control).
static func view_world_rect(center: Vector2, scale_px: float, size: Vector2) -> Rect2:
	var half := size * 0.5 / scale_px
	return Rect2(center - half, half * 2.0)


## Canvas transform that maps world X/Z to the view's screen (the same as MapView.world_to_screen).
static func world_xform(center: Vector2, scale_px: float, size: Vector2) -> Transform2D:
	return Transform2D(0.0, Vector2(scale_px, scale_px), 0.0, size * 0.5 - center * scale_px)


static func workspace() -> String:
	return ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()


static func out_dir() -> String:
	return workspace().path_join("build/backdrop")


static func python() -> String:
	return Paths.python()


## {layer id: layer.json fields} of the document's island layers, JSON-safe (dotted "terrain.x" props folded into terrain{}).
static func layer_overrides(d: Document) -> Dictionary:
	var out := {}
	for lid: String in d.ids_of_kind("layer"):
		var p: Dictionary = d.get_entity(lid).props
		var terrain: Dictionary = (p.get("terrain", {}) as Dictionary).duplicate(true) if p.get("terrain") is Dictionary else {}
		for k: String in p:
			if k.begins_with("terrain."):
				terrain[k.trim_prefix("terrain.")] = p[k]
		out[lid] = {"kind": p.get("kind", ""), "name": p.get("name", ""), "terrain": _json_safe(terrain)}
	return out


static func _json_safe(v):
	if v is Vector2 or v is Vector2i:
		return [v.x, v.y]
	if v is Vector3:
		return [v.x, v.y, v.z]
	if v is Dictionary:
		var d := {}
		for k in v:
			d[k] = _json_safe(v[k])
		return d
	if v is Array:
		return v.map(func(x): return _json_safe(x))
	return v


# --- setup / generation ----------------------------------------------------------------------

func setup(p_view: Control, p_doc: Document) -> void:
	view = p_view
	if doc != null and doc.bus.entity_changed.is_connected(_on_entity_changed):
		doc.bus.entity_changed.disconnect(_on_entity_changed)
	doc = p_doc
	doc.bus.entity_changed.connect(_on_entity_changed)
	if _debounce == null:
		_debounce = Timer.new()
		_debounce.one_shot = true
		_debounce.wait_time = 0.8
		_debounce.timeout.connect(refresh)
		add_child(_debounce)
		_load_settings()
		_build_bar()
	if project_path == "":  # the project Main opened: Project > Open/New (E1, scene reload with this meta), else the command line
		var p: String = Engine.get_meta("jc3_open_project", JC3ProjLoader.new().default_path())
		if FileAccess.file_exists(p.path_join("project.json")):
			project_path = p
	if DisplayServer.get_name() != "headless":  # the headless tests load / generate explicitly
		_load_cached()
		refresh()


## Another project (open/new dialog): call after MapView.setup with the new document.
func set_project(path: String) -> void:
	project_path = path
	_islands.clear()
	_load_cached()
	refresh()


## Runs backdrop.py in the background (vanilla cache once, then the island hillshades); reloads what changed when it ends.
func refresh() -> void:
	if _thread != null and _thread.is_alive():
		_rerun = true
		return
	if _thread != null:
		_thread.wait_to_finish()
	var script := workspace().path_join("tools/editor/backdrop.py")
	var args: Array = [script]
	if project_path != "" and doc != null:
		DirAccess.make_dir_recursive_absolute(out_dir())
		var lf := out_dir().path_join("live_layers.json")
		var f := FileAccess.open(lf, FileAccess.WRITE)
		if f != null:
			f.store_string(JSON.stringify(layer_overrides(doc)))
			f.close()
		args.append_array(["ensure", project_path, "--json", "--layers=" + lf])
	else:
		args.append("vanilla")
	_begin_busy("Generating the map relief…" if project_path != "" else "Generating the vanilla map cache…")
	_thread = Thread.new()
	_thread.start(_run.bind(args))


func _run(args: Array) -> void:
	var out: Array = []
	var code := OS.execute(python(), args, out, true)
	_generated.call_deferred(code, "".join(out))


func _generated(code: int, text: String) -> void:
	var failed := code != 0
	if failed:
		push_warning("backdrop.py failed (%d):\n%s" % [code, text])
	else:
		HeightField.clear_cache()  # backdrop.py ensure also re-exported the islands' ground (heightsrc.py)
	_load_cached(true)
	if _rerun:
		_rerun = false
		refresh()
	elif _island_pending == 0:
		_end_busy()  # nothing left to decode: the map redraw queued by _load_cached is the update
	if failed:
		_set_status("backdrop: generator failed (exit %d)" % code)


func _update_busy_overlay() -> void:
	if _busy_overlay == null:
		return
	var show_it := Time.get_ticks_msec() - _busy_since >= BUSY_SHOW_MS
	if show_it != _busy_overlay.visible:
		_busy_overlay.visible = show_it
	if show_it:
		_busy_overlay.queue_redraw()  # the spinner turns


func _draw_busy() -> void:
	var o := _busy_overlay
	var font := ThemeDB.fallback_font
	var fs := 15
	var ts := font.get_string_size(_busy_text, HORIZONTAL_ALIGNMENT_LEFT, -1, fs)
	var box := Vector2(ts.x + 64.0, 40.0)
	var pos := Vector2((o.size.x - box.x) * 0.5, o.size.y * 0.5 - box.y * 0.5)
	o.draw_rect(Rect2(pos, box), Color(0.06, 0.08, 0.1, 0.88))
	o.draw_rect(Rect2(pos, box), Color(1, 1, 1, 0.25), false, 1.0)
	var c := pos + Vector2(22, box.y * 0.5)
	var a0 := float(Time.get_ticks_msec() % 1000) / 1000.0 * TAU
	o.draw_arc(c, 8.0, a0, a0 + TAU * 0.75, 20, Color(1, 0.9, 0.55), 2.5, true)
	o.draw_string(font, Vector2(pos.x + 44.0, c.y + fs * 0.35), _busy_text, HORIZONTAL_ALIGNMENT_LEFT, -1, fs, Color(1, 1, 1, 0.95))


func _on_entity_changed(id: String, props: Array) -> void:
	var e: Entity = doc.get_entity(id)
	if e == null or e.kind != "layer":
		return
	for p in props:
		if (str(p).begins_with("terrain") and str(p) != "terrain.climate") or str(p) == "kind":  # zones change no heights
			_begin_busy("Updating the map relief…")  # the 0.8 s debounce is part of the wait
			_debounce.start()
			return


func _exit_tree() -> void:
	if _thread != null:
		_thread.wait_to_finish()
	if _island_task >= 0:
		WorkerThreadPool.wait_for_task_completion(_island_task)
	for id: int in _tile_tasks:
		WorkerThreadPool.wait_for_task_completion(id)
	_tile_tasks.clear()


# --- cache loading ---------------------------------------------------------------------------

static func _json(path: String):
	if not FileAccess.file_exists(path):
		return null
	return JSON.parse_string(FileAccess.get_file_as_string(path))


## async: the island images are decoded on a worker and turned into textures in _process (a 4096² PNG blocks ~0.5 s); the busy
## state ends there. Without it (startup, tests) everything is loaded right here.
func _load_cached(async := false) -> void:
	var m = _json(out_dir().path_join("vanilla/manifest.json"))
	if m is Dictionary:
		var levels: Array = m.get("pda", [])
		if levels != _levels:
			_levels = levels
			_tiles.clear()
		if _roads.is_empty():
			_load_roads(out_dir().path_join("vanilla").path_join(str(m.get("roads", "roads.json"))))
			_load_places(out_dir().path_join("vanilla").path_join(str(m.get("places", "places.json"))))
	if project_path != "":
		# backdrop.py names the manifest after project.json's name (a folder renamed by hand keeps its old name)
		var pname := str(doc.meta.get("project", {}).get("name", "")) if doc != null else ""
		if pname == "":
			pname = project_path.get_file().get_basename()
		var pm = _json(out_dir().path_join("projects").path_join(pname + ".json"))
		if pm is Dictionary:
			if async:
				_load_islands_async(pm.get("layers", {}))
			else:
				_load_islands(pm.get("layers", {}))
	if view != null:
		view.queue_redraw()


func _load_islands(layers: Dictionary) -> void:
	for lid in _islands.keys():
		if not layers.has(lid):
			_islands.erase(lid)
	for lid: String in layers:
		var L: Dictionary = layers[lid]
		if _islands.has(lid) and _islands[lid]["key"] == L["key"]:
			continue
		var imgs := _island_images(out_dir().path_join(L["png"]))
		if not imgs.is_empty():
			_make_island(lid, str(L["key"]), Vector2(L["size"][0], L["size"][1]), imgs)


## The full image and its 1/4 and 1/16 copies for the zoomed-out view (no mipmaps on the map's canvas item); [] when unreadable.
## Thread-safe (images only, no textures).
static func _island_images(path: String) -> Array:
	var img := Image.load_from_file(path)
	if img == null or img.is_empty():
		return []
	var imgs: Array = [img]
	for k in 2:
		img = img.duplicate()
		img.resize(maxi(1, img.get_width() / 4), maxi(1, img.get_height() / 4), Image.INTERPOLATE_BILINEAR)
		imgs.append(img)
	return imgs


func _make_island(lid: String, key: String, size: Vector2, imgs: Array) -> void:
	var texs: Array = []
	for im: Image in imgs:
		texs.append(ImageTexture.create_from_image(im))
	_islands[lid] = {"key": key, "size": size, "tex": texs, "px": float(texs[0].get_width())}


## Like _load_islands, but the decoding runs on a worker: _process makes the textures and ends the busy state.
func _load_islands_async(layers: Dictionary) -> void:
	for lid in _islands.keys():
		if not layers.has(lid):
			_islands.erase(lid)
	var jobs: Array = []  # [lid, key, size, path]
	for lid: String in layers:
		var L: Dictionary = layers[lid]
		if _islands.has(lid) and _islands[lid]["key"] == L["key"]:
			continue
		jobs.append([lid, str(L["key"]), Vector2(L["size"][0], L["size"][1]), out_dir().path_join(L["png"])])
	if jobs.is_empty():
		return
	if _island_task >= 0:
		WorkerThreadPool.wait_for_task_completion(_island_task)
	_island_pending += jobs.size()
	_island_task = WorkerThreadPool.add_task(_decode_islands.bind(jobs))
	set_process(true)


func _decode_islands(jobs: Array) -> void:
	for j: Array in jobs:
		var imgs := _island_images(str(j[3]))
		_mutex.lock()
		_island_imgs.append([j[0], j[1], j[2], imgs])
		_mutex.unlock()


# --- S1: busy state ----------------------------------------------------------------------------

func is_busy() -> bool:
	return _busy_since >= 0


## True once the badge is up on the map (the work has lasted more than BUSY_SHOW_MS).
func busy_shown() -> bool:
	return _busy_overlay != null and _busy_overlay.visible


func busy_text() -> String:
	return _busy_text


func _begin_busy(text: String) -> void:
	if _busy_since < 0:
		_busy_since = Time.get_ticks_msec()
	_busy_text = text
	_set_status(text)
	set_process(true)


func _end_busy() -> void:
	_busy_since = -1
	_busy_text = ""
	_set_status("")
	if _busy_overlay != null:
		_busy_overlay.visible = false


func _load_roads(path: String) -> void:
	var r = _json(path)
	if not (r is Dictionary):
		return
	for cls: String in r.get("classes", {}):
		var d := {}
		for lod: String in ["fine", "coarse"]:
			var pairs := PackedVector2Array()
			for line: Array in r["classes"][cls].get(lod, []):
				append_pairs(pairs, line)
			d[lod] = pairs
		_roads[cls] = d


func _load_places(path: String) -> void:
	var p = _json(path)
	if not (p is Dictionary):
		return
	_borders.clear()
	_places.clear()
	for k: String in ["provinces", "regions"]:
		for b: Dictionary in p.get(k, []):
			var f: Array = b.get("border", [])
			var loop := PackedVector2Array()
			for i in range(0, f.size() - 1, 2):
				loop.append(Vector2(f[i], f[i + 1]))
			if loop.size() >= 3:
				loop.append(loop[0])
				_borders.append([loop, k == "regions"])
	for s: Dictionary in p.get("settlements", []):
		if int(s.get("invisible", 0)) == 0:
			_places.append({"name": str(s["name"]), "pos": Vector2(s["x"], s["z"])})


# --- PDA tiles ---------------------------------------------------------------------------------

func _tile(level: Dictionary, row: int, col: int, request: bool) -> Texture2D:
	var key := "%s/%d_%d" % [level["name"], row, col]
	var t = _tiles.get(key)
	if t != null:
		t["used"] = _frame
		return t["tex"]
	if request and not _loading.has(key):
		_loading[key] = true
		var path := out_dir().path_join("vanilla").path_join(level["dir"]).path_join("%d_%d.png" % [row, col])
		_tile_tasks.append(WorkerThreadPool.add_task(_load_tile.bind(key, path)))
		set_process(true)
	return null


func _load_tile(key: String, path: String) -> void:
	var img := Image.load_from_file(path) if FileAccess.file_exists(path) else null
	_mutex.lock()
	_loaded.append([key, img])
	_mutex.unlock()


func _process(_delta: float) -> void:
	_mutex.lock()
	var done := _loaded
	_loaded = []
	var isl := _island_imgs
	_island_imgs = []
	_mutex.unlock()
	if not isl.is_empty():
		for r: Array in isl:
			_island_pending -= 1
			if not (r[3] as Array).is_empty():
				_make_island(r[0], r[1], r[2], r[3])
		if view != null:
			view.queue_redraw()
		if _island_pending <= 0:
			_island_pending = 0
			if _thread == null or not _thread.is_alive():  # a queued re-run keeps the state
				_end_busy()
	if _busy_since >= 0:
		_update_busy_overlay()
	for kv: Array in done:
		_loading.erase(kv[0])
		if kv[1] != null and not (kv[1] as Image).is_empty():
			_tiles[kv[0]] = {"tex": ImageTexture.create_from_image(kv[1]), "used": _frame}
	if not done.is_empty():
		_evict()
		if view != null:
			view.queue_redraw()
	if _loading.is_empty() and _busy_since < 0 and _island_pending == 0:
		set_process(false)


func _evict() -> void:
	if _tiles.size() <= MAX_TILES:
		return
	var keys := _tiles.keys()
	keys.sort_custom(func(a, b): return _tiles[a]["used"] < _tiles[b]["used"])
	for i in keys.size() - MAX_TILES:
		if not String(keys[i]).begins_with("world/"):
			_tiles.erase(keys[i])


# --- drawing -----------------------------------------------------------------------------------

## Draws the enabled layers onto the map view's canvas. Call from its _draw, after the background and before the grid.
func draw_below(v: Control) -> void:
	_frame += 1
	var c: Vector2 = v.center
	var s: float = v.scale_px
	var wr := view_world_rect(c, s, v.size)
	v.draw_set_transform_matrix(world_xform(c, s, v.size))
	if shown("pda") and not _levels.is_empty():
		var want := pick_level(_levels, s)
		for li in want + 1:  # coarser levels underneath while the wanted one loads
			var lev: Dictionary = _levels[li]
			for t: Vector2i in visible_tiles(int(lev["tiles"]), wr):
				var tex := _tile(lev, t.x, t.y, li == want or li == 0)
				if tex != null:
					v.draw_texture_rect(tex, tile_rect(int(lev["tiles"]), t.x, t.y), false)
	if show["hillshade"] and doc != null:
		for lid: String in _islands:
			if not doc.has_entity(lid):
				continue
			var isl: Dictionary = _islands[lid]
			var r := Rect2(doc.world_pos(lid), isl["size"])
			if not r.intersects(wr):
				continue
			var texel_px: float = r.size.x / isl["px"] * s  # screen px per full-res texel
			var k := 0 if texel_px >= 0.5 else (1 if texel_px >= 0.125 else 2)
			var on: bool = doc.get_entity(lid).props.get("enabled", true)
			v.draw_texture_rect(isl["tex"][k], r, false, Color(1, 1, 1, 1.0 if on else 0.45))
	if shown("roads"):
		for b: Array in _borders:
			v.draw_polyline(b[0], Color(1, 1, 1, 0.22 if b[1] else 0.1), -1.0)
		var lod := "fine" if s >= ROADS_FINE_SCALE else "coarse"
		var width := 1.5 / s if s >= 0.3 else -1.0  # zoomed in: 1.5 screen px quads; else 1 px primitives (cheap)
		for cls: String in ["road", "major", "rail"]:
			if _roads.has(cls) and _roads[cls][lod].size() >= 2:
				v.draw_multiline(_roads[cls][lod], ROAD_COLOURS[cls], width)
	v.draw_set_transform_matrix(Transform2D.IDENTITY)
	if shown("roads") and s >= PLACE_DOT_SCALE:
		var font := ThemeDB.fallback_font
		var xf := world_xform(c, s, v.size)
		var screen := Rect2(Vector2(-40, -20), v.size + Vector2(80, 40))
		for p: Dictionary in _places:
			var sp: Vector2 = xf * (p["pos"] as Vector2)
			if not screen.has_point(sp):
				continue
			v.draw_circle(sp, 2.5, Color(1.0, 0.88, 0.6, 0.65))
			if s >= PLACE_LABEL_SCALE:
				v.draw_string(font, sp + Vector2(5, 4), p["name"], HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color(1.0, 0.92, 0.75, 0.6))


# --- toggle bar --------------------------------------------------------------------------------

## UI-1b: the Map / Relief / Roads switches are actions in the viewport header's Layers ▾ and View > Map layers (main.gd); the status goes
## to the status bar (status_changed). Nothing floats over the map but the busy cursor overlay.
func _build_bar() -> void:
	_busy_overlay = Control.new()  # S1: over the whole map; PASS keeps the map's input; the cursor is the busy one while it shows
	_busy_overlay.name = "BusyOverlay"
	_busy_overlay.set_anchors_preset(Control.PRESET_FULL_RECT)
	_busy_overlay.mouse_filter = Control.MOUSE_FILTER_PASS
	_busy_overlay.mouse_default_cursor_shape = Control.CURSOR_BUSY
	_busy_overlay.visible = false
	_busy_overlay.draw.connect(_draw_busy)
	view.add_child(_busy_overlay)


## Is a backdrop layer drawn: switched on, and (the vanilla ones) belonging to this project's world.
func shown(layer: String) -> bool:
	return bool(show[layer]) and (vanilla_world or layer == "hillshade")


func set_layer(layer: String, on: bool) -> void:
	show[layer] = on
	_save_settings()
	if view != null:
		view.queue_redraw()


func _set_status(t: String) -> void:
	status = t
	status_changed.emit(t)


func _load_settings() -> void:
	var cf := ConfigFile.new()
	if cf.load("user://backdrop.cfg") == OK:
		for k: String in show:
			show[k] = bool(cf.get_value("show", k, true))


func _save_settings() -> void:
	var cf := ConfigFile.new()
	for k: String in show:
		cf.set_value("show", k, show[k])
	cf.save("user://backdrop.cfg")
