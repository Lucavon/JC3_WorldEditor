class_name GameControls
extends Node
## UI-8b (docs/work-plans/ui-redesign.md §4.11, mockups 07 / 08): every live-game control in its one home, shown only while a game is
## connected (guideline §5):
##   violet toolbar group   Level design (toggle) + ▾ (its options: HUD, Spawns, Trains, Time of day, Weather, Fly camera, Fly speed, the
##                          mouse state line, the in-game gizmo's axes and snap), the in-game gizmo's Move / Rotate / Scale while Level
##                          design is on (Alt+1/2/3), Live ▾ "n on" (Live move, Live terrain + its state line,
##                          Live roads (RL-5) + its state line, Auto-settle + settle pending, Mark clicks in the game)
##   live line              2 px violet under the toolbar
##   viewport header        Map | Game tabs (Tab) at the left, Game camera ▾ at the right end (show the camera on the map, Follow the
##                          selection, Bring Rico along, Centre the map on the camera Shift+C, Drive here)
##   centre                 the Game view (LiveViewPanel: the game's picture, click = pick); View > Side by side in a wide centre
##   map context menu       Drive here
##   Problems               source "game" (Game link): link off, no signal, Live terrain / Live roads refused, the one "mod older than this editor" message
## Every control is an action (Game / View menus are indexes; F3; keys in the "game" context). The services stay in GameOverlay
## (link, follow, ld, live move, live terrain, gizmo settings, drive); this node only shows and switches them.

const NEED_GAME := "Needs the game: start it with ▶ Play"
const CAPS := {"hud": "HUD", "spawns": "Spawns", "trains": "Trains", "time": "Time of day", "weather": "Weather", "flycam": "Fly camera", "physics": "Physics"}
const CAP_TIPS := {
	"hud": "Weapon / grenade / speed HUD and the aim dot stay on",
	"spawns": "Ambient and heat spawns go on: civilians, soldiers, traffic, boats, planes, helicopters, animals",
	"trains": "Trains run",
	"time": "The clock runs (off: held at the current hour)",
	"weather": "Weather changes (off: held at the current weather)",
	"flycam": "Fly camera: WASD / Space / C in the game window; Rico invisible, noclip, no abilities",
	"physics": "Physics runs: things fall, collide and break (off: held, so moving part of a chaos object cannot blow it up; " +
		"vehicles, debris and Rico's body hold still too)",
}
const GIZMO := [["move", "Move", "tool_move", "Alt+1"], ["rotate", "Rotate", "tool_rotate", "Alt+2"], ["scale", "Scale", "tool_scale", "Alt+3"]]
const SNAP_PRESETS := [["Snap off", 0.0, 0.0, 0.0], ["Snap 0.5 m, 15°, 0.1", 0.5, 15.0, 0.1], ["Snap 1 m, 45°, 0.25", 1.0, 45.0, 0.25]]

var ctx: EditorContext
var shell: Shell
var map: MapView
var ov: GameOverlay
var ld_btn: Button
var ld_more: Button
var gizmo_btns: Array = []
var live_btn: Button
var cam_btn: Button
var tabs: HBoxContainer
var ld_pop: ActionPopover
var live_pop: ActionPopover
var cam_pop: ActionPopover
var game_view: LiveViewPanel
var speed: ValueSlider
var _toasted := ""  ## the last Live terrain refusal that got a toast (one per new refusal)
var _toasted_roads := ""  ## RL-5: the same for Live roads
var _toasted_hook := ""  ## the one "the game's mod is older than this editor" message of the whole live link (one toast per new text)


func setup(p_ctx: EditorContext, p_shell: Shell, p_map: MapView) -> void:
	ctx = p_ctx
	shell = p_shell
	map = p_map
	ov = map.game_overlay
	name = "game_controls"
	_register_keys()
	_bind_actions()
	_build_popovers()
	_build_toolbar()
	_build_header()
	game_view = LiveViewPanel.new()
	game_view.setup(ctx, ov.pick)
	shell.add_centre_view("game", game_view)
	_build_menus()
	ctx.shortcuts.context_providers.append(func() -> Array: return [Shortcuts.GAME] if connected() else [])
	shell.add_hint_provider(hints)
	ov.state_changed.connect(_on_state)
	if ov.terrain != null:
		ov.terrain.changed.connect(_on_state)
	if ov.roads != null:
		ov.roads.changed.connect(_on_state)
	if ov.gs != null:
		ov.gs.settings.changed.connect(func(_k: String) -> void: ctx.actions.notify())
	GameSculpt3d.install(ctx, shell, map, self)  # S3D-E: the 3D sculpt toggle, its ▾ and menu items (ui/play/game_sculpt3d.gd)
	_on_state()


