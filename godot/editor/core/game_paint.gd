class_name GamePaint
extends RefCounted
## The Paint tool of the game's sculpt mode (key P there; docs/sculpt3d.md "Paint in the game"): forest, sand, rock ... painted onto the ground
## from the game's camera. The GAME measures and draws (the point under the cursor, its slope, a roof over it; the ring, the dots of a fresh
## stroke, the list of layers). The EDITOR paints: the dabs go into the same channel the map's Paint tools use (SurfaceChannel, the project's
## paint layers), one stroke is one undo step, and what a layer cannot grow on is SurfaceChannel's own rule. The result reaches the game like
## every ground paint (LiveTerrain, LiveBake). LiveSculpt3d owns this and is the only sender of `s3d` lines:
##   game -> editor  {"ev":"s3d","what":"paint","phase":...}; a point is [x, y, z, normal y, 1 = rock over it]
##                   begin {n, erase, radius, strength, falloff, pts}, dabs {n, pts}, end {n, pts}: a stroke, number n
##                   hover {at}: where the brush is between strokes; pick {layer}: a row of the list; pick_at {at}: the layer painted there;
##                   allow: the limit that keeps the layer from growing under the brush goes
##   editor -> game  s3d paint layers ACTIVE ID|NAME|RRGGBB ...   the project's layers, then the looks that have none yet (ID "+look": the first
##                                                                stroke makes the layer)
##                   s3d paint blocked KIND LABEL TEXT | s3d paint blocked -   why a stroke at the hover point would not show, what `allow` does
##                   s3d paint refused N TEXT, s3d paint shown N (every stroke up to N is on screen: its dots go), s3d paint say TEXT

const SEA := 1024.0  ## the game's sea level (m)
const BRUSH := {"smooth": [0.5, Brush.Shape.SMOOTH], "linear": [0.5, Brush.Shape.LINEAR], "sharp": [1.0, Brush.Shape.TIP], "constant": [0.0, Brush.Shape.SMOOTH]}  ## the game's falloff names -> [falloff, curve] of the map's brush
const FIRST_LOOK := "forest"  ## what a project without paint layers paints first

var svc: LiveSculpt3d
var new_look := ""  ## the look picked that has no layer yet ("" = the channel's active layer is painted)
var stroke := 0  ## the number of the stroke being drawn, 0 = none
var last := 0  ## the newest finished stroke
var shown := 0  ## strokes up to this one are on screen in the game
var brush := Brush.new()
var _erase := false
var _rect := Rect2()
var _on_rock := {}  # finished stroke over 3D-sculpted ground -> {LOD 9 patch: true} still to come: the finished patches bring it (LiveBake), other ground shows at once
var _waits := 0  # the newest stroke the game was told the build has to bring
var _blocked := Vector2.ZERO  # (sum of the dabs' blocked shares, dabs)
var _why := {}  # the last blocked dab's {share, kind, text}
var _hover := {}  # {"w": Vector2, "seen": Dictionary}, {} = not known
var _hover_why := {}
var _sent := {}  # stream key -> the line sent last
var _hooked := false


func _init(p_svc: LiveSculpt3d) -> void:
	svc = p_svc


# --- what is painted -------------------------------------------------------------------------

func panel():
	return svc.ctx.sculpt if svc.ctx != null else null


func surface() -> SurfaceChannel:
	return panel().channel("ground") as SurfaceChannel if panel() != null else null


## The layer the next stroke paints: its id, SurfaceChannel.NEW + look for one the stroke makes, "" = none.
func target() -> String:
	var sc := surface()
	if new_look != "":
		return SurfaceChannel.NEW + new_look
	if sc == null:
		return ""
	return sc.active if sc.active != "" else SurfaceChannel.NEW + FIRST_LOOK


func target_name() -> String:
	var t := target()
	return look_name(t.trim_prefix(SurfaceChannel.NEW)) if t.begins_with(SurfaceChannel.NEW) else (svc.doc.display_name(t) if t != "" else "")


## A look's short name: "Forest (the island's forest ground)" -> "Forest".
static func look_name(look: String) -> String:
	return str((SurfaceChannel.looks().get(look, {}) as Dictionary).get("label", look.capitalize())).get_slice(" (", 0)


## Why no stroke can start anywhere now, "" = it can.
func refusal() -> String:
	if panel() == null or surface() == null:
		return "The editor has no paint tools for this project"
	if svc.doc.frozen:
		return "This project is frozen (read-only): work on a copy"
	return panel().paint_refusal()


