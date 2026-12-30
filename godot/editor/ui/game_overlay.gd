class_name GameOverlay
extends Node
## L1d map overlay: watches the GameLink (the shell's, ctx.link; a bare overlay in tests creates its own), owns the editor's game services
## (GameFollow, GameLd, GamePick, LiveObjects / LiveSpawn, LiveTerrain, LiveRoads, GameSelection, GameDrive) and draws the game camera (position +
## view wedge), the marker and the player on the map. MapView creates it in setup() and calls draw_over() at the end of its _draw.
## UI-8a: the link state (`chip_state()`, `chip_text()`, the ini reason, `enable_link`) is shown by the toolbar's Game pill. UI-8b: the
## old bar over the map is gone; its controls are actions with one home each (GameControls: the violet toolbar group, Game camera ▾,
## Map | Game); this node keeps the services and their switches (`set_follow`, `set_live_move`).

const STALE_MS := 6000  # a connected game that sent no pose for this long: the chip says so instead of "connected" / "following"
const INI_POLL_S := 2.0  # jc3mod.ini is re-read this often for the chip
const CAM_COLOUR := Color("ffd24a")  # map colour
const CURSOR_COLOUR := Color("ff4a3a")  # map colour
const PLAYER_COLOUR := Color("58f08c")  # map colour
const WEDGE_PX := 44.0
const ASPECT := 16.0 / 9.0
const NOT_LIVE_TEXT := "not live: after ▶ Play"
const NOT_LIVE_COLOUR: Color = EditorTheme.TOKENS["warn"]
const REDRAW_MS := 90  # pose events arrive at 10 Hz; the map redraws at most this often because of them

var view: Control  # the MapView (duck-typed: world_to_screen, size, center, queue_redraw)
var doc: Document
## The link state (chip_state) or a switch (Follow, Live move, Level design ...) may have changed (the Game pill and GameControls re-read).
signal state_changed

var link: GameLink
var follow: GameFollow
var _follow_set_editor := false  ## UF-5: Follow itself turned Editor mode on
var ld: GameLd  ## LD-b: level design mode, camera drag / goto, S3 cursor (docs/handbook/07-game-link.md)
var pick: GamePick  ## VE/PK (created when the overlay gets the EditorContext)
var live: LiveObjects  ## LM: moves built props in the game while you drag them (created with the EditorContext)
var spawner: LiveSpawn  ## LS: spawns added props in the game at once (a preview until the next Play)
var terrain: LiveTerrain  ## LT-4: sculpt strokes reach the running game (LOD 9) through the DLL's `lt apply`
var sculpt3d: LiveSculpt3d  ## S3D-E: 3D sculpt strokes of the game (undo history, project log, the tool row; core/live_sculpt3d.gd)
var bake: LiveBake  ## the finished terrain patches in place of the quick live ones, once the edits pause (core/live_bake.gd)
var roads: LiveRoads  ## RL-5: road edits reach the running game (the road objects through the DLL's `rl set`, the ground through `terrain`)
var gs: GameSelection  ## GZ: in-game selection, gizmo edits, delete / undo from the game (core/game_selection.gd)
var gp: GamePlace  ## S3D-P: in-game click-to-place, editor side (core/game_place.gd)
var drive: GameDrive  ## DV: "Drive here" (a car on the selected road / object, Rico next to it)
var live_move := true  ## LM / LS: Live move (dragged props move in the game, added ones appear there)

var _ini_enabled := -3  ## [editor_link] enabled in jc3mod.ini: 1 / 0 / -1 (no key) / -2 (no readable ini) / -3 (not read yet)
var ini_path := ""  ## tests point this at a temp copy
var _last_redraw := 0
var _was_following := false
var messages: Messages  ## UI-2: where the services' notes and enable_link's failure go (null in bare tests)

## Before a build of the project (PlayFlow.before_build): the processes behind the live terrain let go of the build's files (Windows cannot replace a mapped one).
func release_build(done: Callable) -> void:
	bake.release(func(_ok: bool, _why := "") -> void: roads.release(done))


