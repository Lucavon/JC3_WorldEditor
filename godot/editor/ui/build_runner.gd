class_name BuildRunner
extends Node
## Runs a chain of external commands (python tools/editor/build.py ..., tools/game.py ...) in the background, one after
## the other, streams their output as lines and stops the chain at the first failure. Never blocks the UI: a reader thread
## per pipe, the main thread drains the queue in _process. Cancel kills the whole process tree.
## Pure helpers (summarize, check_results, parse_game_status, tp_args, parse_progress) are static so the tests can call them.
## U1: jobs may carry `soft` (a non-zero exit does not stop the chain), `quiet` (output kept in job["lines"], not emitted) and
## `after` (Callable(job) -> null | {insert: [jobs], stop: reason}: the flow decides the next jobs from a job's result, e.g. the
## `game.py status` probe before an install). RL-5c: and `before` (Callable(done)): something asynchronous that must finish before the job's process
## starts; it calls `done.call(ok, why)` once (the build waits for the live road worker to let go of the files it maps); not ok = the job fails
## without starting, `why` is its only output line and `job["before_error"]`. `@progress {json}` lines of `build.py --progress` become `progress` signals and are
## not shown as log lines.

signal line(text: String, is_err: bool)
signal job_started(job: Dictionary)
## job = {title, args, exe, exit, canceled, lines}; ends every job.
signal job_finished(job: Dictionary)
## All jobs of start() are done (or one failed / was cancelled).
signal chain_finished(jobs: Array, ok: bool)
## A parsed `@progress` line of build.py --progress: {ev: begin|start|end|skip|done, step, i, n, seconds, steps}.
signal progress(ev: Dictionary)
## A parsed `@issue` line (B2, C1): {severity: "error"|"warning", step, entity: String|null, pos: [x, z]|null, msg}. Like @progress it is
## not shown as a log line; it is kept in the job's `issues` list.
signal issue(d: Dictionary)

var running := false
var current: Dictionary = {}
var stopped := ""  ## reason when an `after` callback ended the chain on purpose (not a failure)
var jobs_total := 0  ## jobs of the chain so far (grows with inserted ones)
var jobs_done := 0

var _queue: Array = []
var _done: Array = []
var _pid := -1
var _threads: Array[Thread] = []
var _mutex := Mutex.new()
var _pending: Array = []  # [text, is_err] from the reader threads
var _readers_left := 0
var _cancel := false


static func workspace() -> String:
	return Paths.workspace()


static func python() -> String:
	return Paths.python()


## A job: python -u <script relative to workspace/> <args...>. exe/cwd are filled in by start().
static func py_job(title: String, script: String, args: Array = []) -> Dictionary:
	var a: Array = ["-u", script if script.is_absolute_path() else workspace().path_join(script)]  # VanillaIndex.command() is absolute
	a.append_array(args)
	return {"title": title, "exe": python(), "args": a}


## Runs the jobs in order. Returns false while another chain runs.
func start(jobs: Array) -> bool:
	if running:
		return false
	running = true
	_cancel = false
	_queue = jobs.duplicate()
	_done = []
	stopped = ""
	jobs_total = _queue.size()
	jobs_done = 0
	_next.call_deferred()
	return true


func cancel() -> void:
	if not running:
		return
	_cancel = true
	_queue.clear()
	if _pid > 0:
		OS.execute("taskkill", ["/PID", str(_pid), "/T", "/F"])  # build.py spawns tool processes: kill the tree


## Jobs that touch the RUNNING GAME or the installed mods: game.py (start / stop / tp / any pipe command), game_link.py (reload / sync) and
## build.py install / uninstall / finish-live. A headless run (the test suites) refuses them: `BLOCKED_MARK` goes to the output (the
## test runner fails the suite on it) and the job fails with exit 99; nothing is spawned.
const BLOCKED_MARK := "TL-BLOCKED real game job in a headless run"
static var blocked_jobs: Array = []  ## titles of the jobs refused so far (tests read it)
static var quiet_blocks := false  ## only the test that checks the guard itself sets this (no mark = the suite is not failed for it)