# --- the game's events -----------------------------------------------------------------------

func handle(ev: Dictionary) -> void:
	_hook()
	match str(ev.get("phase", "")):
		"begin":
			_begin(ev)
		"dabs":
			_dabs(ev)
		"end":
			_dabs(ev)
			if int(ev.get("n", 0)) == stroke:
				finish()
		"hover":
			var p = ev.get("at")
			_hover = {"w": Vector2(float(p[0]), float(p[2])), "seen": seen_of(p)} if p is Array and (p as Array).size() >= 5 else {}
			_tell_blocked_here()
			if svc.ctx.live_terrain != null and not _hover.is_empty() and surface() != null:
				svc.ctx.live_terrain.warm_paint(surface().layer, Rect2(_hover["w"], Vector2.ZERO).grow(svc.radius))
		"pick":
			pick(str(ev.get("layer", "")))
		"pick_at":
			var q = ev.get("at")
			if q is Array and (q as Array).size() >= 3:
				_pick_at(Vector2(float(q[0]), float(q[2])))
		"allow":
			allow()


## What the game measured at a point, as SurfaceChannel.blocked_at wants it.
static func seen_of(p: Array) -> Dictionary:
	return {"h": float(p[1]) - SEA, "slope": rad_to_deg(acos(clampf(float(p[3]), -1.0, 1.0))), "roof": int(p[4]) != 0}


func _begin(ev: Dictionary) -> void:
	if stroke != 0:
		finish()  # (its end got lost)
	var n := int(ev.get("n", 0))
	var erase := bool(ev.get("erase", false))
	var why := refusal()
	if why == "" and surface().in_stroke():
		why = "A stroke is being drawn on the editor's map"
	if why == "" and erase and target().begins_with(SurfaceChannel.NEW):
		why = "%s is not painted anywhere yet: nothing to erase" % target_name()
	if why == "" and not panel().prepare():
		why = "The island is not ready to paint on"
	if why == "" and target().begins_with(SurfaceChannel.NEW) and _make_layer() == "":
		why = "The paint layer could not be made"
	if why != "":
		send("s3d paint refused %d %s" % [n, why])
		return
	stroke = n
	_erase = erase
	_blocked = Vector2.ZERO
	_why = {}
	_rect = Rect2()
	brush.radius = maxf(float(ev.get("radius", 12.0)), 0.5)
	brush.strength = clampf(float(ev.get("strength", 1.0)), 0.0, 1.0)
	var f: Array = BRUSH.get(str(ev.get("falloff", "smooth")), BRUSH["smooth"])
	brush.falloff = f[0]
	brush.curve = f[1]
	surface().begin_stroke({"shift": erase}, Vector2.ZERO)
	_dabs(ev)


func _dabs(ev: Dictionary) -> void:
	if stroke == 0 or int(ev.get("n", 0)) != stroke:
		return  # (a refused stroke)
	var sc := surface()
	for p in ev.get("pts", []):
		var w := Vector2(float(p[0]), float(p[2]))
		sc.dab(w, brush)
		_rect = brush.dab_rect(w) if not _rect.has_area() else _rect.merge(brush.dab_rect(w))
		if not _erase:
			var b := _blocked_by(w, seen_of(p), brush.radius)
			_blocked += Vector2(float(b.get("share", 0.0)), 1.0)
			if float(b.get("share", 0.0)) >= 0.5:
				_why = b


## The stroke is over (the button went up, the game went away): one undo step, and a word when nothing of it shows.
func finish() -> void:
	if stroke == 0:
		return
	last = stroke
	stroke = 0
	var name := target_name()
	if not panel().commit_stroke(surface(), _rect):
		send("s3d note %s" % ("Nothing changed: no %s here to erase" % name if _erase else "Nothing changed: it is all %s here already" % name))
	elif not _erase and _blocked.x >= 0.9 * _blocked.y and not _why.is_empty():
		var label := _allow_label(_why)
		send("s3d note Your paint is kept, but %s has no effect here: %s%s" % [name, _why["text"], "" if label == "" else " (L: %s)" % label.to_lower()])
	elif svc.ctx.live_terrain == null or not svc.ctx.live_terrain.enabled:
		send("s3d note Painted. Live terrain is off in the editor: it shows after the next build")
	var rock := _rock_patches(_rect)
	if not rock.is_empty():
		_on_rock[last] = rock
	_check_shown()


