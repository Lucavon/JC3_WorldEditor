class_name LiveTerrainWorker
extends RefCounted
## LT-4: the resident Python worker of live terrain (`tools/re/lt_live.py serve`, docs/research/LT_live_terrain.md §6.1) behind a thread.
## request(req, cb) queues one JSON-lines request; the thread writes it to the worker's stdin and blocks on the reply line (never the UI
## thread); poll() (called from LiveTerrain._process) hands finished replies to their callbacks on the main thread, in order.
## A request is the worker's own op dictionary, except that a tile of `delta` holds `cur` (PackedFloat32Array, the sculpt now) and `base`
## (PackedFloat32Array or null, the sculpt when the game's file was built) instead of base64: the thread encodes them and the worker
## subtracts (lt_live.py: `base_b64`). The process starts with the first request and is killed by stop(). A dead process answers
## {"ok": false, "error": ...} and is started again by the next request.

var python := ""  ## "" = Paths.python()
var script_path := ""  ## "" = tools/re/lt_live.py
var roots: Array = []  ## --root folders (the file the game loaded: ..\dropzone)
var extra_args: Array = []  ## e.g. ["--collision"]
var starts := 0  ## processes started (tests)
var last_ms := 0  ## round trip of the last request

var _thread: Thread
var _sem := Semaphore.new()
var _mutex := Mutex.new()
var _jobs: Array = []
var _done: Array = []
var _working := false  # the process has a request (it is in neither list)
var _quit := false
var _pid := -1


func request(req: Dictionary, cb: Callable) -> void:
	_mutex.lock()
	_jobs.append({"req": req, "cb": cb})
	_mutex.unlock()
	if _thread == null:
		_quit = false
		_thread = Thread.new()
		_thread.start(_run)
	_sem.post()


## Main thread: finished requests call back here.
func poll() -> void:
	_mutex.lock()
	var done := _done
	_done = []
	_mutex.unlock()
	for d: Dictionary in done:
		var cb: Callable = d["cb"]
		if cb.is_valid():
			cb.call(d["reply"])


## A request waits, is being made or is not called back yet.
func busy() -> bool:
	_mutex.lock()
	var b := _working or not _jobs.is_empty() or not _done.is_empty()
	_mutex.unlock()
	return b


func stop() -> void:
	if _thread == null:
		return
	_quit = true
	if _pid > 0:
		OS.kill(_pid)  # unblocks a read; the worker keeps nothing on disk
	_sem.post()
	_thread.wait_to_finish()
	_thread = null
	_pid = -1


## What goes on the wire: tiles with `cur` / `base` become base64 (little-endian float32).
static func wire(req: Dictionary) -> Dictionary:
	var out := req.duplicate()
	if req.get("tiles") is Array:  # (`reset` sends "tiles": true = forget the stored tiles: nothing to encode)
		var tiles: Array = []
		for t: Dictionary in req["tiles"]:
			var o := {"x": t["x"], "z": t["z"], "b64": Marshalls.raw_to_base64((t["cur"] as PackedFloat32Array).to_byte_array())}
			if t.get("base") != null:
				o["base_b64"] = Marshalls.raw_to_base64((t["base"] as PackedFloat32Array).to_byte_array())
			tiles.append(o)
		out["tiles"] = tiles
	return out


func _args() -> PackedStringArray:
	var a := PackedStringArray([script_path if script_path != "" else Paths.workspace().path_join("tools/re/lt_live.py"), "serve"])
	for r in roots:
		a.append("--root")
		a.append(str(r))
	for e in extra_args:
		a.append(str(e))
	return a


func _run() -> void:
	var pipe: Dictionary = {}
	while true:
		_sem.wait()
		if _quit:
			break
		_mutex.lock()
		var job: Dictionary = _jobs.pop_front() if not _jobs.is_empty() else {}
		_working = not job.is_empty()
		_mutex.unlock()
		if job.is_empty():
			continue
		var t0 := Time.get_ticks_msec()
		var reply := {}
		if pipe.is_empty():
			pipe = OS.execute_with_pipe(python if python != "" else Paths.python(), _args())
			if pipe.is_empty():
				reply = {"ok": false, "error": "cannot start python (%s)" % (python if python != "" else Paths.python())}
			else:
				_pid = int(pipe["pid"])
				starts += 1
		if reply.is_empty():
			var io: FileAccess = pipe["stdio"]
			io.store_line(JSON.stringify(wire(job["req"])))
			io.flush()
			var line := io.get_line()
			var v = JSON.parse_string(line) if line != "" else null
			if v is Dictionary:
				reply = v
			else:
				reply = {"ok": false, "error": "the worker stopped answering" if line == "" else "bad reply: " + line.left(200)}
				if line == "":
					if _pid > 0:
						OS.kill(_pid)
					pipe = {}
					_pid = -1
		last_ms = Time.get_ticks_msec() - t0
		_mutex.lock()
		_done.append({"cb": job["cb"], "reply": reply})
		_working = false
		_mutex.unlock()
	if not pipe.is_empty():
		(pipe["stdio"] as FileAccess).close()
