class_name GameLink
extends Node
## L1d: client of the mod's editor link (DLL feature `editor_link`, docs/research/L1_live_link.md §1, protocol reference tools/game_link.py).
## Localhost TCP, text command lines out, JSON lines in. Everything is non-blocking: poll() runs from _process, so a missing game
## costs nothing but one read of <game>/jc3mod_link.json every RETRY_MS. Lifecycle:
##   offline -> (link file readable, port connects) connecting -> (hello answered ok) connected -> (socket closed) offline -> retry
## `hello <token> godot_editor quiet` is the first line (quiet: the DLL logs no line per streamed `cam` call). After every (re)connect the
## client sends `watch pose watch_hz` and emits link_state("connected") so owners (GameFollow) re-send their state.
## Requests carry ids (`#7 status`): request() calls back with the reply dictionary, or {"ok": false, "error": ...} on timeout / loss;
## call_async() is the awaitable form; fire() sends and forgets. Pushed events: "pose" -> pose_changed, others -> event_received.
## world_ready (from the poses: world + player, no teleport or fast travel under way) tells owners when what they send can stick: a game
## that was just restarted says hello long before its world exists, and a camera set then is lost (Follow re-sends on world_ready).
## KA keep-alive: while the editor window gets user input, a `ping` at most once a KEEPALIVE_MS, so the harness auto-close (idle
## minutes, OLED) does not close the game under a user who is busy editing; an idle editor sends nothing and lets it close.

signal link_state(state: String)
## camera: {mode, pos [x, y, z], yaw, pitch, fov} of the applied game camera; player: world position (has_player false = unknown).
signal pose_changed(camera: Dictionary, player: Vector3)
signal event_received(event: Dictionary)
signal command_failed(line: String, error: String)
signal world_ready_changed(ready: bool)
## The game's effective live-editing switches changed (or came in with the first pose after a connect): `gates`.
signal gates_changed
signal _box_done

const HOST := "127.0.0.1"
const LINK_FILE_NAME := "jc3mod_link.json"
const CLIENT_NAME := "godot_editor"
const OFFLINE := "offline"
const CONNECTING := "connecting"
const CONNECTED := "connected"
const RETRY_MS := 2000
const CONNECT_TIMEOUT_MS := 3000
const HELLO_TIMEOUT_MS := 3000
const REQUEST_TIMEOUT_MS := 5000
const MAX_BUFFER := 8388608  ## S3D: one stroke event line is 50-100+ KB, a long tunnel more
const STREAM_MIN_MS := 33  ## a stream key sends at most ~30 lines a second
const KEEPALIVE_MS := 60000  ## KA: at most one `ping` a minute, only while the user works in the editor
## A game mod (hook) that does not know a command of the live link (terrain, roads, trees, settlements ...): the ONE message for every feature, with the short form for a chip.
## The editor has no "install live roads" or any per-feature step: every live feature is part of the link, and a mod that lacks one is older than the editor.
const OLD_MOD := "The game's mod is older than this editor: update it"
const OLD_MOD_SHORT := "the game's mod is older than this editor"

var link_file := ""
var enabled := true
var watch_hz := 10
var retry_ms := RETRY_MS
var state := OFFLINE
var hello: Dictionary = {}
var last_error := ""
var camera: Dictionary = {}
var player := Vector3.ZERO
var gates: Dictionary = {}  ## the game's EFFECTIVE live-editing switches, {"live_roads.set": true, ...} (the `gates` of its status / pose events: on unless its jc3mod.ini kills one); {} = an older mod that reports none, or nothing heard yet
var ld: Dictionary = {}  ## LD: the game's level design state from the pose events {on, caps, flycam: {speed}}; {} = unknown / old DLL
var has_player := false
var pose_count := 0
var last_pose_ms := 0  ## now_ms() of the last pose (or of the connect): the chip says "no signal" when a connected game goes quiet
var clock := Callable()  ## () -> msec; tests replace the real clock
var world_ready := false  ## the game shows its world (last pose: world, player, no teleport / fast travel); false while offline
var poses_this_link := 0  ## poses since this connection came up (world_ready means something only once one arrived)
var keepalive_sent := 0
var _last_input := -1000000000  # now_ms() of the last user input in the editor window (note_input)
var _last_keepalive := -1000000000