## The LOD 9 patches with 3D-sculpted ground under a world rect: {Vector2i: true}.
func _rock_patches(rect: Rect2) -> Dictionary:
	var out := {}
	var st: Sculpt3dStore = svc.doc.sculpt3d.get(surface().layer)
	if st == null or not rect.has_area():
		return out
	var origin := WorldBounds.of_doc(svc.doc).rect.position
	for p: Vector2i in LiveTerrain.tiles_of(rect, origin):
		var part := Rect2(origin + Vector2(p) * LiveTerrain.PATCH_M, Vector2.ONE * LiveTerrain.PATCH_M).intersection(rect)
		if part.has_area() and not st.touching(part).is_empty():
			out[p] = true
	return out


func _on_took(patches: Array) -> void:
	for n: int in _on_rock.keys():
		for p: Dictionary in patches:
			if int(p["lod"]) == 9:
				(_on_rock[n] as Dictionary).erase(Vector2i(int(p["x"]), int(p["z"])))
		if (_on_rock[n] as Dictionary).is_empty():
			_on_rock.erase(n)
	_check_shown()


## The game went away: what was painted stays, the next game starts from nothing.
func offline() -> void:
	finish()
	last = 0
	shown = 0
	_waits = 0
	_on_rock.clear()
	_hover = {}
	_hover_why = {}
	_sent = {}


# --- layers ----------------------------------------------------------------------------------

func pick(id: String) -> void:
	var sc := surface()
	if sc == null or stroke != 0:
		return
	if id.begins_with(SurfaceChannel.NEW):
		if SurfaceChannel.looks().has(id.trim_prefix(SurfaceChannel.NEW)):
			new_look = id.trim_prefix(SurfaceChannel.NEW)
	elif sc.paint_layers().has(id):
		new_look = ""
		panel().data_sets.select_layer(id)  # (the map's Paint tools paint the same one)
	refresh()


func _pick_at(w: Vector2) -> void:
	var sc := surface()
	if sc == null or stroke != 0:
		return
	if sc.pick_layer(w) == "":
		send("s3d paint say Nothing is painted here: this is the island's own ground")
		return
	new_look = ""
	panel().show_ground_layer()
	refresh()
	send("s3d paint say Paint layer: %s" % target_name())


## The picked look gets its layer ("Add" on the map: an undo step of its own).
func _make_layer() -> String:
	var look := target().trim_prefix(SurfaceChannel.NEW)
	new_look = ""
	return panel().data_sets._add_layer(look)


## The limit that keeps the layer from growing under the brush goes (the map's "Allow steep ground").
func allow() -> void:
	if refusal() != "" or stroke != 0 or _allow_label(_hover_why) == "" or not panel().prepare():
		return
	var pid := _make_layer() if target().begins_with(SurfaceChannel.NEW) else target()
	var fix := SurfaceChannel.without_limit(svc.doc, pid, str(_hover_why["kind"]), SurfaceChannel.looks())
	if pid == "" or fix.is_empty():
		return
	svc.doc.execute(Commands.SetProperty.new(pid, fix[0], fix[1]))
	send("s3d paint say %s grows here now: its limit is off (Ctrl+Z brings it back)" % target_name())


func _allow_label(b: Dictionary) -> String:
	var kind := str(b.get("kind", ""))
	return "" if SurfaceChannel.without_limit(svc.doc, target(), kind, SurfaceChannel.looks()).is_empty() else SurfaceChannel.allow_label(kind)


# --- where it does not grow ------------------------------------------------------------------

## {share, kind, text} of a brush circle at `w`. On sculpted ground the map knows neither height nor slope: there the measured point speaks for it.
func _blocked_by(w: Vector2, seen: Dictionary, radius: float) -> Dictionary:
	var sc := surface()
	var looks := SurfaceChannel.looks()
	if sc.ground != null and sc.ground.src != null and not sc.on_sculpt(w):
		return sc.blocked_under(w, radius, target(), looks)
	var b := sc.blocked_at(w, target(), looks, seen)
	if not b.is_empty():
		b["share"] = 1.0
	return b


