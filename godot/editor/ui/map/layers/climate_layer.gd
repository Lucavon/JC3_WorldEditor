class_name ClimateLayer
extends MapLayer
## The climate zones as a translucent picture over the map (docs/work-plans/europe-biomes.md CZ2e): Layers ▾ > Climate zones. It shows the raster the layer's
## `terrain.climate` names (overlay.png, written by tools/re/earth_climate.py build; row 0 = z min, like the map). Off until asked for, and draws nothing on a
## project without climate zones. A click says which zone is there. Nothing here changes the document.

const ALPHA := 0.7

var ctx: EditorContext
var _folder := ""
var _image: Image
var _texture: ImageTexture
var _rect := Rect2()


func _init(p_ctx: EditorContext = null) -> void:
	id = "climate"
	z = 7  # over the backdrop, under the grid and everything placed
	visible = false
	ctx = p_ctx


func toggle_label() -> String:
	return "Climate zones"


## Loads the picture when the project's raster folder changed. False = nothing to draw.
func refresh(doc: Document) -> bool:
	var folder := ClimateZones.folder_of(doc)
	if folder == _folder:
		return _texture != null
	_folder = folder
	_image = null
	_texture = null
	if folder == "" or not FileAccess.file_exists(folder.path_join("meta.json")):
		return false
	var meta = JSON.parse_string(FileAccess.get_file_as_string(folder.path_join("meta.json")))
	if not meta is Dictionary:
		return false
	var im := Image.load_from_file(folder.path_join("overlay.png"))
	if im == null or im.is_empty():
		return false
	_image = im
	_texture = ImageTexture.create_from_image(im)
	_rect = Rect2(float(meta["ox"]), float(meta["oz"]), float(meta["size"]), float(meta["size"]))
	return true


func _doc(map: MapView) -> Document:
	return ctx.doc if ctx != null else map.doc


func draw(map: MapView) -> void:
	if not refresh(_doc(map)):
		return
	var r := Rect2(map.world_to_screen(_rect.position), _rect.size * map.scale_px)
	map.draw_texture_rect(_texture, r, false, Color(1, 1, 1, ALPHA))


## The zone at a world point ("" = outside the raster, or no raster).
func zone_at(w: Vector2) -> String:
	if _image == null or not _rect.has_point(w):
		return ""
	var u := (w - _rect.position) / _rect.size
	var px := Vector2i(clampi(int(u.x * _image.get_width()), 0, _image.get_width() - 1), clampi(int(u.y * _image.get_height()), 0, _image.get_height() - 1))
	var c := _image.get_pixelv(px)
	return ClimateZones.zone_of_colour(c) if c.a >= 0.5 else ""  # the picture is clear over the sea


func describe(map: MapView, screen: Vector2) -> String:
	if not visible or not refresh(_doc(map)):
		return ""
	var zone := zone_at(map.screen_to_world(screen))
	return "Climate here: %s" % str(ClimateZones.LABELS[zone]) if zone != "" else ""
