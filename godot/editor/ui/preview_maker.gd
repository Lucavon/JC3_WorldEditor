class_name PreviewMaker
extends Node
## The background job that makes missing model previews (ModelCatalog.make_thumbs on a thread, `batch` at a time, lowest slot first; a key
## that was asked for once is not asked again). Its owner says which slot waits for which preview key (`watch`) and hears `arrived(slot, key)`
## when it is there. ModelThumbs: the browser's rows and their pictures; View3DObjects: the 3D view's models (`mesh`).

signal arrived(slot: int, key: String)

var batch := 80  ## previews per background run
var mesh := false  ## wait for the 3D mesh (.glb) too, not only the thumbnail
var _waiting: Dictionary = {}  # slot -> preview key that is not there yet
var _tried: Dictionary = {}  # keys a background run already asked for (no retry loop when python fails)
var _thread: Thread
var _poll: Timer


func _init() -> void:
	_poll = Timer.new()
	_poll.wait_time = 0.4
	_poll.timeout.connect(poll)
	add_child(_poll)


## True when nothing is left to make for a key: its thumbnail exists and, with `mesh`, its .glb (or its preview has none).
func have(key: String) -> bool:
	if not mesh:
		return ModelCatalog.has_thumb(key)
	return ModelCatalog.has_mesh(key) or ModelCatalog.preview_meta(key).get("status", "") in ModelCatalog.NO_MESH


## Nothing waits any more.
func clear() -> void:
	_waiting.clear()


## `slot` waits for the preview of `key`.
func watch(slot: int, key: String) -> void:
	_waiting[slot] = key


func busy() -> bool:
	return _thread != null


func waiting() -> int:
	return _waiting.size()


## Starts a background run for the first `batch` waiting keys not tried yet (and polls for arrivals).
func request() -> void:
	if _waiting.is_empty():
		_poll.stop()
		return
	if is_inside_tree():
		_poll.start()
	if _thread != null:
		return
	var idx := _waiting.keys()
	idx.sort()
	var keys: Array = []
	for i in idx:
		var k: String = _waiting[i]
		if not _tried.has(k) and not keys.has(k):
			keys.append(k)
			if keys.size() >= batch:
				break
	if keys.is_empty():
		return
	for k in keys:
		_tried[k] = true
	var with_mesh := mesh
	_thread = Thread.new()
	_thread.start(func() -> void:
		ModelCatalog.make_thumbs(keys, 4, with_mesh)
		_done.call_deferred())


func _done() -> void:
	if _thread == null:  # closed while the thread ran: _exit_tree has waited for it
		return
	_thread.wait_to_finish()
	_thread = null
	poll()
	request()


## Says which previews exist now (arrived).
func poll() -> void:
	var there := {}  # key -> bool: many slots wait for one key
	for i in _waiting.keys():
		var k: String = _waiting[i]
		if not there.has(k):
			there[k] = have(k)
		if there[k]:
			_waiting.erase(i)
			arrived.emit(i, k)
	if _waiting.is_empty() or (_thread == null and _waiting.values().all(func(k): return _tried.has(k))):
		_poll.stop()


func _exit_tree() -> void:
	if _thread != null:
		_thread.wait_to_finish()
		_thread = null
