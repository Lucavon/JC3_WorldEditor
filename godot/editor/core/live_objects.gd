class_name LiveObjects
extends Node
## LM (docs/work-plans/editor-push-2026-10-22.md §2.5 LM, L1e): moving a built prop in the editor moves it in the running game at once.
## The only sender of `obj get` / `obj move` (§1.7). It listens to the document (entity_changed, interaction_started / _ended):
## a pose change (pos / yaw / tilt / roll / ground, of the entity or an ancestor) of an entity the last build placed
## (ctx.objects = out/objects.json: entity -> game object ids, prefab parts too) marks it dirty; every frame the dirty ones go out
## as ONE batched `obj move` line through `link.stream("obj")` (≤ 30 Hz, the newest pose wins, D1 coalesces in the game too).
## The new game matrix of each object = E1 · E0⁻¹ · G0: E0 = the editor's absolute pose when the game object last matched it
## (at first the built position from objects.json), G0 = the game's matrix then (`obj get`, then what we sent), E1 = the editor's
## pose now (absolute: ground-relative kinds get the baked ground, else the ground at E0). So template offsets and prefab parts
## follow exactly, whatever the build did with them.
## Dynamic props (motion 3: they fall) move only when the drag ends; `edit` entities move their vanilla target (position, or
## pos + offset). Undo is just another change. Live move is a preview: the next Sync's location reload puts the built state back.

signal message(text: String)  ## status bar text (refusals, "not in the game yet", "moved live")

const POSE_PROPS := ["pos", "yaw", "tilt", "roll", "ground", "origin", "parent"]
const EDIT_PROPS := ["pos", "offset", "position", "op", "target", "turn"]
const MOVABLE := ["CRigidObject", "CHavokDestructionObject", "CScrapObject"]  ## classes D1 moves (refused classes are not sent)
const WORLD_Y_KINDS := ["water_box", "traffic_zone", "road_obstacle"]
const BATCH := 64  ## objects per `obj move` line (D1's limit)
const REFRESH_MS := 2000  ## objects.json is checked this often (a build rewrites it: ids may shift)
const NOT_LOADED := "not loaded"
const STATIC_KINDS := ["building", "static", "landmark"]  ## kinds the game moves only after a build (MDIC / building clones)
const BADGE_KINDS := ["building", "static", "edit"]  ## of those, the ones that get the "not live" badge (not every landmark part)
const HOUSE_KINDS := ["building"]  ## HL-2: a built building moves live as ONE thing: its location pair (`house move`, DLL house_live)

var ctx: EditorContext
var enabled := true
var ground_y := Callable()  ## (Vector2 world X/Z) -> absolute ground y or NAN; default: the project's baked heightmap
var moved_live: Dictionary = {}  ## entity id -> true: moved in the game since the last build (Sync keeps them)
## LM2: classes the in-game check cleared for `obj move ... any` (the DLL's generic route, the object's own SetTransform):
## lights, effect emitters, decals ... move live like props once listed here (build/lm2/lm2_check.py decides; empty until then)
var cleared_any: Array = ["CDynamicLightObject", "CStaticDecalObject", "CEffectPointEmitter"]  # LM2c (build/lm2) + g-dll (build/g_dll), in-game 2026-10-22: drawn at the new place
var _cls: Dictionary = {}  # oid -> class (the batch line gets `any` when it carries a cleared_any class)
## entity id -> true: moved while Live move is on, but a building / static piece moves in the game only after ▶ Play (the map
## draws a "not live" badge on it until the next build)
var not_live: Dictionary = {}
var sent_lines := 0
var house_lines := 0  ## `house move` lines sent (live checks)
const LOCSYNC_M := 25.0  ## m: a drop this far from where the index row was put moves the row (sync_plan's LOCMOVE_MIN)
var locsync_lines := 0  ## `house locsync` lines sent (tests)
var _row_at: Dictionary = {}  # location title -> the move (from its built place) its index row was last put at
var houses: LiveHouses  ## HL-5: library houses not built yet, added live
var pads: HousePads  ## HL-6: the ground under a dropped house is levelled (live through Live terrain)
var settlements: LiveSettlements  ## SL: settlement / province / region borders follow live (DLL settle_live)
var _pad_at: Dictionary = {}  # entity id -> [Vector2 world xz, yaw]: where its ground was last levelled / built
var _house_f: Dictionary = {}  # entity id -> Transform3D: the building's frame at the build (objects.json `xf`, else the pose at first sight)

