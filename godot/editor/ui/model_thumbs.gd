class_name ModelThumbs
extends Node
## The model browser's thumbnails (U2): the icon cache (one texture per png, a grey placeholder frame) and the background job
## that makes missing thumbnails (ModelCatalog.make_thumbs on a thread, THUMB_BATCH at a time, top of the list first; a key
## that already failed once is not asked again). The browser tells it which list rows wait for which preview key (`watch`) and
## gets `icon_ready(row, texture)` as they arrive. Split out of model_browser.gd (FO review).

signal icon_ready(row: int, texture: Texture2D)

const ICON := 48
const THUMB_BATCH := 80  # thumbnails per background run (the first missing ones of the list, top first)

static var _icons: Dictionary = {}  # png path -> Texture2D
static var _placeholder: Texture2D

var _waiting: Dictionary = {}  # list row -> preview key whose thumbnail is not there yet
var _tried: Dictionary = {}  # keys a background run already asked for (no retry loop when python fails)
var _thread: Thread
var _poll: Timer


func _init() -> void:
	name = "ModelThumbs"
	_poll = Timer.new()
	_poll.wait_time = 0.4
	_poll.timeout.connect(poll)
	add_child(_poll)


## Forgets the cached thumbnails (EditorTeardown: a Texture in a static var can crash the engine at exit).
static func clear_icons() -> void:
	_icons.clear()
	_placeholder = null


## A thumbnail as a texture (cached per file).
static func load_png(path: String) -> Texture2D:
	if _icons.has(path):
		return _icons[path]
	var img := Image.load_from_file(path)
	if img == null or img.is_empty():
		return placeholder()
	var t := ImageTexture.create_from_image(img)
	if _icons.size() > 4000:
		_icons.clear()
	_icons[path] = t
	return t


## The icon of an entry whose thumbnail is still being made: a grey frame.
static func placeholder() -> Texture2D:
	if _placeholder == null:
		var img := Image.create(ICON, ICON, false, Image.FORMAT_RGBA8)
		img.fill(Color(0, 0, 0, 0))
		for k in range(4, ICON - 4):
			for p: Vector2i in [Vector2i(k, 4), Vector2i(k, ICON - 5), Vector2i(4, k), Vector2i(ICON - 5, k)]:
				img.set_pixelv(p, Color(0.5, 0.5, 0.5, 0.6))
		_placeholder = ImageTexture.create_from_image(img)
	return _placeholder


## The list was rebuilt: nothing waits any more.
func clear() -> void:
	_waiting.clear()


## Row `row` shows the placeholder until the thumbnail of `key` exists.
func watch(row: int, key: String) -> void:
	_waiting[row] = key


func busy() -> bool:
	return _thread != null


func waiting() -> int:
	return _waiting.size()


## Starts a background run for the first THUMB_BATCH waiting keys not tried yet (and polls for arrivals).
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
			if keys.size() >= THUMB_BATCH:
				break
	if keys.is_empty():
		return
	for k in keys:
		_tried[k] = true
	_thread = Thread.new()
	_thread.start(func() -> void:
		ModelCatalog.make_thumbs(keys)
		_done.call_deferred())


func _done() -> void:
	if _thread == null:  # closed while the thread ran: _exit_tree has waited for it
		return
	_thread.wait_to_finish()
	_thread = null
	poll()
	request()


## Hands every thumbnail that exists now to its row (icon_ready).
func poll() -> void:
	for i in _waiting.keys():
		var k: String = _waiting[i]
		if ModelCatalog.has_thumb(k):
			icon_ready.emit(i, load_png(ModelCatalog.preview_file(k, ".png")))
			_waiting.erase(i)
	if _waiting.is_empty() or (_thread == null and _waiting.values().all(func(k): return _tried.has(k))):
		_poll.stop()


func _exit_tree() -> void:
	if _thread != null:
		_thread.wait_to_finish()
		_thread = null
