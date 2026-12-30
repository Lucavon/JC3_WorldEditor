class_name ModelPreview
extends VBoxContainer
## The model browser's preview of the selected entry (U2): the model's finest LOD in 3D (a .glb made by
## tools/editor/model_previews.py: drag to turn it, wheel to zoom), its size in metres and what the preview shows (blocks not
## decoded, bounding-box fallback, the children a vanilla prop template brings). Until the .glb exists (made in a background
## thread on first selection, ~1 s) and for kinds without a mesh (decal texture, fallback sketch) the thumbnail is shown.

const VIEW_H := 220
const CHILDREN_V := 2  # model_previews.CHILDREN_V: the meta's children count is current

var title: Label
var info: Label
var view_box: SubViewportContainer
var viewport: SubViewport
var camera: Camera3D
var pivot: Node3D
var ground: MeshInstance3D  ## under a building: hides what the game has below the ground (foundations, downpipes)
var still: TextureRect
var stack: Control
var key := ""
var meta: Dictionary = {}
var yaw := -45.0
var pitch := 22.0
var radius := 1.0
var dist_scale := 1.0
var _model: Node3D
var _centre := Vector3.ZERO
var _thread: Thread
var _want := ""          # key whose 3D mesh the thread should make next
var _want_children := false


func _init() -> void:
	title = Label.new()
	title.clip_text = true
	title.add_theme_font_size_override("font_size", 12)
	add_child(title)
	stack = Control.new()
	stack.custom_minimum_size = Vector2(0, VIEW_H)
	stack.clip_contents = true
	add_child(stack)
	view_box = SubViewportContainer.new()
	view_box.stretch = true
	view_box.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	view_box.tooltip_text = "Drag: turn the model. Wheel: zoom. Double click: reset the view."
	view_box.gui_input.connect(_on_input)
	stack.add_child(view_box)
	viewport = SubViewport.new()
	viewport.own_world_3d = true
	viewport.msaa_3d = Viewport.MSAA_4X
	viewport.render_target_update_mode = SubViewport.UPDATE_WHEN_VISIBLE
	view_box.add_child(viewport)
	var env := WorldEnvironment.new()
	var e := Environment.new()
	e.background_mode = Environment.BG_COLOR
	e.background_color = Color(0.17, 0.18, 0.21)
	e.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	e.ambient_light_color = Color(0.62, 0.64, 0.7)
	e.ambient_light_energy = 0.9
	e.tonemap_mode = Environment.TONE_MAPPER_FILMIC
	env.environment = e
	viewport.add_child(env)
	var sun := DirectionalLight3D.new()
	sun.rotation_degrees = Vector3(-50, -35, 0)
	sun.light_energy = 1.1
	viewport.add_child(sun)
	pivot = Node3D.new()
	viewport.add_child(pivot)
	ground = MeshInstance3D.new()
	var disc := CylinderMesh.new()
	disc.top_radius = 1.0
	disc.bottom_radius = 1.0
	disc.height = 0.0001
	disc.cap_bottom = false  # seen from below, the foundations show
	ground.mesh = disc
	var gm := StandardMaterial3D.new()
	gm.albedo_color = Color(0.3, 0.32, 0.28)
	gm.roughness = 1.0
	ground.material_override = gm
	ground.visible = false
	viewport.add_child(ground)
	camera = Camera3D.new()
	camera.fov = 35.0
	camera.current = true
	viewport.add_child(camera)
	still = TextureRect.new()
	still.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	still.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	still.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
	still.texture_filter = CanvasItem.TEXTURE_FILTER_LINEAR
	still.mouse_filter = Control.MOUSE_FILTER_IGNORE
	stack.add_child(still)
	info = Label.new()
	info.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	info.add_theme_font_size_override("font_size", EditorTheme.FONT_MIN)
	add_child(info)
	clear()


## Height of the 3D view (the browser's own window uses a taller one).
func set_view_height(h: int) -> void:
	stack.custom_minimum_size.y = h


func clear() -> void:
	key = ""
	meta = {}
	title.text = ""
	info.text = "Pick an entry to see it here."
	still.texture = null
	_set_model(null)
	visible = false


## Shows a browser entry. `children`: also ask for the vanilla template's children (prop entries with vanilla uses).
func show_entry(p_key: String, label: String, children: bool = false) -> void:
	visible = p_key != ""
	if p_key == "":
		return
	if p_key != key:
		key = p_key
		_set_model(null)
		yaw = -45.0
		pitch = 22.0
		dist_scale = 1.0
	title.text = label
	meta = ModelCatalog.preview_meta(key)
	_show_still()
	_update_info()
	var glb := ModelCatalog.preview_file(key, ".glb")
	var st := str(meta.get("status", ""))
	var need_glb := not FileAccess.file_exists(glb) and not st in ModelCatalog.NO_MESH
	var need_children := children and int(meta.get("children_v", 0)) != CHILDREN_V and st != "failed"
	if FileAccess.file_exists(glb):
		_load_glb(glb)
	if need_glb or need_children or meta.is_empty():
		_request(key, children)


## S3D-X: shows a .glb file as it is (the import dialog's mesh), without a cache key.
func show_glb(path: String, label: String) -> void:
	visible = true
	key = "glb:" + path
	meta = {}
	_set_model(null)
	yaw = -45.0
	pitch = 22.0
	dist_scale = 1.0
	title.text = label
	info.text = ""
	still.texture = null
	_load_glb(path)
	info.text = ""  # the caller says what the mesh is (size, triangles); this preview has no catalogue meta