var _dirty: Dictionary = {}  # entity id -> true
var _out: Dictionary = {}  # oid -> [Transform3D, entity id]: the newest pose not sent yet (one per object: latest wins)
var _in_ia := false
var _g: Dictionary = {}  # oid -> Transform3D: the game matrix we know
var _ref: Dictionary = {}  # oid -> Transform3D: the editor's absolute pose that _g[oid] corresponds to
var _asked: Dictionary = {}  # oid -> true while an `obj get` is out
var _dynamic: Dictionary = {}  # oid -> true (motion 3)
var _gone: Dictionary = {}  # oid -> reason: refused (final until the next build / game) or NOT_LOADED (asked again later)
var _gone_at: Dictionary = {}  # oid -> msec when it was found not loaded
var not_loaded_retry_ms := 5000  ## an object that was not loaded is asked again after this (the area may have streamed in)
var _said: Dictionary = {}  # message key -> true (each said once)
var _stamp := -1
var _pid := -1  # the game process the poses belong to
var _next_refresh := 0
const VERIFY_MS := 2000  ## live-moved objects are checked this often: a location reload (stream out and in) puts them back
var verify_ms := VERIFY_MS
var _next_verify := 0
var _verifying: Dictionary = {}  # oid -> true while its check is out


func setup(p_ctx: EditorContext) -> void:
	ctx = p_ctx
	houses = LiveHouses.new()
	add_child(houses)
	houses.setup(ctx, self)
	houses.message.connect(func(t: String) -> void: message.emit(t))
	pads = HousePads.new(ctx, self)
	settlements = LiveSettlements.new()
	add_child(settlements)
	settlements.setup(ctx)
	settlements.message.connect(func(t: String) -> void: message.emit(t))
	ctx.doc.bus.entity_changed.connect(_on_changed)
	ctx.doc.bus.interaction_started.connect(func(_l: String, _ids: Array) -> void:
		_in_ia = true
		_refresh_objects())
	ctx.doc.bus.interaction_ended.connect(func(_l: String, ids: Array) -> void:
		_in_ia = false
		on_drop(ids)
		if not moved_live.is_empty() and _any_mapped(ids):
			message.emit("Moved live in the game (%d object(s) so far): Play / Sync keeps them" % moved_live.size()))
	if ctx.link != null:
		ctx.link.link_state.connect(_on_link_state)


## A reconnect to the same game keeps what we know about poses (the game keeps the live-moved state); another game process
## (pid) starts from the built state again.
func _on_link_state(st: String) -> void:
	if st != GameLink.CONNECTED:
		return
	var pid := int(ctx.link.hello.get("pid", 0))
	if pid != _pid:
		_pid = pid
		_forget_game()
		_row_at.clear()  # SL-B6: a new game has the index rows of the installed build
		for id: String in moved_live:  # HL-2: a new game process has no house entries: send the moved buildings again
			if ctx.doc.has_entity(id) and house_location(id) != "":
				_dirty[id] = true
	else:
		_out.clear()
		_g.clear()
		_asked.clear()
		_gone.clear()


## Off: changes are not sent; the poses we know stay valid (the game did not move), so the next change after turning it on
## moves the object from where the game has it to where the editor has it.
func set_enabled(on: bool) -> void:
	enabled = on
	if settlements != null:
		settlements.enabled = on


## Everything the game told us is stale (reconnect, a new build): ask again.
func _forget_game() -> void:
	_out.clear()
	_g.clear()
	_ref.clear()
	_asked.clear()
	_dynamic.clear()
	_gone.clear()
	_said.clear()


func _refresh_objects() -> void:
	var build := str(ctx.project.get("build", ""))
	if build != "":
		ctx.objects.load_file(ObjectsMap.path_in(build))
	if ctx.objects.stamp != _stamp:
		_stamp = ctx.objects.stamp
		moved_live.clear()
		not_live.clear()
		if houses != null:
			houses.on_new_build()
		_house_f.clear()  # a new build: its files hold the moved houses (the DLL drops its entries when they stream in)
		_row_at.clear()  # and Sync put their index rows at the built places
		_pad_at.clear()
		_forget_game()


