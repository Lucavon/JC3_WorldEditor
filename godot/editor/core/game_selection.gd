class_name GameSelection
extends RefCounted
## GZ (docs/work-plans/ingame-gizmos.md §2, wire contract §2.6): the in-game selection and gizmos, editor side. ONE selection, owned by the
## editor (Selection); the game mirrors it. The only code that sends `sel set|clear|name`, `gizmo mode|space|snap`, `obj hide|show|scale`
## and the only receiver of the game's `sel_click`, `xf`, `key`, `gizmo`, `input` events (GameLink.event_received).
##  - Editor selection changes -> `sel set PRIMARY OID:e ...` (objects of the last build, edits of vanilla objects; anything else, or no
##    game object -> `sel clear`). Lists everywhere: N items + a primary index (the DLL refuses N > 1 until the multi-selection WP).
##  - `sel_click` -> resolve the oid (objects.json, else a vanilla edit through GamePick.apply) -> select -> answered by `sel set`; an
##    object nobody can edit goes back as `sel set` with no `e` flag (grey outline, no gizmo); a click on nothing clears the selection.
##  - `xf drag` -> transient preview (`preview`, the map layer draws it; NO document change); `xf end` -> ONE undoable command for all
##    items (world -> layer-relative: GameXf); `xf cancel` -> drop the preview.
##  - Delete (the game's `key delete`; in the editor the existing Delete) = removal of the entities; a state machine on the document's
##    entity_added / removed / changed sends `obj hide` / `obj show` for their game objects, so redo, undo and Ctrl+Z from the game all
##    show the same result. An `edit` (vanilla object) is deleted by op=delete, not removed.
##  - `key undo|redo` runs the editor's own undo / redo (the newest step of any section); the result reaches the game through
##    LiveObjects (`obj move`), hide / show and `sel set`.
##  - Drag ownership: while a drag runs in the game the document refuses edits (doc.frozen, "busy: dragging in the game"); a game drag
##    that starts while an editor interaction is open is ignored ("busy: dragging in the editor").
## Needs from LiveObjects (read through get() / call(), private by name, until it gets accessors): `_g` / `_ref` (the game matrix and the editor
## pose that matched), `_ground`. Without them the baseline is one `obj get` made when the selection changes.

signal message(text: String)  ## status bar text
signal preview_changed  ## `preview` changed (the map layer redraws)
signal input_mode_changed(mode: String)
signal drag_changed(dragging: bool)

const STATIC := "static"  ## class of a static building piece: its id is "<loc>#<mdic index>" (no game object id), flags `es`
const HIDE_MSG_MS := 250  ## the live position text of a drag at most this often

var ctx: EditorContext
var live: LiveObjects
var hide := GameHide.new(self)  ## `obj hide|show` for deleted / restored entities
var drag := GameDrag.new(self)  ## the `xf` events
var keys := GameKeys.new(self)  ## Del, Ctrl+Z, Ctrl+Y from the game
var settings := GizmoSettings.new()
var input_mode := "fly"  ## "fly" | "mouse" (the game's `input` event, `ld.input` of the pose events)
var static_xf_sent := 0  ## `sel xf` lines sent (live checks)
var dragging := false
var drag_mode := ""
## entity id -> {oid, world: Vector3 (absolute), local: {pos, yaw, tilt, roll}, scale}: what the running game drag would write.
var preview: Dictionary = {}
var apply_pick := Callable()  ## (res: Dictionary) -> void: GamePick.apply (makes the `edit` of a vanilla object); set by the overlay
var ground_y := Callable()  ## (Vector2) -> absolute ground y or NAN; default LiveObjects' lookup
var cfg_path := ""  ## "" = not persisted (headless runs)

var _foreign: Array = []  # [oid] shown in the game although the editor cannot edit it
var _keep_foreign := false
var _last_sel := ""
var _answered := false  # sync_selection sent something since the last click
var base: Dictionary = {}  # oid -> [Transform3D game, Transform3D editor] own baseline (obj get)
var _asked: Dictionary = {}
var _froze := false
var _last_msg := 0
var _stamp := -1
var _pid := -1
var _applying := false  # a setting is being applied from the game: do not echo it


