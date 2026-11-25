class_name SyncTracker
extends Node
## B2 (was the "Sync" chip; UI-8a: no widget of its own): what the game does not have yet. Watches the document (which entities changed
## since the last build that reached the game), the game link (running), LiveObjects (moved live, not in the game files) and the sync plan
## (restart needed); SyncState decides the words. The Play badge (the count) and the Game pill (the link part) show it.
## BuildPlay tells it when a flow starts (`begin_flow`, the edits so far are what the build will carry) and when the game has the build
## (`synced`), and when a plan needs a restart (`set_restart`).

## The state changed (the badge and the pill re-read it).
signal state_changed

var bp: BuildPlay
var state: Dictionary = {}  ## the last SyncState.evaluate result ({state, text, tip, level})
var changed: Dictionary = {}  ## entity id -> {name, n}: edits since the last build that reached the game (n counts the edits)
var restart := ""
var saved_older := false
var _snapshot: Dictionary = {}  ## id -> n at the start of the running flow
var _timer: Timer


func _init() -> void:
	name = "sync_tracker"


func setup(p_bp: BuildPlay) -> void:
	bp = p_bp
	var bus := bp.doc.bus
	bus.entity_changed.connect(func(id: String, _p: Array) -> void: _edited(id))
	bus.entity_added.connect(_edited)
	bus.entity_removed.connect(_edited)
	_timer = Timer.new()
	_timer.wait_time = 1.0
	_timer.autostart = true  # starts when the tracker enters the tree (BuildPlay adds it right after setup)
	_timer.timeout.connect(refresh)
	add_child(_timer)
	saved_older = SyncState.saved_older(_project_time(), FileAccess.get_modified_time(PlayFlow.installed_dir(bp.project_name()).path_join("mod.json")))
	refresh()


func _project_time() -> int:
	return FileAccess.get_modified_time(bp.project_path().path_join("project.json"))


func _edited(id: String) -> void:
	if bp.doc.has_entity(id):
		var kind := bp.doc.get_entity(id).kind
		if kind == "layer":
			return  # a layer's own props (name, view state) are not world content; its children are counted one by one
	var c: Dictionary = changed.get(id, {"name": "", "n": 0})
	c["name"] = bp.doc.display_name(id) if bp.doc.has_entity(id) else str(c["name"]) if str(c["name"]) != "" else id
	c["n"] = int(c["n"]) + 1
	changed[id] = c
	refresh()


## A flow that builds starts: what is edited now is what the build carries.
func begin_flow() -> void:
	_snapshot = {}
	for id: String in changed:
		_snapshot[id] = int(changed[id]["n"])


## The game has the build (Play / Restart / Install finished): the snapshotted edits are in it, newer ones still wait.
func synced() -> void:
	for id: String in _snapshot:
		if changed.has(id) and int(changed[id]["n"]) == int(_snapshot[id]):
			changed.erase(id)
	_snapshot = {}
	restart = ""
	saved_older = false
	refresh()


func set_restart(msg: String) -> void:
	restart = msg
	refresh()


func inputs() -> Dictionary:
	var live: LiveObjects = bp.map.game_overlay.live if bp.map != null and bp.map.get("game_overlay") != null else null
	return {"running": bp.link_connected(), "changed": changed.values().map(func(c: Dictionary) -> String: return str(c["name"])),
		"saved_older": saved_older, "moved_live": live.moved_live.size() if live != null else 0, "restart": restart}


func refresh() -> void:
	var old := state
	state = SyncState.evaluate(inputs())
	if state != old:
		state_changed.emit()


## The Play badge's count: edited entities not in the game files plus objects moved only live; -1 = saved in an earlier session (no
## count known), 0 = nothing waits.
func pending_count() -> int:
	var i := inputs()
	var n := (i["changed"] as Array).size() + int(i["moved_live"])
	if n == 0 and bool(i["saved_older"]):
		return -1
	return n
