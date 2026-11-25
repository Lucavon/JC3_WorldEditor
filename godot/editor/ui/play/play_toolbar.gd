class_name PlayToolbar
extends RefCounted
## UI-1a: BuildPlay's actions (Play, Build only, Install, Play without building, Restart, Stop, the link and restart-choice items, Show
## Output; UI-8a: Stop the running job), their Game / Build menu items and the toolbar items (▶ Play with its badge / ■ Stop, its ▾ step
## menu, the Game pill). The chains
## themselves stay in BuildPlay / PlayController; this only registers the ways to start them.


static func install(bp: BuildPlay, shell: Shell) -> void:
	_register_actions(bp, shell)
	_build_toolbar(bp, shell)


## UI-1a: every step is an action (Game / Build menus, the Play ▾ menu, keys F5 / Shift+F5 / Ctrl+F5 / F7).
const ACTIONS := [
	["game.play", "Play", "Save, build, put the build into the game and play it: starts the game (or updates the running one live, without a " +
		"restart where possible) and teleports to the selected entity, else the middle of the island.", BuildPlay.Menu.BUILD - 1],
	["build.build_only", "Build only", "Build the project (no install, no game)", BuildPlay.Menu.BUILD],
	["build.install", "Install the last build", "Put the last build into the game files (the game must be closed)", BuildPlay.Menu.INSTALL],
	["game.play_only", "Play without building", "Install the last build and start / sync the game without building first", BuildPlay.Menu.PLAY_ONLY],
	["game.restart", "Restart game", "Stop the game, install, start it again and teleport", BuildPlay.Menu.RESTART],
	["game.stop", "Stop game", "Stop the running game cleanly (asks it to quit, kills it if it does not)", BuildPlay.Menu.STOP_GAME],
	["game.forget_restart", "Forget my restart choice", "Play asks again before restarting the game", BuildPlay.Menu.FORGET_RESTART],
	["game.enable_link", "Switch the game link on", "Writes the one line in jc3mod.ini that lets the editor talk to the game", BuildPlay.Menu.ENABLE_LINK],
]


static func _register_actions(bp: BuildPlay, shell: Shell) -> void:
	var run := {"game.play": bp._on_play, "build.build_only": bp._on_menu.bind(BuildPlay.Menu.BUILD), "build.install": bp._on_menu.bind(BuildPlay.Menu.INSTALL),
		"game.play_only": bp._on_menu.bind(BuildPlay.Menu.PLAY_ONLY), "game.restart": bp._on_menu.bind(BuildPlay.Menu.RESTART), "game.stop": bp._on_menu.bind(BuildPlay.Menu.STOP_GAME),
		"game.forget_restart": bp._on_menu.bind(BuildPlay.Menu.FORGET_RESTART), "game.enable_link": bp._on_menu.bind(BuildPlay.Menu.ENABLE_LINK)}
	for a: Array in ACTIONS:
		shell.bind_action(a[0], run[a[0]], {"label": a[1], "tooltip": a[2], "icon": "play" if a[0] == "game.play" else ""})
	var output_open := func() -> bool: return shell.is_slot_visible("drawer") and shell.current_tab("drawer") == "log"
	shell.bind_action("build.show_output", func() -> void: bp._show_log(not output_open.call()), {"label": "Show Output",
		"tooltip": "Show / hide the full output of Play, Build and Install (the drawer under the map)", "icon": "output", "checked": output_open})
	for id: String in ["game.play", "game.play_only", "game.restart", "game.stop"]:
		shell.add_action_item("Game", bp.ctx.actions.label(id), id)
	shell.menus.add_separator("Game")
	for id: String in ["game.enable_link", "game.forget_restart"]:
		shell.add_action_item("Game", bp.ctx.actions.label(id), id)
	shell.bind_action("game.cancel_chain", bp.cancel_chain, {"label": "Stop the running job", "icon": "stop",
		"tooltip": "Stop the running Play / Build / Install chain (■ Stop on the Play button; the progress card's Cancel)",
		"available": func() -> String: return "" if bp.chain_running() else "Nothing is running"})
	for id: String in ["build.build_only", "build.install", "game.cancel_chain"]:
		shell.add_action_item("Build", bp.ctx.actions.label(id), id)
	shell.menus.add_separator("Build")
	shell.add_action_item("Build", "Show Problems", "build.show_problems")
	shell.add_action_item("Build", "Show Output", "build.show_output")