func connected() -> bool:
	return ov.link != null and ov.link.state == GameLink.CONNECTED


func _need_game() -> String:
	return "" if connected() else NEED_GAME


func _register_keys() -> void:
	for k: Array in [["view.game_view", "Map | Game: show the game's picture in the centre (again: the map)", ["Tab"]],
			["game.centre_camera", "Centre the map on the game camera", ["Shift+C"]],
			["game.camera_to_rico", "Camera back to Rico", []], ["game.rico_to_camera", "Bring Rico to the camera", []]]:
		if not ctx.shortcuts.has_action(k[0]):
			ctx.shortcuts.register(k[0], k[1], k[2], Shortcuts.GAME)
	for g: Array in GIZMO:
		if not ctx.shortcuts.has_action("game.gizmo_" + g[0]):
			ctx.shortcuts.register("game.gizmo_" + g[0], "In-game gizmo: %s (while Level design is on)" % str(g[1]).to_lower(), [g[3]], Shortcuts.GAME)


func _bind_actions() -> void:
	var ld := ov.ld
	var need := _need_game
	var need_ld := func() -> String:  # #4: greyed with the reason while the game itself has Level design switched off
		if not connected():
			return NEED_GAME
		return "" if ld.on or ld.refused_reason() == "" else ld.refused_reason()
	shell.bind_action("game.level_design", func() -> void: ld.set_on(not ld.on), {"label": "Level design", "icon": "level_design",
		"checked": func() -> bool: return ld.on, "available": need_ld, "keywords": ["fly camera", "editor camera", "hud", "spawns", "freeze time"],
		"tooltip": "Level design in the game: no HUD, no spawns, no trains, clock and weather held, a fly camera (WASD / Space / C in the game " +
			"window). Which of these stay on: Level design options. Restored when the editor disconnects"})
	shell.bind_action("game.ld_options", func() -> void: ld_pop.open_at(ld_more), {"label": "Level design options...", "available": need,
		"tooltip": "What the game keeps doing under Level design, the fly speed, the in-game gizmo's axes and snap"})
	for cap: String in CAPS:
		var c := cap
		shell.bind_action("game.ld_cap." + c, func() -> void: ld.set_cap(c, not bool(ld.caps[c])), {"label": CAPS[c], "tooltip": CAP_TIPS[c],
			"checked": func() -> bool: return bool(ld.caps[c]), "keywords": ["level design"]})
	if ov.gs != null:
		var st: GizmoSettings = ov.gs.settings
		var ld_on := func() -> String:
			if not connected():
				return NEED_GAME
			return "" if ld.on else "Needs Level design on: the in-game gizmo works in the game window"
		for g: Array in GIZMO:
			var m: String = g[0]
			shell.bind_action("game.gizmo_" + m, func() -> void: st.set_mode(m), {"label": g[1], "icon": g[2], "available": ld_on,
				"checked": func() -> bool: return st.mode == m, "keywords": ["in-game gizmo", "gizmo"],
				"tooltip": "In-game gizmo: %s (in the game window: %d)" % [str(g[1]).to_lower(), GIZMO.find(g) + 1]})
		for sp: String in GizmoSettings.SPACES:
			var s := sp
			shell.bind_action("game.gizmo_" + s, func() -> void: st.set_space(s), {"label": "%s axes" % s.capitalize(),
				"checked": func() -> bool: return st.space == s, "keywords": ["in-game gizmo"], "tooltip": "The in-game gizmo's axes (Tab in the game)"})
		for i in SNAP_PRESETS.size():
			var p: Array = SNAP_PRESETS[i]
			shell.bind_action("game.gizmo_snap_%d" % i, func() -> void: st.set_snap(p[1], p[2], p[3]), {"label": p[0], "keywords": ["in-game gizmo", "snap"],
				"checked": func() -> bool: return is_equal_approx(st.snap_move, p[1]) and is_equal_approx(st.snap_rot, p[2]) and is_equal_approx(st.snap_scale, p[3]),
				"tooltip": "In-game gizmo snap (also the map's rotation ring and height handle)"})
	shell.bind_action("game.live_options", func() -> void: live_pop.open_at(live_btn), {"label": "Live switches...", "available": need,
		"tooltip": "What reaches the running game at once: Live move, Live terrain, Auto-settle, Mark clicks"})
	shell.bind_action("game.live_move", func() -> void: ov.set_live_move(not ov.live_move), {"label": "Live move", "checked": func() -> bool: return ov.live_move,
		"keywords": ["live"], "tooltip": "Dragged props move in the running game at once (a preview: ▶ Play keeps it); falling props move when you let go; " +
			"a prop you add stands in the game at once"})
	var t := ov.terrain
	if t != null:
		shell.bind_action("game.live_terrain", func() -> void: t.set_enabled(not t.enabled), {"label": "Live terrain", "checked": func() -> bool: return t.enabled,
			"keywords": ["live", "sculpt", "ground"], "tooltip": "Sculpt and Ground strokes show in the running game within a fraction of a second " +
				"(LOD 9 ground, collision, ground material); far terrain, baked trees and the files follow with the settle or ▶ Play"})
		shell.bind_action("game.auto_settle", func() -> void:
			t.auto_settle = not t.auto_settle
			t.changed.emit(), {"label": "Auto-settle", "checked": func() -> bool: return t.auto_settle, "keywords": ["live", "settle"],
			"available": func() -> String: return "" if t.enabled else "Works with Live terrain on",
			"tooltip": "A few seconds after you stop sculpting or painting, the editor saves and builds the changed terrain in the background; the " +
				"game re-loads those patches (far terrain, baked trees and plants, a restart keep the edit). Off: only ▶ Play does that"})
	var rd := ov.roads
	if rd != null:
		shell.bind_action("game.live_roads", func() -> void: rd.set_enabled(not rd.enabled), {"label": "Live roads", "checked": func() -> bool: return rd.enabled,
			"keywords": ["live", "road", "spline", "point"],
			"available": func() -> String: return "" if t != null and t.enabled else "Works with Live terrain on (the ground goes through it)",
			"tooltip": "Dragging a road point on the map, adding one or extending an end moves the road in the running game while you drag, and its ground " +
				"when you let go (road, bed, collision, asphalt, the trees along it); navmesh and the files follow with the settle or ▶ Play"})
	shell.bind_action("game.mark_clicks", func() -> void: ld.set_cursor(not ld.cursor_on), {"label": "Mark clicks in the game",
		"checked": func() -> bool: return ld.cursor_on, "keywords": ["marker", "cursor"],
		"tooltip": "With Level design on, a click on the map marks that spot in the game (a click on an object selects and marks it); " +
			"Alt+click marks even with Level design off"})
	shell.bind_action("game.camera_options", func() -> void: cam_pop.open_at(cam_btn), {"label": "Game camera...", "available": need,
		"tooltip": "How the map shows the game: the camera on the map, Follow the selection, Bring Rico along, Centre, Drive here"})
	shell.bind_action("game.follow", func() -> void: ov.set_follow(not ov.follow.follow), {"label": "Follow the selection", "available": need,
		"checked": func() -> bool: return ov.follow.follow, "keywords": ["camera", "frame"],
		"tooltip": "The game camera frames what you select; also turns Editor mode on (Rico floats, invisible) so the world loads there " +
			"(not with Level design's fly camera). Dragging the game camera on the map lets Follow go"})
	shell.bind_action("game.bring_rico", func() -> void: ov.follow.bring_rico = not ov.follow.bring_rico, {"label": "Bring Rico along",
		"checked": func() -> bool: return ov.follow.bring_rico,
		"available": func() -> String: return "" if ov.follow.editor_mode else "Works with Follow the selection (Editor mode)",
		"tooltip": "With Follow: when the camera looks more than 400 m from Rico, he is moved under it so the world there loads"})
	shell.bind_action("game.centre_camera", func() -> void: ov.go_to_camera(), {"label": "Centre the map on the camera", "icon": "game_camera",
		"available": func() -> String:
			if not connected():
				return NEED_GAME
			return "" if ov.markers().has("camera") else "The game has not sent its camera yet"})
	shell.bind_action("game.camera_to_rico", func() -> void: ov.camera_to_rico(), {"label": "Camera back to Rico", "icon": "game_camera",
		"keywords": ["reattach", "attach", "detach", "stuck", "player", "back"], "available": func() -> String: return ov.camera_back_reason(),
		"tooltip": "The game camera goes back to following Rico (after dragging it on the map, or Follow)"})
	shell.bind_action("game.rico_to_camera", func() -> void: ov.rico_to_camera(), {"label": "Bring Rico to the camera", "icon": "rico",
		"keywords": ["reattach", "attach", "teleport", "player", "here"], "available": func() -> String: return ov.camera_back_reason(),
		"tooltip": "Rico lands under the game camera (the world there loads), then the camera follows him again"})
	shell.bind_action("game.drive_here", func() -> void: ov.drive_here(), {"label": "Drive here", "icon": "drive",
		"keywords": ["car", "vehicle", "test drive"],
		"tooltip": "A drivable car on the selected road (where you clicked it, heading along it) or at the selected object; Rico stands next to " +
			"it, Follow and Level design go off. Click into the game and get in", "available": func() -> String:
			if not connected():
				return NEED_GAME
			return "" if not ctx.selection.is_empty() else "Select a road (click it where the car should stand) or an object"})
	shell.bind_action("view.map_view", func() -> void: shell.show_centre("map"), {"label": "Map", "icon": "map",
		"checked": func() -> bool: return shell.centre_view() == "map", "tooltip": "The map in the centre"})
	shell.bind_action("view.game_view", func() -> void: shell.show_centre("map" if shell.centre_view() == "game" else "game"), {"label": "Game view",
		"icon": "game", "available": need, "checked": func() -> bool: return shell.centre_view() == "game", "keywords": ["live view", "picture", "screen"],
		"tooltip": "The game's picture in the centre (click = pick there)"})
	shell.bind_action("view.side_by_side", func() -> void: shell.set_side_by_side(not shell.side_by_side_wanted()), {"label": "Side by side",
		"checked": func() -> bool: return shell.side_by_side_wanted(),
		"tooltip": "Map and the game's picture (or the 3D view) next to each other while that view is shown", "available": func() -> String:
			if not connected() and shell.centre_view() != "3d":  # S3D-V: the 3D view needs no game
				return NEED_GAME
			return "" if shell.can_side_by_side() else "Needs a centre at least %d px wide" % int(Shell.SIDE_BY_SIDE_MIN)})