var _tcp: StreamPeerTCP
var _info: Dictionary = {}
var _phase := 0  # 0 idle, 1 tcp connecting, 2 waiting for the hello reply, 3 connected
var _deadline := 0
var _next_try := 0
var _buf := PackedByteArray()
var _next_id := 1
var _pending: Dictionary = {}  # id -> {cb, deadline, line}
var _streams: Dictionary = {}  # LM: key -> {busy, waiting (line or ""), cb, last (msec)}


func _init() -> void:
	link_file = default_link_file()


## The link file a new GameLink reads. Real editor: the game folder's jc3mod_link.json. **Never the real one in a test run**: the environment
## variable JC3_LINK_FILE overrides it (run_godot_tests.py sets it to a file that does not exist), and a headless run (every scene / unit
## suite) without the variable gets that nonexistent file too, so a test can never attach to a game a person is playing.
static func default_link_file() -> String:
	var env := OS.get_environment("JC3_LINK_FILE")
	if env != "":
		return env
	if DisplayServer.get_name() == "headless":
		return Paths.workspace().path_join("build/no_game_link.json").simplify_path()
	return real_link_file()


## The game's own link file (workspace/../jc3mod_link.json).
static func real_link_file() -> String:
	return Paths.game_dir().path_join(LINK_FILE_NAME)


func _process(_delta: float) -> void:
	poll()


func _exit_tree() -> void:
	disconnect_link()


## The game's error text says it does not know the command (an older mod than this editor).
static func is_unknown_command(error_text: String) -> bool:
	return "unknown command" in error_text


## The game reports this switch ("live_roads.graph") OFF. Only a switch the game says is off is off: no report, no default.
func gate_off(key: String) -> bool:
	return gates.has(key) and not bool(gates[key])


## The first of `keys` ("live_roads.set" ...) the game reports switched OFF ("" = none: on, or the game reports no gates). The editor repeats no default: only a switch the game says is off is off.
func first_off(keys: Array) -> String:
	for k: String in keys:
		if gates.has(k) and not bool(gates[k]):
			return k
	return ""


## The game's own words for a switch that is off, from its key ("live_roads.set" -> "[live_roads] set=0 in jc3mod.ini (a kill switch)"); the road texts map it to "switched off in the game".
static func gate_text(key: String) -> String:
	return "[%s] %s=0 in jc3mod.ini (a kill switch)" % [key.get_slice(".", 0), key.get_slice(".", 1)]


func now_ms() -> int:
	return int(clock.call()) if clock.is_valid() else Time.get_ticks_msec()


## KA: the editor window got user input (keys, clicks, mouse moves; _input sees them all, nothing is consumed).
func note_input() -> void:
	_last_input = now_ms()


func _input(event: InputEvent) -> void:
	if event is InputEventKey or event is InputEventMouseButton or event is InputEventMouseMotion:
		note_input()


## KA: a `ping` when the user worked in the editor during the last minute and none went out for a minute. True = sent.
func keep_alive(now: int) -> bool:
	if _phase != 3 or now - _last_input >= KEEPALIVE_MS or now - _last_keepalive < KEEPALIVE_MS:
		return false
	_last_keepalive = now
	keepalive_sent += 1
	fire("ping")
	return true


func is_connected_to_game() -> bool:
	return state == CONNECTED


## Turns the link on or off; off closes the socket (the DLL hands the camera and editor mode back) and stops retrying.
func set_enabled(on: bool) -> void:
	enabled = on
	if not on:
		disconnect_link()
	else:
		_next_try = 0


## Closes the connection on purpose (no retry delay beyond the usual one).
func disconnect_link() -> void:
	if _tcp != null:
		_tcp.disconnect_from_host()
		_tcp = null
	if state != OFFLINE or _phase != 0:
		_go_offline("disconnected", false)


