class_name View3DSculpt
extends Node3D
## S3D-V: the 3-D sculpt surface (tunnels, caves, overhangs) in the 3D view. Per island layer with strokes (the document's Sculpt3dStore,
## unsaved strokes included) it runs tools/editor/view3d_sculpt.py on a thread: the sculpt kernel replays the log over the build's
## ground and meshes each 512 m patch that has sculpted 32 m chunk columns with the build's own mesher (the one mesher: the game's live
## preview and the bake use it too). Such a patch is the whole ground there, so all its columns are cut out of the 3D view's ground tiles
## (View3DTerrain.set_holes) and the patch is drawn instead, coloured like the ground (GroundColours by height and normal: overhang
## undersides are rock).
## A new stroke, an undo or a new build starts the next run (one at a time, the newest log wins). Without a build: nothing (the bar says so).

const CHECK_MS := 500  ## how often the logs are compared with what was meshed
const SCRIPT := "tools/editor/view3d_sculpt.py"

var ctx: EditorContext
var terrain: View3DTerrain
var out_root := ""  ## where the runs write (default: user data); tests point it at build/s3dv_test
var runs := 0  ## finished runs (tests)
var last_error := ""
var chunk_count := 0
var _material: StandardMaterial3D
var _done_key: Dictionary = {}  ## layer -> key of what is drawn
var _thread: Thread
var _running := ""  ## layer being meshed ("" = none)
var _running_key := ""
var _check_ms := -CHECK_MS
var _meshes: Dictionary = {}  ## layer -> Array[MeshInstance3D]
var _holes: Dictionary = {}  ## layer -> {Vector2i: true}


func _init() -> void:
	name = "sculpt"
	_material = StandardMaterial3D.new()
	_material.vertex_color_use_as_albedo = true
	_material.roughness = 1.0
	_material.cull_mode = BaseMaterial3D.CULL_DISABLED  # inside a bore and under an overhang both sides are seen


func setup(p_ctx: EditorContext) -> void:
	ctx = p_ctx
	if out_root == "":
		out_root = OS.get_user_data_dir().path_join("view3d_sculpt")


func _exit_tree() -> void:
	if _thread != null and _thread.is_started():
		_thread.wait_to_finish()


## The ground files changed (a new build): mesh everything again.
func ground_changed() -> void:
	_done_key.clear()
	_check_ms = -CHECK_MS


func busy() -> bool:
	return _running != ""


func update(_eye: Vector3) -> void:
	var now := Time.get_ticks_msec()
	if _running != "" or now - _check_ms < CHECK_MS:
		return
	_check_ms = now
	var doc := ctx.doc
	var build := str(ctx.project.get("build", ""))
	var src := Sculpt3dGround.source_of(build)
	for l: String in doc.ids_of_kind("layer"):
		if not Placement.is_island(doc, l):
			continue
		var st: Sculpt3dStore = doc.sculpt3d.get(l)
		var text := Sculpt3dStore.text_of(st.records) if st != null else ""
		var key := "%s|%d|%s" % [src, FileAccess.get_modified_time(src) if src != "" else 0, text.md5_text()]
		if text.strip_edges() == "" or src == "":
			if _done_key.get(l, "") != "":
				_clear(l)
			_done_key[l] = ""
			if text.strip_edges() != "" and src == "":
				last_error = "3D sculpt: build the project once to see it in 3D"
			continue
		if _done_key.get(l, "") == key:
			continue
		var e: Entity = doc.get_entity(l)
		var cell: Dictionary = Sculpt3dGround.cell_of(Document.xz(e.props.get("origin", [0, 0])), WorldBounds.of_doc(doc).rect.position)
		if not bool(cell["ok"]):
			_done_key[l] = key
			last_error = "3D sculpt: the layer's origin is not on the 4,096 m grid"
			continue
		var dir := out_root.path_join(l)
		DirAccess.make_dir_recursive_absolute(dir)
		var log_path := dir.path_join("strokes.jsonl")
		var f := FileAccess.open(log_path, FileAccess.WRITE)
		if f == null:
			last_error = "3D sculpt: cannot write %s" % log_path
			continue
		f.store_string(text)
		f.close()
		_running = l
		_running_key = key
		var c: Vector2i = cell["cell"]
		_thread = Thread.new()
		_thread.start(_run.bind([log_path, "--build", build, "--heightmap", src, "--cell", str(c.x), str(c.y), "--out", dir.path_join("mesh")]))
		return


