class_name GamePlace
extends RefCounted
## S3D-P: the editor side of the in-game click-to-place (mod/src/features/place_tool.cpp, docs/live-spawn.md "In-game placer"). The only receiver
## of the game's `{"ev":"place"}` events and the only sender of `place ...` link lines.
##  - `query` (the selector panel asks for a page): the catalogue is the editor's own ModelCatalog (the Add palette's model browser): filtered like
##    the browser (every word of the search in the name or path, category, destruction pieces hidden), most used first, or the recent picks;
##    answered with `place list SEQ TOTAL OFFSET TOKEN...` (key | name | category | uses | box | thumbnail mosaic) and, the first time,
##    `place cats ...`. Models without a thumbnail get one made on a thread (tools/editor/model_previews.py) and the page is sent again.
##  - `pick`: remembered as a recent pick (user://game_place.cfg).
##  - `add` (a click, or a scatter of several): ONE undo step = a batch of prop entities, placed like the map's PlaceTool does (parent layer, unique
##    names, `with: prefab` etc. from Placement.new_props). The game sends the model origin, yaw, tilt, roll and the surface point it hit: on the ground
##    (within GROUND_TOL m of the baked / sculpted ground) the prop stays `ground: true` and keeps its height above it, else (a roof, a rock top, the
##    inside of a tunnel) it gets `ground: false` and the world height. LiveSpawn then stands each prop in the game.
##  - roads (`road:<preset>`): each click is a point of a new road (GameRoadDraw); `back` (Backspace) takes the last one away.
## Moving an existing object is the gizmo path (GameSelection / GameDrag `xf` events), not this class.

signal message(text: String)

const KIND := "prop"
const GROUND_TOL := 0.35  ## m: a hit this close to the ground is ground (`ground: true`), else the prop keeps its world height
const RECENT_MAX := 30
const THUMB := 8  ## the mosaic's cells per side
const PAGE_MAX := 40
const CATS_MAX := 80

var ctx: EditorContext
var gs: GameSelection  ## ground_at() for the ground rule
var spawner: LiveSpawn  ## prewarms the picked model's live spawn slot (optional)
var prefab_place := Callable()  ## (id: String, world pos: Vector3, yaw: float) -> String (the new entity's id, "" = failed); default: PrefabOps.place when that class exists (S3D-F)
var cfg_path := ""  ## "" = recents are not persisted (tests)
var ground_y := Callable()  ## (Vector2) -> absolute ground y or NAN; default GameSelection.ground_at
var recent: Array = []  ## model keys, newest first
var placing := false  ## the game says it is placing / carrying (its `state` event)
var placed_total := 0
var draw := GameRoadDraw.new()  ## the road being drawn in the game

const CAT_DEPTH := 3  ## categories are the first three folders of a model's path ("jc_environments/structures/military")
const MISS := -1.0e9  ## rank() of an entry that does not match
const PREFAB_PREFIX := "prefab:"
const CAT_PREFIX := "cat:"
const ROAD_PREFIX := "road:"
const CHAOS_PREFIX := "chaos:"  # a whole vanilla chaos object (its model alone is a plain entry too)

var _hay: Dictionary = {}  # model key -> lower case search text (label, readable name, path)
var _cat_rows: Array = []  # the default view: one row per category, most used first
var _by_key: Dictionary = {}
var _entries: Array = []
var _cats_sent := false
var _thumb_busy := false
var _threads: Array = []
var _last_query: Dictionary = {}


func setup(p_ctx: EditorContext, p_gs: GameSelection) -> void:
	ctx = p_ctx
	gs = p_gs
	draw.ctx = ctx
	draw.send = _send
	draw.refuse = _refuse
	if ctx.link != null:
		ctx.link.event_received.connect(_on_event)
		ctx.link.link_state.connect(_on_link_state)


func connected() -> bool:
	return ctx != null and ctx.link != null and ctx.link.is_connected_to_game()


func _send(line: String) -> void:
	if connected():
		ctx.link.fire(line)


func _on_link_state(st: String) -> void:
	if st == GameLink.CONNECTED:
		_cats_sent = false  # a new game process knows nothing we sent