## The three popovers (rows = the actions above).
func _build_popovers() -> void:
	var ld := ov.ld
	ld_pop = ActionPopover.new()
	ld_pop.name = "ld_popover"
	ld_pop.setup(ctx.actions)
	ld_pop.add_title("Level design")
	ld_pop.add_line(func() -> String: return "What the game keeps doing while Level design is on:")
	for cap: String in CAPS:
		ld_pop.add_switch("game.ld_cap." + cap)
	speed = ValueSlider.new()
	speed.min_value = GameLd.SPEED_MIN
	speed.max_value = GameLd.SPEED_MAX
	speed.step = 1.0
	speed.exp_edit = true
	speed.unit = "m/s"
	speed.limits = GameLd.SPEED_DEF
	speed.tooltip_text = "Base speed of the fly camera; Shift ×4, Alt ×0.25 in the game. Click to type any value, drag to slide."
	speed.value_changed.connect(func(v: float) -> void: ld.set_speed(v))
	ld_pop.add_control("Fly speed", speed)
	ld.changed.connect(func() -> void: speed.set_value_no_signal(ld.fly_speed))
	speed.set_value_no_signal(ld.fly_speed)
	ld_pop.add_line(func() -> String: return mouse_line() if ld.on else "")
	if ov.gs != null:
		ld_pop.add_separator()
		ld_pop.add_title("In-game gizmo")
		ld_pop.add_choice("Axes", GizmoSettings.SPACES.map(func(s: String) -> String: return "game.gizmo_" + s))
		for i in SNAP_PRESETS.size():
			ld_pop.add_switch("game.gizmo_snap_%d" % i)
	live_pop = ActionPopover.new()
	live_pop.name = "live_popover"
	live_pop.setup(ctx.actions)
	live_pop.add_title("Live in the game")
	live_pop.add_switch("game.live_move", "Dragged props move in the game at once")
	if ov.terrain != null:
		var t := ov.terrain
		live_pop.add_switch("game.live_terrain")
		live_pop.add_line(func() -> String: return t.chip_text().trim_prefix("Live terrain: ") if t.enabled else "",
			func() -> String: return LIVE_TOKENS.get(t.state(), "dim"), "", func() -> String: return t.chip_tooltip())  # (the tooltip is where the quiet line of a switch the game turned off sits)
		live_pop.add_switch("game.auto_settle")
		live_pop.add_line(func() -> String: return settle_line(), func() -> String: return "error" if t.settle_failed else "warn" if t.settle_pending else "dim")
	if ov.roads != null:
		var rd := ov.roads
		live_pop.add_switch("game.live_roads")
		live_pop.add_line(func() -> String: return rd.chip_text().trim_prefix("Live roads: ") if rd.enabled else "",
			func() -> String: return LIVE_TOKENS.get(rd.state(), "dim"), "", func() -> String: return rd.chip_tooltip())  # (the tooltip is where the one quiet line of a feature the game switched off sits)
	live_pop.add_switch("game.mark_clicks", "Alt+click on the map marks the spot in the game")
	cam_pop = ActionPopover.new()
	cam_pop.name = "camera_popover"
	cam_pop.setup(ctx.actions)
	cam_pop.add_title("Game camera")
	if ctx.actions.has("view.layer.game"):
		cam_pop.add_switch("view.layer.game")
	cam_pop.add_switch("game.follow", "The game camera frames what you select")
	cam_pop.add_switch("game.bring_rico", "With Follow: the world loads under the camera")
	cam_pop.add_separator()
	cam_pop.add_action("game.camera_to_rico", "After dragging the camera on the map")
	cam_pop.add_action("game.rico_to_camera", "Keep the view: Rico comes here")
	cam_pop.add_action("game.centre_camera")
	cam_pop.add_action("game.drive_here", "Or right-click a road or an object on the map")