func _any_mapped(ids: Array) -> bool:
	for id: String in ids:
		if ctx.doc.has_entity(id) and ctx.doc.get_entity(id).kind in ["road", "rail"]:
			continue  # RL-5 settle fix (R4): a road's own state is the Live roads chip ("applies at the next settle"), not "Moved live in the game"
		if not ctx.objects.record(id).is_empty():
			return true
	return false


# --- what changed --------------------------------------------------------------------------------

func _on_changed(id: String, props: Array) -> void:
	if not enabled or not ctx.doc.has_entity(id):
		return
	var e: Entity = ctx.doc.get_entity(id)
	if e.kind == "edit":
		if _hits(props, EDIT_PROPS):
			_dirty[id] = true
		return
	if not _hits(props, POSE_PROPS):
		return
	_dirty[id] = true
	for d: String in ctx.doc.descendants_of(id):
		_dirty[d] = true


## The game reloads a location from its installed files when it streams back in (the player went away and came back): a live-moved
## object is then at its built pose again while we still believe it is where we sent it. Every verify_ms one `obj get` per moved
## entity (its main object; not dynamic ones, physics moves them, nor live spawns, they never reload); a pose that differs from the
## one we sent means a reload: forget what we knew and send the editor's pose again (from the built pose the game has now).
func _verify() -> void:
	for id: String in moved_live.keys():
		if not ctx.doc.has_entity(id) or _dirty.has(id) or ctx.objects.record(id).has("live"):
			continue
		var tg := targets_of(id)
		if tg.is_empty():
			continue
		var oid: String = tg[0][0]
		if not _g.has(oid) or _asked.has(oid) or _verifying.has(oid) or _dynamic.has(oid) or _out.has(oid):
			continue
		_verifying[oid] = true
		var sent: Transform3D = _g[oid]
		ctx.link.request("obj get %s" % oid, func(r: Dictionary) -> void:
			_verifying.erase(oid)
			if not r.get("found", false) or not (r.get("xf") is Array) or not _g.has(oid) or _g[oid] != sent:
				return  # not loaded (streamed out: checked again when it is back), or moved again meanwhile
			if same_pose(xf_to_transform(r["xf"]), sent):
				return
			for t: Array in targets_of(id):
				_g.erase(t[0])
				_ref.erase(t[0])
			_dirty[id] = true
			_say_once("reload:" + id, "%s was reloaded by the game (built pose): moved to the editor's pose again" % ctx.doc.display_name(id)))


static func same_pose(a: Transform3D, b: Transform3D) -> bool:
	return a.origin.distance_to(b.origin) < 0.05 and a.basis.x.distance_to(b.basis.x) < 0.01 and a.basis.y.distance_to(b.basis.y) < 0.01 		and a.basis.z.distance_to(b.basis.z) < 0.01


## LS: the entity's game objects are (re)known (a live spawn landed): send its current pose with the next batch.
func mark_dirty(id: String) -> void:
	_dirty[id] = true


static func _hits(props: Array, names: Array) -> bool:
	if props.is_empty():
		return true
	for p in props:
		if str(p) in names:
			return true
	return false


func _process(_dt: float) -> void:
	if ctx == null:
		return
	var now := Time.get_ticks_msec()
	if now >= _next_refresh and not _in_ia:
		_next_refresh = now + REFRESH_MS
		_refresh_objects()
	if not enabled or ctx.link == null or not ctx.link.is_connected_to_game():
		return
	if now >= _next_verify and not _in_ia:
		_next_verify = now + verify_ms
		_verify()
	var batch: Array = []  # [[oid hex, Transform3D, entity]]
	for id: String in _dirty.keys():
		if _plan(id, batch):
			_dirty.erase(id)
	for b: Array in batch:
		_out[b[0]] = [b[1], b[2]]
	if _out.is_empty() or ctx.link.stream_busy("obj"):
		return  # the line in flight comes back first; meanwhile each object keeps only its newest pose
	var items: Array = []
	for oid: String in _out:
		items.append([oid, _out[oid][0], _out[oid][1]])
		moved_live[_out[oid][1]] = true
	_out.clear()
	for i in range(0, items.size(), BATCH):  # more than 64 objects at once: the rest goes in the next free frame
		if i > 0:
			for it: Array in items.slice(i):
				_out[it[0]] = [it[1], it[2]]
			break
		var line := move_line(items.slice(0, BATCH))
		if items.slice(0, BATCH).any(func(it: Array) -> bool: return str(_cls.get(it[0], "")) in cleared_any):
			line += " any"  # LM2: a cleared scenery class rides the generic route
		ctx.link.stream("obj", line, _on_moved)
		sent_lines += 1