func _on_event(ev: Dictionary) -> void:
	if str(ev.get("ev", "")) != "place":
		return
	match str(ev.get("act", "")):
		"query":
			query(ev)
		"pick":
			note_pick(str(ev.get("key", "")))
			if str(ev.get("key", "")).begins_with(ROAD_PREFIX):
				draw.start(str(ev["key"]).trim_prefix(ROAD_PREFIX))
			else:
				draw.stop()
		"back":
			draw.back()
		"add":
			add_items(str(ev.get("key", "")), ev.get("items", []), str(ev.get("kind", "prop")))
		"state":
			placing = int(ev.get("on", 0)) != 0
			if not placing:
				draw.stop()


# --- catalogue ---------------------------------------------------------------------------------------

## The catalogue entries of the prop browser, indexed by model path. Loaded once per catalogue file.
func entries() -> Array:
	if _entries.is_empty():
		_entries = ModelCatalog.entries(KIND)
		_by_key.clear()
		for e: Dictionary in _entries:
			_by_key[str(e["v"])] = e
			_hay[str(e["v"])] = (str(e.get("label", "")) + " " + ModelCatalog.pretty_name(str(e.get("label", ""))) + " " + str(e["v"])).to_lower()
		_build_cat_rows()
	return _entries


## One row per category (cat3), most used first: count of models in `cat`, the most used model supplies the thumbnail.
func _build_cat_rows() -> void:
	var by: Dictionary = {}
	for e: Dictionary in _entries:
		if ModelCatalog.is_piece(e):
			continue
		var c := cat3(e)
		if not by.has(c):
			by[c] = {"count": 0, "uses": 0, "top": e}
		by[c]["count"] += 1
		by[c]["uses"] += int(e.get("n", 0))
		if int(e.get("n", 0)) > int((by[c]["top"] as Dictionary).get("n", 0)):
			by[c]["top"] = e
	_cat_rows = []
	for c: String in by:
		var d: Dictionary = by[c]
		_cat_rows.append({"v": CAT_PREFIX + c, "label": pretty_cat(c), "cat": "%s models" % _thousands(int(d["count"])), "n": 0, "kind": "cat", "uses": int(d["uses"]),
			"top": str((d["top"] as Dictionary)["v"])})
	_cat_rows.sort_custom(func(a: Dictionary, b: Dictionary) -> bool: return int(a["uses"]) > int(b["uses"]))


static func cat3(e: Dictionary) -> String:
	var parts := str(e.get("cat", "")).split("/", false)
	return "/".join(parts.slice(0, mini(CAT_DEPTH, parts.size()))) if parts.size() > 0 else "(none)"


## "jc_environments/structures/military" -> "structures/military" (the leading engine folder says nothing to a builder).
static func strip_cat(c: String) -> String:
	for pre: String in ["jc_environments/", "jc_environment/"]:
		if c.begins_with(pre):
			return c.substr(pre.length())
	return c


static func pretty_cat(c: String) -> String:
	var parts := strip_cat(c).split("/", false)
	if parts.is_empty():
		return c
	return parts[parts.size() - 1].capitalize() + (" (" + " / ".join(parts.slice(0, parts.size() - 1)) + ")" if parts.size() > 1 else "")


static func _thousands(n: int) -> String:
	var s := str(n)
	var o := ""
	for i in s.length():
		if i > 0 and (s.length() - i) % 3 == 0:
			o += ","
		o += s[i]
	return o


func entry_of(key: String) -> Dictionary:
	entries()
	if key.begins_with(PREFAB_PREFIX) or key.begins_with(ROAD_PREFIX) or key.begins_with(CHAOS_PREFIX):
		for e: Dictionary in prefab_entries() + road_entries() + chaos_entries():
			if str(e["v"]) == key:
				return e
		return {}
	return _by_key.get(key, {})


## The user's prefabs (S3D-F): <project>/prefabs/index.json = [{"id", "name", "category", "size_m": [x, y, z]}]. Optional: no file, no prefabs.
func prefab_entries() -> Array:
	var out: Array = []
	if ctx == null or ctx.project.is_empty():
		return out
	var p := str(ctx.project.get("dir", "")).path_join("prefabs/index.json")
	if not FileAccess.file_exists(p):
		return out
	var v = JSON.parse_string(FileAccess.get_file_as_string(p))
	if not v is Array:
		return out
	for raw in v:
		var d: Dictionary = raw
		if str(d.get("id", "")) == "":
			continue
		var thumb := str(d.get("thumb", ""))
		if thumb != "" and thumb.is_relative_path():  # (relative to <project>/prefabs; an older index held the whole path)
			thumb = p.get_base_dir().path_join(thumb)
		var e := {"v": PREFAB_PREFIX + str(d["id"]), "label": str(d.get("name", d["id"])), "cat": "prefabs", "n": 0, "kind": "prefab", "thumb": thumb}
		var sz = d.get("size_m")
		if sz is Array and (sz as Array).size() == 3:
			e["box"] = [-float(sz[0]) / 2.0, 0.0, -float(sz[2]) / 2.0, float(sz[0]) / 2.0, float(sz[1]), float(sz[2]) / 2.0]
		out.append(e)
	return out