# --- state machine ---------------------------------------------------------------------------

func poll() -> void:
	var now := now_ms()
	if _phase == 0:
		if enabled and now >= _next_try:
			_try_connect(now)
		return
	_tcp.poll()
	var st := _tcp.get_status()
	if _phase == 1:
		if st == StreamPeerTCP.STATUS_CONNECTED:
			_phase = 2
			_deadline = now + HELLO_TIMEOUT_MS
			_send_raw("hello %s %s quiet" % [str(_info.get("token", "")), CLIENT_NAME])
		elif st == StreamPeerTCP.STATUS_ERROR or st == StreamPeerTCP.STATUS_NONE:
			_fail("connect to 127.0.0.1:%s failed" % str(_info.get("port", "?")))
		elif now > _deadline:
			_fail("connect timed out")
		return
	if st != StreamPeerTCP.STATUS_CONNECTED:
		_fail("closed by the game" if _phase == 3 else "closed after hello (wrong token, stale link file or link disabled)")
		return
	_read_lines()
	if _tcp == null:
		return
	if _phase == 2 and now > _deadline:
		_fail("no hello reply")
	elif _phase == 3:
		_expire(now)
		for key: String in _streams.keys():
			_pump_stream(key)
		keep_alive(now)


func _try_connect(now: int) -> void:
	_next_try = now + retry_ms
	var info := read_link_file(link_file)
	if info.is_empty():
		last_error = "no link file (game not running, or [editor_link] enabled=0)"
		return
	_info = info
	_tcp = StreamPeerTCP.new()
	if _tcp.connect_to_host(HOST, int(info["port"])) != OK:
		_tcp = null
		last_error = "connect failed"
		return
	_phase = 1
	_deadline = now + CONNECT_TIMEOUT_MS
	_buf = PackedByteArray()
	_set_state(CONNECTING)


## {port, token, pid, ...} of the link file, {} when missing or unusable.
static func read_link_file(path: String) -> Dictionary:
	if not FileAccess.file_exists(path):
		return {}
	var json := JSON.new()
	if json.parse(FileAccess.get_file_as_string(path)) != OK:
		return {}
	var v = json.data
	if not (v is Dictionary) or not v.has("port") or not v.has("token"):
		return {}
	var port := int(v["port"])
	if port <= 0 or port > 65535:
		return {}
	return v


func _fail(why: String) -> void:
	if _tcp != null:
		_tcp.disconnect_from_host()
		_tcp = null
	_go_offline(why, true)


func _go_offline(why: String, keep_error: bool) -> void:
	_phase = 0
	_tcp = null
	_buf = PackedByteArray()
	if keep_error:
		last_error = why
	var dead := _pending
	_pending = {}
	_streams = {}  # what waits is stale after a reconnect
	for id: int in dead:
		_deliver(dead[id], {"ok": false, "error": why})
	camera = {}
	ld = {}
	gates = {}  # (a new connection starts without what the last game said; its first pose brings its own)
	has_player = false
	_set_world_ready(false)
	poses_this_link = 0
	hello = {}
	_next_try = now_ms() + retry_ms
	_set_state(OFFLINE)


## Milliseconds since the game last sent a pose (0 right after connecting).
func pose_age_ms() -> int:
	return maxi(0, now_ms() - last_pose_ms)


func _set_state(s: String) -> void:
	if s == state:
		return
	state = s
	link_state.emit(s)


func _expire(now: int) -> void:
	var late: Array = []
	for id: int in _pending:
		if now > int(_pending[id]["deadline"]):
			late.append(id)
	for id: int in late:
		var p: Dictionary = _pending[id]
		_pending.erase(id)
		_deliver(p, {"ok": false, "error": "timeout: no reply to '%s'" % p["line"]})


# --- sending ---------------------------------------------------------------------------------

func _send_raw(line: String) -> bool:
	if _tcp == null:
		return false
	if _tcp.put_data((line + "\n").to_utf8_buffer()) != OK:
		_fail("send failed")
		return false
	return true