func setup(p_view: Control, p_doc: Document, ctx: EditorContext = null) -> void:
	view = p_view
	doc = p_doc
	if ctx != null:
		messages = ctx.messages
	if link == null:
		if ctx != null and ctx.link != null:  # A2: the shell's one link; this overlay shows it, it does not own it
			link = ctx.link
		else:
			link = GameLink.new()
			add_child(link)
		follow = GameFollow.new()
		add_child(follow)
		ld = GameLd.new()
		add_child(ld)
		ld.setup(link, follow)
		if DisplayServer.get_name() != "headless":
			ld.cfg_path = "user://level_design.cfg"  # tests never touch the user's settings
			ld.load_settings()
		ld.taking_camera.connect(func() -> void: if follow.follow: set_follow(false, true))  # Editor mode stays: the camera is about to look elsewhere
		ld.changed.connect(_refresh)
		ld.land_message.connect(_note)
		ld.refused.connect(func(t: String) -> void: if messages != null: messages.post(Messages.WARNING, t))
		follow.editor_mode_changed.connect(_refresh)
		follow.message.connect(_note)
	follow.setup(doc, link, ctx.selection if ctx != null else null)
	if ctx != null:
		follow.sculpt = ctx.ground  # PH: one shared sculpted-ground lookup
		if not follow.build_dir.is_valid():
			follow.build_dir = func() -> String: return str(ctx.project.get("build", ""))
	if ctx != null and pick == null:
		pick = GamePick.new()
		add_child(pick)
		pick.setup(ctx, view)
		ctx.game_pick = pick  # PF: the palette's crosshair placement asks through it
		live = LiveObjects.new()
		add_child(live)
		live.setup(ctx)
		spawner = LiveSpawn.new()  # LS: placed props stand in the game at once
		add_child(spawner)
		spawner.setup(ctx, live)
		live.message.connect(_note)
		spawner.message.connect(_note)
		_setup_gizmos(ctx)
		if view.has_method("add_layer"):  # VE slice 2: vanilla objects on the map (View > Map layers > Vanilla objects)
			for l: MapLayer in [VanillaLayer.new(ctx), VanillaSettlementLayer.new(ctx)]:  # SL: vanilla settlements / outposts, drag one to edit its border
				l.visible = view.get("world") == null or (view.get("world") as WorldBounds).is_vanilla()  # a project with its own world: they are not its own (still on in View > Map layers)
				view.add_layer(l)
		terrain = LiveTerrain.new()  # LT-4
		add_child(terrain)
		terrain.setup(ctx)
		ctx.live_terrain = terrain
		terrain.installed = func() -> bool:
			return DirAccess.dir_exists_absolute(PlayFlow.installed_dir(str(doc.meta.get("project", {}).get("name", ""))))
		terrain.message.connect(_note)
		SessionLog.watch_live("terrain", terrain)  # F5: the chip text goes to the session log whenever it changes
		sculpt3d = LiveSculpt3d.new()  # S3D-E
		add_child(sculpt3d)
		if DisplayServer.get_name() != "headless":
			sculpt3d.cfg_path = "user://sculpt3d.cfg"  # tests never touch the user's settings
		sculpt3d.ld = ld
		sculpt3d.setup(ctx)
		sculpt3d.announce_open.call_deferred()  # a journal replayed from a crashed session, unreadable log lines
		sculpt3d.message.connect(_note)
		sculpt3d.changed.connect(view.queue_redraw)
		bake = LiveBake.new()  # the finished patches in place of the quick live ones
		add_child(bake)
		bake.setup(terrain)
		bake.log_file = sculpt3d.log_of
		bake.show_roads = sculpt3d.show_roads
		bake.refused.connect(sculpt3d.on_patches_refused)
		if view.has_method("add_layer"):
			var s3_layer := Sculpt3dLayer.new()
			view.add_layer(s3_layer)
			if ctx.shell != null and ctx.shell.has_method("add_legend_provider"):  # Layers ▾ > Legend: what the three colours mean
				ctx.shell.add_legend_provider(func() -> Array: return s3_layer.legend_rows(doc))
		roads = LiveRoads.new()  # RL-5
		add_child(roads)
		roads.setup(ctx, terrain)
		roads.message.connect(_note)
		roads.issues_found.connect(_road_issues)
		SessionLog.watch_live("roads", roads)
		drive = GameDrive.new()
		add_child(drive)
		drive.setup(ctx)
		drive.ground_y = follow.ground_y
		drive.message.connect(_note)
	link.link_state.connect(func(s: String) -> void:
		SessionLog.trace("link", s)
		_refresh())
	var tm := Timer.new()
	tm.wait_time = INI_POLL_S
	tm.autostart = true
	tm.timeout.connect(func() -> void:
		refresh_reason()
		_refresh())  # also lets a quiet connection turn into "no signal"
	add_child(tm)
	link.pose_changed.connect(_on_pose)
	refresh_reason()
	_refresh()