func _run(args: Array) -> void:
	var script := Paths.workspace().path_join(SCRIPT)
	var output: Array = []
	var code := OS.execute(Paths.python(), ["-X", "utf8", "-E", script] + args, output, true)
	_finished.call_deferred(code, str(output[0]) if not output.is_empty() else "")


func _finished(code: int, text: String) -> void:
	if _thread != null:
		_thread.wait_to_finish()
		_thread = null
	var l := _running
	_running = ""
	runs += 1
	if code != 0:
		var why := text.strip_edges().right(300)
		for ln: String in text.split("\n"):
			if ln.contains("Error: ") and not ln.begins_with(" "):  # the exception line, not the traceback around it
				why = ln.strip_edges().left(300)
				break
		last_error = "3D sculpt mesh failed: %s" % why
		push_warning(last_error)
		_done_key[l] = _running_key  # not again until the log or the build changes
		return
	last_error = ""
	_done_key[l] = _running_key
	load_dir(l, out_root.path_join(l).path_join("mesh"))


## Draws what a run wrote (index.json + p_*.bin) for a layer and cuts its chunk columns out of the ground.
func load_dir(layer: String, dir: String) -> bool:
	var idx = JSON.parse_string(FileAccess.get_file_as_string(dir.path_join("index.json")))
	if not idx is Dictionary:
		return false
	_clear(layer)
	var list: Array = []
	for p: Dictionary in idx.get("patches", []):
		var mi := mesh_instance(dir.path_join(str(p["file"])), _material)
		if mi != null:
			add_child(mi)
			list.append(mi)
	_meshes[layer] = list
	var holes := {}
	for c in idx.get("chunks", []):
		holes[Vector2i(int(c[0]), int(c[1]))] = true
	_holes[layer] = holes
	_push_holes()
	return true


func _clear(layer: String) -> void:
	for mi: Node in _meshes.get(layer, []):
		mi.queue_free()
	_meshes.erase(layer)
	_holes.erase(layer)
	_push_holes()


func _push_holes() -> void:
	var all := {}
	for l in _holes:
		all.merge(_holes[l])
	chunk_count = all.size()
	if terrain != null:
		terrain.set_holes(all if visible else {})


## Show / hide: hidden, the ground is whole again.
func set_shown(v: bool) -> void:
	visible = v
	_push_holes()


func mesh_count() -> int:
	var n := 0
	for l in _meshes:
		n += (_meshes[l] as Array).size()
	return n


## One p_*.bin as a MeshInstance3D (the kernel's counter-clockwise faces turned to Godot's clockwise front), coloured like the ground.
static func mesh_instance(path: String, mat: Material) -> MeshInstance3D:
	var b := FileAccess.get_file_as_bytes(path)
	if b.size() < 8:
		return null
	var nv := b.decode_s32(0)
	var nt := b.decode_s32(4)
	var o := 8
	if nv <= 0 or nt <= 0 or b.size() < o + nv * 24 + nt * 12:
		return null
	var pf := b.slice(o, o + nv * 12).to_float32_array()
	o += nv * 12
	var nf := b.slice(o, o + nv * 12).to_float32_array()
	o += nv * 12
	var ti := b.slice(o, o + nt * 12).to_int32_array()
	var pos := PackedVector3Array()
	var nrm := PackedVector3Array()
	var col := PackedColorArray()
	pos.resize(nv)
	nrm.resize(nv)
	col.resize(nv)
	for i in nv:
		pos[i] = Vector3(pf[i * 3], pf[i * 3 + 1], pf[i * 3 + 2])
		nrm[i] = Vector3(nf[i * 3], nf[i * 3 + 1], nf[i * 3 + 2])
		col[i] = GroundColours.colour(pos[i].y, nrm[i].y)
	var idx := PackedInt32Array()
	idx.resize(nt * 3)
	for t in nt:
		idx[t * 3] = ti[t * 3]
		idx[t * 3 + 1] = ti[t * 3 + 2]
		idx[t * 3 + 2] = ti[t * 3 + 1]
	var arrays := []
	arrays.resize(Mesh.ARRAY_MAX)
	arrays[Mesh.ARRAY_VERTEX] = pos
	arrays[Mesh.ARRAY_NORMAL] = nrm
	arrays[Mesh.ARRAY_COLOR] = col
	arrays[Mesh.ARRAY_INDEX] = idx
	var m := ArrayMesh.new()
	m.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, arrays)
	m.surface_set_material(0, mat)
	var mi := MeshInstance3D.new()
	mi.mesh = m
	mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	return mi
