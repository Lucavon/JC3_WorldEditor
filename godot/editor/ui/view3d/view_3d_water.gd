class_name View3DWater
extends Node3D
## S3D-V: water in the 3D view: the sea (a plane at sea level 1024 that follows the camera) and every water box (WaterCheck.rect at
## WaterCheck.surface: its surface as a translucent quad). Alpha blending only (no screen reads: the compatibility renderer).

const SEA_SIZE := 200000.0

var doc: Document
var _sea: MeshInstance3D
var _bed: MeshInstance3D
const BED_DEPTH := 120.0  ## m under the sea: the floor where no layer has ground
var _boxes: Dictionary = {}  ## id -> MeshInstance3D
var _mat: StandardMaterial3D


func _init() -> void:
	name = "water"
	_mat = StandardMaterial3D.new()
	_mat.albedo_color = GroundColours.WATER
	_mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	_mat.roughness = 0.15
	_mat.metallic_specular = 0.6
	_mat.cull_mode = BaseMaterial3D.CULL_DISABLED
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


func update(eye: Vector3) -> void:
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
	mi.material_override = _mat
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
