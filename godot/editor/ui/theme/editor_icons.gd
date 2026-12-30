class_name EditorIcons
extends RefCounted
## UI-0: the editor's one icon set (docs/work-plans/ui-redesign.md §10). Ids are ours ("save", "terrain_flatten"); MAP says which SVG
## draws each: Godot's editor icons (`icons/godot/`, MIT, see icons/README.md) or our own (`icons/own/`). The folder has a .gdignore,
## so the SVG text is read and rasterised here at the size a control asks for, times the Interface scale (crisp at 150 %, the
## texture keeps the logical size), and tinted by replacing the icons' base colour #e0e0e0 with the wanted colour.
##   EditorIcons.icon("save")                       18 px, theme text colour
##   EditorIcons.icon("warning", 15, EditorTheme.color("warn"))

const DIR := "res://ui/theme/icons/"
const BASE_FILL := "#e0e0e0"
const SIZE := 18  ## toolbar / palette / header icons
const SIZE_SMALL := 15  ## trees, menus, list rows

## id -> "godot/<Name>" or "own/<name>" (no extension).
const MAP := {
	# file / edit
	"save": "godot/Save", "undo": "godot/UndoRedo", "redo": "godot/Redo", "copy": "godot/ActionCopy", "paste": "godot/ActionPaste",
	"duplicate": "godot/Duplicate", "delete": "godot/Remove", "group": "godot/Group", "ungroup": "godot/Ungroup", "history": "godot/History",
	"search": "godot/Search", "close": "godot/Close", "menu": "godot/GuiTabMenuHl", "more": "own/more", "add": "godot/Add",
	"folder": "godot/Folder", "file": "godot/File", "reload": "godot/Reload", "edit": "godot/Edit", "rename": "godot/Rename",
	"settings": "godot/Tools", "help": "godot/Help", "info": "godot/NodeInfo", "external": "godot/ExternalLink", "keyboard": "godot/Keyboard",
	"favourite": "godot/Favorites", "not_favourite": "godot/NonFavorite", "lock": "godot/Lock", "unlock": "godot/Unlock",
	"visible": "godot/GuiVisibilityVisible", "hidden": "godot/GuiVisibilityHidden", "pin": "godot/Pin",
	"arrow_down": "godot/GuiDropdown", "arrow_right": "godot/GuiTreeArrowRight", "arrow_left": "godot/ArrowLeft", "back": "godot/Back",
	"collapse": "godot/Collapse", "expand": "godot/ExpandTree", "panel_left": "godot/Panels2", "panels": "godot/Panels3", "outliner": "own/outliner", "sev_error": "own/sev_error", "sev_warning": "own/sev_warning", "sev_info": "own/sev_info",
	# messages
	"warning": "godot/StatusWarning", "error": "godot/StatusError", "success": "godot/StatusSuccess", "notification": "godot/Notification",
	"output": "godot/Output", "problems": "godot/ErrorWarning",
	# game
	"play": "godot/Play", "stop": "godot/Stop", "pause": "godot/Pause", "restart": "godot/Reload", "game": "godot/Game", "build": "godot/Bake",
	"rico": "own/rico", "level_design": "own/level_design", "live": "own/live", "game_camera": "own/game_camera", "drive": "own/drive",
	"pick_game": "own/pick_game", "sculpt3d": "own/sculpt3d",
	# map / view
	"snap": "godot/Snap", "grid": "godot/Grid", "layers": "own/layers", "frame_selection": "own/frame_selection", "fit_world": "own/fit_world",
	"compass": "own/compass", "zoom_in": "godot/ZoomMore", "zoom_out": "godot/ZoomLess", "ruler": "godot/Ruler", "map": "godot/WorldEnvironment",
	"view_3d": "own/view_3d",  # S3D-V: the 3D view
	# modes and tools
	"mode_objects": "own/mode_objects", "mode_terrain": "own/mode_terrain", "mode_paint": "own/mode_paint", "mode_scatter": "own/mode_scatter",
	"tool_select": "godot/ToolSelect", "tool_move": "godot/ToolMove", "tool_rotate": "godot/ToolRotate", "tool_scale": "godot/ToolScale",
	"tool_place": "own/tool_place", "tool_draw": "own/tool_draw", "tool_bridge": "own/tool_bridge", "tool_water": "own/tool_water",
	"terrain_raise": "own/terrain_raise", "terrain_smooth": "own/terrain_smooth", "terrain_flatten": "own/terrain_flatten",
	"terrain_noise": "own/terrain_noise", "terrain_ramp": "own/terrain_ramp", "terrain_stamp": "own/terrain_stamp",
	"paint": "godot/Paint", "paint_smooth": "own/paint_smooth", "erase": "godot/Eraser", "pick_color": "godot/ColorPick",
	"eyedropper": "godot/ColorPick", "brush": "godot/Paint", "curve": "godot/Curve",
	# kinds (UI-6 / UI-7: the Assets kind list and the Outliner; Godot's class icons are coloured on purpose: they tell kinds apart)
	"k_prop": "godot/RigidBody3D", "k_chaos_object": "own/chaos", "k_static": "godot/StaticBody3D", "k_building": "godot/MeshInstance3D", "k_plant": "godot/MultiMeshInstance3D",
	"k_light": "godot/OmniLight3D", "k_decal": "godot/Decal", "k_effect": "godot/GPUParticles3D", "k_speaker": "godot/AudioStreamPlayer3D",
	"k_ao_volume": "godot/FogVolume", "k_occluder": "godot/OccluderInstance3D", "k_road": "godot/Path3D", "k_rail": "godot/Curve3D",
	"k_sea_lane": "godot/NavigationLink3D", "k_river": "godot/Line2D", "k_patrol_path": "godot/NavigationAgent3D", "k_air_spline": "godot/Camera3D",
	"k_region": "godot/Polygon2D", "k_province": "godot/CollisionPolygon3D", "k_settlement": "godot/NavigationRegion3D", "k_water_box": "godot/BoxMesh",
	"k_water_area": "godot/PlaneMesh", "k_audio_zone": "godot/Area3D", "k_detail_zone": "godot/ReflectionProbe", "k_pad": "godot/TileMap",
	"k_restart_point": "godot/Marker3D", "k_traffic_zone": "godot/NavigationObstacle3D", "k_road_obstacle": "godot/PrismMesh",
	"k_traffic_rule": "godot/Signals", "k_landmark": "godot/Label3D", "k_group": "godot/Group", "k_prefab": "godot/PackedScene", "k_parked_vehicle": "godot/VehicleBody3D",
	"k_parking_lot": "godot/MeshLibrary", "k_people_spot": "godot/CharacterBody3D", "k_cover_point": "godot/ShapeCast3D", "k_poi": "godot/Sprite3D",
	"k_bridge": "own/tool_bridge", "k_layer": "own/layers", "k_paint_layer": "godot/Paint", "k_edit": "godot/Edit", "k_entity": "godot/Node3D",
}