# --- planning ------------------------------------------------------------------------------------

## The game objects an entity moves: [[oid hex, class]] ([] = not built / nothing movable).
func targets_of(id: String) -> Array:
	var e: Entity = ctx.doc.get_entity(id)
	if e.kind == "edit":
		var t := str(e.props.get("target", ""))
		var p := VanillaIndex.parse_target(t)
		if p.is_empty() or int(p["src"]) != VanillaIndex.SRC_BLO or str(e.props.get("op", "move")) != "move":
			return []
		return [["%012x" % int(p["oid"]), str(e.props.get("expect_class", "CRigidObject"))]]
	var rec := ctx.objects.record(id)
	if rec.is_empty() or str(rec.get("oid", "")) == "":
		return []
	return record_targets(rec)


## The movable game objects of one objects.json record: [[oid hex, class]], the root first, no duplicates.
func record_targets(rec: Dictionary) -> Array:
	var out: Array = []
	if live_class(str(rec.get("class", "CRigidObject"))):
		out.append([str(rec["oid"]).to_lower(), str(rec.get("class", ""))])
	# every prefab part (top-level nodes "<loc> obj i.k"). A part's `nested` is the LIST of its sub-objects' oids (a street light's
	# lamp head carries its lights and glow emitter), not a "this is nested" flag: the DLL moves those children with the part.
	for p: Dictionary in rec.get("parts", []):
		if live_class(str(p.get("class", ""))):
			out.append([str(p["oid"]).to_lower(), str(p["class"])])
	return out


## Does a game class move live: the CRigidObject family, or a class cleared for `any` (LM2).
func live_class(cls: String) -> bool:
	return cls in MOVABLE or cls in cleared_any


## A building, a static piece (or one of their parts), or an edit of a vanilla static: the game moves these only after a build
## and install (▶ Play), never live.
func is_static_piece(id: String) -> bool:
	var e: Entity = ctx.doc.get_entity(id)
	if e.kind in STATIC_KINDS:
		return true
	if e.kind == "edit":
		var p := VanillaIndex.parse_target(str(e.props.get("target", "")))
		return not p.is_empty() and int(p["src"]) != VanillaIndex.SRC_BLO and str(e.props.get("op", "move")) == "move"
	var rec := ctx.objects.record(id)
	return not rec.is_empty() and str(rec.get("oid", "")) != "" and not live_class(str(rec.get("class", "CRigidObject")))


## Adds an entity's objects to the batch; false = keep it dirty (an `obj get` is out, or a dynamic one waits for the drag's end).
func _plan(id: String, batch: Array) -> bool:
	if not ctx.doc.has_entity(id):
		return true
	var e: Entity = ctx.doc.get_entity(id)
	if houses != null and houses.wants(id):  # HL-5: a library house the last build does not have: added live
		houses.plan(id)
		return true
	if house_location(id) != "":  # a building, or a static in its own location (SL-B4)
		_plan_house(id)
		return true
	if e.kind == "edit" and VanillaEdits.is_location_target(str(e.props.get("target", ""))):  # SL-B3: a whole vanilla location
		_plan_location_edit(id)
		return true
	var tg := targets_of(id)
	if tg.is_empty():
		if is_static_piece(id):
			if e.kind in BADGE_KINDS:
				not_live[id] = true
			_say_once("static", "Buildings and static pieces move in the game after ▶ Play (about 20 s); Live move moves props only")
		elif e.kind != "edit" and e.kind != "layer" and e.kind != "group" and ctx.doc.has_pos(id) and ctx.objects.record(id).is_empty():
			_say_once("new:" + id, "%s is not in the game yet: Play / Sync builds it, then it moves live" % ctx.doc.display_name(id))
		return true
	var done := true
	for t: Array in tg:
		var oid: String = t[0]
		_cls[oid] = str(t[1])
		if _gone.has(oid):
			if _gone[oid] != NOT_LOADED:
				continue  # refused: final
			if Time.get_ticks_msec() - int(_gone_at.get(oid, 0)) < not_loaded_retry_ms:
				done = false  # stays pending: asked again once the area may have streamed in (Rico walked there, Bring Rico)
				continue
			_gone.erase(oid)
		if not _g.has(oid):
			_ask(oid)
			done = false
			continue
		if _in_ia and _dynamic.has(oid):
			done = false  # falls if moved while dragging: sent when the drag ends
			continue
		var e1 := pose_now(id, _ref.get(oid, null))
		var w: Transform3D
		if e.kind == "edit":
			w = Transform3D(_g[oid].basis, e1.origin)
		else:
			w = e1 * (_ref[oid] as Transform3D).affine_inverse() * (_g[oid] as Transform3D)
		batch.append([oid, w, id])
		_g[oid] = w
		_ref[oid] = e1
	return done