## The roads that can be drawn: one per road type (the presets of the road's schema).
static func road_entries() -> Array:
	return (Schemas.prop_def("road", "preset").get("options", []) as Array).map(func(o: Dictionary) -> Dictionary:
		return {"v": ROAD_PREFIX + str(o["value"]), "label": str(o.get("label", o["value"])), "cat": "roads", "n": 0, "kind": "road"})


## The whole vanilla chaos objects (the Assets list's "Chaos object"): placed as they are, `top` = the model for the picture.
static func chaos_entries() -> Array:
	return ModelCatalog.chaos_objects().map(func(e: Dictionary) -> Dictionary:
		return e.merged({"v": CHAOS_PREFIX + str(e["props"]["chaos"]["type"]), "cat": "chaos", "kind": "chaos", "top": e["preview"]}, true))


## The props a click with this entry gives (Placement.new_props' preset).
static func preset_for(key: String, e: Dictionary) -> Dictionary:
	if e.is_empty():
		return {"asset": key}
	return ModelCatalog.preset_of("chaos_object" if e.get("kind", "") == "chaos" else KIND, e)


## The entries a query names, in page order: the exact key, the recent picks, or the browser's filter (most used first, no destruction pieces).
func matches(q: String, cat: String, only_recent: bool, key: String) -> Array:
	entries()  # (builds the indexes and the category rows)
	if key != "":
		var e := entry_of(key)
		return [e] if not e.is_empty() else []
	if only_recent:
		var out: Array = []
		for k: String in recent:
			var e := entry_of(k)
			if not e.is_empty() and (q == "" or _words_match(e, q)):
				out.append(e)
		return out
	var words := q.to_lower().split(" ", false)
	if words.is_empty() and cat == "":  # the default view: categories first (a builder picks a kind of thing, then the most used models of it)
		var rows := _cat_rows.duplicate()
		var ch := chaos_entries()
		if not ch.is_empty():
			rows.push_front({"v": CAT_PREFIX + "chaos", "label": "Chaos objects", "cat": "%d kinds, whole: they explode and count" % ch.size(), "n": 0, "kind": "cat", "uses": 0, "top": str(ch[0]["top"])})
		rows.push_front({"v": CAT_PREFIX + "roads", "label": "Roads", "cat": "draw a new road, point by point", "n": 0, "kind": "cat", "uses": 0, "top": ""})
		var pf := prefab_entries()
		if not pf.is_empty():
			rows.push_front({"v": CAT_PREFIX + "prefabs", "label": "Prefabs", "cat": "%d prefabs of this project" % pf.size(), "n": 0, "kind": "cat", "uses": 0, "top": str(pf[0]["v"])})
		return rows
	var piece_search := false
	for w in words:
		piece_search = piece_search or ModelCatalog.PIECE_WORDS.has(str(w))
	var scored: Array = []
	for e: Dictionary in entries() + prefab_entries() + road_entries() + chaos_entries():
		if cat != "" and cat3(e) != cat:
			continue
		if not piece_search and e.get("kind", "prop") == "prop" and ModelCatalog.is_piece(e):
			continue
		var s := rank(e, words)
		if s > MISS:
			scored.append([s, int(e.get("n", 0)), e])
	scored.sort_custom(func(a: Array, b: Array) -> bool: return a[0] > b[0] or (a[0] == b[0] and a[1] > b[1]))  # best match, then most used
	return scored.map(func(x: Array) -> Dictionary: return x[2])


