class_name View3DObjects
extends Node3D
## S3D-V: the project's placed objects in the 3D view. Each one stands at its world pose (Transforms via Document.world_xf3; a
## ground-relative height is added to the ground: GameFollow.describe says which) as its preview model (the model browser's .glb,
## ModelCatalog.preview_file: loaded once per model, MAX_LOADS_PER_FRAME new ones a frame, then shared) or, without one, a box of
## its preview size or the kind's size (KIND_BOX). Models that no one has looked at yet are made in the background (PreviewMaker) and
## replace their boxes. A building's model is in the frame the build places it by (model_previews.building_parts). Far objects are
## hidden (hide_beyond). The selection gets a wire box in the accent colour.

const KINDS := ["prop", "static", "building", "landmark", "light", "effect", "speaker", "decal", "restart_point", "plant",
	"parked_vehicle", "poi", "cover_point", "people_spot", "road_obstacle"]
const KIND_BOX := {"building": Vector3(30, 12, 30), "landmark": Vector3(20, 20, 20), "static": Vector3(6, 4, 6), "prop": Vector3(2, 2, 2),
	"light": Vector3(0.5, 5, 0.5), "parked_vehicle": Vector3(2, 1.6, 4.5), "plant": Vector3(3, 6, 3), "decal": Vector3(4, 0.2, 4)}
const DEFAULT_BOX := Vector3(1.5, 1.5, 1.5)
const MAX_LOADS_PER_FRAME := 2

var doc: Document
var ground: Callable  ## (Vector2) -> float world height (NAN = unknown)
var hide_beyond := 3000.0
var select_colour := EditorTheme.color("accent")
var _nodes: Dictionary = {}  ## id -> Node3D (a holder: the model or box under it)
var _boxes: Dictionary = {}  ## id -> AABB in the holder's space (pick, frame, the wire box)
var _models: Dictionary = {}  ## model key -> Node3D template (null = no .glb)
var _want_model: Dictionary = {}  ## id -> model key still to load
var _selected: Dictionary = {}
var _wire: Dictionary = {}  ## id -> MeshInstance3D
var maker: PreviewMaker  ## makes the missing models
var _slot_of: Dictionary = {}  ## model key being made -> its slot in `maker`
var _ids_of: Dictionary = {}  ## model key being made -> {id: true}
var _box_mats: Dictionary = {}
var _wire_mat: StandardMaterial3D


func _init() -> void:
	name = "objects"
	maker = PreviewMaker.new()
	maker.mesh = true
	maker.batch = 4  # closing the editor waits for a run
	maker.arrived.connect(_on_made)
	add_child(maker)


func setup(p_doc: Document, p_ground: Callable) -> void:
	doc = p_doc
	ground = p_ground


func is_object(id: String) -> bool:
	var e: Entity = doc.get_entity(id)
	return e != null and e.kind in KINDS and doc.has_pos(id)


func rebuild_all() -> void:
	for id in _nodes.keys():
		drop(id)
	for k: String in KINDS:
		for id: String in doc.ids_of_kind(k):
			rebuild(id)


func drop(id: String) -> void:
	if _nodes.has(id):
		(_nodes[id] as Node).queue_free()
	_nodes.erase(id)
	_boxes.erase(id)
	_wire.erase(id)
	_want_model.erase(id)


func rebuild(id: String) -> void:
	drop(id)
	if not is_object(id):
		return
	var e: Entity = doc.get_entity(id)
	var holder := Node3D.new()
	holder.set_meta("entity", id)
	holder.transform = world_transform(doc, id, ground)
	add_child(holder)
	_nodes[id] = holder
	var key := model_key(e)
	var meta := ModelCatalog.preview_meta(key) if key != "" else {}
	var box := box_of(e, meta)
	_boxes[id] = box
	if key != "" and _models.has(key) and _models[key] != null:
		_attach_model(id, key)
	else:
		_attach_box(id, e.kind)
		if key != "" and not _models.has(key):
			if ModelCatalog.has_mesh(key):
				_want_model[id] = key
			elif not meta.get("status", "") in ModelCatalog.NO_MESH:
				_make(id, key)
	if _selected.has(id):
		_add_wire(id)


## The model of `key` does not exist: have it made; `id` keeps its box until then.
func _make(id: String, key: String) -> void:
	if not _slot_of.has(key):
		_slot_of[key] = _slot_of.size()
		maker.watch(_slot_of[key], key)
		maker.request.call_deferred()  # after the whole rebuild: all missing models at once
	(_ids_of.get_or_add(key, {}) as Dictionary)[id] = true


func _on_made(_slot: int, key: String) -> void:
	for id: String in _ids_of.get(key, {}):
		if _nodes.has(id):
			rebuild(id)
	_ids_of.erase(key)


## The world transform of an entity: position (ground added for ground-relative kinds) and its full rotation. A building stands on its pad
## as the build puts it there: Pad height, else the ground; its own height does not count.
static func world_transform(p_doc: Document, id: String, p_ground: Callable) -> Transform3D:
	var xf: Array = p_doc.world_xf3(id)
	var p: Vector3 = xf[0]
	var e: Entity = p_doc.get_entity(id)
	var pad = e.props.get("pad_y") if e.kind == "building" else null
	if e.kind == "building":
		p.y = 0.0 if pad == null else float(pad)
	var d := GameFollow.describe(p_doc, id)
	if pad == null and not bool(d.get("abs_y", true)):
		var g: float = p_ground.call(Vector2(p.x, p.z)) if p_ground.is_valid() else NAN
		p.y += g if not is_nan(g) else GroundColours.SEA
	var r: Array = xf[1]
	return Transform3D(Basis(r[0], r[1], r[2]), p)