## HL-6: buildings dropped (a map drag ended, a game gizmo drag ended): the ground under the moved ones is levelled. Not on Esc
## (the pose is back where it was levelled) nor on undo / redo (they do not end an interaction).
func on_drop(ids: Array) -> void:
	_locsync(ids)
	if pads == null:
		return
	for id: String in ids:
		if not ctx.doc.has_entity(id) or not (ctx.doc.get_entity(id).kind in HOUSE_KINDS):
			continue
		if house_location(id) == "" and not houses.houses.has(id):
			continue  # not in the game: nothing to stand on yet
		var xf: Array = ctx.doc.world_xf(id)
		var was: Array = _pad_at.get(id, [])
		if was.is_empty() and house_location(id) != "":
			var f := house_frame(id)  # built: its pad is where the build put it
			was = [Vector2(f.origin.x, f.origin.z), float(xf[1]) if not ctx.objects.record(id).has("xf") else rad_to_deg(atan2(-f.basis.x.z, f.basis.x.x))]
		if not was.is_empty() and (was[0] as Vector2).distance_to(xf[0]) < 0.05 and absf(angle_difference(deg_to_rad(float(was[1])), deg_to_rad(float(xf[1])))) < 0.002:
			continue
		if pads.level(id):
			_pad_at[id] = [xf[0], float(xf[1])]
			message.emit("%s: ground levelled under it (%s)" % [ctx.doc.display_name(id), pads.last_info])


## SL-B6: a building / own-location static / whole vanilla location dropped >= LOCSYNC_M from where its index row was last put: the
## row (streaming centre) follows (`house locsync <loc>` -> `world locpos`, absolute), so after a far drag it streams in where it
## stands and Sync's own `world locpos` never adds to it. Moving back puts the row back the same way.
func _locsync(ids: Array) -> void:
	if ctx.link == null or not ctx.link.is_connected_to_game():
		return
	var all: Array = []
	for id: String in ids:  # a dragged parent (a settlement, a group) carries its children
		if ctx.doc.has_entity(id):
			all += [id] + Array(ctx.doc.descendants_of(id))
	for id: String in all:
		var e: Entity = ctx.doc.get_entity(id)
		var loc := house_location(id)
		var t := Vector3.ZERO
		if loc != "":
			t = pose_now(id, house_frame(id)).origin - house_frame(id).origin
		elif e.kind == "edit" and VanillaEdits.is_location_target(str(e.props.get("target", ""))):
			loc = str(e.props["target"])
			var o = e.props.get("offset")
			t = Vector3(float(o[0]), float(o[1]), float(o[2])) if o is Array and o.size() >= 3 else Vector3.ZERO
		if loc == "":
			continue
		var was: Vector3 = _row_at.get(loc, Vector3.ZERO)
		if Vector2(t.x - was.x, t.z - was.z).length() < LOCSYNC_M:
			continue
		_row_at[loc] = t
		locsync_lines += 1
		ctx.link.request("house locsync %s" % loc, func(r: Dictionary) -> void:
			if r.get("ok", false):
				message.emit("%s: its streaming centre follows (%d index row(s))" % [loc.get_file(), (r.get("rows", []) as Array).size()]))