## Sends one command with a request id. cb(reply: Dictionary) is called with the reply, or {"ok": false, "error"} on timeout / loss /
## when offline (called at once then). Returns the id (0 when offline).
func request(line: String, cb: Callable = Callable(), timeout_ms: int = REQUEST_TIMEOUT_MS) -> int:
	if _phase != 3:
		_deliver({"cb": cb, "line": line}, {"ok": false, "error": "offline"})
		return 0
	var id := _next_id
	_next_id += 1
	_pending[id] = {"cb": cb, "line": line, "deadline": now_ms() + timeout_ms}
	_send_raw("#%d %s" % [id, line])
	return id


## LM (roadmap §1.7 streams): high-rate state, the latest line wins. At most one line per key is in flight; a newer line replaces
## the one still waiting; lines of one key go out at most every STREAM_MIN_MS. cb(reply) gets the reply of each line that was
## sent (not of a replaced one). Offline the line is dropped (a stream re-sends its current state anyway); going offline drops
## what waits, so a reconnect never replays stale state.
func stream(key: String, line: String, cb: Callable = Callable()) -> void:
	if _phase != 3:
		return
	if not _streams.has(key):
		_streams[key] = {"busy": false, "waiting": "", "cb": Callable(), "last": -1000000}
	var st: Dictionary = _streams[key]
	st["waiting"] = line
	st["cb"] = cb
	_pump_stream(key)


## True while a stream key has a line in flight or waiting.
func stream_busy(key: String) -> bool:
	var st: Dictionary = _streams.get(key, {})
	return not st.is_empty() and (bool(st["busy"]) or str(st["waiting"]) != "")


func _pump_stream(key: String) -> void:
	var st: Dictionary = _streams.get(key, {})
	if st.is_empty() or st["busy"] or str(st["waiting"]) == "" or _phase != 3:
		return
	var now := now_ms()
	if now - int(st["last"]) < STREAM_MIN_MS:
		return  # poll() sends it once the interval is over
	var line: String = st["waiting"]
	var cb: Callable = st["cb"]
	st["waiting"] = ""
	st["busy"] = true
	st["last"] = now
	request(line, func(r: Dictionary) -> void:
		st["busy"] = false
		if cb.is_valid():
			cb.call(r)
		_pump_stream(key))


## Sends a command and forgets it (streamed `cam target`); a failed reply only raises command_failed.
func fire(line: String) -> int:
	return request(line)


## Awaitable request: `var r: Dictionary = await link.call_async("ground 10 20")`.
func call_async(line: String, timeout_ms: int = REQUEST_TIMEOUT_MS) -> Dictionary:
	var box: Dictionary = {}
	var done := func(r: Dictionary) -> void:
		box["r"] = r
		_box_done.emit()
	request(line, done, timeout_ms)
	while not box.has("r"):
		await _box_done
	return box["r"]


func _deliver(p: Dictionary, reply: Dictionary) -> void:
	var cb: Callable = p.get("cb", Callable())
	if cb.is_valid():
		cb.call(reply)
	elif not reply.get("ok", false) and reply.get("error", "") != "offline":
		command_failed.emit(str(p.get("line", "")), str(reply.get("error", "failed")))


# --- receiving -------------------------------------------------------------------------------

func _read_lines() -> void:
	var n := _tcp.get_available_bytes()
	if n > 0:
		var r := _tcp.get_data(n)
		if r[0] == OK:
			_buf.append_array(r[1])
	if _buf.size() > MAX_BUFFER and _buf.find(10) < 0:
		_fail("oversized line")
		return
	while _tcp != null:
		var nl := _buf.find(10)
		if nl < 0:
			return
		var line := _buf.slice(0, nl).get_string_from_utf8().strip_edges()
		_buf = _buf.slice(nl + 1)
		if line != "":
			_on_line(line)


