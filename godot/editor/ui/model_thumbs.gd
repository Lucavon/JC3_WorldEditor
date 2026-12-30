class_name ModelThumbs
extends PreviewMaker
## The model browser's thumbnails (U2): the icon cache (one texture per png, a grey placeholder frame) and the background job that makes
## missing ones (PreviewMaker). The browser tells it which list rows wait for which preview key (`watch`) and gets
## `icon_ready(row, texture)` as they arrive.

signal icon_ready(row: int, texture: Texture2D)

const ICON := 48

static var _icons: Dictionary = {}  # png path -> Texture2D
static var _placeholder: Texture2D


func _init() -> void:
	super()
	name = "ModelThumbs"
	arrived.connect(func(row: int, key: String) -> void: icon_ready.emit(row, load_png(ModelCatalog.preview_file(key, ".png"))))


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