## Search ranking: MISS = a word is missing; else a name that is the search > starts with it > has it at a word start > contains it > only the path does.
func rank(e: Dictionary, words: PackedStringArray) -> float:
	var hay := str(_hay.get(str(e["v"]), (str(e.get("label", "")) + " " + str(e["v"]) + " " + str(e.get("words", ""))).to_lower()))
	var label := ModelCatalog.pretty_name(str(e.get("label", ""))).to_lower()
	if words.is_empty():
		return 0.0  # no search: every entry ties, so the most used comes first
	var score := 0.0
	var joined := " ".join(words)
	if words.size() > 1 and label.contains(joined):
		score += 50.0  # the whole phrase in order
	for w: String in words:
		if hay.find(w) < 0:
			return MISS
		if label == w:
			score += 100.0
		elif label.begins_with(w):
			score += 60.0
		elif (" " + label).contains(" " + w):
			score += 40.0
		elif label.contains(w):
			score += 20.0
		else:
			score += 5.0
	return score - label.length() * 0.05


static func _words_match(e: Dictionary, q: String) -> bool:
	var hay := (str(e.get("label", "")) + " " + str(e.get("v", "")) + " " + ModelCatalog.pretty_name(str(e.get("label", "")))).to_lower()
	for w in q.to_lower().split(" ", false):
		if hay.find(w) < 0:
			return false
	return true


func query(ev: Dictionary) -> void:
	_last_query = ev
	if not ModelCatalog.available():
		_send("place notice The model catalogue is missing: open the Add palette in the editor once (it builds it)")
		return
	var seq := int(ev.get("seq", 0))
	var off := maxi(0, int(ev.get("off", 0)))
	var lim := clampi(int(ev.get("lim", 8)), 1, PAGE_MAX)
	var found := matches(str(ev.get("q", "")), str(ev.get("cat", "")), int(ev.get("recent", 0)) != 0, str(ev.get("key", "")))
	if not _cats_sent:
		_cats_sent = true
		_send("place cats " + " ".join(PackedStringArray(_cat_rows.slice(0, CATS_MAX).map(func(r: Dictionary) -> String: return enc(str(r["v"]).trim_prefix(CAT_PREFIX))))))
	var page := found.slice(off, off + lim)
	_send_page(seq, found.size(), off, page)
	var missing: Array = []
	for e: Dictionary in page:
		var k := thumb_key_of(e)
		if k != "" and not k.begins_with(PREFAB_PREFIX) and not k.begins_with(ROAD_PREFIX) and not ModelCatalog.has_thumb(k):
			missing.append(k)
	if not missing.is_empty():
		_make_thumbs(missing, seq, found.size(), off, page)


func _send_page(seq: int, total: int, off: int, page: Array) -> void:
	var parts := PackedStringArray(["place list", str(seq), str(total), str(off)])
	for e: Dictionary in page:
		parts.append(token(e))
	_send(" ".join(parts))


## A catalogue entry as the game parses it (mod/src/features/place_tool_math.h ParseEntry): key|name|category|uses|box|thumbnail, every text
## field percent-encoded.
func token(e: Dictionary) -> String:
	var key := str(e["v"])
	var kind := str(e.get("kind", "prop"))
	var tk := thumb_key_of(e)
	var meta := ModelCatalog.preview_meta(tk) if kind in ["prop", "chaos"] else {}
	var box := "-"
	var bb = meta.get("bbox", e.get("box"))
	if bb is Array and (bb as Array).size() == 6 and kind != "cat":
		box = ",".join(PackedStringArray((bb as Array).map(func(v) -> String: return "%.3f" % float(v))))
	var label := str(e.get("label", ""))
	var shown := label if kind in ["cat", "prefab", "road", "chaos"] else ModelCatalog.pretty_name(label)
	var cat_text := str(e.get("cat", "")) if kind == "cat" else strip_cat(cat3(e))
	if kind == "prefab":  # S3D-F: the picture is the plan PrefabService.write_index drew (prefabs/thumbs/<id>_v<version>.png), not a model preview
		var tp := str(e.get("thumb", ""))
		return "|".join(PackedStringArray([enc(key), enc(shown), enc(cat_text), str(int(e.get("n", 0))), box, mosaic_of(tp), png_of(tp), enc(kind)]))
	return "|".join(PackedStringArray([enc(key), enc(shown), enc(cat_text), str(int(e.get("n", 0))), box, mosaic(tk), png_path(tk), enc(kind)]))


## The model whose preview picture represents an entry (a category row: its most used model).
static func thumb_key_of(e: Dictionary) -> String:
	return str(e.get("top", e["v"]))