const LIVE_TOKENS := {"off": "dim", "no_game": "dim", "unavailable": "warn", "working": "warn", "waiting": "warn", "refused": "error",
	"unloaded": "warn", "applied": "ok", "ready": "ok", "settling": "live", "preview": "live", "settle": "warn"}


## "Mouse in the game: fly · Ctrl+Alt in the game switches" (GZ input mode under Level design).
func mouse_line() -> String:
	var m := ov.gs.input_mode if ov.gs != null else "fly"
	return "Mouse in the game: %s · Ctrl+Alt in the game switches" % ("a cursor (click, select, gizmos)" if m == "mouse" else "fly")


func settle_line() -> String:
	var t := ov.terrain
	if t == null or not t.enabled:
		return ""
	if t.settling:
		return "Settling: building the changed patches..."
	if t.settle_status() != "":  # stopped (the build failed) or waiting for a road problem to be fixed: with what to do
		return t.settle_status()
	if t.settle_pending:
		return "Settle pending" + (" (far terrain, trees, plants follow when you pause)" if t.auto_settle else ": ▶ Play makes it permanent")
	return ""


## How many of the Live switches are on (the Live ▾ button's "n on").
func live_count() -> int:
	var n := (1 if ov.live_move else 0) + (1 if ov.ld.cursor_on else 0)
	if ov.terrain != null:
		n += (1 if ov.terrain.enabled else 0) + (1 if ov.terrain.enabled and ov.terrain.auto_settle else 0)
	if ov.roads != null:
		n += 1 if ov.roads.enabled else 0
	return n