## The request id of a reply line: the DLL puts it first (`{"id":12,...`). Read from that prefix, not from the parsed JSON: a reply may
## carry its own "id" field (a picked static: "locations/...#fl5"), and JSON keeps the last of two equal keys, so the request would
## never be answered (Pick from game timed out on every static). -1 = no request id.
static func request_id_of(line: String) -> int:
	if not line.begins_with("{\"id\":"):
		return -1
	var i := 6
	var j := i
	while j < line.length() and line[j] >= "0" and line[j] <= "9":
		j += 1
	return int(line.substr(i, j - i)) if j > i else -1


func _on_line(line: String) -> void:
	var v = JSON.parse_string(line)
	if v is Dictionary and (v as Dictionary).get("ev") == "s3d":  # S3D-E: a stroke record is stored as sent: JsonIn keeps its ints apart from its floats
		var exact = JsonIn.try_parse(line)
		if exact[0] and exact[1] is Dictionary:
			v = exact[1]
			(v as Dictionary)["_line"] = line  # the line as sent: LiveSculpt3d keeps the record's own text (no number is re-printed)
	if not (v is Dictionary):
		return
	var msg: Dictionary = v
	if _phase == 2:  # the first line answers hello
		if not msg.get("ok", false):
			_fail("hello refused: %s" % str(msg.get("error", "?")))
			return
		var want = _info.get("pid")
		if want != null and msg.has("pid") and int(want) != int(msg["pid"]):
			_fail("stale link file (pid %d, game %d)" % [int(want), int(msg["pid"])])
			return
		hello = msg
		_phase = 3
		last_error = ""
		last_pose_ms = now_ms()
		_set_state(CONNECTED)
		if watch_hz > 0:
			fire("watch pose %d" % watch_hz)
		return
	if msg.has("ev"):
		_on_event(msg)
	elif request_id_of(line) >= 0 or (msg.get("id") is float or msg.get("id") is int):
		var id := request_id_of(line) if request_id_of(line) >= 0 else int(msg["id"])  # (stubs may put a numeric id anywhere)
		if _pending.has(id):
			var p: Dictionary = _pending[id]
			_pending.erase(id)
			_deliver(p, msg)


func _on_event(ev: Dictionary) -> void:
	if ev["ev"] != "pose":
		event_received.emit(ev)
		return
	if ev.has("error"):
		return
	var cam = ev.get("camera")
	camera = cam if cam is Dictionary else {}
	var l = ev.get("ld")
	if l is Dictionary:
		ld = l
	var g = ev.get("gates")
	if g is Dictionary and (g as Dictionary).hash() != gates.hash():
		gates = g
		gates_changed.emit()
	var pos = ev.get("pos")
	has_player = pos is Array and pos.size() == 3
	player = Vector3(float(pos[0]), float(pos[1]), float(pos[2])) if has_player else Vector3.ZERO
	pose_count += 1
	poses_this_link += 1
	last_pose_ms = now_ms()
	_set_world_ready(bool(ev.get("world", has_player)) and has_player and not bool(ev.get("teleporting", false))
		and not bool(ev.get("fast_travel_pending", false)))
	pose_changed.emit(camera, player)


func _set_world_ready(r: bool) -> void:
	if r == world_ready:
		return
	world_ready = r
	world_ready_changed.emit(r)


# --- helpers ---------------------------------------------------------------------------------

## The command lines that put the player at a world X/Z: `gravity off` first when the ground is unknown (floating 200 m up),
## then `tp X Y Z load HEADING` (y = 1024 + ground + 2 m). Same values as BuildRunner.tp_args / `game.py tp`.
static func tp_lines(world: Vector2, ground_m: float, heading: float) -> Array:
	var lines: Array = []
	var y := 1024.0 + 200.0
	if ground_m < 0.0:
		lines.append("gravity off")
	else:
		y = 1024.0 + ground_m + 2.0
	lines.append("tp %s %s %s load %s" % [str(snappedf(world.x, 0.01)), str(snappedf(y, 0.01)), str(snappedf(world.y, 0.01)),
		str(snappedf(heading, 0.1))])
	return lines