func setup(p_ctx: EditorContext, p_live: LiveObjects) -> void:
	ctx = p_ctx
	live = p_live
	var bus := ctx.doc.bus
	ctx.selection.changed.connect(func(_p: String, _i: Array) -> void: _on_selection())
	bus.entity_added.connect(_on_entity_added)
	bus.entity_removed.connect(hide.sync)
	bus.entity_changed.connect(_on_entity_changed)
	bus.edit_refused.connect(func(_w: String) -> void: if dragging and _froze: message.emit("Busy: dragging in the game"))
	settings.changed.connect(_on_setting)
	if ctx.link != null:
		ctx.link.link_state.connect(_on_link_state)
		ctx.link.event_received.connect(_on_event)
		ctx.link.pose_changed.connect(func(_c: Dictionary, _p: Vector3) -> void: _adopt_input())


## Breaks the reference cycle with GameHide (call before the object is dropped; tests do).
func release() -> void:
	hide.owner = null
	keys.owner = null
	drag.owner = null


func connected() -> bool:
	return ctx != null and ctx.link != null and ctx.link.is_connected_to_game()


func send(line: String) -> void:
	if connected():
		ctx.link.fire(line)


# --- link --------------------------------------------------------------------------------------

func _on_link_state(st: String) -> void:
	if st != GameLink.CONNECTED:
		if dragging:
			drag.end_drag_state()
		return
	var pid := int(ctx.link.hello.get("pid", 0))
	if pid != _pid:  # another game process: nothing we hid is hidden there
		_pid = pid
		hide.reset()
		base.clear()
	_last_sel = ""
	send("gizmo mode " + settings.mode)
	send("gizmo space " + settings.space)
	send(settings.snap_line())
	for lv: String in GizmoSettings.LEVELS:
		send(settings.level_line(lv))
	sync_selection(true)


func _adopt_input() -> void:
	var m = ctx.link.ld.get("input") if ctx.link != null else null
	if m is String:
		_set_input(m)


func _set_input(m: String) -> void:
	if m in ["fly", "mouse"] and m != input_mode:
		input_mode = m
		input_mode_changed.emit(m)


func _on_setting(key: String) -> void:
	save_settings()
	if _applying:
		return
	match key:
		"mode":
			send("gizmo mode " + settings.mode)
		"space":
			send("gizmo space " + settings.space)
		"snap":
			send(settings.snap_line())
		"level":
			for lv: String in GizmoSettings.LEVELS:
				send(settings.level_line(lv))


func load_settings() -> void:
	var cf := ConfigFile.new()
	if cfg_path != "" and cf.load(cfg_path) == OK:
		settings.load_from(cf)


func save_settings() -> void:
	if cfg_path == "":
		return
	var cf := ConfigFile.new()
	cf.load(cfg_path)
	settings.save_to(cf)
	cf.save(cfg_path)


# --- the mirror: editor selection -> `sel set` ---------------------------------------------------

func _on_selection() -> void:
	if not _keep_foreign:
		_foreign = []
	if ctx.doc != null:
		for id: String in ctx.selection.ids:  # a deleted entity has no props any more: what it was is remembered while it is selected
			hide.remember(id)
	sync_selection(false)


## The selected entities that have a game object: [{id, oid (primary), cls, oids (primary first, prefab parts after)}] in selection order (roots only: a child rides on its parent).
func items() -> Array:
	var out: Array = []
	if ctx == null or live == null:
		return out
	refresh_objects()
	for id: String in ctx.selection.roots(ctx.doc):
		var tg := targets(id)
		if not tg.is_empty():
			out.append({"id": id, "oid": tg[0][0], "cls": tg[0][1], "oids": tg.map(func(t: Array) -> String: return t[0])})
	return out


## Sends the selection (`sel set` / `sel clear` and the names) when it differs from what was sent last; force re-sends it.
func sync_selection(force: bool) -> void:
	if not connected():
		return
	var its := items()
	var line := "sel clear"
	var names: Array = []
	if not its.is_empty():
		var parts := PackedStringArray(["sel set", str(_primary_index(its))])
		for it: Dictionary in its:
			var is_static: bool = it["cls"] == STATIC
			var flags := "es" if is_static else ("e" if live.live_class(str(it["cls"])) else "")
			parts.append("+".join(PackedStringArray(it["oids"])) + (":" + flags if flags != "" else ""))  # a prefab: primary + its parts, one item
			names.append("sel name %s %s" % [it["oid"], ctx.doc.display_name(it["id"]).replace("\n", " ")])
		line = " ".join(parts)
	elif not _foreign.is_empty():
		line = "sel set 0 " + " ".join(PackedStringArray(_foreign))
	var key := line + "|" + "|".join(PackedStringArray(names))
	if key == _last_sel and not force:
		return
	if line == "sel clear" and _last_sel == "" and not force:
		return  # nothing was ever sent on this connection: the game has no selection to clear
	_last_sel = key
	_answered = true
	send(line)
	for n: String in names:
		send(n)
	for it: Dictionary in its:
		if it["cls"] == STATIC:
			send_static_xf(it["id"], str(it["oid"]))
	_prefetch(its)