## The icon id of an entity kind (the Assets kind list, the Outliner); "k_entity" for kinds without their own.
static func kind_icon(kind: String) -> String:
	return "k_" + kind if MAP.has("k_" + kind) else "k_entity"

static var _cache: Dictionary = {}  # "id|px|rgba" -> [ImageTexture, id, px, colour]
static var _svg: Dictionary = {}  # file -> SVG text
static var scale := 1.0  ## the main window's Interface scale (EditorTheme sets it with set_scale); icons are rasterised at px * scale


static func has(id: String) -> bool:
	return MAP.has(id)


## The icon `id` at `px` logical pixels in `tint` (default: the theme's text colour). An unknown id gives a magenta square and an
## error, so a typo is seen at once.
static func icon(id: String, px: int = SIZE, tint: Color = Color(0, 0, 0, 0)) -> Texture2D:
	var col: Color = EditorTheme.color("text") if tint.a == 0.0 else tint
	var key := "%s|%d|%s" % [id, px, col.to_html(true)]
	if not _cache.has(key):
		_cache[key] = [_put(ImageTexture.new(), id, px, col), id, px, col]
	return _cache[key][0]


## The Interface scale changed (the preference, or the window is on another monitor): every icon in use is drawn again at the new size into
## the texture its control already has.
static func set_scale(p_scale: float) -> void:
	if is_equal_approx(p_scale, scale):
		return
	scale = p_scale
	for e: Array in _cache.values():
		_put(e[0], e[1], e[2], e[3])


## Draws the icon into `tex`, which keeps its logical size `px`.
static func _put(tex: ImageTexture, id: String, px: int, col: Color) -> ImageTexture:
	tex.set_image(rasterise(id, px, col))
	tex.set_size_override(Vector2i(px, px))
	return tex


## The icon's picture at the scale in force.
static func rasterise(id: String, px: int, col: Color) -> Image:
	var text := svg_text(id)
	var img := Image.new()
	var ok := false
	if text != "":
		text = text.replace(BASE_FILL, "#" + col.to_html(false)).replace("#fff\"", "#" + col.to_html(false) + "\"")
		var sc: float = float(px) * maxf(scale, 0.5) / 16.0
		ok = img.load_svg_from_string(text, sc) == OK
	if not ok:
		push_error("EditorIcons: no icon '%s'" % id)
		img = Image.create(px, px, false, Image.FORMAT_RGBA8)
		img.fill(Color(1, 0, 1))
	return img


## The SVG source of an icon ("" when the id or its file is missing).
static func svg_text(id: String) -> String:
	if not MAP.has(id):
		return ""
	var file: String = DIR + str(MAP[id]) + ".svg"
	if not _svg.has(file):
		var f := FileAccess.open(file, FileAccess.READ)
		_svg[file] = f.get_as_text() if f != null else ""
	return _svg[file]


## Drops every rasterised icon; controls ask again.
static func clear_cache() -> void:
	_cache.clear()


## Lets go of the static caches (EditorTeardown: textures in static vars crashed the engine at exit).
static func release() -> void:
	_cache.clear()
	_svg.clear()