## RL-5: the live road feed's road rules (on the live ground) replace the rows of the roads it moved in the road check layer, and so in Problems.
func _road_issues(rows: Array, seeds: Array) -> void:
	var l: Object = view.layer("road_check") if view != null and view.has_method("layer") else null
	if l != null and l.has_method("adopt"):
		l.adopt(rows, seeds)


## A service's note for the user (INFO: the status bar; UI-2 messages instead of the legacy shell shim).
func _note(text: String) -> void:
	if messages != null:
		messages.post(Messages.INFO, text)


## GZ: the in-game selection / gizmo service and the drag preview layer.
func _setup_gizmos(ctx: EditorContext) -> void:
	if ctx.selection == null or ctx.doc == null:
		return  # a bare context in a test: no selection service, nothing to mirror
	gs = GameSelection.new()
	gs.setup(ctx, live)
	gs.apply_pick = pick.apply
	gp = GamePlace.new()  # S3D-P: the selector panel's catalogue and the click's entity
	gp.setup(ctx, gs)
	gp.spawner = spawner
	gp.message.connect(_note)
	if DisplayServer.get_name() != "headless":
		gp.cfg_path = "user://game_place.cfg"
		gp.load_recent()
	if DisplayServer.get_name() != "headless":
		gs.cfg_path = "user://gizmo.cfg"  # tests never touch the user's settings
		gs.load_settings()
	if view.has_method("add_layer"):
		view.add_layer(GamePreviewLayer.new(gs))
	gs.preview_changed.connect(view.queue_redraw)
	gs.message.connect(_note)
	gs.input_mode_changed.connect(func(_m: String) -> void: _refresh())
	if spawner != null:
		spawner.spawned.connect(gs.object_ready)  # a duplicate / paste: highlighted in the game once it stands there


## Follow the selection with the game camera. On also turns Editor mode on (LV2: Follow alone looked at unloaded land far from Rico),
## unless Level design's fly camera keeps Rico near the camera.
func set_follow(on: bool, keep_editor_mode: bool = false) -> void:
	follow.set_follow(on)
	if on and not follow.editor_mode and not ld.on and link.state == GameLink.CONNECTED:
		follow.set_editor_mode(true)
		_follow_set_editor = true
		follow.message.emit("Follow turned Editor mode on, so Bring Rico keeps the world loaded under the camera")
	elif not on and _follow_set_editor and not keep_editor_mode:  # UF-5: what Follow turned on goes off with it (else Rico stays floating and invisible)
		_follow_set_editor = false
		if follow.editor_mode:
			follow.set_editor_mode(false)
	_refresh()


## UF-5: the game camera is held away from Rico by an override nothing else will end (a map drag leaves a fixed camera until `cam off`).
func camera_away() -> bool:
	if link == null or link.state != GameLink.CONNECTED or follow.follow:
		return false
	return str(link.camera.get("mode", "")) in CAMERA_AWAY_MODES