func _violet(b: Button, lit: bool = false) -> void:
	var idle := EditorTheme.box(EditorTheme.color("live", 0.16), EditorTheme.color("live"), 4, 8.0, 3.0)
	var on := EditorTheme.box(EditorTheme.color("live"), EditorTheme.color("live"), 4, 8.0, 3.0)
	b.add_theme_stylebox_override("normal", on if lit else idle)
	b.add_theme_stylebox_override("hover", EditorTheme.box(EditorTheme.color("live", 0.3), EditorTheme.color("live"), 4, 8.0, 3.0))
	b.add_theme_stylebox_override("pressed", on)
	b.add_theme_stylebox_override("hover_pressed", on)
	b.add_theme_color_override("font_pressed_color", EditorTheme.color("bg"))
	b.add_theme_color_override("font_hover_pressed_color", EditorTheme.color("bg"))
	b.add_theme_color_override("font_color", EditorTheme.color("text"))
	b.focus_mode = Control.FOCUS_NONE


## The violet group (plan §4.3: priority 2, after the Game pill): Level design + ▾, the in-game gizmo while LD is on, Live ▾.
func _build_toolbar() -> void:
	var on := connected
	ld_btn = Button.new()
	ld_btn.name = "level_design"
	ld_btn.text = "Level design"
	ld_btn.icon = EditorIcons.icon("level_design", EditorIcons.SIZE)
	ld_btn.toggle_mode = true
	_violet(ld_btn)
	ld_btn.pressed.connect(func() -> void: ctx.actions.run("game.level_design"))
	shell.add_toolbar_item(ld_btn, 2, "game.level_design", on)
	ld_btn.set_meta("label_priority", 3)
	shell.register_action_button("game.level_design", ld_btn)
	ld_more = Button.new()
	ld_more.name = "ld_options"
	ld_more.icon = EditorIcons.icon("arrow_down", EditorIcons.SIZE_SMALL)
	_violet(ld_more)
	ld_more.pressed.connect(func() -> void: ctx.actions.run("game.ld_options"))
	shell.add_toolbar_item(ld_more, 2, "game.ld_options", on)
	ld_more.add_child(ld_pop)  # (the theme reaches a popup through its Control parent)
	shell.register_action_button("game.ld_options", ld_more)
	if ov.gs != null:
		for g: Array in GIZMO:
			var b := Button.new()
			b.name = "gizmo_" + g[0]
			b.icon = EditorIcons.icon(g[2], EditorIcons.SIZE)
			b.toggle_mode = true
			_violet(b)
			b.pressed.connect(func() -> void: ctx.actions.run("game.gizmo_" + g[0]))
			shell.add_toolbar_item(b, 3, "game.gizmo_" + g[0], func() -> bool: return connected() and ov.ld.on)
			shell.register_action_button("game.gizmo_" + g[0], b)
			gizmo_btns.append(b)
	live_btn = Button.new()
	live_btn.name = "live"
	live_btn.icon = EditorIcons.icon("live", EditorIcons.SIZE)
	_violet(live_btn)
	live_btn.pressed.connect(func() -> void: ctx.actions.run("game.live_options"))
	shell.add_toolbar_item(live_btn, 2, "game.live_options", on)
	live_btn.add_child(live_pop)
	live_btn.set_meta("label_priority", 3)
	shell.register_action_button("game.live_options", live_btn)