## The preview key of an entity's model ("" = none): its props.asset, a building's unit or selection.
static func model_key(e: Entity) -> String:
	return ModelCatalog.shown_key(e.kind, e.props, str(e.props.get("asset", "")))


## The box an entity is drawn as / picked by (holder space): the preview's bbox, else KIND_BOX standing on its origin.
static func box_of(e: Entity, meta: Dictionary) -> AABB:
	var bb = meta.get("bbox")
	if bb is Array and (bb as Array).size() == 6:
		return AABB(Vector3(bb[0], bb[1], bb[2]), Vector3(bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]))
	var s: Vector3 = KIND_BOX.get(e.kind, DEFAULT_BOX)
	var size = e.props.get("size")
	if size is Array and size.size() >= 2:
		s = Vector3(float(size[0]), s.y, float(size[1]))
	return AABB(Vector3(-s.x * 0.5, 0, -s.z * 0.5), s)


func _attach_box(id: String, kind: String) -> void:
	var box: AABB = _boxes[id]
	var mi := MeshInstance3D.new()
	var bm := BoxMesh.new()
	bm.size = box.size
	mi.mesh = bm
	mi.position = box.get_center()
	if not _box_mats.has(kind):
		var m := StandardMaterial3D.new()
		m.albedo_color = GroundColours.BUILDING if kind in ["building", "landmark", "static"] else GroundColours.PROP
		m.roughness = 0.8
		_box_mats[kind] = m
	mi.material_override = _box_mats[kind]
	mi.name = "box"
	(_nodes[id] as Node3D).add_child(mi)


func _attach_model(id: String, key: String) -> void:
	var holder: Node3D = _nodes[id]
	var b := holder.get_node_or_null("box")
	if b != null:
		b.queue_free()
	var m: Node3D = (_models[key] as Node3D).duplicate()
	m.name = "model"
	holder.add_child(m)


## Per frame: load a few wanted models, hide what is far from the eye.
func update(eye: Vector3) -> void:
	var loads := 0
	for id: String in _want_model.keys():
		if loads >= MAX_LOADS_PER_FRAME:
			break
		var key: String = _want_model[id]
		_want_model.erase(id)
		if not _nodes.has(id):
			continue
		if not _models.has(key):
			_models[key] = _load_glb(ModelCatalog.preview_file(key, ".glb"))
			loads += 1
		if _models[key] != null:
			_attach_model(id, key)
	for id: String in _nodes:
		var n: Node3D = _nodes[id]
		n.visible = n.position.distance_to(eye) < hide_beyond or _selected.has(id)


static func _load_glb(path: String) -> Node3D:
	var gd := GLTFDocument.new()
	var st := GLTFState.new()
	if gd.append_from_file(path, st) != OK:
		return null
	return gd.generate_scene(st) as Node3D


func set_selected(ids: Array) -> void:
	for id: String in _wire.keys():
		if not ids.has(id):
			(_wire[id] as Node).queue_free()
			_wire.erase(id)
	_selected.clear()
	for id: String in ids:
		_selected[id] = true
		if _nodes.has(id) and not _wire.has(id):
			_add_wire(id)


func _add_wire(id: String) -> void:
	if _wire_mat == null:
		_wire_mat = StandardMaterial3D.new()
		_wire_mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
		_wire_mat.no_depth_test = true
		_wire_mat.render_priority = 10
	_wire_mat.albedo_color = select_colour
	var box: AABB = _boxes[id]
	var im := ImmediateMesh.new()
	im.surface_begin(Mesh.PRIMITIVE_LINES, _wire_mat)
	for e in _box_edges(box.grow(0.1)):
		im.surface_add_vertex(e[0])
		im.surface_add_vertex(e[1])
	im.surface_end()
	var mi := MeshInstance3D.new()
	mi.mesh = im
	mi.name = "wire"
	(_nodes[id] as Node3D).add_child(mi)
	_wire[id] = mi


static func _box_edges(b: AABB) -> Array:
	var out := []
	var c := []
	for i in 8:
		c.append(b.get_endpoint(i))
	for pair: Array in [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]]:
		out.append([c[pair[0]], c[pair[1]]])
	return out


func ids() -> Array:
	return _nodes.keys()


func has_model(id: String) -> bool:
	return _nodes.has(id) and (_nodes[id] as Node).get_node_or_null("model") != null


## World box of an entity (frame, tests); empty AABB when not drawn.
func world_box(id: String) -> AABB:
	if not _nodes.has(id):
		return AABB()
	return (_nodes[id] as Node3D).transform * (_boxes[id] as AABB)


## The nearest object whose box the ray hits: {id, t} or {}.
func pick(origin: Vector3, dir: Vector3, max_t: float) -> Dictionary:
	var best := {}
	for id: String in _nodes:
		var n: Node3D = _nodes[id]
		if not n.visible:
			continue
		var inv := n.transform.affine_inverse()
		var o := inv * origin
		var d := (inv.basis * dir)
		var hit = (_boxes[id] as AABB).intersects_ray(o, d)
		if hit == null:
			continue
		var t := origin.distance_to(n.transform * (hit as Vector3))
		if t < max_t and (best.is_empty() or t < float(best["t"])):
			best = {"id": id, "t": t}
	return best
