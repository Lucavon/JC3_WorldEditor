class_name LiveHouses
extends Node
## HL-5 (docs/research/HL_houses_live.md §7 step 3): a `building` with a library `unit` stands in the running game before any build.
## tools/editor/live_house.py writes the unit at the entity's pose into the dropzone as its own location (on a thread, ~0.7 s), then
## `world locadd <file>` adds its index row and the game streams it in. From then on a pose change is `house move <title> F M` (DLL
## house_live, the same path as a built house), so dragging it is live. The live location is disabled (`world locenable <title> 0`;
## index rows cannot be removed) when the entity is removed, its unit changes, or a build has it; a new game process re-adds it.
## Owned by LiveObjects (its `_plan` hands over a `unit` building that the last build does not have).

signal message(text: String)

const SCRIPT := "tools/editor/live_house.py"

var ctx: EditorContext
var live: LiveObjects
var enabled := true
var dropzone := ""  ## "" = the game's dropzone (tests use a temp folder)
var lib := ""  ## "" = build/house_lib
var adds := 0  ## live adds started (tests)
## entity id -> {name, title, unit, state ("writing" | "added" | "failed"), f: Transform3D (the pose it was written at)}
var houses: Dictionary = {}
var _seq := 0
var _threads: Array = []
var _pid := -1


func setup(p_ctx: EditorContext, p_live: LiveObjects) -> void:
	ctx = p_ctx
	live = p_live
	ctx.doc.bus.entity_removed.connect(func(id: String) -> void: drop(id, "removed"))
	ctx.doc.bus.entity_added.connect(func(id: String) -> void: if wants(id): live.mark_dirty(id))
	ctx.doc.bus.entity_changed.connect(func(id: String, props: Array) -> void: if "unit" in props and wants(id): live.mark_dirty(id))
	if ctx.link != null:
		ctx.link.link_state.connect(_on_link_state)


## A new game process has none of our rows: everything is added again on the next pose plan.
func _on_link_state(st: String) -> void:
	if st != GameLink.CONNECTED:
		return
	var pid := int(ctx.link.hello.get("pid", 0))
	if pid != _pid:
		_pid = pid
		for id: String in houses.keys():
			houses.erase(id)
			if ctx.doc.has_entity(id):
				live.mark_dirty(id)


## True when this entity is ours to show live: a building with a unit that the last build does not have.
func wants(id: String) -> bool:
	if not enabled or not ctx.doc.has_entity(id):
		return false
	var e: Entity = ctx.doc.get_entity(id)
	return e.kind in LiveObjects.HOUSE_KINDS and str(e.props.get("unit", "")) != "" and live.house_location(id) == ""


## LiveObjects._plan: add it (first time / unit changed) or move it.
func plan(id: String) -> void:
	var e: Entity = ctx.doc.get_entity(id)
	var unit := str(e.props.get("unit", ""))
	var m := live.pose_now(id, null)
	var h: Dictionary = houses.get(id, {})
	if not h.is_empty() and str(h["unit"]) != unit:
		drop(id, "unit changed")
		h = {}
	if h.is_empty():
		_add(id, unit, m)
		return
	if h["state"] == "added":
		ctx.link.stream("house:" + str(h["title"]), LiveObjects.house_line(str(h["title"]), h["f"], m), Callable())
		live.moved_live[id] = true
	# "writing": the pose is taken again when the add lands (_added sends the newest pose)


func _add(id: String, unit: String, m: Transform3D) -> void:
	_seq += 1
	var name := "lh_%s_%03d" % [id.replace("ent_", ""), _seq]
	var yaw := rad_to_deg(atan2(-m.basis.x.z, m.basis.x.x))
	houses[id] = {"name": name, "title": "", "unit": unit, "state": "writing", "f": m}
	adds += 1
	var args := [Paths.workspace().path_join(SCRIPT), "add", unit, name, "%.3f" % m.origin.x, "%.3f" % m.origin.y, "%.3f" % m.origin.z,
		"%.3f" % yaw] + (["--dropzone", dropzone] if dropzone != "" else []) + (["--lib", lib] if lib != "" else [])
	var t := Thread.new()
	_threads.append(t)
	t.start(func() -> void:
		var out: Array = []
		OS.execute(Paths.python(), args, out, true)
		var lines := "".join(out).strip_edges().split("\n")
		var res = JSON.parse_string(lines[lines.size() - 1]) if not lines.is_empty() else null
		_written.call_deferred(id, name, res if res is Dictionary else {"ok": false, "error": "".join(out).right(300)}, t))


func _written(id: String, name: String, res: Dictionary, t: Thread) -> void:
	t.wait_to_finish()
	_threads.erase(t)
	var h: Dictionary = houses.get(id, {})
	if h.is_empty() or str(h["name"]) != name:
		return  # dropped meanwhile (its files stay unused; the next add has another name)
	if not res.get("ok", false):
		h["state"] = "failed"
		message.emit("House %s could not be placed live: %s" % [ctx.doc.display_name(id), str(res.get("error", "?"))])
		return
	h["title"] = str(res["location"])
	ctx.link.request("world locadd %s" % str(res["locadd"]), func(r: Dictionary) -> void:
		if not houses.has(id) or str(houses[id]["name"]) != name:
			return
		if not r.get("ok", false):
			houses[id]["state"] = "failed"
			message.emit("House %s: the game refused its index row: %s" % [ctx.doc.display_name(id), str(r.get("error", "?"))])
			return
		houses[id]["state"] = "added"
		live.moved_live[id] = true
		message.emit("%s stands in the game (live; Play / Sync builds it)" % ctx.doc.display_name(id))
		if ctx.doc.has_entity(id):
			plan(id))  # moved while it was written: the newest pose


## Disable the live row (and forget it): removed, unit changed, or the build has it now.
func drop(id: String, _why: String) -> void:
	var h: Dictionary = houses.get(id, {})
	if h.is_empty():
		return
	houses.erase(id)
	if str(h["title"]) != "" and ctx.link != null and ctx.link.is_connected_to_game():
		ctx.link.request("world locenable %s 0" % str(h["title"]))


## A new build: entities it contains are built houses now; their live rows go.
func on_new_build() -> void:
	for id: String in houses.keys():
		if live.house_location(id) != "":
			drop(id, "built")


func _exit_tree() -> void:
	for t: Thread in _threads:
		t.wait_to_finish()
	_threads.clear()