## `sel xf <id> <16 floats>`: the world matrix (row-major, row 3 = position) of a static building piece, which the game cannot read itself.
func send_static_xf(entity: String, sid: String) -> void:
	static_xf_sent += 1
	if sid.ends_with("#house"):  # HL-2: the build frame first, so a game drag moves the house absolutely (D = F^-1 M)
		var f := LiveObjects.transform_to_xf(live.house_frame(entity))
		send("house frame %s %s" % [sid.trim_suffix("#house"), " ".join(PackedStringArray(f.map(func(v: float) -> String: return "%.5f" % v if absf(v) < 100.0 else "%.3f" % v)))])
	var m := LiveObjects.transform_to_xf(live.pose_now(entity, null))
	send("sel xf %s %s" % [sid, " ".join(PackedStringArray(m.map(func(v: float) -> String: return "%.5f" % v if absf(v) < 100.0 else "%.3f" % v)))])


func _primary_index(its: Array) -> int:
	for i in its.size():
		if its[i]["id"] == ctx.selection.primary:
			return i
	return 0


## [[oid, class]] of an entity: the objects of the last build, or the vanilla object an `edit` moves (also with op delete).
func targets(id: String) -> Array:
	if not ctx.doc.has_entity(id):
		return []
	var e: Entity = ctx.doc.get_entity(id)
	if e.kind == "edit":
		var p := VanillaIndex.parse_target(str(e.props.get("target", "")))
		if not p.is_empty() and int(p["src"]) != VanillaIndex.SRC_BLO:
			return [[static_id_of_target(p), STATIC]]
		if p.is_empty():
			return []
		return [["%012x" % int(p["oid"]), str(e.props.get("expect_class", "CRigidObject"))]]
	var tg: Array = live.targets_of(id)
	if tg.is_empty() and e.kind != "edit":
		var sid := static_id(ctx.objects.record(id))
		if sid != "":
			return [[sid, STATIC]]
	return tg


## "<loc>#fl<i>" / "<loc>#nl<i>" of a built static (objects.json record with an MDIC target, "<loc>:mdicfl:<i>"), "" for anything else.
static func static_id(rec: Dictionary) -> String:
	if (str(rec.get("kind", "")) in LiveObjects.HOUSE_KINDS or bool(rec.get("own", false))) and str(rec.get("location", "")) != "":
		return str(rec["location"]) + "#house"  # HL-2: the whole building location (DLL house_live); SL-B4: a static alone in its own
	var t := str(rec.get("target", ""))
	if rec.is_empty() or not t.contains(":mdic") or str(rec.get("location", "")) == "":
		return ""
	return "%s#%s%d" % [rec["location"], "nl" if t.contains(":mdicnl:") else "fl", int(rec.get("index", 0))]


## The same for the parsed target of an `edit` (VanillaIndex.parse_target with a non-.blo src).
static func static_id_of_target(p: Dictionary) -> String:
	return "%s#%s%d" % [p["loc"], "nl" if int(p["src"]) == VanillaIndex.SRC_MDICNL else "fl", int(p["oid"])]


## The id the game uses for a sel_click / xf item: its oid (lower case), or "<loc>#fl<i>" / "#nl<i>" for a static building.
static func item_oid(it: Dictionary) -> String:
	var o := str(it.get("oid", ""))
	if o.contains("#"):
		return o
	if it.has("mdic_index") and str(it.get("loc", "")) != "":
		return "%s#%s%d" % [it["loc"], "nl" if str(it.get("side", "fl")) == "nl" else "fl", int(it["mdic_index"])]
	return o.to_lower()