func _tell_blocked_here() -> void:
	if not _wanted():
		return
	var why := refusal()
	_hover_why = {}
	if why != "":
		_stream("blocked", "s3d paint blocked no - %s" % GamePlace.enc(why))
		return
	if not _hover.is_empty():
		_hover_why = _blocked_by(_hover["w"], _hover["seen"], svc.radius)
	if float(_hover_why.get("share", 0.0)) < 0.5:
		_hover_why = {}
		_stream("blocked", "s3d paint blocked -")
		return
	var label := _allow_label(_hover_why)
	_stream("blocked", "s3d paint blocked %s %s %s" % [_hover_why["kind"], "-" if label == "" else GamePlace.enc(label),
		GamePlace.enc("%s has no effect here: %s" % [target_name(), _hover_why["text"]])])


# --- to the game -----------------------------------------------------------------------------

func _wanted() -> bool:
	return svc.connected() and not svc.old_mod and svc.on and svc.tool == "paint"


## The game's list and its warning follow the project (a layer added, renamed, deleted, picked on the map; the tool chosen).
func refresh() -> void:
	if not _wanted() or panel() == null:
		return
	_hook()
	var sc := surface()
	if sc != null and panel().island_layer() != "" and (sc.layer != panel().island_layer() or sc._doc != svc.doc):
		panel().prepare()
	_stream("layers", list_line())
	_tell_blocked_here()


func list_line() -> String:
	var parts := PackedStringArray(["s3d paint layers", GamePlace.enc(target()) if target() != "" else "-"])
	var looks := SurfaceChannel.looks()
	var used := {}
	var sc := surface()
	if sc != null and refusal() == "":
		for r: Dictionary in panel().data_sets._layer_rows():
			used[str(svc.doc.get_entity(r["id"]).props.get("look", FIRST_LOOK))] = true
			parts.append(_row(r["id"], r["name"], r["color"]))
		for k: String in looks:
			if k != "custom" and not used.has(k):  # (a custom mix needs its materials: the editor's Paint mode)
				var c: Array = looks[k]["color"]
				parts.append(_row(SurfaceChannel.NEW + k, look_name(k), Color(c[0], c[1], c[2])))
	return " ".join(parts)


static func _row(id: String, label: String, c: Color) -> String:
	return "|".join(PackedStringArray([GamePlace.enc(id), GamePlace.enc(label), c.to_html(false)]))


## Which finished strokes are on screen: those the quick rounds brought, on sculpted rock those the finished patches brought. When neither can
## (the game runs another build than the project's folder), the settle's build does: the dots stay until then and the game says so.
func _check_shown() -> void:
	if last == 0:
		return
	var lt: LiveTerrain = svc.ctx.live_terrain
	var upto := last
	if lt != null and lt.enabled:
		if not lt.is_quiet() or lt.held():
			return
		var why := lt.why
		if lt.bake != null and lt.bake.busy():
			upto = last if _on_rock.is_empty() else mini(last, int(_on_rock.keys().min()) - 1)
		elif lt.bake != null and lt.settle_pending and lt.bake.why != "":
			why = lt.bake.why
		if why != "":
			var builds := lt.auto_settle and lt.settle_pending and not lt.settle_blocked()
			if _waits < last:
				_waits = last
				send("s3d paint say Painted. It shows %s" % ("once the editor has built it: that starts when you pause" if builds else "after Play in the editor"))
			if builds:
				return
	if upto == last:
		_on_rock.clear()
	if upto > shown:
		shown = upto
		send("s3d paint shown %d" % shown)


func send(line: String) -> void:
	if svc.connected() and not svc.old_mod:
		svc.link.request(line)  # (a mod without the Paint tool answers "unknown": it never sends paint events either)


func _stream(key: String, line: String) -> void:
	if _sent.get(key) != line:
		_sent[key] = line
		svc.link.stream("s3d_paint_" + key, line, func(r: Dictionary) -> void:
			if not bool(r.get("ok", false)) and _sent.get(key) == line:  # (the game never got it: the next refresh sends it again)
				_sent.erase(key))


# --- following the project -------------------------------------------------------------------

func _hook() -> void:
	if _hooked or panel() == null or panel().data_sets == null:
		return
	_hooked = true
	panel().data_sets.paint_layers.changed.connect(refresh.unbind(1))
	svc.doc.bus.entity_changed.connect(_on_entity_changed)
	var lt: LiveTerrain = svc.ctx.live_terrain
	if lt != null:
		lt.changed.connect(_check_shown)
		if lt.bake != null:
			lt.bake.finished.connect(_check_shown)
			lt.bake.took.connect(_on_took)


func _on_entity_changed(id: String, _props: Array) -> void:
	if svc.doc.has_entity(id) and svc.doc.get_entity(id).kind == "paint_layer":
		refresh()