static func touches_game(job: Dictionary) -> bool:
	var args: Array = (job.get("args", []) as Array).map(func(x) -> String: return str(x).replace("\\", "/"))
	for x: String in args:
		if x.ends_with("/game.py") or x.ends_with("/game_link.py"):
			return true
	var builds := args.any(func(x: String) -> bool: return x.ends_with("/build.py"))
	return builds and (args.has("install") or args.has("uninstall") or args.has("finish-live"))


func _take() -> void:
	current = _queue.pop_front()
	current["lines"] = PackedStringArray()
	current["issues"] = []
	current["exit"] = -1
	current["canceled"] = false


func _next() -> void:
	if _queue.is_empty():
		_end_chain()
		return
	var head: Dictionary = _queue[0]
	if head.get("before", Callable()).is_valid() and not head.has("before_done"):  # RL-5c: wait for it, then come back here
		head["before_done"] = true
		(head["before"] as Callable).call(func(ok: bool, why := "") -> void: _before_done(head, ok, why))
		return
	_take()
	if DisplayServer.get_name() == "headless" and touches_game(current):
		blocked_jobs.append(str(current.get("title", "?")))
		if not quiet_blocks:
			print("%s: %s %s" % [BLOCKED_MARK, current.get("title", "?"), str(current.get("args", []))])
		job_started.emit(current)
		current["lines"].append("blocked: a headless (test) run never touches the game")
		line.emit(current["lines"][0], true)
		_finish_job(99)
		return
	var proc := OS.execute_with_pipe(current["exe"], current["args"], false)
	job_started.emit(current)
	if proc.is_empty():
		current["lines"].append("could not start %s" % current["exe"])
		line.emit(current["lines"][0], true)
		_finish_job(-1)
		return
	_pid = proc["pid"]
	_readers_left = 2
	for k: String in ["stdio", "stderr"]:
		var t := Thread.new()
		t.start(_read.bind(proc[k], k == "stderr", _pid))
		_threads.append(t)
	set_process(true)