func refresh_objects() -> void:
	var build := str(ctx.project.get("build", ""))
	if build != "":
		ctx.objects.load_file(ObjectsMap.path_in(build))
	if ctx.objects.stamp != _stamp:  # a new build: the game reloads its objects, hidden ones are back
		_stamp = ctx.objects.stamp
		hide.reset()
		base.clear()


## One `obj get` per selected object whose baseline LiveObjects does not have (the pair G0 / E0 of GameXf.editor_pose).
func _prefetch(its: Array) -> void:
	for it: Dictionary in its:
		for oid: String in it["oids"]:  # the parts too: the gizmo moves them in the game, LiveObjects must not ask after that
			if oid.contains("#") or pair(oid, it["id"]) != null or _asked.has(oid) or not connected():
				continue
			_asked[oid] = true
			ctx.link.request("obj get %s" % oid, func(r: Dictionary) -> void:
				_asked.erase(oid)
				if r.get("found", false) and r.get("xf") is Array and ctx.doc.has_entity(it["id"]):
					base[oid] = [LiveObjects.xf_to_transform(r["xf"]), live.reference_pose(it["id"])])


## LiveObjects asks `obj get` for the pair of an object it has not moved yet - but after a gizmo drag the game already holds the NEW
## matrix, so its first move would apply the delta twice (undo then moved the object further). Before the commit reaches it, it gets the
## pre-drag pair we know. Existing pairs stay (they are consistent: both sides of the relation date from the same moment).
func give_live_pair(oid: String) -> void:
	var g = live.get("_g")
	var r = live.get("_ref")
	var pair = base.get(oid)
	if pair != null and g is Dictionary and r is Dictionary and not g.has(oid):
		g[oid] = pair[0]
		r[oid] = pair[1]


## [game matrix, editor pose] that matched, or null.
func pair(oid: String, _id: String):
	var g = live.get("_g")
	var r = live.get("_ref")
	if g is Dictionary and r is Dictionary and g.has(oid) and r.has(oid):
		return [g[oid], r[oid]]
	return base.get(oid)


func ground_at(w: Vector2) -> float:
	if ground_y.is_valid():
		return float(ground_y.call(w))
	return float(live.call("_ground", w))


# --- game events ---------------------------------------------------------------------------------

func _on_event(ev: Dictionary) -> void:
	match str(ev.get("ev", "")):
		"sel_click":
			_on_sel_click(ev)
		"xf":
			drag.on_xf(ev)
		"key":
			_on_key(str(ev.get("action", "")), ev)
		"gizmo":
			_applying = true
			settings.set_mode(str(ev.get("mode", settings.mode)))
			settings.set_space(str(ev.get("space", settings.space)))
			if ev.has("snap") and ev["snap"] is Array and ev["snap"].size() >= 3:
				settings.set_snap(float(ev["snap"][0]), float(ev["snap"][1]), float(ev["snap"][2]))
			_applying = false
		"input":
			_set_input(str(ev.get("mode", input_mode)))


## Entity of a game object: objects.json (prefab parts included), else the `edit` whose target ends with it.
func entity_of_oid(oid: String) -> String:
	refresh_objects()
	if oid.contains("#"):  # a static building piece
		for id: String in ctx.objects.entities:
			if static_id(ctx.objects.entities[id]) == oid and ctx.doc.has_entity(id):
				return id
		var loc := oid.substr(0, oid.rfind("#"))
		for id: String in ctx.objects.entities:  # HL-2: a piece of a built building (its wall, roof ...) selects the building
			var rec: Dictionary = ctx.objects.entities[id]
			if str(rec.get("kind", "")) in LiveObjects.HOUSE_KINDS and str(rec.get("location", "")) == loc and ctx.doc.has_entity(id):
				return id
		for id: String in ctx.doc.ids_of_kind("edit"):
			var p := VanillaIndex.parse_target(str(ctx.doc.get_entity(id).props.get("target", "")))
			if not p.is_empty() and int(p["src"]) != VanillaIndex.SRC_BLO and static_id_of_target(p) == oid:
				return id
		return ""
	var ent := ctx.objects.entity_of(oid)
	if ent != "":
		return ent
	for id: String in ctx.doc.ids_of_kind("edit"):
		if str(ctx.doc.get_entity(id).props.get("target", "")).ends_with(":" + oid):
			return id
	return ""


