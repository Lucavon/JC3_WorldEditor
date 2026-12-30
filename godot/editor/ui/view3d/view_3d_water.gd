class_name View3DWater
extends Node3D
## S3D-V: water in the 3D view: the sea (a plane at sea level 1024 that follows the camera) and every water box (WaterCheck.rect at
## WaterCheck.surface: its surface as a translucent quad). Alpha blending only (no screen reads: the compatibility renderer).
## The selected box has an arrow on its surface (a constant size on the screen) with the level beside it: View3D drags it up and down.

const SEA_SIZE := 200000.0

var doc: Document
var _sea: MeshInstance3D
var _bed: MeshInstance3D
const BED_DEPTH := 120.0  ## m under the sea: the floor where no layer has ground
var _boxes: Dictionary = {}  ## id -> MeshInstance3D
var _mat: StandardMaterial3D
var _picked_mat: StandardMaterial3D
var _handle: Node3D
var _label: Label3D
var _lake: Array = []  # the boxes drawn as selected: the whole lake
var selected := ""  ## the water box that shows the level handle ("" = none)
const ARROW := 0.055  ## the arrow's half height as a share of its distance to the eye


func _init() -> void:
	name = "water"
	_mat = StandardMaterial3D.new()
	_mat.albedo_color = GroundColours.WATER
	_mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	_mat.roughness = 0.15
	_mat.metallic_specular = 0.6
	_mat.cull_mode = BaseMaterial3D.CULL_DISABLED
	_picked_mat = _mat.duplicate()
	_picked_mat.albedo_color = GroundColours.WATER.lightened(0.25)
	_make_handle()
	_sea = MeshInstance3D.new()
	var pm := PlaneMesh.new()
	pm.size = Vector2(SEA_SIZE, SEA_SIZE)
	_sea.mesh = pm
	_sea.material_override = _mat
	_sea.name = "sea"
	_sea.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	add_child(_sea)
	_bed = MeshInstance3D.new()  # the sea floor where no layer has ground: the same look as the layers' own deep bed
	var bm := PlaneMesh.new()
	bm.size = Vector2(SEA_SIZE, SEA_SIZE)
	_bed.mesh = bm
	var bmat := StandardMaterial3D.new()
	bmat.albedo_color = GroundColours.BED.darkened(0.3)
	bmat.roughness = 1.0
	_bed.material_override = bmat
	_bed.name = "sea_bed"
	_bed.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	add_child(_bed)


func setup(p_doc: Document) -> void:
	doc = p_doc


## The arrow: a line with a head at both ends, over everything; its nodes are 1 m, scaled in update().
func _make_handle() -> void:
	_handle = Node3D.new()
	_handle.name = "level_handle"
	_handle.visible = false
	add_child(_handle)
	var m := StandardMaterial3D.new()
	m.albedo_color = BoxHandles.ACTIVE
	m.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	m.no_depth_test = true
	m.render_priority = 10
	for k: Array in [[0.03, 0.03, 1.4, 0.0], [0.0, 0.12, 0.3, 0.85], [0.12, 0.0, 0.3, -0.85]]:  # top radius, bottom radius, height, y
		var c := CylinderMesh.new()
		c.top_radius = k[0]
		c.bottom_radius = k[1]
		c.height = k[2]
		c.radial_segments = 12
		var mi := MeshInstance3D.new()
		mi.mesh = c
		mi.material_override = m
		mi.position.y = k[3]
		mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		_handle.add_child(mi)
	_label = Label3D.new()
	_label.billboard = BaseMaterial3D.BILLBOARD_ENABLED
	_label.no_depth_test = true
	_label.render_priority = 11
	_label.outline_render_priority = 10
	_label.font_size = 64
	_label.outline_size = 20
	_label.pixel_size = 0.006
	_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_LEFT
	_label.offset = Vector2(60, 0)
	_handle.add_child(_label)


## Where the arrow stands: the middle of the box, on the water.
func handle_at() -> Vector3:
	var c := WaterCheck.rect(doc, selected).get_center()
	return Vector3(c.x, WaterCheck.surface(doc, selected), c.y)


## The arrow's half height (m) seen from `eye`.
func arrow(eye: Vector3) -> float:
	return maxf(eye.distance_to(handle_at()) * ARROW, 0.2)


## The only selected entity, when it is a water box, gets the handle.
func set_selected(ids: Array) -> void:
	var id: String = ids[0] if ids.size() == 1 else ""
	selected = id if id != "" and doc.has_entity(id) and doc.get_entity(id).kind == "water_box" else ""  # (a new box may not be drawn yet)
	_handle.visible = selected != ""
	_lake = WaterFit.lake_of(doc, selected) if selected != "" else ids
	for b: String in _boxes:
		(_boxes[b] as MeshInstance3D).material_override = _picked_mat if _lake.has(b) else _mat


## {id, t} of the nearest water box surface a ray meets before max_t, {} = none.
func pick(o: Vector3, d: Vector3, max_t: float) -> Dictionary:
	var best := {}
	for id: String in _boxes:
		var y := WaterCheck.surface(doc, id)
		if absf(d.y) < 1e-6:
			continue
		var t := (y - o.y) / d.y
		var p := o + d * t
		if t > 0.0 and t < max_t and (best.is_empty() or t < float(best["t"])) and WaterCheck.rect(doc, id).has_point(Vector2(p.x, p.z)):
			best = {"id": id, "t": t}
	return best


func update(eye: Vector3) -> void:
	if selected != "" and doc.has_entity(selected):
		_handle.position = handle_at()
		_handle.scale = Vector3.ONE * arrow(eye)
		_label.text = "%.1f m" % (WaterCheck.surface(doc, selected) - HeightField.SEA)
	_sea.position = Vector3(snappedf(eye.x, 1000.0), GroundColours.SEA, snappedf(eye.z, 1000.0))
	_bed.position = _sea.position - Vector3(0, BED_DEPTH, 0)


func rebuild_all() -> void:
	for id in _boxes.keys():
		drop(id)
	for id: String in doc.ids_of_kind("water_box"):
		rebuild(id)


func drop(id: String) -> void:
	if _boxes.has(id):
		(_boxes[id] as Node).queue_free()
		_boxes.erase(id)


func rebuild(id: String) -> void:
	drop(id)
	var e: Entity = doc.get_entity(id)
	if e == null or e.kind != "water_box" or not doc.has_pos(id):
		return
	var r := WaterCheck.rect(doc, id)
	var mi := MeshInstance3D.new()
	var pm := PlaneMesh.new()
	pm.size = r.size
	mi.mesh = pm
	mi.material_override = _picked_mat if _lake.has(id) else _mat
	mi.position = Vector3(r.get_center().x, WaterCheck.surface(doc, id), r.get_center().y)
	mi.set_meta("entity", id)
	mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	add_child(mi)
	_boxes[id] = mi


func ids() -> Array:
	return _boxes.keys()


func set_sea_visible(v: bool) -> void:
	_sea.visible = v
	_bed.visible = v