## The preview PNG's absolute path for the game's high-resolution panel (it decodes the file itself: the game runs on the same PC), "-" = none yet.
static func png_path(key: String) -> String:
	return png_of(ModelCatalog.preview_file(key, ".png"))


static func png_of(p: String) -> String:
	return enc(p) if p != "" and FileAccess.file_exists(p) else "-"


## The thumbnail PNG as a THUMB x THUMB mosaic: "WxH:RRGGBBAA..." or "-".
static func mosaic(key: String) -> String:
	return mosaic_of(ModelCatalog.preview_file(key, ".png"))


## The mosaic of a PNG file.
static func mosaic_of(p: String) -> String:
	if p == "" or not FileAccess.file_exists(p):
		return "-"
	var img := Image.load_from_file(p)
	if img == null or img.is_empty():
		return "-"
	img.convert(Image.FORMAT_RGBA8)
	img.resize(THUMB, THUMB, Image.INTERPOLATE_LANCZOS)
	var s := PackedStringArray()
	for y in THUMB:
		for x in THUMB:
			var c := img.get_pixel(x, y)
			s.append("%02X%02X%02X%02X" % [c.r8, c.g8, c.b8, c.a8])
	return "%dx%d:%s" % [THUMB, THUMB, "".join(s)]


static func enc(s: String) -> String:
	return s.uri_encode()


## Makes the missing thumbnails on a thread, then sends the same page again (the game takes an answer with the same seq).
func _make_thumbs(keys: Array, seq: int, total: int, off: int, page: Array) -> void:
	if _thumb_busy:
		return
	_thumb_busy = true
	var t := Thread.new()
	_threads.append(t)
	t.start(func() -> void:
		ModelCatalog.make_thumbs(keys)
		_thumbs_done.call_deferred(t, seq, total, off, page))


func _thumbs_done(t: Thread, seq: int, total: int, off: int, page: Array) -> void:
	t.wait_to_finish()
	_threads.erase(t)
	_thumb_busy = false
	if int(_last_query.get("seq", -1)) == seq:  # still the page the panel shows
		_send_page(seq, total, off, page)


# --- recent picks ------------------------------------------------------------------------------------------

func note_pick(key: String) -> void:
	if key == "":
		return
	recent.erase(key)
	recent.push_front(key)
	if recent.size() > RECENT_MAX:
		recent.resize(RECENT_MAX)
	save()
	var e := entry_of(key)
	_prewarm(key, e)
	message.emit("Placing %s in the game: click to place, Esc to stop" % (ModelCatalog.pretty_name(str(e.get("label", ""))) if not e.is_empty() else key))


## The picked model's slot is made while the user aims (LiveSpawn.prewarm), with the props the click will give the entity.
func _prewarm(key: String, e: Dictionary) -> void:
	if spawner == null or ctx == null or ctx.doc == null or not spawner.enabled:
		return
	var layers := ctx.doc.ids_of_kind("layer").filter(func(l: String) -> bool: return Placement.is_island(ctx.doc, l))
	if layers.is_empty():
		return
	if str(e.get("kind", "prop")) == "prefab" or key.begins_with(PREFAB_PREFIX):  # a prefab: its parts' models (the first copy would otherwise wait for every slot file)
		for m: String in _prefab_models(key.trim_prefix(PREFAB_PREFIX)):
			var me := entry_of(m)
			spawner.prewarm(Placement.new_props(ctx.doc, KIND, str(layers[0]), Vector3.ZERO, ModelCatalog.preset_of(KIND, me) if not me.is_empty() else {"asset": m}))
		return
	var preset := preset_for(key, e)
	spawner.prewarm(Placement.new_props(ctx.doc, KIND, str(layers[0]), Vector3.ZERO, preset))


## The model paths a library prefab needs (PrefabLibrary item "models", from the prefab file's `requires`); [] without a PrefabService.
func _prefab_models(id: String) -> Array:
	var out: Array = []
	if ctx == null or ctx.prefabs == null:
		return out
	for it: Dictionary in ctx.prefabs.lib.shown():
		if str(it.get("id", "")) == id:
			for m in it.get("models", []):
				out.append(str(m))
			break
	return out


func load_recent() -> void:
	if cfg_path == "":
		return
	var cf := ConfigFile.new()
	if cf.load(cfg_path) == OK:
		recent = Array(cf.get_value("place", "recent", []))