## N3: what lies under the cursor, front first. `items` (what the ray hit) is one level; each item of `under` (what the same ray meets
## behind it: today the road under an object, our roads having no collision) is one more. A plain click on the level that is selected
## now selects the next one (after the last, the front again), as editors cycle through what overlaps under the cursor; Shift / Ctrl
## (add) always toggles the front. Nothing of the stack selected = the front.
func _on_sel_click(ev: Dictionary) -> void:
	var add := bool(ev.get("add", false))
	var levels: Array = []
	for its: Array in [ev.get("items", [])] + (ev.get("under", []) as Array).map(func(u) -> Array: return [u]):
		var lv := _level(its)
		if not (lv["found"] as Array).is_empty() or not (lv["unknown"] as Dictionary).is_empty():
			levels.append(lv)
	var at := 0
	if not add and levels.size() > 1:
		at = (_selected_level(levels) + 1) % levels.size()  # -1 (none of them) + 1 = the front
	var found: Array = levels[at]["found"] if not levels.is_empty() else []
	var unknown: Dictionary = levels[at]["unknown"] if not levels.is_empty() else {}
	if not add and at + 1 < levels.size():
		message.emit(_next_hint(levels[at + 1]))
	_keep_foreign = true
	_answered = false
	_foreign = []
	if not found.is_empty():
		if add:
			for id: String in found:
				ctx.selection.toggle(id)
		else:
			ctx.selection.set_many(found, found[0])
	elif not unknown.is_empty() and not add:
		_click_unknown(unknown)
	elif not add:
		ctx.selection.clear()  # the ground, the sky: nothing selected
	_keep_foreign = false
	if not _answered:
		sync_selection(true)  # the answer, also when the selection did not change


## One level of a click's stack: {found: entity ids of its items, unknown: the first item no entity owns}.
func _level(its: Array) -> Dictionary:
	var found: Array = []
	var unknown: Dictionary = {}
	for raw in its:
		var it: Dictionary = raw
		var oid := item_oid(it)
		var id := entity_of_oid(oid) if oid != "" else ""
		if id != "":
			if not found.has(id):
				found.append(id)
		elif unknown.is_empty():
			unknown = it
	return {"found": found, "unknown": unknown, "item": its[0] if not its.is_empty() else {}}


## The level of the stack that is selected now (the primary is one of its entities, or it is the grey object shown), -1 = none.
func _selected_level(levels: Array) -> int:
	for i in levels.size():
		var lv: Dictionary = levels[i]
		if (lv["found"] as Array).has(ctx.selection.primary):
			return i
		if not (lv["unknown"] as Dictionary).is_empty() and _foreign.has(item_oid(lv["unknown"])):
			return i
	return -1


## The status bar hint while a click left something under the selected one: "Click again to select the road under it (A)".
func _next_hint(lv: Dictionary) -> String:
	var kind := str((lv["item"] as Dictionary).get("kind", "object"))
	var what := "the road" if kind == "road" else "the object"
	var found: Array = lv["found"]
	var name := ctx.doc.display_name(str(found[0])) if not found.is_empty() and ctx.doc.has_entity(str(found[0])) else ""
	return "Click again to select %s under it%s" % [what, " (%s)" % name if name != "" else ""]


## An object the project does not own: a vanilla object becomes an `edit` (GamePick.apply); anything else is shown grey, not editable.
func _click_unknown(it: Dictionary) -> void:
	var oid := item_oid(it)
	var pos = it.get("pos", [0, 0, 0])
	var oid48 := ObjectsMap.oid48_of_key(oid) if oid.length() == 16 else oid  # vanilla tables know objectid48s, not full keys
	var reply := {"ok": true, "hit": true, "kind": str(it.get("kind", "object")), "oid": oid48, "loc": str(it.get("loc", "")), "pos": pos,
		"cls": str(it.get("cls", ""))}
	var res := VanillaEdits.resolve(reply, ctx.objects, ctx.vanilla_index)
	if str(res.get("action", "")) == "edit" and apply_pick.is_valid():
		apply_pick.call(res)  # selects the edit; the selection change answers the click
		return
	var road := road_click_note(ctx.objects, it, not ctx.doc.ids_of_kind("road").is_empty())
	if not road.is_empty() and ctx.messages != null:  # P2c: say why this road can't be selected, with the fix
		ctx.messages.post(int(road["level"]), str(road["text"]), {"action": road["fix"]} if road.has("fix") else {})
	if oid != "":
		_foreign = [oid]
	elif str(res.get("action", "")) != "centre":
		message.emit(str(res.get("message", "Not editable")))
	ctx.selection.clear()  # (after _foreign: the change is answered with the grey object)