## HL-2: the location title of a built building ("" = not built / not a building). SL-B4: also a static built in a location of its
## own (objects.json `own`): it moves whole with its collision the same way.
func house_location(id: String) -> String:
	if not ctx.doc.has_entity(id):
		return ""
	var kind := ctx.doc.get_entity(id).kind
	var rec := ctx.objects.record(id)
	if kind in HOUSE_KINDS or (kind == "static" and bool(rec.get("own", false))):
		return str(rec.get("location", ""))
	return ""


## The building's frame at the build: objects.json `xf` (HL-4 builder), else its pose the first time we see it after that build
## (true when it was not moved since; a Sync starts over).
func house_frame(id: String) -> Transform3D:
	var xf = ctx.objects.record(id).get("xf")
	if xf is Array and xf.size() == 16:
		return xf_to_transform(xf)
	if not _house_f.has(id):
		_house_f[id] = pose_now(id, null)
	return _house_f[id]


## `house move <loc> F M`: the whole location pair follows (DLL house_live; latest line wins per house).
func _plan_house(id: String) -> void:
	var loc := house_location(id)
	var f := house_frame(id)
	var m := pose_now(id, f)
	not_live.erase(id)
	moved_live[id] = true
	ctx.link.stream("house:" + loc, house_line(loc, f, m), _on_house)
	house_lines += 1


## SL-B3: an edit that moves a whole vanilla location: F = the pivot (expect_position), M = pivot + offset turned by `turn`, so the
## game's D = F^-1 M is the builder's placement(pivot, pivot + offset, turn) (tools/re/location_move.py).
func _plan_location_edit(id: String) -> void:
	var e: Entity = ctx.doc.get_entity(id)
	var loc := str(e.props["target"])
	var line := location_edit_line(loc, e.props.get("expect_position", e.props.get("pos")), e.props.get("offset"), float(e.props.get("turn", 0.0)))
	if line == "":
		return
	moved_live[id] = true
	not_live.erase(id)
	ctx.link.stream("house:" + loc, line, _on_house)
	house_lines += 1


static func location_edit_line(loc: String, pivot, offset, turn: float) -> String:
	if not (pivot is Array) or pivot.size() < 3:
		return ""
	var pv := Vector3(float(pivot[0]), float(pivot[1]), float(pivot[2]))
	var off := Vector3(float(offset[0]), float(offset[1]), float(offset[2])) if offset is Array and offset.size() >= 3 else Vector3.ZERO
	return house_line(loc, Transform3D(Basis(), pv), Transform3D(Basis(Vector3.UP, deg_to_rad(turn)), pv + off))


static func house_line(loc: String, f: Transform3D, m: Transform3D) -> String:
	var parts := PackedStringArray(["house move", loc])
	for t: Transform3D in [f, m]:
		for v: float in transform_to_xf(t):
			parts.append("%.5f" % v if absf(v) < 100.0 else "%.3f" % v)
	return " ".join(parts)


func _on_house(r: Dictionary) -> void:
	if not r.get("ok", false):
		_say_once("house:" + str(r.get("error", "")), "Live house move: %s" % str(r.get("error", "failed")))
	elif int(r.get("loaded", 0)) == 0:
		_say_once("house_unloaded:" + str(r.get("loc", "")), "%s is not loaded in the game: it moves when it streams in" % str(r.get("loc", "")))


func _ask(oid: String) -> void:
	if _asked.has(oid):
		return
	_asked[oid] = true
	ctx.link.request("obj get %s" % oid, func(r: Dictionary) -> void:
		_asked.erase(oid)
		if not r.get("found", false) or not (r.get("xf") is Array):
			_gone[oid] = NOT_LOADED
			_gone_at[oid] = Time.get_ticks_msec()
			_say_once("gone:" + oid, "Live move: object %s is not loaded in the game (too far from the player?)" % oid)
			return
		_g[oid] = xf_to_transform(r["xf"])
		if int(r.get("motion", 0)) == 3:
			_dynamic[oid] = true
		var ent := ctx.objects.entity_of(oid)
		if not _ref.has(oid):
			_ref[oid] = reference_pose(ent if ent != "" else _edit_of(oid)))