## The pipes are non-blocking (get_line returns "" with an error while nothing is there), so poll until the process is gone
## and one more read finds nothing.
func _read(pipe: FileAccess, is_err: bool, pid: int) -> void:
	while pipe.is_open():
		var l := pipe.get_line()
		if l == "" and pipe.get_error() != OK:
			if not OS.is_process_running(pid):
				l = pipe.get_line()
				if l == "" and pipe.get_error() != OK:
					break
			else:
				OS.delay_msec(15)
				continue
		_mutex.lock()
		_pending.append([l.trim_suffix("
"), is_err])
		_mutex.unlock()
	_mutex.lock()
	_readers_left -= 1
	_mutex.unlock()


func _process(_dt: float) -> void:
	if _pid <= 0:
		return
	_mutex.lock()
	var batch := _pending
	_pending = []
	var left := _readers_left
	_mutex.unlock()
	for p: Array in batch:
		if not p[1] and String(p[0]).begins_with(PROGRESS_PREFIX):
			var ev := parse_progress(p[0])
			if not ev.is_empty():
				progress.emit(ev)
			continue
		if not p[1] and String(p[0]).begins_with(ISSUE_PREFIX):
			var d := parse_issue(p[0])
			if not d.is_empty():
				(current["issues"] as Array).append(d)
				issue.emit(d)
			continue
		current["lines"].append(p[0])
		if not current.get("quiet", false):
			line.emit(p[0], p[1])
	if left == 0 and not OS.is_process_running(_pid):
		var code := OS.get_process_exit_code(_pid)
		_pid = -1
		for t in _threads:
			t.wait_to_finish()
		_threads.clear()
		_finish_job(code)


## The job's `before` step answered (ok: its process starts; not ok: it fails with `why`, nothing runs). A cancel meanwhile ends the chain.
func _before_done(job: Dictionary, ok: bool, why: String) -> void:
	if _cancel or _queue.is_empty() or _queue[0] != job:
		_end_chain()
		return
	if ok:
		_next.call_deferred()
		return
	_take()
	current["lines"].append(why)
	current["before_error"] = why
	job_started.emit(current)
	line.emit(why, true)
	_finish_job(-2)


func _finish_job(code: int) -> void:
	current["exit"] = code
	current["canceled"] = _cancel
	_done.append(current)
	jobs_done += 1
	job_finished.emit(current)
	var after: Callable = current.get("after", Callable())
	if after.is_valid() and not _cancel and (code == 0 or current.get("soft", false)):
		var r = after.call(current)
		if r is Dictionary:
			if r.has("insert"):
				var ins: Array = r["insert"]
				for i in ins.size():
					_queue.insert(i, ins[i])
				jobs_total += ins.size()
			if r.get("stop", "") != "":
				stopped = r["stop"]
				_queue.clear()
	if _cancel or (code != 0 and not current.get("soft", false)):
		_end_chain()
	else:
		_next.call_deferred()


func _end_chain() -> void:
	running = false
	set_process(false)
	var ok := not _done.is_empty() and not _cancel
	for j: Dictionary in _done:
		if j["exit"] != 0 and not j.get("soft", false):
			ok = false
	chain_finished.emit(_done, ok)


func _exit_tree() -> void:
	if running:
		cancel()
	for t in _threads:
		if t.is_started():
			t.wait_to_finish()


# ---------------------------------------------------------------- pure helpers

const PROGRESS_PREFIX := "@progress "


## One `@progress {json}` line of build.py --progress -> its dictionary ({} when it is not one / not valid).
static func parse_progress(l: String) -> Dictionary:
	if not l.begins_with(PROGRESS_PREFIX):
		return {}
	var j := JSON.new()
	if j.parse(l.substr(PROGRESS_PREFIX.length())) != OK:
		return {}
	var v = j.data
	return v if v is Dictionary and v.has("ev") else {}

const ISSUE_PREFIX := "@issue "


## One `@issue {json}` line (C1) -> {severity, step, entity, pos: Vector2 or null, msg} ({} when it is not one / has no message).
static func parse_issue(l: String) -> Dictionary:
	if not l.begins_with(ISSUE_PREFIX):
		return {}
	var j := JSON.new()
	if j.parse(l.substr(ISSUE_PREFIX.length())) != OK or not (j.data is Dictionary):
		return {}
	var v: Dictionary = j.data
	var msg := str(v.get("msg", ""))
	if msg == "":
		return {}
	var pos = v.get("pos")
	return {"severity": "error" if str(v.get("severity", "")) == "error" else "warning", "step": str(v.get("step", "")),
		"entity": str(v["entity"]) if v.get("entity") != null else "", "msg": msg,
		"pos": Vector2(float(pos[0]), float(pos[1])) if pos is Array and pos.size() >= 2 else null}


## Pass/fail summary of a finished `build.py build` run. Returns {ok, headline, details: [String], leaks: int (-1 unknown),
## ran: [String]}. The lines are the stdout/stderr of the run (build.py prints "BUILD FAILED" + the failing check's tail on
## failure, "done in N s; ran: ..." and the lint's "total: N leaked fields" on success).
## `steps` = the build steps that had started and not ended when the run stopped (BuildLog.open_steps()): the one that crashed.
## A Python crash (`Traceback (most recent call last):`) is recognised: headline "BUILD FAILED: terrain step crashed: FileNotFoundError: ...",
## `crashed` true, `details` = the exception line and a pointer to the full log (the traceback itself stays there, collapsed).
static func summarize(lines: PackedStringArray, exit_code: int, canceled: bool = false, steps: Array = []) -> Dictionary:
	var r := {"ok": false, "headline": "", "details": [], "leaks": -1, "ran": [], "seconds": -1.0, "crashed": false, "warnings": []}
	if canceled:
		r["headline"] = "Build cancelled"
		return r
	var crash := traceback_exception(lines)
	if crash != "":
		r["crashed"] = true
		var where := (" in the %s step" % ", ".join(steps) if steps.size() == 1 else " in the %s steps" % ", ".join(steps)) if not steps.is_empty() else ""
		var words := describe_exception(crash)
		r["headline"] = "BUILD CRASHED%s: %s" % [where, words.substr(0, CRASH_HEADLINE_MAX) + ("..." if words.length() > CRASH_HEADLINE_MAX else "")]
		r["details"] = [crash, "The Python traceback is in the full log (▸ Full log)."]
		return r
	var failed_at := -1
	var done := false
	var rx_done := RegEx.create_from_string("^done in (\\d+) s; ran: (.*)$")
	var rx_leak := RegEx.create_from_string("^total: (\\d+) leaked fields")
	for i in lines.size():
		var l := lines[i]
		if is_warning_line(l) and not (r["warnings"] as Array).has(l.strip_edges()):
			(r["warnings"] as Array).append(l.strip_edges())
		if l.begins_with("BUILD FAILED") or l.begins_with("project invalid") or l.contains("check ") and l.contains(" FAILED"):
			if failed_at < 0:
				failed_at = i
		var m := rx_done.search(l)
		if m:
			done = true
			r["seconds"] = float(m.get_string(1))
			r["ran"] = [] if m.get_string(2).begins_with("nothing") else Array(m.get_string(2).split(", "))
		m = rx_leak.search(l)
		if m:
			r["leaks"] = int(m.get_string(1))
	if failed_at >= 0 or exit_code != 0 or not done:
		var from := maxi(failed_at, 0) if failed_at >= 0 else maxi(lines.size() - 8, 0)
		var det: Array = []
		var error_rx := RegEx.create_from_string(ERROR_PATTERN)
		if failed_at > 0:  # the failing check usually explains itself on the line(s) just BEFORE the failure marker (it names the entity)
			for i in range(maxi(failed_at - ERROR_CONTEXT_BEFORE, 0), failed_at):
				var l := lines[i].strip_edges()
				if l != "" and not l.begins_with("==") and not l.begins_with("#") and error_rx.search(l) != null:
					det.append(lines[i])
		for i in range(from, mini(from + 12, lines.size())):
			if lines[i].strip_edges() != "":
				det.append(lines[i])
		r["details"] = det
		r["headline"] = "BUILD FAILED" if failed_at >= 0 or exit_code != 0 else "Build ended without a result"
		return r
	r["ok"] = true
	var nw: int = (r["warnings"] as Array).size()
	r["headline"] = "Build OK%s in %d s (%s)" % [", %d warning%s" % [nw, "" if nw == 1 else "s"] if nw > 0 else "", int(r["seconds"]),
		", ".join(r["ran"]) if not r["ran"].is_empty() else "nothing to do, all unchanged"]
	return r


## A line the build prints as a warning ("regions: WARNING: ...", "  warning: ...", "network warning: ..."); "0 warnings" summaries are not.
static func is_warning_line(l: String) -> bool:
	return l.to_lower().contains("warning:")


## The status-bar text of a failed build: the headline and the first detail that says something new ("BUILD FAILED" is not repeated).
static func failure_status(headline: String, details: Array) -> String:
	for d in details:
		var t := str(d).strip_edges()
		if t.begins_with(headline):
			t = t.substr(headline.length()).lstrip(": ").strip_edges()
		if t != "" and t != headline:
			return "%s: %s" % [headline, t]
	return headline


const CRASH_HEADLINE_MAX := 180
const ERROR_PATTERN := "(?i)error|fail|invalid|cannot|must|too |exceed|slope|rule|missing|not found|limit|wrong"
const ERROR_CONTEXT_BEFORE := 3  ## lines before "BUILD FAILED" kept as details
const EXCEPTION_WORDS := {"FileNotFoundError": "a file or folder was not found", "PermissionError": "access to a file was denied",
	"KeyError": "a value is missing", "ValueError": "a value is not valid", "TypeError": "a value has the wrong type",
	"AssertionError": "an internal check failed", "MemoryError": "it ran out of memory", "IndexError": "a list was too short",
	"ZeroDivisionError": "a division by zero", "NotADirectoryError": "a folder was expected", "IsADirectoryError": "a file was expected"}


## "FileNotFoundError: [Errno 2] No such file or directory: 'x'" -> "a file or folder was not found: 'x'". The words first, the raw detail
## after the colon; an unknown exception keeps its own line. (The traceback itself stays in the full log.)
static func describe_exception(line: String) -> String:
	var cut := line.find(": ")
	var name_ := line.substr(0, cut) if cut >= 0 else line
	var msg := line.substr(cut + 2) if cut >= 0 else ""
	msg = RegEx.create_from_string("^\\[(Errno|WinError) \\d+\\] ").sub(msg, "")
	msg = msg.trim_prefix("No such file or directory: ").strip_edges()
	if line.contains("[WinError 206]") or line.contains("filename too long") or line.contains("File name too long"):
		return "a path is too long for Windows (%s)" % msg
	var words: String = EXCEPTION_WORDS.get(name_, "")
	if words == "":
		return line if name_ != "RuntimeError" and name_ != "SystemExit" else (msg if msg != "" else line)
	return words if msg == "" else "%s: %s" % [words, msg]


## A line of builder output without advice for the command line ("(advice only: python tools/...)", "run: python ..."): the editor's users
## have no command line; "" = the whole line was advice.
static func strip_advice(text: String) -> String:
	var t := RegEx.create_from_string("\\s*\\((?:advice only: )?(?:run )?python [^)]*\\)").sub(text, "", true)
	var low := t.strip_edges().to_lower()
	if low.begins_with("run: python") or low.begins_with("run python") or low.begins_with("hint: python") or low.begins_with("python tools"):
		return ""
	return t


## The exception line of the LAST Python traceback in the lines ("FileNotFoundError: [Errno 2] ..."), "" when there is none.
## The traceback block is the indented lines after "Traceback (most recent call last):"; the first unindented line after it is the
## exception (a chained "During handling ..." block is followed by a newer traceback, which wins).
static func traceback_exception(lines: PackedStringArray) -> String:
	var start := -1
	for i in lines.size():
		if lines[i].begins_with("Traceback (most recent call last)"):
			start = i
	if start < 0:
		return ""
	for i in range(start + 1, lines.size()):
		var l := lines[i]
		if l.strip_edges() == "" or l.begins_with(" ") or l.begins_with("	"):
			continue
		return l.strip_edges()
	return ""


## Check results from the finished build's work logs (out_dir = <workspace>/build/<name>): terrain check, navmesh check,
## track check. Returns [{name, ok, text}] for the logs that exist.
static func check_results(out_dir: String) -> Array:
	var res: Array = []
	var specs := [
		["terrain", "work/terrain/check.log", "files with errors: (\\d+) of (\\d+)", "terrain patches: %s of %s with errors"],
		["navmesh", "work/navmesh/navcheck.log", "tiles \\(.*\\), (\\d+) with errors", "navmesh tiles: %s with errors"],
		["tracks", "work/tracks/r6_track.log", "", ""],
	]
	for s: Array in specs:
		var p := out_dir.path_join(s[1])
		if not FileAccess.file_exists(p):
			continue
		var text := FileAccess.get_file_as_string(p)
		if s[2] == "":
			res.append({"name": s[0], "ok": text.contains("CHECK OK"), "text": "tracks: CHECK OK" if text.contains("CHECK OK") else "tracks: no CHECK OK"})
			continue
		var m := RegEx.create_from_string(s[2]).search(text)
		if m == null:
			res.append({"name": s[0], "ok": false, "text": "%s: no result line in %s" % [s[0], s[1]]})
			continue
		var vals: Array = []
		for g in range(1, m.get_group_count() + 1):
			vals.append(m.get_string(g))
		res.append({"name": s[0], "ok": int(vals[0]) == 0, "text": s[3] % vals})
	return res


## game.py status output -> {running: bool, text}. Exit 0 = the harness pipe answered; a non-zero exit with the
## "cannot open ... pipe" error = no game (or no harness).
static func parse_game_status(output: String, exit_code: int) -> Dictionary:
	if exit_code == 0 and output.strip_edges().begins_with("{"):
		return {"running": true, "text": "the game is running"}
	return {"running": false, "text": output.strip_edges()}


## `game.py tp` arguments: X Y Z with game coordinates (y = 1024 + metres above sea), heading degrees.
## ground_m < 0 (unknown: outside every island heightmap) = 1024 + 200 m with --float (gravity off, nothing to fall into).
## A known ground is only an estimate for the first arrival (the freshly streamed area has no terrain collision yet): `--land` holds
## the player above it until the game's `ground` ray hits and places him on that (tools/game.py, docs/harness.md "Landing").
static func tp_args(world: Vector2, ground_m: float, heading: float) -> Array:
	var a: Array = [str(snappedf(world.x, 0.01)), "", str(snappedf(world.y, 0.01))]
	if ground_m < 0.0:
		a[1] = str(1024.0 + 200.0)
		a.append_array(["--heading", str(snappedf(heading, 0.1)), "--float"])
	else:
		a[1] = str(snappedf(1024.0 + ground_m + 2.0, 0.01))
		a.append_array(["--heading", str(snappedf(heading, 0.1)), "--land"])
	return a
