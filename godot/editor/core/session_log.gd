class_name SessionLog
extends RefCounted
## F5 (incident 2026-11-08, build/rl/incident_20261108.md): the editor's own log of ONE real editor session, written by the editor itself and kept.
##
## Why this and not "a log folder beside the project": Godot writes every run of the project to the same rotated `user://logs/godot.log` and keeps five, so a test run
## (headless or not) pushed the user's session log out of that folder; `--log-file` for every tool (tools/editor/godot_log.py) stops that from now on, but a log that
## depends on every other process being polite is not a log. This one cannot be rotated away: its own file name (`session-<date>-<time>-<pid>.log`, the engine's clean-up
## only touches `godot*.log`), written only by a real editor (never headless, never a test), pruned only by age (KEEP_DAYS, by modification time, so the log of a session
## that is still running is never touched). The project folder is the user's: nothing is written there, and it is not known when the editor starts anyway (Project > Open).
##
## What it holds, in one timeline with a millisecond stamp (the game's jc3mod.log has the same clock, local time):
##   - what the engine says: every print, every error and warning WITH its script backtrace (an engine `Logger`, OS.add_logger: the same text godot.log gets);
##   - the live chain: `trace(tag, text)` lines of the live services (link state, the game's switches, each preview / final request, `rl set` and its answer, the round's stages,
##     `lt apply` rounds with their recovery, builds and settles) and the chip text of Live roads / Live terrain every time it changes (`watch_live`). The chip text is what
##     the user saw; the lines around it say what the editor did. Nothing per frame: a drag gives about ten lines a second.
## Tests: `open_at(dir)` opens it anywhere (a test checks the format); `start()` is the editor's one call (ui/main.gd). A tool that wants the trace of a windowed run it
## drives without a session log (an e2e driver that does not start the main scene) sets `JC3_LIVE_TRACE=1`: `trace` then prints.

const DIR := "user://logs"
const PREFIX := "session-"
const KEEP_DAYS := 14
const MAX_BYTES := 32 * 1024 * 1024  ## one session's cap: a runaway loop stops writing here (and says so) instead of filling the disk
const ENV_OFF := "JC3_NO_SESSION_LOG"
const ENV_TRACE := "JC3_LIVE_TRACE"

static var max_bytes := MAX_BYTES  ## (a test lowers it)
static var path := ""  ## the global path of this session's log ("" = none: a headless run, a test, or JC3_NO_SESSION_LOG)
static var _file: FileAccess
static var _sink: Sink
static var _mutex := Mutex.new()
static var _bytes := 0
static var _full := false
static var _last_chip: Dictionary = {}  # watched service name -> the last chip text written


## The editor's one call: a real (windowed) session writes its log. Returns the log's path, "" when there is none. Safe to call twice.
static func start() -> String:
	if _file != null:
		return path
	if DisplayServer.get_name() == "headless" or OS.has_environment(ENV_OFF):
		return ""
	prune(DIR)
	return open_at(DIR)


## Opens the log of this session in `dir` (made if needed) and hooks the engine's messages. Returns its global path ("" = could not).
static func open_at(dir: String) -> String:
	if _file != null:
		return path
	DirAccess.make_dir_recursive_absolute(dir)
	var stamp := Time.get_datetime_string_from_system(false, false).replace("-", "").replace(":", "").replace("T", "-")
	var f := FileAccess.open(dir.path_join("%s%s-%d.log" % [PREFIX, stamp, OS.get_process_id()]), FileAccess.WRITE)
	if f == null:
		return ""
	_file = f
	_bytes = 0
	_full = false
	_last_chip.clear()
	path = ProjectSettings.globalize_path(f.get_path())
	_sink = Sink.new()
	OS.add_logger(_sink)
	var v := Engine.get_version_info()
	_write("JC3 map editor session log. Clock: local time, hh:mm:ss.mmm (the game's jc3mod.log has the same).")
	_write("started %s, pid %d, Godot %s, %s, %s" % [Time.get_datetime_string_from_system(false, true), OS.get_process_id(), str(v.get("string", "?")),
		OS.get_name(), DisplayServer.get_name()])
	_write("executable %s" % OS.get_executable_path())
	_write("project %s" % ProjectSettings.globalize_path("res://"))
	_write("arguments %s | user arguments %s" % [" ".join(OS.get_cmdline_args()), " ".join(OS.get_cmdline_user_args())])
	_write("engine log of this run (godot.log) is rotated by other runs of the project; this file is not")
	return path