## The reason `game.camera_to_rico` / `game.rico_to_camera` are greyed; "" = they can run.
func camera_back_reason() -> String:
	if link == null or link.state != GameLink.CONNECTED:
		return "Needs the game: start it with ▶ Play"
	if ld != null and ld.on and bool(ld.caps.get("flycam", false)):
		return "Level design's fly camera is the camera: switch Level design off and Rico lands under it"
	return "" if camera_away() or follow.follow else "The camera is already with Rico"


func camera_to_rico() -> void:
	if follow.follow:
		set_follow(false)
	else:
		link.fire("cam off")
	_follow_set_editor = false
	if follow.editor_mode:
		follow.set_editor_mode(false)
	_refresh()
	_note("The camera is back with Rico")


## Rico lands under the camera (loading the world there), then the camera is his again: for a camera dragged somewhere on purpose.
func rico_to_camera() -> void:
	if follow.follow:
		set_follow(false, true)
	_follow_set_editor = false
	if follow.editor_mode:
		follow.set_editor_mode(false)
	ld.rico_to_camera()
	_refresh()


## A fixed camera (a map drag) must not outlive what puts Rico somewhere new: Play, Restart, Drive here, a double click.
static func release_dragged_camera(p_link: GameLink) -> void:
	if p_link != null and str(p_link.camera.get("mode", "")) == "fixed":
		p_link.fire("cam off")


## LM / LS: Live move on / off (moves of built props and new props reach the running game at once).
func set_live_move(on: bool) -> void:
	live_move = on
	if live != null:
		live.set_enabled(on)
	if spawner != null:
		spawner.set_enabled(on)
	_refresh()


## "offline" / "connecting" / "connected" / "following", plus the reasons U1 tells apart when there is no link:
## "link_off" (jc3mod.ini has [editor_link] enabled=0 or no key) and "not_running" (the link file is stale or missing: nothing listens).
func chip_state() -> String:
	if link.state == GameLink.CONNECTED:
		if link.pose_age_ms() > STALE_MS:
			return "no_signal"
		if follow.follow:  # LV2: "following" only once the game shows a framed, loaded world
			return "following" if follow_confirmed() else "follow_wait"
		return "connected"
	if _ini_enabled == 0 or _ini_enabled == -1:
		return "link_off"
	if link.state == GameLink.CONNECTING and link.last_error == "":
		return "connecting"
	if link.last_error != "" or link.state == GameLink.OFFLINE:
		return "not_running"
	return link.state


## LV2: Follow has sent a frame and the game says it applied it (camera mode "target") in a loaded world.
func follow_confirmed() -> bool:
	return follow.follow and follow.sent_count > 0 and link.world_ready and str(link.camera.get("mode", "")) == "target"


func chip_text() -> String:
	match chip_state():
		"follow_wait":
			return "Game: Follow waiting for the game..." if link.world_ready else "Game: Follow waiting (the game is loading)..."
		"no_signal":
			return "Game: connected, no signal for %d s (paused or frozen?)" % (link.pose_age_ms() / 1000)
		"connected":
			return "Game: connected"
		"following":
			return "Game: following"
		"connecting":
			return "Game: connecting..."
		"link_off":
			return "Game link is off in jc3mod.ini"
		"not_running":
			return "Game: not running"
	return "Game: offline"


## Re-reads [editor_link] enabled from jc3mod.ini (cheap; every INI_POLL_S) and refreshes the chip.
func refresh_reason() -> void:
	var r := GameIni.read(ini_path)
	var now := int(r["enabled"]) if r["ok"] else -2  # -2: no readable ini, the chip then goes by the link alone
	if now != _ini_enabled:
		_ini_enabled = now
		_refresh()


## Switches the link on in the ini (that line only; the pill's "Enable" runs game.enable_link, which writes the same line).
func enable_link() -> void:
	var r := GameIni.set_link(true, ini_path)
	if r["ok"]:
		link.set_enabled(true)
		refresh_reason()
	elif messages != null:
		messages.post(Messages.WARNING, "Could not switch the game link on: %s" % r["error"])


