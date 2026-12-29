class_name GamePill
extends Button
## UI-8a: the Game pill in the main toolbar (docs/work-plans/ui-redesign.md §4.11): the one place that says the game link state. It merges
## the old overlay chip ("Game: not running"), its Stop menu, the overlay Enable button and the link part of the Sync chip. Dim "Game"
## while no game runs (about 80 px), "Link off" (warn) when jc3mod.ini keeps the link closed, "Starting..." while a Play chain runs,
## "Game · in sync / n changes / n moved live / restart needed / no signal 9 s" while connected (violet = live, warn where something
## waits). A click opens its menu: the step that fits the state first, then the Game actions as an index (all actions, so keys and
## disabled reasons show). What it reads: the overlay's link state (GameOverlay.chip_state), the SyncTracker (edits not in the game),
## BuildPlay's running chain. `evaluate()` is pure (the suites feed it).

const MENU := "@game_pill"

var bp: BuildPlay
var state: Dictionary = {}  ## the last evaluate() result
var _menu: PopupMenu


func setup(p_bp: BuildPlay, shell: Shell) -> void:
	bp = p_bp
	name = "game_pill"
	focus_mode = Control.FOCUS_NONE
	theme_type_variation = "FlatButton"
	var sb := EditorTheme.box(EditorTheme.color("panel"), EditorTheme.color("border"), 12, 10.0, 3.0)
	add_theme_stylebox_override("normal", sb)
	var hv := EditorTheme.box(EditorTheme.color("header"), EditorTheme.color("dim"), 12, 10.0, 3.0)
	add_theme_stylebox_override("hover", hv)
	add_theme_stylebox_override("pressed", hv)
	_menu = PopupMenu.new()
	add_child(_menu)
	shell.menus.register_popup(MENU, _menu)
	pressed.connect(func() -> void:
		_fill(shell)
		_menu.position = Vector2i(get_screen_transform() * Vector2(0, size.y))
		_menu.reset_size()
		_menu.popup())
	var ov = bp.map.get("game_overlay") if bp.map != null else null
	if ov != null:
		ov.state_changed.connect(refresh)
	var t := Timer.new()
	t.wait_time = 1.0
	t.autostart = true
	t.timeout.connect(refresh)
	add_child(t)
	refresh()


## Inputs from the editor now: {link (GameOverlay.chip_state), no_signal_s, running (a chain runs), kind (BuildPlay._last_kind), changed,
## moved_live, restart, saved_older}.
func inputs() -> Dictionary:
	var ov = bp.map.get("game_overlay") if bp.map != null else null
	var tr: Dictionary = bp.sync_tracker.inputs() if bp.sync_tracker != null else {}
	return {"link": ov.chip_state() if ov != null else "not_running", "no_signal_s": (ov.link.pose_age_ms() / 1000) if ov != null and ov.link != null else 0,
		"running": bp.chain_running(), "kind": bp._last_kind, "changed": (tr.get("changed", []) as Array).size(), "moved_live": int(tr.get("moved_live", 0)),
		"restart": str(tr.get("restart", "")), "saved_older": bool(tr.get("saved_older", false)), "camera_away": ov != null and ov.camera_away()}


## {text, level ("dim" | "live" | "warn"), icon, first: [action id, menu text], tip}.
static func evaluate(i: Dictionary) -> Dictionary:
	var link := str(i.get("link", "not_running"))
	var n := int(i.get("changed", 0))
	var moved := int(i.get("moved_live", 0))
	var connected := link in ["connected", "following", "follow_wait", "no_signal"]
	if bool(i.get("running", false)) and str(i.get("kind", "")) != "settle":
		var words := {"play": "Starting...", "play_only": "Starting...", "restart": "Restarting...", "stop": "Stopping...", "build": "Building...",
			"install": "Installing..."}
		return _r(str(words.get(str(i.get("kind", "")), "Working...")), "live" if connected else "dim", "reload", ["build.show_output", "Show Output"],
			"A Play / Build job is running: its card shows the steps (Cancel there or ■ Stop)")
	if link == "link_off":
		return _r("Link off", "warn", "warning", ["game.enable_link", "Enable the game link"],
			"jc3mod.ini keeps the editor link closed, so the editor cannot talk to the game. Enable writes that one line (▶ Play does it too)")
	if not connected:
		var take := " (takes %d change%s there)" % [n, "" if n == 1 else "s"] if n > 0 else ""
		return _r("Game", "dim", "game", ["game.play", "Play" + take], "No game is connected. ▶ Play builds, starts the game and teleports there")
	if link == "no_signal":
		return _r("Game · no signal %d s" % int(i.get("no_signal_s", 0)), "warn", "warning", ["game.stop", "Stop game"],
			"The game is connected but sent nothing for a while: paused, frozen or loading")
	if str(i.get("restart", "")) != "":
		return _r("Game · restart needed", "warn", "warning", ["game.restart", "Restart game"], str(i["restart"]))
	if bool(i.get("camera_away", false)):
		return _r("Game · camera away from Rico", "warn", "game_camera", ["game.camera_to_rico", "Camera back to Rico"],
			"The game camera stays where it was dragged on the map. Camera back to Rico returns it; Bring Rico to the camera keeps the view")
	if n > 0:
		return _r("Game · %d change%s" % [n, "" if n == 1 else "s"], "live", "live", ["game.play", "Sync now"],
			"Edits the running game does not have yet. Sync now (▶ Play) updates it live")
	if bool(i.get("saved_older", false)):
		return _r("Game · saved changes", "live", "live", ["game.play", "Sync now"], "The project was saved after the build the game has")
	if moved > 0:
		return _r("Game · %d moved live" % moved, "warn", "live", ["game.play", "Sync now"],
			"Objects moved in the running game only: a restart loses them unless ▶ Play puts them into the game files")
	return _r("Game · in sync", "live", "live", ["game.stop", "Stop game"], "The running game has what the editor has")


static func _r(text: String, level: String, icon: String, first: Array, tip: String) -> Dictionary:
	return {"text": text, "level": level, "icon": icon, "first": first, "tip": tip}


func refresh() -> void:
	if bp == null:
		return
	state = evaluate(inputs())
	text = str(state["text"])
	var tok: String = {"dim": "dim", "live": "live", "warn": "warn"}[state["level"]]
	icon = EditorIcons.icon(str(state["icon"]), EditorIcons.SIZE_SMALL, EditorTheme.color(tok))
	add_theme_color_override("font_color", EditorTheme.color(tok))
	add_theme_color_override("font_hover_color", EditorTheme.color(tok))
	var ov = bp.map.get("game_overlay") if bp.map != null else null
	var detail: String = ov.link_detail() if ov != null else ""
	tooltip_text = "%s%s\n(click: %s and the other game steps)" % [state["tip"], "\n" + detail if detail != "" else "", str(state["first"][1])]


## The pill's menu: the state's step first, then every game step as an index.
func _fill(shell: Shell) -> void:
	refresh()
	shell.menus.clear(MENU)
	var first: Array = state["first"]
	shell.add_action_item(MENU, str(first[1]), str(first[0]))
	shell.menus.add_separator(MENU)
	for a: Array in [["game.play", "Play"], ["game.play_only", "Play without building"], ["game.restart", "Restart game"], ["game.stop", "Stop game"],
			["game.enable_link", "Switch the game link on"], ["build.show_output", "Show Output"]]:
		if a[0] != first[0]:
			shell.add_action_item(MENU, a[1], a[0])
	shell.menus.refresh(_menu)


## Menu texts now (tests).
func menu_texts(shell: Shell) -> Array:
	_fill(shell)
	return shell.menus.item_texts(MENU)