func _show_still() -> void:
	var png := ModelCatalog.preview_file(key, ".png")
	still.texture = ModelBrowser.load_png(png) if FileAccess.file_exists(png) else null
	still.visible = _model == null


func _update_info() -> void:
	var parts: PackedStringArray = []
	var d := ModelCatalog.dims_text(meta)
	if d != "":
		parts.append(d)
	if int(meta.get("tris", 0)) > 0:
		parts.append("%d triangles" % int(meta["tris"]))
	if int(meta.get("instances", 0)) > 0:
		parts.append("%d pieces" % int(meta["instances"]))
	var n := int(meta.get("children", 0)) if int(meta.get("children_v", 0)) == CHILDREN_V else 0
	if n > 0:
		var cls: PackedStringArray = []
		var c: Dictionary = meta.get("classes", {})
		for k in c:
			cls.append("%s %d" % [str(k).trim_prefix("C"), int(c[k])])
		parts.append("+%d children (%s): the prefab places them too, not shown here" % [n, ", ".join(cls)])
	match str(meta.get("status", "")):
		"":
			parts.append("making the preview ...")
		"partial":
			parts.append("partial preview: " + str(meta.get("reason", "")).left(160))
		"fallback":
			parts.append("no mesh preview (bounding box only): " + str(meta.get("reason", "")).left(160))
		"failed":
			parts.append("no preview: " + str(meta.get("reason", "")).left(160))
	if _model == null and str(meta.get("status", "")) in ["ok", "partial"]:
		parts.append("loading 3D ...")
	info.text = "\n".join(parts)


func _request(k: String, children: bool) -> void:
	_want = k
	_want_children = children
	if _thread == null:
		_start()


func _start() -> void:
	var k := _want
	var ch := _want_children
	_want = ""
	_thread = Thread.new()
	_thread.start(func() -> void:
		ModelCatalog.make_preview(k, ch)
		_made.call_deferred(k))


func _made(k: String) -> void:
	_thread.wait_to_finish()
	_thread = null
	if k == key:
		meta = ModelCatalog.preview_meta(key)
		var glb := ModelCatalog.preview_file(key, ".glb")
		if _model == null and FileAccess.file_exists(glb):
			_load_glb(glb)
		_show_still()
		_update_info()
		made.emit(k)
	if _want != "" and _want != k:
		_start()
	else:
		_want = ""


signal made(k: String)


## True once the 3D model of the shown key is loaded.
func has_model() -> bool:
	return _model != null


func busy() -> bool:
	return _thread != null


func _load_glb(path: String) -> void:
	var doc := GLTFDocument.new()
	var state := GLTFState.new()
	if doc.append_from_file(path, state) != OK:
		push_warning("model preview: cannot read " + path)
		return
	var scene := doc.generate_scene(state)
	if scene == null:
		return
	_set_model(scene as Node3D)
	var bb = meta.get("bbox")
	var aabb := AABB()
	if bb is Array and (bb as Array).size() == 6:
		aabb = AABB(Vector3(bb[0], bb[1], bb[2]), Vector3(bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]))
	else:
		aabb = _aabb_of(_model)
	_centre = aabb.get_center()
	radius = maxf(aabb.size.length() * 0.5, 0.05)
	ground.visible = key.begins_with(ModelCatalog.HOUSE)
	ground.scale = Vector3.ONE * radius * 4.0
	_place_camera()
	still.visible = false
	_update_info()


func _set_model(n: Node3D) -> void:
	if _model != null:
		_model.queue_free()
	_model = n
	if n != null:
		pivot.add_child(n)


static func _aabb_of(n: Node) -> AABB:
	var out := AABB()
	var first := true
	for c in n.find_children("*", "MeshInstance3D", true, false):
		var mi := c as MeshInstance3D
		var b := mi.global_transform * mi.get_aabb() if mi.is_inside_tree() else mi.transform * mi.get_aabb()
		out = b if first else out.merge(b)
		first = false
	return out


func _place_camera() -> void:
	var d := radius / sin(deg_to_rad(camera.fov * 0.5)) * 1.05 * dist_scale
	var dir := Vector3(0, 0, 1).rotated(Vector3.RIGHT, -deg_to_rad(pitch)).rotated(Vector3.UP, deg_to_rad(yaw))
	camera.position = _centre + dir * d
	camera.near = maxf(d * 0.01, 0.01)
	camera.far = d * 10.0 + radius * 4.0
	camera.look_at(_centre, Vector3.UP)


func _on_input(ev: InputEvent) -> void:
	if _model == null:
		return
	if ev is InputEventMouseMotion and (ev as InputEventMouseMotion).button_mask & MOUSE_BUTTON_MASK_LEFT:
		var r := (ev as InputEventMouseMotion).relative
		yaw -= r.x * 0.5
		pitch = clampf(pitch + r.y * 0.4, -85.0, 85.0)
		_place_camera()
		view_box.accept_event()
	elif ev is InputEventMouseButton and (ev as InputEventMouseButton).pressed:
		var b := ev as InputEventMouseButton
		if b.button_index == MOUSE_BUTTON_WHEEL_UP:
			dist_scale = maxf(dist_scale / 1.15, 0.2)
		elif b.button_index == MOUSE_BUTTON_WHEEL_DOWN:
			dist_scale = minf(dist_scale * 1.15, 5.0)
		elif b.button_index == MOUSE_BUTTON_LEFT and b.double_click:
			yaw = -45.0
			pitch = 22.0
			dist_scale = 1.0
		else:
			return
		_place_camera()
		view_box.accept_event()


func _exit_tree() -> void:
	if _thread != null:
		_thread.wait_to_finish()
		_thread = null
