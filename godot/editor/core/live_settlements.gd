class_name LiveSettlements
extends Node
## SL (docs/research/SL_settlements_live.md §5): a built settlement / outpost, province or region border follows the editor in the
## running game at once. The engine reads its revolution records every frame (entering / leaving), on every position lookup (spawn,
## traffic and AI rules) and when the PDA map opens, so the DLL (settle_live) writes the new border into the record:
## `settle border <kind>:<record> x z ...` (world X/Z of the entity's points; the DLL computes the exporter's centre / radius /
## winding). Which records an entity became comes from objects.json (`records`, written by the build). A dragged settlement carries
## its child entities (they move live through LiveObjects: houses with `house move`, props with `obj move`).
## A vanilla settlement / outpost the project edits (props.vanilla = its record name, VanillaSettlementLayer) is live without a
## build: `remove` drops it (`settle drop`), switching it back or deleting the entity restores the vanilla record (`settle restore`).
## What is not live (a new settlement before its first Sync, a province change, discovery of a new one) is said in the status bar;
## Sync then plans `settle put` / restarts with the reason (tools/editor/settle_sync.py). Owned by LiveObjects.

signal message(text: String)

const KINDS := ["settlement", "province", "region"]
const POSE := ["pos", "yaw", "points", "parent", "origin", "remove"]
const SEND_MS := 100  ## a drag sends at most this often per record (the link keeps only the newest line per key)

var ctx: EditorContext
var enabled := true
var sent_lines := 0  ## `settle border` lines sent (tests)
var _dirty: Dictionary = {}  # entity id -> true
var _said: Dictionary = {}
var _next := 0
var _pid := -1
var _vanilla: Dictionary = {}  # entity id -> vanilla record name, of the vanilla edits we sent (Delete restores them)


func setup(p_ctx: EditorContext) -> void:
	ctx = p_ctx
	ctx.doc.bus.entity_changed.connect(_on_changed)
	ctx.doc.bus.entity_removed.connect(_on_removed)
	if ctx.link != null:
		ctx.link.link_state.connect(_on_link_state)


## A new game process has the built borders: everything we moved is sent again with its next change.
func _on_link_state(st: String) -> void:
	if st == GameLink.CONNECTED and int(ctx.link.hello.get("pid", 0)) != _pid:
		_pid = int(ctx.link.hello.get("pid", 0))
		_said.clear()


## The revolution records of an entity: [[kind, name], ...] (kind "s" / "p" / "r"): a vanilla edit's record by its name, else
## objects.json's (the build's); [] when the build has none.
func records_of(id: String) -> Array:
	if ctx.doc.has_entity(id) and str(ctx.doc.get_entity(id).props.get("vanilla", "")) != "":
		return [["s", str(ctx.doc.get_entity(id).props["vanilla"])]]
	var r = ctx.objects.record(id).get("records", []) if ctx.objects != null else []
	return r if r is Array else []


## A deleted vanilla edit: the game gets the vanilla record back.
func _on_removed(id: String) -> void:
	if not _vanilla.has(id):
		return
	var name: String = _vanilla[id]
	_vanilla.erase(id)
	if enabled and ctx.link != null and ctx.link.is_connected_to_game():
		ctx.link.stream("settle:s:" + name, "settle restore s:" + escape(name), func(r: Dictionary) -> void:
			if r.get("ok", false):
				message.emit("%s: vanilla border back in the game" % name))


func _on_changed(id: String, props: Array) -> void:
	if not enabled or not ctx.doc.has_entity(id) or not LiveObjects._hits(props, POSE):
		return
	for d: String in [id] + Array(ctx.doc.descendants_of(id)):
		if ctx.doc.has_entity(d) and ctx.doc.get_entity(d).kind in KINDS:
			_dirty[d] = true


func _process(_dt: float) -> void:
	if ctx == null or _dirty.is_empty() or not enabled or ctx.link == null or not ctx.link.is_connected_to_game():
		return
	var now := Time.get_ticks_msec()
	if now < _next:
		return
	_next = now + SEND_MS
	for id: String in _dirty.keys():
		_dirty.erase(id)
		if ctx.doc.has_entity(id):
			_send(id)


func _send(id: String) -> void:
	var recs := records_of(id)
	var pts := Curves.world_points(ctx.doc, id)
	var name := ctx.doc.display_name(id)
	if recs.is_empty():
		_say_once("new:" + id, "%s is not in the game yet: Sync adds its record live (discovery / liberation after a restart)" % name)
		return
	if pts.size() < 4:
		_say_once("pts:" + id, "%s: the game needs >= 4 border points" % name)
		return
	var e: Entity = ctx.doc.get_entity(id)
	var vanilla := str(e.props.get("vanilla", ""))
	if vanilla != "":
		_vanilla[id] = vanilla
		if bool(e.props.get("remove", false)):
			sent_lines += 1
			ctx.link.stream("settle:s:" + vanilla, "settle drop s:" + escape(vanilla), func(r: Dictionary) -> void: _replied(id, r))
			return
	for rec in recs:
		var kind := str(rec[0])
		var line := border_line(kind, str(rec[1]), pts)
		sent_lines += 1
		ctx.link.stream("settle:%s:%s" % [kind, rec[1]], line, func(r: Dictionary) -> void: _replied(id, r))


func _replied(id: String, r: Dictionary) -> void:
	var name := ctx.doc.display_name(id) if ctx.doc.has_entity(id) else id
	if not r.get("ok", false):
		var err := str(r.get("error", "no reply"))
		if err.contains("settle_live disabled"):
			_say_once("off", "Live settlements are off in the game: [settle_live] enabled=1 in jc3mod.ini (read per command, no restart)")
		elif GameLink.is_unknown_command(err):
			_say_once("old", "%s (settlement borders follow after Sync + restart)" % GameLink.OLD_MOD)
		else:
			_say_once("err:" + id + err, "Live border of %s: %s" % [name, err])
		return
	if r.has("warning"):
		_say_once("warn:" + id + str(r["warning"]), "%s: %s" % [name, str(r["warning"])])
	else:
		_say_once("ok:" + id, "%s: border live in the game (the PDA map shows it when it is opened again)" % name)


func _say_once(key: String, text: String) -> void:
	if _said.has(key):
		return
	_said[key] = true
	message.emit(text)


## `settle border <kind>:<name> x z ...` (the name as one link token: %XX for '%' and whitespace, as the DLL's Unescape).
static func border_line(kind: String, name: String, pts: PackedVector2Array) -> String:
	var parts := PackedStringArray(["settle", "border", "%s:%s" % [kind, escape(name)]])
	for p in pts:
		parts.append("%.3f" % p.x)
		parts.append("%.3f" % p.y)
	return " ".join(parts)


static func escape(name: String) -> String:
	var out := ""
	for ch in name:
		out += "%%%02X" % ch.unicode_at(0) if ch == "%" or ch == " " or ch == "\t" else ch
	return out