## P2c: why a road the game names maps to no entity of this project ({} = the click was not on a road). `it` = a `sel_click` item
## (kind, oid, loc: the location title the game holds); project_has_roads = the document has road entities.
## E2: "own" = the road's location lies in the folder of this project's road location. Every streamed location of a project lives in
## its own namespaced folder (tools/editor/naming.py `folder`), and a big world splits the roads into one location per cell in that
## same folder (r6_build.cell_location), so the folder names the project without a copy of the cell naming rule, also in an
## objects.json from before the split was recorded.
static func road_click_note(objects: ObjectsMap, it: Dictionary, project_has_roads: bool) -> Dictionary:
	if str(it.get("kind", "")) != "road":
		return {}
	var folder := str(it.get("loc", "")).get_base_dir()
	var own := false
	var pieces := false
	var entities: Dictionary = objects.entities if objects != null else {}
	for id: String in entities:
		var rec: Dictionary = entities[id]
		if str(rec.get("kind", "")) == "road":
			own = own or (folder != "" and str(rec.get("location", "")).get_base_dir() == folder)
			pieces = pieces or not (rec.get("objects", []) as Array).is_empty()
	if entities.is_empty() and project_has_roads:
		own = true  # no build of this project yet: the game shows an older install of it
	if own and not pieces:
		return {"level": Messages.WARNING, "text": "This road was built before live road editing: Build once to edit it here",
			"fix": {"label": "Build", "action": "build.build_only"}}
	if own:
		return {"level": Messages.WARNING, "text": "The game holds an older build of this road: Play once to edit it here",
			"fix": {"label": "Play", "action": "game.play"}}
	return {"level": Messages.INFO, "text": "This road belongs to the base game or another project: only this project's roads can be edited here"}


# --- keys: delete, undo, redo (GameKeys) -------------------------------------------------------------

func _on_key(action: String, ev: Dictionary = {}) -> void:
	if not dragging:
		keys.handle(action, ev)  # (a key during a game drag is ignored)


## A selected entity got its game object later than its selection (LiveSpawn: a duplicate / paste stands in the game a moment after
## it was selected): the game highlights it now and the gizmo moves to it.
func object_ready(id: String) -> void:
	if ctx != null and ctx.selection.ids.has(id):
		sync_selection(false)


func _on_entity_added(id: String) -> void:
	keys.note_added(id)
	hide.sync(id)


## A changed `scale` property (the gizmo's end, its undo / redo, the Inspector) -> `obj scale OID S` for the entity's main object
## (uniform scales only; the game scales live, the build writes it formally later).
func _send_scale(id: String) -> void:
	var tg := targets(id)
	if tg.is_empty() or tg[0][1] == STATIC or not connected():
		return
	var sc := GameXf.scale_prop(ctx.doc.get_entity(id))
	if absf(sc.x - sc.y) > GameXf.SCALE_EPS or absf(sc.y - sc.z) > GameXf.SCALE_EPS:
		message.emit("Live scale is uniform only: %s keeps its old size in the game until the next build" % ctx.doc.display_name(id))
		return
	send("obj scale %s %s" % [tg[0][0], str(snappedf(sc.x, 0.001))])


func _on_entity_changed(id: String, props: Array) -> void:
	if not dragging and not ctx.selection.is_empty() and connected() and ctx.doc.has_entity(id) and _pose_prop(props):
		_resend_static_xf(id)
	if ctx.doc.has_entity(id) and "scale" in props:
		_send_scale(id)
	if not ctx.doc.has_entity(id) or ctx.doc.get_entity(id).kind != "edit":
		return
	if props.is_empty() or "op" in props or "target" in props:
		hide.sync(id)


static func _pose_prop(props: Array) -> bool:
	return LiveObjects._hits(props, LiveObjects.POSE_PROPS + LiveObjects.EDIT_PROPS)


## An editor-side move of a selected static (or of a parent): its matrix is sent again.
func _resend_static_xf(id: String) -> void:
	for it: Dictionary in items():
		if it["cls"] == STATIC and (it["id"] == id or ctx.doc.descendants_of(id).has(it["id"])):
			send_static_xf(it["id"], str(it["oid"]))