func save() -> void:
	if cfg_path == "":
		return
	var cf := ConfigFile.new()
	cf.load(cfg_path)
	cf.set_value("place", "recent", recent)
	cf.save(cfg_path)


# --- the click ---------------------------------------------------------------------------------------------

func _ground(w: Vector2) -> float:
	if ground_y.is_valid():
		return float(ground_y.call(w))
	return gs.ground_at(w) if gs != null else NAN


## One undo step: a prop entity per item {pos [x,y,z] (the model's origin, world), yaw, tilt, roll, hit [x,y,z], kind}. Returns the new ids
## ([] when nothing could be placed: the editor says why to the game and in the status bar).
func add_items(key: String, items: Array, kind: String = "prop") -> Array:
	if key == "" or items.is_empty() or ctx == null or ctx.doc == null:
		return []
	if kind == "prefab" or key.begins_with(PREFAB_PREFIX):
		return _add_prefabs(key.trim_prefix(PREFAB_PREFIX), items)
	if kind == "road" or key.begins_with(ROAD_PREFIX):
		return _add_road_point(key.trim_prefix(ROAD_PREFIX), items[0])
	var doc := ctx.doc
	if doc.frozen:
		_refuse("Busy: the editor is in the middle of an edit")
		return []
	var e := entry_of(key)
	var preset := preset_for(key, e)
	var cmds: Array = []
	var ids: Array = []
	var names := {}
	var why := ""
	var can_scale := items.any(func(it) -> bool: return it is Dictionary and not is_equal_approx(float(it.get("scale", 1.0)), 1.0)) and not preset.has("chaos") and _can_scale(key)
	for raw in items:
		var it: Dictionary = raw
		var p = it.get("pos")
		if not (p is Array and (p as Array).size() == 3):
			continue
		var w := Vector3(float(p[0]), float(p[1]), float(p[2]))
		var at := Vector2(w.x, w.z)
		var parent := Placement.parent_for(doc, KIND, at, ctx.selection.primary if ctx.selection != null else "")
		if parent == "":
			why = Placement.why(KIND)
			continue
		var layer := doc.layer_of(parent)
		var lp := Placement.local_pos(doc, KIND, parent, at, NAN)
		var props := Placement.new_props(doc, KIND, layer, lp, preset)
		var base := str(props["name"])
		var n := 2
		while names.has(str(props["name"])):  # the batch's earlier names are not in the document yet
			props["name"] = "%s_%d" % [base, n]
			n += 1
		names[str(props["name"])] = true
		var hit_y := float((it.get("hit", p) as Array)[1]) if it.get("hit") is Array else w.y
		var g := _ground(at)
		var py := float(doc.world_xf3(parent)[0].y)
		if not is_nan(g) and absf(hit_y - g) <= GROUND_TOL:
			lp.y = w.y - g  # standing on the ground: the height above it
		else:
			props["ground"] = false  # on a roof / a rock / inside a tunnel: the world height
			lp.y = w.y - py
		props["pos"] = [snappedf(lp.x, 0.01), snappedf(lp.y, 0.01), snappedf(lp.z, 0.01)]
		var pyaw := float(doc.world_xf(parent)[1])
		props["yaw"] = snappedf(fposmod(float(it.get("yaw", 0.0)) - pyaw, 360.0), 0.01)
		var tilt := snappedf(float(it.get("tilt", 0.0)), 0.1)
		var roll := snappedf(float(it.get("roll", 0.0)), 0.1)
		if tilt != 0.0:
			props["tilt"] = tilt
		if roll != 0.0:
			props["roll"] = roll
		var sc := snappedf(float(it.get("scale", 1.0)), 0.01)  # the scatter brush's random size (a few steps: each distinct scale is its own live bundle)
		if can_scale and sc > 0.0 and not is_equal_approx(sc, 1.0):
			props["scale"] = [sc, sc, sc]
			props.erase("with")  # a resized prop is the single model: the build refuses a scale on a prop that comes with vanilla parts ("Absent = just the model")
		var id := doc.new_id()
		cmds.append(Commands.AddEntity.new(KIND, parent, props, id))
		ids.append(id)
	if cmds.is_empty():
		_refuse("Cannot place here: %s" % (why if why != "" else "no position"))
		return []
	doc.execute_batch(cmds, "Place %s%s" % [ModelCatalog.pretty_name(str(e.get("label", key.get_file().get_basename()))), " x%d" % ids.size() if ids.size() > 1 else ""])
	placed_total += ids.size()
	message.emit("Placed %d in the game (Ctrl+Z undoes it)" % ids.size())
	return ids