## The details of the link state for the Game pill's tooltip (process, link file, the last error).
func link_detail() -> String:
	match chip_state():
		"connected", "following", "no_signal", "follow_wait":
			return "%s (pid %s, %s)" % [chip_text(), str(link.hello.get("pid", "?")), link.link_file]
		"link_off":
			return "[editor_link] enabled is not 1 in %s, so the game opens no link." % (GameIni.default_path() if ini_path == "" else ini_path)
		"not_running":
			return "%s (link file: %s)" % [link.last_error if link.last_error != "" else "No game answers", link.link_file]
	return "%s (link file: %s)" % [link.last_error if link.last_error != "" else "Waiting for the game", link.link_file]


func _refresh() -> void:
	state_changed.emit()
	if view != null:
		view.queue_redraw()


func _on_pose(_camera: Dictionary, _player: Vector3) -> void:
	if follow.follow and (chip_state() == "following") != _was_following:
		_was_following = chip_state() == "following"
		_refresh()  # Follow got (or lost) the game's confirmation
	var now := Time.get_ticks_msec()
	if now - _last_redraw >= REDRAW_MS:
		_last_redraw = now
		view.queue_redraw()


## DV: Follow and Editor mode off (the game camera and a visible, walking Rico), then GameDrive puts Rico and a car at the
## selection (a road: where it was clicked, MapGizmos' anchor; else the view centre picks the road point).
func drive_here() -> void:
	var id: String = view.selection.primary if view.selection != null else ""
	if follow.follow:
		set_follow(false)
	if follow.editor_mode:
		follow.set_editor_mode(false)
	_follow_set_editor = false
	release_dragged_camera(link)
	ld.set_on(false)
	var near: Vector2 = view.gizmos.anchors.get(id, view.center) if view.get("gizmos") != null else view.center
	drive.drive(id, near)


## MapView hands every mouse event over first (camera drag, Alt+click cursor); true = consumed.
func map_input(map: Control, event: InputEvent) -> bool:
	return ld != null and ld.map_input(map, event)


func go_to_camera() -> void:
	var m := markers()
	if m.has("camera"):
		view.center = m["camera"]["pos"]
		view.queue_redraw()


# --- markers (pure data, tested) -------------------------------------------------------------

## {camera: {pos: Vector2 (world X/Z), y, yaw, hfov}, player: {pos: Vector2, y}} for what is known now; {} while not connected.
func markers() -> Dictionary:
	var out := {}
	if link == null or link.state != GameLink.CONNECTED:
		return out
	var c := link.camera
	var cp = c.get("pos")
	if cp is Array and cp.size() == 3:
		out["camera"] = {"pos": Vector2(float(cp[0]), float(cp[2])), "y": float(cp[1]), "yaw": float(c.get("yaw", 0.0)),
			"hfov": hfov_of(float(c.get("fov", FOV_DEFAULT)))}
		if ld != null and ld.dragging:
			out["camera"]["pos"] = ld.drag_world  # the dot follows the mouse, not the 10 Hz poses
	if link.has_player:
		out["player"] = {"pos": Vector2(link.player.x, link.player.z), "y": link.player.y}
	return out


const FOV_DEFAULT := 50.0
const CAMERA_AWAY_MODES := ["fixed", "orbit", "target", "lookat"]  ## the pose's camera modes that are not the game's own camera nor Level design's


## Horizontal field of view (degrees) of a vertical one at a 16:9 view.
static func hfov_of(vfov_deg: float) -> float:
	return rad_to_deg(2.0 * atan(tan(deg_to_rad(clampf(vfov_deg, 8.0, 120.0)) * 0.5) * ASPECT))


## Unit screen direction of a game yaw (0 = north = up on the map = -Z, 90 = east = right).
static func dir_of(yaw_deg: float) -> Vector2:
	var a := deg_to_rad(yaw_deg)
	return Vector2(sin(a), -cos(a))