## Map | Game at the header's left end, Game camera ▾ at its right end (before the compass), both only while connected.
func _build_header() -> void:
	tabs = HBoxContainer.new()
	tabs.name = "centre_tabs"
	tabs.add_theme_constant_override("separation", 0)
	for a: Array in [["view.map_view", "Map"], ["view.game_view", "Game"]]:
		var b := Button.new()
		b.name = str(a[1]).to_lower()
		b.text = a[1]
		b.theme_type_variation = "FlatButton"
		b.toggle_mode = true
		b.focus_mode = Control.FOCUS_NONE
		b.pressed.connect(func() -> void:
			ctx.actions.run(a[0])
			shell.refresh_surfaces())
		tabs.add_child(b)
		shell.register_action_button(a[0], b)
	shell.add_view_control("left", tabs, 1, "", connected)
	shell.header_bar.move_child(tabs, 0)
	cam_btn = Button.new()
	cam_btn.name = "game_camera"
	cam_btn.text = "Game camera"
	cam_btn.icon = EditorIcons.icon("game_camera", EditorIcons.SIZE_SMALL)
	_violet(cam_btn)
	cam_btn.pressed.connect(func() -> void: ctx.actions.run("game.camera_options"))
	shell.add_view_control("right", cam_btn, 2, "game.camera_options", connected)
	cam_btn.add_child(cam_pop)
	shell.header_bar.move_child(cam_btn, shell.header_bar.get_child_count() - 2)  # the compass stays last
	shell.register_action_button("game.camera_options", cam_btn)


