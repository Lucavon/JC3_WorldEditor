extends SceneTree
## F5 (incident 2026-11-08): the editor's own session log (core/session_log.gd) and the rule that tools never rotate it away. Checks: a headless run writes no session log and leaves
## user://logs alone; open_at() writes the header, `trace` lines with a millisecond stamp, every print, warning and error (with where it happened) of the engine; watch_live() writes
## the chip text once per change; prune() removes only old session logs; the size limit stops a runaway log and says so; close() makes it silent. The live chain of a real edit
## in the rl5 stub world has its own part in run_rl5_tests.gd (test_session_trace).
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . --log-file ..\..\build\logs\slog__godot.log -s res://tests/run_slog_tests.gd

var fails := 0
var checks := 0


class FakeService:
	extends RefCounted
	signal changed
	var text := "Live roads: ready"

	func chip_text() -> String:
		return text


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _initialize() -> void:
	_run.call_deferred()


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/slog_test/%d" % OS.get_process_id())
	DirAccess.make_dir_recursive_absolute(d)
	return d


func _lines(p: String) -> PackedStringArray:
	return FileAccess.get_file_as_string(p).split("\n")


func _has(p: String, part: String) -> bool:
	return FileAccess.get_file_as_string(p).contains(part)


func _run() -> void:
	print("a headless run writes no session log")
	var before := DirAccess.get_files_at(SessionLog.DIR)
	check(SessionLog.start() == "" and SessionLog.path == "" and not SessionLog.on(), "start() in a headless run: no log, nothing listening")
	SessionLog.trace("roads", "nobody hears this")
	check(DirAccess.get_files_at(SessionLog.DIR) == before, "and user://logs is as it was: " + str(DirAccess.get_files_at(SessionLog.DIR)))

	print("open_at: the header, say, and what the engine says")
	var dir := _tmp()
	var p := SessionLog.open_at(dir)
	check(p != "" and FileAccess.file_exists(p) and p.get_file().begins_with("session-") and p.get_file().ends_with("-%d.log" % OS.get_process_id()), "the file: " + p.get_file())
	check(SessionLog.on() and SessionLog.open_at(dir) == p, "opening twice is the same log")
	check(_has(p, "JC3 map editor session log") and _has(p, "pid %d" % OS.get_process_id()) and _has(p, "project ") and _has(p, "arguments "), "the header names the pid, the project and the arguments")
	SessionLog.trace("roads", "final #7: ent_a (points moved: 1)")
	var rx := RegEx.create_from_string("(?m)^\\d\\d:\\d\\d:\\d\\d\\.\\d{3} \\[roads\\] final #7: ent_a \\(points moved: 1\\)$")
	check(rx.search(FileAccess.get_file_as_string(p)) != null, "a trace line: hh:mm:ss.mmm [tag] text")
	print("a print goes to the session log too")
	push_warning("slog test warning")
	push_error("slog test error")
	var t := FileAccess.get_file_as_string(p)
	check(t.contains("a print goes to the session log too"), "a print of the engine is in it")
	check(t.contains("WARNING: slog test warning") and t.contains("
    at "), "a warning with where it happened")
	check(t.contains("ERROR: slog test error"), "an error")
	check(t.contains("run_slog_tests.gd:") and t.contains("_run"), "with the script backtrace: the test's own file, line and function")

	print("watch_live: the chip text, once per change")
	var svc := FakeService.new()
	SessionLog.watch_live("roads", svc)
	svc.changed.emit()
	svc.changed.emit()
	svc.text = "Live roads: ground pending..."
	svc.changed.emit()
	svc.changed.emit()
	svc.text = "Live roads: road live, ground on 1 patch, 85 ms"
	svc.changed.emit()
	t = FileAccess.get_file_as_string(p)
	check(t.count("[chip] roads: Live roads: ready") == 1 and t.count("[chip] roads: Live roads: ground pending...") == 1 and t.count("[chip] roads: Live roads: road live, ground on 1 patch, 85 ms") == 1,
		"three texts, each once, in order")
	check(t.find("ready") < t.find("ground pending") and t.find("ground pending") < t.find("85 ms"), "in the order they happened")

	print("the size limit")
	SessionLog.max_bytes = SessionLog._bytes + 600
	for i in 60:
		SessionLog.trace("spam", "line %d of a runaway loop" % i)
	var size_now := FileAccess.get_file_as_bytes(p).size()
	for i in 60:
		SessionLog.trace("spam", "line %d after the limit" % i)
	check(_has(p, "reached its size limit") and not _has(p, "after the limit") and FileAccess.get_file_as_bytes(p).size() == size_now, "stops writing at the limit, and says so once")
	SessionLog.max_bytes = SessionLog.MAX_BYTES

	print("close")
	SessionLog.close()
	check(not SessionLog.on() and SessionLog.path == "", "closed: nothing listening")
	var size_closed := FileAccess.get_file_as_bytes(p).size()
	SessionLog.trace("roads", "after close")
	print("a print after close")
	check(FileAccess.get_file_as_bytes(p).size() == size_closed, "nothing more is written, not even the engine's prints")

	print("prune: old session logs only")
	var pd := dir.path_join("prune")
	DirAccess.make_dir_recursive_absolute(pd)
	for n: String in ["session-20200101-000000-1.log", "session-20200101-000001-2.log", "godot.log", "godot2026-11-08T01.14.56.log", "notes.txt"]:
		var f := FileAccess.open(pd.path_join(n), FileAccess.WRITE)
		f.store_string("x")
		f.close()
	check(SessionLog.prune(pd) == 0, "files written today are kept")
	check(SessionLog.prune(pd, -1) == 2 and FileAccess.file_exists(pd.path_join("godot.log")) and FileAccess.file_exists(pd.path_join("godot2026-11-08T01.14.56.log")) and FileAccess.file_exists(pd.path_join("notes.txt")),
		"older than the limit: only the two session logs go, the engine's logs and other files stay")
	check(not FileAccess.file_exists(pd.path_join("session-20200101-000000-1.log")), "the session logs are gone")

	print("the tools' rule: every Godot run has its own --log-file")
	var gl := FileAccess.get_file_as_string(BuildRunner.workspace().path_join("tools/editor/godot_log.py"))
	var rt := FileAccess.get_file_as_string(BuildRunner.workspace().path_join("tools/editor/run_godot_tests.py"))
	check(gl.contains("--log-file") and rt.contains("log_args(name, ENGINE_LOGS)") and rt.contains("log_args(\"_import\", ENGINE_LOGS)"), "the test runner passes a log file to every suite and to its import")
	var cmd := FileAccess.get_file_as_string(ProjectSettings.globalize_path("res://start_editor.cmd"))
	check(cmd.contains("--log-file") and cmd.contains("--import"), "start_editor.cmd gives its import run a log file")
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)