## Screen triangle fan of the view wedge: the apex, then the arc from yaw - hfov/2 to yaw + hfov/2.
static func wedge_points(apex: Vector2, yaw_deg: float, hfov_deg: float, radius: float, steps: int = 8) -> PackedVector2Array:
	var pts := PackedVector2Array([apex])
	for i in steps + 1:
		var a := yaw_deg - hfov_deg * 0.5 + hfov_deg * float(i) / steps
		pts.append(apex + dir_of(a) * radius)
	return pts


# --- drawing ---------------------------------------------------------------------------------

func draw_over(v: Control) -> void:
	_draw_not_live(v)
	var m := markers()
	if m.is_empty():
		return
	var font := ThemeDB.fallback_font
	if m.has("camera"):
		var c: Dictionary = m["camera"]
		var p: Vector2 = v.world_to_screen(c["pos"])
		var wedge := wedge_points(p, c["yaw"], c["hfov"], WEDGE_PX)
		v.draw_colored_polygon(wedge, Color(CAM_COLOUR, 0.22))
		v.draw_polyline(wedge, Color(CAM_COLOUR, 0.9), 1.5)
		v.draw_line(p, p + dir_of(c["yaw"]) * (WEDGE_PX + 8.0), CAM_COLOUR, 2.0)
		v.draw_circle(p, 4.0, CAM_COLOUR)
		v.draw_string(font, p + Vector2(8, 16), "game camera · away from Rico" if camera_away() else "game camera", HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color(CAM_COLOUR, 0.95))
	if ld != null and ld.has_cursor:
		var cp: Vector2 = v.world_to_screen(Vector2(ld.cursor_pos.x, ld.cursor_pos.z))
		v.draw_arc(cp, 9.0, 0.0, TAU, 24, CURSOR_COLOUR, 2.0)
		v.draw_line(cp - Vector2(14, 0), cp + Vector2(14, 0), CURSOR_COLOUR, 1.0)
		v.draw_line(cp - Vector2(0, 14), cp + Vector2(0, 14), CURSOR_COLOUR, 1.0)
		v.draw_string(font, cp + Vector2(12, -8), "marker", HORIZONTAL_ALIGNMENT_LEFT, -1, 11, CURSOR_COLOUR)
	if m.has("player"):
		var pp: Vector2 = v.world_to_screen(m["player"]["pos"])
		v.draw_circle(pp, 5.0, PLAYER_COLOUR)
		v.draw_arc(pp, 6.5, 0.0, TAU, 20, Color.WHITE, 1.5)
		v.draw_string(ThemeDB.fallback_font, pp + Vector2(8, -6), "Rico", HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color(PLAYER_COLOUR, 0.95))
		if m.has("camera") and camera_away():  # UF-5: not by colour alone: a dashed tie and a word on the wedge
			v.draw_dashed_line(pp, v.world_to_screen(m["camera"]["pos"]), Color(CAM_COLOUR, 0.7), 1.5, 8.0)


## LM: a "not live" badge next to buildings / static pieces moved with Live move on (they move in the game after ▶ Play).
func _draw_not_live(v: Control) -> void:
	if live == null or live.not_live.is_empty():
		return
	var font := ThemeDB.fallback_font
	for id: String in live.not_live:
		if not doc.has_entity(id):
			continue
		var p: Vector2 = v.world_to_screen(doc.world_pos(id)) + Vector2(10, -22)
		if not Rect2(Vector2(-60, -20), v.size + Vector2(120, 40)).has_point(p):
			continue
		var w := font.get_string_size(NOT_LIVE_TEXT, HORIZONTAL_ALIGNMENT_LEFT, -1, 10).x + 8.0
		v.draw_rect(Rect2(p, Vector2(w, 14)), Color(0.15, 0.1, 0.05, 0.85))  # map colour
		v.draw_rect(Rect2(p, Vector2(w, 14)), NOT_LIVE_COLOUR, false, 1.0)
		v.draw_string(font, p + Vector2(4, 11), NOT_LIVE_TEXT, HORIZONTAL_ALIGNMENT_LEFT, -1, 10, NOT_LIVE_COLOUR)