func _edit_of(oid: String) -> String:
	for id: String in ctx.doc.ids_of_kind("edit"):
		if str(ctx.doc.get_entity(id).props.get("target", "")).ends_with(":" + oid):
			return id
	return ""


func _on_moved(r: Dictionary) -> void:
	var results: Array = r.get("results", [r])
	for x: Dictionary in results:
		if x.get("ok", false) or x.get("coalesced", false):
			continue
		var oid := str(x.get("oid", ""))
		if oid != "":
			_gone[oid] = str(x.get("error", "refused"))
		_say_once("err:" + oid, "Live move: %s" % str(x.get("error", r.get("error", "failed"))))


func _say_once(key: String, text: String) -> void:
	if _said.has(key):
		return
	_said[key] = true
	message.emit(text)


# --- poses (absolute world, row-vector matrices as Transform3D: basis columns = the rows' axes) ---------------------------------

## The editor's absolute pose of an entity now. ref = the pose the game last matched (its y is kept when the ground is unknown).
func pose_now(id: String, ref) -> Transform3D:
	var e: Entity = ctx.doc.get_entity(id)
	if e.kind == "edit":
		var base := _v3(e.props.get("pos"))
		var at: Vector3 = _v3(e.props["position"]) if e.props.has("position") else base + _v3(e.props.get("offset"))
		return Transform3D(Basis(), at)
	var xf: Array = ctx.doc.world_xf3(id)
	var p: Vector3 = xf[0]
	var r: Array = xf[1]
	if not (e.kind in WORLD_Y_KINDS or e.props.get("ground", true) == false):
		var g := _ground(Vector2(p.x, p.z))
		if is_nan(g) and ref is Transform3D:
			g = (ref as Transform3D).origin.y - _local_y(id)
		p.y += 0.0 if is_nan(g) else g
	return Transform3D(Basis(r[0], r[1], r[2]), p)


## The pose the build placed the entity at: its rotation now, objects.json's built position (else the pose now).
func reference_pose(id: String) -> Transform3D:
	if id == "" or not ctx.doc.has_entity(id):
		return Transform3D()
	var t := pose_now(id, null)
	var built = ctx.objects.record(id).get("pos")
	if built is Array and built.size() == 3:
		t.origin = _v3(built)
	return t


func _local_y(id: String) -> float:
	return (ctx.doc.world_xf3(id)[0] as Vector3).y


func _ground(w: Vector2) -> float:
	if ground_y.is_valid():
		return float(ground_y.call(w))
	ctx.ground.use_project(ctx.project)
	var s: float = ctx.ground.height(ctx.doc, w)  # PH: freshly sculpted ground (not built yet) counts
	if not is_nan(s):
		return HeightField.SEA + s
	var layer := Placement.layer_at(ctx.doc, w)
	var hf := HeightField.for_layer(ctx.doc, layer, str(ctx.project.get("build", ""))) if layer != "" else null
	if hf == null:
		return NAN
	var h := hf.height(w)
	return NAN if is_nan(h) else HeightField.SEA + h


static func _v3(a) -> Vector3:
	return Vector3(float(a[0]), float(a[1]), float(a[2])) if a is Array and a.size() >= 3 else Vector3.ZERO


## 16 floats (row-major, row-vector: rows = x, y, z axis, translation) <-> Transform3D.
static func xf_to_transform(m: Array) -> Transform3D:
	return Transform3D(Basis(Vector3(m[0], m[1], m[2]), Vector3(m[4], m[5], m[6]), Vector3(m[8], m[9], m[10])),
		Vector3(m[12], m[13], m[14]))


static func transform_to_xf(t: Transform3D) -> Array:
	var b := t.basis
	return [b.x.x, b.x.y, b.x.z, 0.0, b.y.x, b.y.y, b.y.z, 0.0, b.z.x, b.z.y, b.z.z, 0.0, t.origin.x, t.origin.y, t.origin.z, 1.0]


## One `obj move` line for [[oid, Transform3D, ...]] (D1 batch form).
static func move_line(items: Array) -> String:
	var parts := PackedStringArray(["obj move"])
	for it: Array in items:
		parts.append(str(it[0]))
		for v: float in transform_to_xf(it[1]):
			parts.append("%.5f" % v if absf(v) < 100.0 else "%.3f" % v)
	return " ".join(parts)
