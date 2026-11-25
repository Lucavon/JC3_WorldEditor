class_name ModelThumbBatch
extends RefCounted
## Gap 7 of build/reports/stamp-gap-research.md: Tools > Make all thumbnails. The handbook sent the user to `python tools/editor/model_previews.py batch` for every model's
## preview at once; this runs the same command as a job with a progress card (about a minute, below-normal work is the tool's own `--jobs`), on a thread, and says what came
## out. The single-model thumbnails of the browser already work in the background; this is the "all of them" button. Needs the model catalogue (Make the model catalogue).

var messages: Messages
var running := false
var last: Dictionary = {}  ## {ok, code, text}: the last run
var _thread: Thread
var _job := 0
var python_args_override: Array = []  ## suites: a command instead of the real batch


static func script_path() -> String:
	return Paths.workspace().path_join("tools/editor/model_previews.py")


## The arguments of the batch command (after the interpreter).
static func args(jobs := 0, force := false) -> Array:
	var a: Array = ["-X", "utf8", script_path(), "batch"]
	if jobs > 0:
		a.append_array(["--jobs", str(jobs)])
	if force:
		a.append("--force")
	return a


## "" when the batch can start, else why not.
func unavailable() -> String:
	if running:
		return "Thumbnails are being made already"
	if not ModelCatalog.available():
		return "Make the model catalogue first (Tools > Make the model catalogue)"
	return ""


## Starts the job on a thread; `on_done` (Callable(result)) runs on the main thread when it ends. False when it cannot start.
func start(p_messages: Messages, on_done: Callable = Callable()) -> bool:
	if unavailable() != "" and python_args_override.is_empty():
		return false
	if running:
		return false
	messages = p_messages
	running = true
	if messages != null:
		_job = messages.begin_job("Make all thumbnails", {"output": false, "step": "rendering a preview of every vanilla model (about a minute)"})
	_thread = Thread.new()
	var a: Array = python_args_override if not python_args_override.is_empty() else args()
	_thread.start(func() -> void:
		var out: Array = []
		var code := OS.execute(Paths.python(), a, out, true)
		_finished.call_deferred({"ok": code == 0, "code": code, "text": "".join(PackedStringArray(out.map(func(x) -> String: return str(x)))).strip_edges()}, on_done))
	return true


func _finished(res: Dictionary, on_done: Callable) -> void:
	if _thread != null:
		_thread.wait_to_finish()
		_thread = null
	running = false
	last = res
	ModelThumbs.clear_icons()  # the browser shows the new pictures on its next look
	if messages != null and _job != 0:
		var tail := str(res["text"]).get_slice("\n", maxi(str(res["text"]).count("\n"), 0)).left(120)
		if bool(res["ok"]):
			messages.end_job(_job, Messages.SUCCESS, "All thumbnails are made" + ((": " + tail) if tail != "" else ""))
		else:
			messages.end_job(_job, Messages.ERROR, "The thumbnail batch failed (exit %d): %s" % [int(res["code"]), tail])
		_job = 0
	if on_done.is_valid():
		on_done.call(res)