## Ends the log (tests; the editor's exit closes the file with the process).
static func close() -> void:
	if _file == null:
		return
	if _sink != null:
		OS.remove_logger(_sink)
		_sink = null
	_mutex.lock()
	_file.flush()
	_file = null
	_mutex.unlock()
	path = ""


## One line of the live chain: `[tag] text` with its time stamp. With no session log (a headless run, a test) it is silent, unless JC3_LIVE_TRACE is set: then it prints.
static func trace(tag: String, text: String) -> void:
	if _file != null:
		_write("%s [%s] %s" % [stamp(), tag, text])
	elif OS.has_environment(ENV_TRACE):
		print("%s [%s] %s" % [stamp(), tag, text])


## Is anything listening (a session log, or a printing trace)? A caller that would build a long text asks first.
static func on() -> bool:
	return _file != null or OS.has_environment(ENV_TRACE)


## Writes the chip text of `service` (a LiveRoads / LiveTerrain, anything with chip_text() and a `changed` signal) whenever it changes: the user's view of the chain, in the timeline.
static func watch_live(name: String, service: Object) -> void:
	if service == null or not service.has_signal("changed") or not service.has_method("chip_text"):
		return
	service.connect("changed", func() -> void:
		if not on():
			return
		var t := str(service.call("chip_text"))
		if str(_last_chip.get(name, "")) != t:
			_last_chip[name] = t
			trace("chip", "%s: %s" % [name, t]))


## "hh:mm:ss.mmm", local time.
static func stamp() -> String:
	var t := Time.get_unix_time_from_system()
	return "%s.%03d" % [Time.get_time_string_from_system(false), int((t - floorf(t)) * 1000.0)]


## Deletes the session logs in `dir` that nothing has written to for `keep_days` days (by modification time: a session that is still running keeps its file). Returns how many.
static func prune(dir: String, keep_days := KEEP_DAYS) -> int:
	var d := DirAccess.open(dir)
	if d == null:
		return 0
	var cutoff := Time.get_unix_time_from_system() - keep_days * 86400.0
	var n := 0
	for f: String in d.get_files():
		if f.begins_with(PREFIX) and f.ends_with(".log") and float(FileAccess.get_modified_time(dir.path_join(f))) < cutoff:
			if d.remove(f) == OK:
				n += 1
	return n


static func _write(line: String) -> void:
	_mutex.lock()
	if _file != null and not _full:
		_bytes += line.length() + 2
		if _bytes > max_bytes:
			_full = true
			_file.store_line("%s [session] this log reached its size limit (%d bytes): nothing more is written" % [stamp(), max_bytes])
		else:
			_file.store_line(line)
		_file.flush()
	_mutex.unlock()


## The engine's own messages (any thread): prints as they are, errors and warnings with where they happened and the script backtrace.
class Sink:
	extends Logger

	func _log_message(message: String, error: bool) -> void:
		var t := message.strip_edges(false, true)
		if t != "":
			SessionLog._write("%s %s%s" % [SessionLog.stamp(), "(stderr) " if error else "", t])

	func _log_error(function: String, file: String, line: int, code: String, rationale: String, _editor_notify: bool, error_type: int, script_backtraces: Array) -> void:
		var kind := "ERROR"
		match error_type:
			Logger.ERROR_TYPE_WARNING:
				kind = "WARNING"
			Logger.ERROR_TYPE_SCRIPT:
				kind = "SCRIPT ERROR"
			Logger.ERROR_TYPE_SHADER:
				kind = "SHADER ERROR"
		var what := rationale if rationale != "" else code
		var out := "%s %s: %s\n    at %s:%d in %s" % [SessionLog.stamp(), kind, what, file, line, function]
		for bt in script_backtraces:
			if bt != null and bt.has_method("format"):
				out += "\n" + str(bt.call("format", 4, 4)).strip_edges(false, true)
		SessionLog._write(out)
