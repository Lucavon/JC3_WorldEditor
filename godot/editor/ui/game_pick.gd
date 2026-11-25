class_name GamePick
extends Node
## PK / VE (docs/work-plans/editor-push-2026-10-22.md §2.5a): "what is that in the game?" -> the editor selects or edits it.
## Pick (the Objects palette's Pick from game tool, key P; also a click in the Game view with its frame seq) sends `pick` over the link and
## applies VanillaEdits.resolve(): our entity -> selected and framed; a vanilla / other mod's object or static building ->
## an `edit` entity in the "Base edits" layer (created on first use; one undo step), selected and framed, its origin from
## `obj get`; terrain -> the map centres there. Also registers Project > Add layer > Base edits.
## GameOverlay creates it; everything else comes from ctx. UI-8b: no button of its own (the action greys without a game).

signal picked(result: Dictionary)  ## after the result was applied (tests, status)

const FOCUS_M := 120.0  ## size of the map rect centred on a terrain pick

var ctx: EditorContext
var view  ## the MapView (duck-typed: focus_rect(Rect2), frame_selection())
var last: Dictionary = {}  ## the last resolved result
var _busy := false
var _index_job_started := false


func setup(p_ctx: EditorContext, p_view) -> void:
	ctx = p_ctx
	view = p_view
	if ctx.shortcuts != null and not ctx.shortcuts.has_action("game.pick"):
		ctx.shortcuts.register("game.pick", "Pick what the game's crosshair shows (select it, or edit a vanilla object)", ["P"],
			Shortcuts.MAP)
	if ctx.shell != null:
		ctx.shell.bind_action("game.pick", func() -> void: pick(), {"label": "Pick from game", "icon": "pick_game",
			"tooltip": "What the game's crosshair shows: your own object is selected; a vanilla object or building gets an edit in the Base edits layer; the ground centres the map",
			"keywords": ["crosshair", "vanilla", "edit", "select in game"],
			"available": func() -> String: return "" if ctx.link != null and ctx.link.is_connected_to_game() else "Needs the game: start it with ▶ Play"})
		ctx.shell.bind_action("add.layer_base_edits", add_layer, {"label": "Base edits", "tooltip": "Add the layer that holds edits of vanilla objects"})
		ctx.shell.add_action_item("Add/Layer", "Base edits", "add.layer_base_edits")
	if ctx.link != null and ctx.actions != null:
		ctx.link.link_state.connect(func(_s: String) -> void: ctx.actions.notify())


## UI-2 messages: what a pick did (INFO), or why it could not (WARNING).
func _say(text: String, level: int = Messages.INFO) -> void:
	if ctx.messages != null:
		ctx.messages.post(level, text)


## Sends `pick U V [@SEQ]` (default the crosshair). seq >= 1 = the camera of that Live view frame.
func pick(u: float = 0.5, v: float = 0.5, seq: int = 0) -> bool:
	if ctx.link == null or not ctx.link.is_connected_to_game():
		_say("Pick needs the game: start it with ▶ Play (the Game pill says when it is connected)", Messages.WARNING)
		return false
	if _busy:
		return false
	_busy = true
	var line := "pick" if is_equal_approx(u, 0.5) and is_equal_approx(v, 0.5) and seq <= 0 else "pick %.4f %.4f" % [u, v]
	if seq > 0:
		line += " @%d" % seq
	ctx.link.request(line, _on_pick)
	return true


## PF: where the game's crosshair points, for others (the palette's "At the game's crosshair"): cb(world position: Vector3,
## or null when the crosshair hits nothing / the game is not there). No document change, no selection; GamePick stays the
## only `pick` sender (§1.7). False when it cannot ask (no game, a pick already out).
func pick_point(cb: Callable) -> bool:
	if ctx.link == null or not ctx.link.is_connected_to_game() or _busy:
		return false
	_busy = true
	ctx.link.request("pick", func(r: Dictionary) -> void:
		_busy = false
		var p = r.get("pos")
		cb.call(Vector3(float(p[0]), float(p[1]), float(p[2])) if r.get("hit", false) and p is Array and p.size() == 3 else null))
	return true