var _scalable: Dictionary = {}  # model path -> bool: the build can resize it (GeneralMK3-only meshes; tools/editor/model_scalable.py)


## Can the build give this model a `scale`? Asked once per model (one python call); a model it cannot resize keeps its size in a brush stroke.
func _can_scale(model: String) -> bool:
	if _scalable.has(model):
		return bool(_scalable[model])
	var out: Array = []
	var script := ProjectSettings.globalize_path("res://").path_join("../../tools/editor/model_scalable.py").simplify_path()
	OS.execute(Paths.python(), PackedStringArray(["-X", "utf8", script, model]), out, true)
	var txt := str(out[0]).strip_edges() if not out.is_empty() else ""
	var d: Variant = JSON.parse_string(txt.get_slice(char(10), txt.get_slice_count(char(10)) - 1))
	if d is Dictionary and bool(d.get("ok", false)):
		_scalable[model] = bool((d.get("scalable", {}) as Dictionary).get(model, false))
		return bool(_scalable[model])
	push_warning("model_scalable.py gave no answer for %s: %s" % [model, txt.right(200)])  # not remembered: the next stroke asks again
	return false


## A user prefab: one PrefabOps.place per item (S3D-F makes the instance entity and its children as ordinary entities, one undo step each).
func _add_prefabs(id: String, items: Array) -> Array:
	var fn := prefab_place if prefab_place.is_valid() else _default_prefab_place()
	if not fn.is_valid():
		_refuse("Prefabs are not available in this editor yet")
		return []
	var ids: Array = []
	var many := _default_prefab_many() if not prefab_place.is_valid() and items.size() > 1 else Callable()
	if many.is_valid():  # a stroke of the brush: one prefab.py call and one undo step for all the copies
		ids = many.call(id, items.filter(func(it) -> bool: return it is Dictionary and it.get("pos") is Array and (it["pos"] as Array).size() == 3))
	else:
		for raw in items:
			var it: Dictionary = raw
			var p = it.get("pos")
			if not (p is Array and (p as Array).size() == 3):
				continue
			var r := str(fn.call(id, Vector3(float(p[0]), float(p[1]), float(p[2])), float(it.get("yaw", 0.0))))
			if r != "":
				ids.append(r)
	if ids.is_empty():
		_refuse("The prefab %s could not be placed" % id)
		return []
	placed_total += ids.size()
	message.emit("Placed prefab %s x%d in the game (Ctrl+Z undoes it)" % [id, ids.size()])
	return ids


## A click while a road is drawn: its point is where the cursor met the ground.
func _add_road_point(preset: String, item: Dictionary) -> Array:
	var at = item.get("hit", item.get("pos"))
	if not (at is Array and (at as Array).size() == 3):
		return []
	if draw.preset != preset:
		draw.start(preset)  # (the pick's own event was lost: a link that came back)
	draw.click(Vector3(float(at[0]), float(at[1]), float(at[2])))
	return [draw.road] if draw.road != "" else []


## PrefabOps.place(id, pos, yaw) when the editor has that class (S3D-F), else an invalid Callable.
static func _default_prefab_place() -> Callable:
	for c: Dictionary in ProjectSettings.get_global_class_list():
		if str(c.get("class", "")) == "PrefabOps":
			var s = load(str(c.get("path", "")))
			if s != null and s.has_method("place"):
				return Callable(s, "place")
	return Callable()


## PrefabOps.place_many(id, items) when the editor has it (S3D-F), else an invalid Callable.
static func _default_prefab_many() -> Callable:
	for c: Dictionary in ProjectSettings.get_global_class_list():
		if str(c.get("class", "")) == "PrefabOps":
			var s = load(str(c.get("path", "")))
			if s != null and s.has_method("place_many"):
				return Callable(s, "place_many")
	return Callable()


func _refuse(text: String) -> void:
	message.emit(text)
	_send("place notice " + text.replace("\n", " ").replace("%", "pct"))


func release() -> void:
	for t: Thread in _threads:
		t.wait_to_finish()
	_threads.clear()