## UI-8a (plan §4.3 / §4.11): ▶ Play with its badge (edits not in the game files, in every state) that turns into ■ Stop while its chain
## runs, the ▾ step menu (actions: keys and disabled reasons show), and the Game pill. The Sync chip, the toolbar Stop and the overlay
## chip / Enable are gone: the badge and the pill say it once.
static func _build_toolbar(bp: BuildPlay, shell: Shell) -> void:
	bp.sync_tracker = SyncTracker.new()
	bp.add_child(bp.sync_tracker)
	bp.sync_tracker.setup(bp)
	bp.play_btn = Button.new()
	bp.play_btn.name = "play"
	bp.play_btn.text = "Play"
	bp.play_btn.pressed.connect(func() -> void: bp.ctx.actions.run("game.cancel_chain" if bp.chain_running() else "game.play"))
	shell.add_toolbar_item(bp.play_btn, 1, "game.play")
	bp.play_badge = Label.new()
	bp.play_badge.name = "badge"
	bp.play_badge.theme_type_variation = "SmallLabel"
	bp.play_badge.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	bp.play_badge.add_theme_stylebox_override("normal", EditorTheme.box(EditorTheme.color("warn"), EditorTheme.color("warn"), 8, 4.0, 0.0))
	bp.play_badge.add_theme_color_override("font_color", EditorTheme.color("bg"))
	bp.play_badge.set_anchors_preset(Control.PRESET_TOP_RIGHT)
	bp.play_badge.grow_horizontal = Control.GROW_DIRECTION_BEGIN
	bp.play_badge.offset_top = -4.0
	bp.play_badge.offset_right = 8.0
	bp.play_badge.mouse_filter = Control.MOUSE_FILTER_IGNORE
	bp.play_btn.add_child(bp.play_badge)
	bp.preflight = Preflight.new()  # R3-b: the pre-flight popover hangs off ▶ Play
	bp.play_btn.add_child(bp.preflight)
	bp.preflight.setup(bp.ctx, bp.play_btn)
	var bc := BuilderCheckRunner.new()  # R3-e: the builder's pre-check in the background (and fresh in the pre-flight)
	bp.add_child(bc)
	bc.setup(bp.ctx)
	bp.preflight.builder = bc
	if bp.ctx.validator != null:
		bp.ctx.validator.changed.connect(refresh_play.bind(bp))
	bp.more_btn = MenuButton.new()
	bp.more_btn.icon = EditorIcons.icon("arrow_down", EditorIcons.SIZE_SMALL)
	bp.more_btn.flat = false
	bp.more_btn.tooltip_text = "The single steps: Build only, Install, Play without building, Restart game, Stop game"
	shell.menus.register_popup(PLAY_MENU, bp.more_btn.get_popup())
	for a: Array in ACTIONS.slice(1):
		if a[0] == "game.forget_restart":
			shell.menus.add_separator(PLAY_MENU)
		shell.add_action_item(PLAY_MENU, a[1], a[0])
	shell.add_toolbar_item(bp.more_btn, 1)
	bp.pill = GamePill.new()
	bp.pill.setup(bp, shell)
	shell.add_toolbar_item(bp.pill, 1)
	bp.sync_tracker.state_changed.connect(refresh_play.bind(bp))
	bp.runner.job_started.connect(func(_j: Dictionary) -> void: refresh_play(bp))
	bp.runner.chain_finished.connect(func(_j: Array, _ok: bool) -> void: refresh_play.call_deferred(bp))
	var t := Timer.new()
	t.wait_time = 0.5
	t.autostart = true
	t.timeout.connect(refresh_play.bind(bp))
	bp.play_btn.add_child(t)
	refresh_play(bp)


const PLAY_MENU := "@play_menu"


## ▶ Play (with the badge) or ■ Stop while a chain runs; the pill follows.
static func refresh_play(bp: BuildPlay) -> void:
	var running := bp.chain_running()
	var tok := "error" if running else "ok"
	bp.play_btn.text = "Stop" if running else "Play"
	bp.play_btn.icon = EditorIcons.icon("stop" if running else "play", EditorIcons.SIZE, EditorTheme.color(tok))
	bp.play_btn.add_theme_color_override("font_color", EditorTheme.color(tok))
	var n := bp.sync_tracker.pending_count()
	var errs: int = bp.ctx.validator.counts()["errors"] if bp.ctx.validator != null else 0
	# R3-b: while errors exist the badge is red with their count (Play refuses); the change count moves into the tooltip
	var tok_badge := "error" if errs > 0 else "warn"
	if str(bp.play_badge.get_meta("token", "")) != tok_badge:
		bp.play_badge.set_meta("token", tok_badge)
		bp.play_badge.add_theme_stylebox_override("normal", EditorTheme.box(EditorTheme.color(tok_badge), EditorTheme.color(tok_badge), 8, 4.0, 0.0))
	bp.play_badge.text = str(errs) if errs > 0 else ("•" if n < 0 else str(n))
	bp.play_badge.visible = (errs > 0 or n != 0) and not running
	var tip := bp.ctx.actions.tooltip("game.cancel_chain" if running else "game.play")
	if n != 0 and not running:
		tip = "%s\n%s" % [str(bp.sync_tracker.state.get("text", "")), str(bp.sync_tracker.state.get("tip", ""))] + "\n\n" + tip
	if errs > 0 and not running:
		tip = "Can't build yet: %d error%s (Play shows them)\n" % [errs, "" if errs == 1 else "s"] + tip
	bp.play_btn.tooltip_text = tip
	bp.pill.refresh()