func _on_pick(reply: Dictionary) -> void:
	_busy = false
	_ensure_data()
	apply(VanillaEdits.resolve(reply, ctx.objects, ctx.vanilla_index))


## objects.json of the last build (re-read when it changed) and the vanilla index (made by a background job the first time).
func _ensure_data() -> void:
	var build := str(ctx.project.get("build", ""))
	if build != "":
		ctx.objects.load_file(ObjectsMap.path_in(build))
	var index := ctx.vanilla_index
	if not index.is_ready() and not index.load_manifest() and not _index_job_started and ctx.runner != null:
		var a := VanillaIndex.command()
		_index_job_started = ctx.runner.start([BuildRunner.py_job("Vanilla object index", a[0], Array(a.slice(1)))])


## Applies a VanillaEdits.resolve() result (also called by tests and, later, the map's vanilla layer).
func apply(res: Dictionary) -> void:
	last = res
	match str(res.get("action", "")):
		"select":
			ctx.selection.set_single(str(res["entity"]))
			if view != null:
				view.frame_selection()
			_say("Picked %s (in this project)" % ctx.doc.display_name(str(res["entity"])))
			picked.emit(res)
		"edit":
			var have := VanillaEdits.existing_edit(ctx.doc, str(res["target"]))
			if have != "":
				_select(have)
				_say("%s is already edited: %s selected" % [_pretty(res), ctx.doc.display_name(have)])
				picked.emit(res)
			elif res.get("target_kind", "") == "object" and ctx.link != null and ctx.link.is_connected_to_game():
				ctx.link.request("obj get %s" % str(res["oid"]), func(g: Dictionary) -> void: _make_edit(res, VanillaEdits.origin_of(g)))
			else:
				_make_edit(res, null)
		"centre":
			var p: Vector3 = res["pos"]
			if view != null:
				view.focus_rect(Rect2(Vector2(p.x, p.z) - Vector2(FOCUS_M, FOCUS_M) * 0.5, Vector2(FOCUS_M, FOCUS_M)))
			_say("Picked the ground at X %.0f  Z %.0f (height %.1f m)" % [p.x, p.z, p.y])
			picked.emit(res)
		_:
			_say(str(res.get("message", "Pick: nothing to do")))
			picked.emit(res)


func _make_edit(res: Dictionary, origin) -> void:
	var r := VanillaEdits.create_edit(ctx.doc, res, origin)
	res["edit"] = r["edit"]
	res["created_layer"] = r["created_layer"]
	_select(r["edit"])
	_say("Editing vanilla %s %s%s: set offset / op (move, delete, restore) in its properties, then Build" % [
		"building" if res.get("target_kind", "") == "static" else "object", _pretty(res),
		" (new layer Base edits)" if r["created_layer"] else ""])
	picked.emit(res)


## VE3: what the user reads for a pick result: the index record's readable name, else the target's.
static func _pretty(res: Dictionary) -> String:
	var rec = res.get("record")
	if rec is Dictionary and not rec.is_empty():
		return VanillaEdits.pretty_record(rec)
	return VanillaEdits.pretty_target(str(res.get("target", "")))


func _select(id: String) -> void:
	ctx.selection.set_single(id)
	if view != null:
		view.frame_selection()


## Project > Add layer > Base edits.
func add_layer() -> void:
	var have := VanillaEdits.base_edit_layer(ctx.doc)
	var id := VanillaEdits.add_layer(ctx.doc)
	ctx.selection.set_single(id)
	_say("Added the layer \"Base edits\"%s: Pick (P) a vanilla object in the game to edit it" % (
		" (the project has one already: edits go to the first)" if have != "" else ""))