## The Game menu as the index of every live control; View gets Map / Game view / Side by side; the map context menu Drive here.
func _build_menus() -> void:
	shell.menus.add_separator("Game", "Live")
	shell.add_action_item("Game", "Level design", "game.level_design")
	for cap: String in CAPS:
		shell.add_action_item("Game/Level design options", CAPS[cap], "game.ld_cap." + cap)
	if ov.gs != null:
		for g: Array in GIZMO:
			shell.add_action_item("Game/In-game gizmo", g[1], "game.gizmo_" + g[0])
		shell.menus.add_separator("Game/In-game gizmo")
		for sp: String in GizmoSettings.SPACES:
			shell.add_action_item("Game/In-game gizmo", "%s axes" % sp.capitalize(), "game.gizmo_" + sp)
		shell.menus.add_separator("Game/In-game gizmo")
		for i in SNAP_PRESETS.size():
			shell.add_action_item("Game/In-game gizmo", SNAP_PRESETS[i][0], "game.gizmo_snap_%d" % i)
	for id: String in ["game.live_move", "game.live_terrain", "game.live_roads", "game.auto_settle", "game.mark_clicks"]:
		if ctx.actions.has_handler(id):
			shell.add_action_item("Game", ctx.actions.label(id), id)
	for id: String in ["game.follow", "game.bring_rico", "game.camera_to_rico", "game.rico_to_camera", "game.centre_camera", "game.drive_here"]:
		shell.add_action_item("Game/Game camera", ctx.actions.label(id), id)
	shell.menus.add_separator("View", "Centre")
	for id: String in ["view.map_view", "view.game_view", "view.side_by_side"]:
		shell.add_action_item("View", ctx.actions.label(id), id)


## Runs on every link / switch change: the live line, the Live ▾ count, a hidden Game view back to the map, the Game link problems.
func _on_state() -> void:
	var on := connected()
	shell.set_live(on)
	if not on and shell.centre_view() == "game":  # S3D-V: only the Game view needs the game (the 3D view stays)
		shell.show_centre("map")
	live_btn.text = "Live · %d on" % live_count()
	game_view.set_hint("click = pick · %s = map" % ctx.shortcuts.first_key("view.game_view"))
	_problems()
	shell.refresh_hints()
	ctx.actions.notify()


## Status-bar hints while a game is connected (after the tool's own).
func hints() -> String:
	if not connected():
		return ""
	var parts := ["%s game view" % ctx.shortcuts.first_key("view.game_view")]
	if ov.ld.on:
		parts.append("Alt+click mark in game")
		if ov.gs != null:
			parts.append("%s in-game gizmo" % "/".join(GIZMO.map(func(g: Array) -> String: return ctx.shortcuts.first_key("game.gizmo_" + g[0]))))
	return " · ".join(parts)


## Problems of the source "game" (plan §6.3): they go away with their state. A new Live terrain refusal also gets one toast.
func _problems() -> void:
	var items: Array = []
	var st := ov.chip_state()
	if st == "link_off":
		items.append({"severity": "warning", "text": "The game link is off in jc3mod.ini: the editor cannot talk to the game",
			"action": {"label": "Switch the link on", "action": "game.enable_link"}})
	elif st == "no_signal":
		items.append({"severity": "warning", "text": "The game is connected but sends nothing (paused, frozen or loading)"})
	var refusal := ""
	var t := ov.terrain
	if t != null and t.enabled and connected():
		if t.hook_old() or t.switched_off():
			pass  # (a mod older than this editor: the one message below; a switch the game turned off itself: the quiet line in the chip's tooltip; neither is a Live terrain row)
		elif t.state() == "refused":
			refusal = t.chip_text()
		elif t.state() == "unavailable":
			refusal = "Live terrain: not live (%s)" % t.reason()
	if refusal != "":
		items.append({"severity": "warning", "text": refusal})
		if refusal != _toasted:
			ctx.messages.post(Messages.WARNING, refusal, {"action": {}, "source": "game"})
	_toasted = refusal
	var rd := ov.roads  # RL-5: a refused road edit is a row like the terrain's (its own toast memory); a game that switched live roads off itself shows one quiet line in the chip's tooltip
	var road_refusal := ""
	if rd != null and rd.enabled and connected() and not rd.hook_old() and rd.state() == "refused":
		road_refusal = rd.chip_text()
	if road_refusal != "":
		items.append({"severity": "warning", "text": road_refusal})
		if road_refusal != _toasted_roads:
			ctx.messages.post(Messages.WARNING, road_refusal, {"action": {}, "source": "game"})
	_toasted_roads = road_refusal
	var hook := ""  # a mod that lacks a command of the live link (terrain, roads, trees ...): ONE message for all of them
	if connected() and ((t != null and t.enabled and t.hook_old()) or (rd != null and rd.enabled and rd.hook_old())):
		hook = GameLink.OLD_MOD
		items.append({"severity": "warning", "text": hook})
		if hook != _toasted_hook:
			ctx.messages.post(Messages.WARNING, hook, {"action": {}, "source": "game"})
	_toasted_hook = hook
	ctx.messages.set_problems("game", items)
