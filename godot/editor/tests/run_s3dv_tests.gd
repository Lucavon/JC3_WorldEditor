extends SceneTree
## S3D-V tests: the editor's 3D view (docs/work-plans/sculpt3d.md §4a; build/s3d/v/plan.md). TerrainLod (tile choice, ancestors, what is
## drawn while finer tiles are missing), TerrainTileMesh (counts, normals, skirts), GroundColours, the paged tile build against a
## known heightfield, View3DCamera (the game's yaw convention, frame, dolly), road ribbons, object transforms, and the view inside
## main.tscn on a copy of the S3D test project (actions, tiles appear, selection both ways, pick, Camera from game / Go to in game).
## Run (from workspace/godot/editor):  ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_s3dv_tests.gd
## Writes only build/s3dv_test/.

var fails := 0
var checks := 0
var tmp := ""


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	tmp = Paths.workspace().path_join("build/s3dv_test")
	DirAccess.make_dir_recursive_absolute(tmp)
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	test_lod()
	test_drawable()
	test_tile_mesh()
	test_colours()
	test_paged_build()
	test_camera()
	test_ribbon()
	await test_houses()
	await test_scene()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_lod() -> void:
	print("TerrainLod: tiles for a camera")
	var world := Rect2(-16384, -16384, 32768, 32768)
	var root := TerrainLod.root_of(world)
	check(root.size.x == 32768 and TerrainLod.levels_of(root) == 8, "vanilla world: root 32,768 m, 8 levels above 128 m")
	var eu := TerrainLod.root_of(Rect2(-27648, -39936, 65536, 65536))
	check(eu.size.x == 65536 and TerrainLod.levels_of(eu) == 9, "65 km world: 9 levels")
	check(TerrainLod.root_of(Rect2(0, 0, 5000, 3000)).size.x == 8192, "a 5 km world rounds up to 8,192 m")
	var cam := Vector3(100, 1100, 200)
	var leaves := TerrainLod.select(root, cam, 12000.0)
	var finest := 0
	var area := 0.0
	var overlap := false
	var rects: Array = []
	for k in leaves:
		var r := TerrainLod.rect_of(root, k)
		area += r.get_area()
		if k.z == 0:
			finest += 1
		rects.append(r)
	for i in rects.size():
		for j in range(i + 1, rects.size()):
			if (rects[i] as Rect2).intersection(rects[j]).get_area() > 0.0:
				overlap = true
	check(not overlap, "leaves never overlap (%d leaves)" % leaves.size())
	check(finest > 0, "128 m tiles near the camera (%d)" % finest)
	var at_cam := false
	for k in leaves:
		if k.z == 0 and TerrainLod.rect_of(root, k).has_point(Vector2(cam.x, cam.z)):
			at_cam = true
	check(at_cam, "the tile under the camera is a finest one")
	check(area >= PI * 11000.0 * 11000.0 * 0.9, "the leaves cover the view distance around the camera (%.0f km2)" % (area / 1e6))
	var far := false
	for k in leaves:
		if TerrainLod.distance(TerrainLod.rect_of(root, k), cam) > 12000.0:
			far = true
	check(not far, "nothing beyond the view distance")
	var high := TerrainLod.select(root, Vector3(100, 6000, 200), 12000.0)
	var high_fine := 0
	for k in high:
		if k.z == 0:
			high_fine += 1
	check(high_fine == 0, "5 km up: no 128 m tiles (the height counts in the distance)")
	var island := Rect2(-2048, -2048, 4096, 4096)
	var only := TerrainLod.select(root, cam, 12000.0, func(r: Rect2) -> bool: return r.intersects(island))
	var outside := false
	for k in only:
		if not TerrainLod.rect_of(root, k).intersects(island):
			outside = true
	check(not outside and only.size() < leaves.size(), "has_data drops tiles over no layer (%d of %d)" % [only.size(), leaves.size()])
	var capped := TerrainLod.select(root, cam, 12000.0, Callable(), 1024.0, 40)
	check(capped.size() <= 40, "max_tiles caps the leaves (%d)" % capped.size())


func test_drawable() -> void:
	print("TerrainLod.drawable: coarse tiles stand in until the fine ones are ready")
	var root := TerrainLod.root_of(Rect2(0, 0, 1024, 1024))  # 3 levels: 1024, 512, 256, 128
	var cam := Vector3(10, 1030, 10)
	var leaves := TerrainLod.select(root, cam, 5000.0)
	var wanted := TerrainLod.with_ancestors(leaves, TerrainLod.levels_of(root))
	var top := Vector3i(0, 0, TerrainLod.levels_of(root))
	check(wanted.has(top), "the root is wanted (fallback)")
	var built_root := func(k: Vector3i) -> bool: return k == top
	check(TerrainLod.drawable(root, wanted, built_root) == [top], "only the root built: the root is drawn")
	var built_all := func(k: Vector3i) -> bool: return wanted.has(k)
	var all := TerrainLod.drawable(root, wanted, built_all)
	check(all.size() == leaves.size(), "everything built: exactly the leaves are drawn (%d)" % all.size())
	# all but one finest leaf built: its parent level stands in for that quarter, never a hole and never an overlap
	var missing: Vector3i = Vector3i(-1, -1, -1)
	for k in leaves:
		if k.z == 0:
			missing = k
			break
	var built_most := func(k: Vector3i) -> bool: return wanted.has(k) and k != missing
	var most := TerrainLod.drawable(root, wanted, built_most)
	var area := 0.0
	for k in most:
		area += TerrainLod.rect_of(root, k).get_area()
	var full := 0.0
	for k in leaves:
		full += TerrainLod.rect_of(root, k).get_area()
	check(not most.has(missing) and is_equal_approx(area, full), "one fine tile missing: same area drawn, without it (%d tiles)" % most.size())


func _flat(n: int, y: float) -> PackedFloat32Array:
	var a := PackedFloat32Array()
	a.resize((n + 3) * (n + 3))
	a.fill(y)
	return a


func test_tile_mesh() -> void:
	print("TerrainTileMesh")
	var n := 8
	var r := Rect2(0, 0, 64, 64)
	var pts := TerrainTileMesh.sample_points(r, n)
	check(pts.size() == 121 and pts[0] == Vector2(-8, -8) and pts[12] == Vector2(0, 0), "samples: (n+3)^2 with a ring one step outside")
	var a := TerrainTileMesh.build(r, n, _flat(n, 1030.0))
	var pos: PackedVector3Array = a[Mesh.ARRAY_VERTEX]
	var nrm: PackedVector3Array = a[Mesh.ARRAY_NORMAL]
	var idx: PackedInt32Array = a[Mesh.ARRAY_INDEX]
	check(pos.size() == 81 + 4 * 9, "vertices: (n+1)^2 + four skirts")
	check(idx.size() == n * n * 6 + 4 * n * 6, "indices: two triangles a quad + the skirt quads")
	check(nrm[40].is_equal_approx(Vector3.UP) and is_equal_approx(pos[40].y, 1030.0), "flat ground: normal up, height kept")
	check(pos[81].y < 1030.0 - 8.0 * 2.9, "skirts hang down by about 3 steps")
	check(pos[80] == Vector3(64, 1030, 64), "the last vertex is the tile's far corner")
	var slope := PackedFloat32Array()
	slope.resize((n + 3) * (n + 3))
	for zi in n + 3:
		for xi in n + 3:
			slope[zi * (n + 3) + xi] = 1030.0 + (xi - 1) * 8.0  # 45 degrees up towards +X
	var s := TerrainTileMesh.build(r, n, slope)
	var sn: Vector3 = (s[Mesh.ARRAY_NORMAL] as PackedVector3Array)[40]
	check(sn.is_equal_approx(Vector3(-1, 1, 0).normalized()), "a 45 degree slope up to +X: normal (-1, 1, 0)/sqrt2: %s" % str(sn))
	var nan := _flat(n, NAN)
	var e := TerrainTileMesh.build(r, n, nan)
	check(is_equal_approx((e[Mesh.ARRAY_VERTEX] as PackedVector3Array)[0].y, 1024.0 - TerrainTileMesh.NO_DATA_DEPTH), "no ground: sea bed depth")
	check(TerrainTileMesh.y_range(slope, n) == Vector2(1030.0, 1030.0 + 64.0), "y range of the tile's own samples")


func test_colours() -> void:
	print("GroundColours")
	check(GroundColours.colour(1025.0, 1.0) == GroundColours.SAND, "1 m over the sea: sand")
	check(GroundColours.colour(1010.0, 1.0).is_equal_approx(GroundColours.BED), "under water: sea bed")
	check(GroundColours.colour(1200.0, 0.3).is_equal_approx(GroundColours.ROCK), "steep: rock")
	check(GroundColours.colour(3000.0, 1.0).is_equal_approx(GroundColours.SNOW), "high and flat: snow")
	check(GroundColours.colour(1100.0, 1.0, "desert") != GroundColours.colour(1100.0, 1.0, "boreal"), "climate zones tint the ground")


## A .npy of rows x cols float32 (row 0 = +Z edge) with h = f(x, z).
func _write_npy(path: String, rows: int, cols: int, f: Callable, ext: Vector2) -> void:
	var header := "{'descr': '<f4', 'fortran_order': False, 'shape': (%d, %d), }" % [rows, cols]
	var total := 10 + header.length() + 1
	var pad := (64 - total % 64) % 64
	header += " ".repeat(pad) + "\n"
	var fa := FileAccess.open(path, FileAccess.WRITE)
	fa.store_buffer(PackedByteArray([0x93]))
	fa.store_buffer("NUMPY".to_ascii_buffer())
	fa.store_8(1)
	fa.store_8(0)
	fa.store_16(header.length())
	fa.store_buffer(header.to_ascii_buffer())
	var row := PackedFloat32Array()
	row.resize(cols)
	for r in rows:
		var z := ext.y - float(r) / (rows - 1) * ext.y
		for c in cols:
			row[c] = f.call(float(c) / (cols - 1) * ext.x, z)
		fa.store_buffer(row.to_byte_array())
	fa.close()


func test_paged_build() -> void:
	print("Tiles from a paged height field (the 65 km rule)")
	var p := tmp.path_join("ramp.npy")
	var f := func(x: float, z: float) -> float: return 10.0 + x * 0.05 + z * 0.02
	_write_npy(p, 257, 257, f, Vector2(512, 512))
	var hf := HeightField.open_npy(p, 0)  # paged however small
	check(hf != null and hf.is_paged(), "opened paged")
	hf.origin = Vector2(1000, 2000)
	hf.extent = Vector2(512, 512)
	hf.max_pages = 3
	var fields := [{"rect": Rect2(hf.origin, hf.extent), "hf": hf}]
	var res := View3DTerrain.build_tile(Rect2(1000, 2000, 128, 128), fields)
	var pos: PackedVector3Array = res["arrays"][Mesh.ARRAY_VERTEX]
	var worst := 0.0
	for i in 65 * 65:
		var v := pos[i]
		worst = maxf(worst, absf(v.y - 1024.0 - float(f.call(v.x - 1000.0, v.z - 2000.0))))
	check(worst < 0.01, "a 128 m tile (2 m spacing, pages): heights match the field (worst %.4f m)" % worst)
	check(hf.resident_bytes() <= 3 * HeightField.PAGE * HeightField.PAGE * 4, "resident pages stay at the cap")
	var big := View3DTerrain.build_tile(Rect2(1000, 2000, 1024, 1024), fields)
	var bp: PackedVector3Array = big["arrays"][Mesh.ARRAY_VERTEX]
	var worst2 := 0.0
	var outside := 0
	for i in 65 * 65:
		var v := bp[i]
		if v.x > 1512.0 or v.z > 2512.0:
			outside += int(is_equal_approx(v.y, 1024.0 - 2.0))  # the edge carried on, held under the sea
			continue
		worst2 = maxf(worst2, absf(v.y - 1024.0 - float(f.call(v.x - 1000.0, v.z - 2000.0))))
	check(worst2 < 0.01 and outside > 0, "a coarse tile (16 m spacing, scattered reads): same heights; past the layer the edge goes on 2 m under the sea, no wall (worst %.4f)" % worst2)


func test_camera() -> void:
	print("View3DCamera (the game's yaw)")
	var c := View3DCamera.new()
	c.yaw = 90.0
	c.pitch = 0.0
	check(c.forward().is_equal_approx(Vector3(1, 0, 0)), "yaw 90 looks east (+X)")
	c.yaw = 0.0
	check(c.forward().is_equal_approx(Vector3(0, 0, -1)), "yaw 0 looks north (-Z)")
	c.yaw = 30.0
	c.pitch = -40.0
	var t := c.transform()
	check((-t.basis.z).is_equal_approx(c.forward()), "the Camera3D looks along forward()")
	check(t.origin.is_equal_approx(c.pivot - c.forward() * c.dist), "the eye is dist behind the pivot")
	c.set_eye(Vector3(10, 1100, 20), 200.0, -10.0)
	check(c.eye().is_equal_approx(Vector3(10, 1100, 20)) and is_equal_approx(c.yaw, 200.0), "set_eye keeps the eye where the game camera is")
	var e0 := c.eye()
	var target := e0 + c.forward() * 100.0 + Vector3(5, 0, 0)
	c.dolly(1.0, target)
	check(c.eye().distance_to(target) < e0.distance_to(target), "the wheel moves towards the cursor's point")
	c.frame(AABB(Vector3(0, 1000, 0), Vector3(100, 20, 100)))
	check(c.pivot.is_equal_approx(Vector3(50, 1010, 50)) and c.dist > 50.0, "frame: pivot at the box centre, far enough back")
	var p0 := c.pivot
	c.pan(0.1, 0.0)
	check(c.pivot.distance_to(p0) > 1.0 and absf((c.pivot - p0).dot(c.forward())) < 0.01, "pan moves sideways, not along the view")


func test_ribbon() -> void:
	print("Road ribbons")
	var line := PackedVector3Array([Vector3(0, 1030, 0), Vector3(10, 1030, 0), Vector3(20, 1031, 0)])
	var m := View3DRoads.ribbon(line, 6.0)
	var pos: PackedVector3Array = m.surface_get_arrays(0)[Mesh.ARRAY_VERTEX]
	check(pos.size() == 6 and is_equal_approx(pos[0].distance_to(pos[1]), 6.0), "two vertices a point, the road's width apart")
	check(is_equal_approx(pos[2].z, -3.0) and is_equal_approx(pos[3].z, 3.0), "the sides are across the road")


## Placed houses are drawn as their own models, at the size, turn and height the build gives them; a model no one has made is made.
func test_houses() -> void:
	print("Houses in the 3D view")
	var units := ModelCatalog.house_units()
	if units.is_empty():
		print("  skip: no house library")
		return
	var prev := tmp.path_join("previews")
	_wipe(prev)
	ModelCatalog.use_previews_dir(prev)
	var unit := str(units[0]["v"])
	var d := Document.new()
	d.load_entity("building", "ent_a", "", {"name": "a", "pos": [100.0, 55.0, 200.0], "yaw": 90.0, "unit": unit})
	d.load_entity("building", "ent_b", "", {"name": "b", "pos": [150.0, 0.0, 200.0], "yaw": 0.0, "unit": unit, "pad_y": 1040.5})
	d.load_entity("building", "ent_c", "", {"name": "c", "pos": [200.0, 0.0, 200.0], "yaw": 0.0})
	var o := View3DObjects.new()
	o.setup(d, func(_p: Vector2) -> float: return 1100.0)
	root.add_child(o)
	o.rebuild_all()
	check(not o.has_model("ent_a") and o.world_box("ent_a").size.y > 1.0, "a box stands there until the model is made")
	var t0 := Time.get_ticks_msec()
	while not (o.has_model("ent_a") and o.has_model("ent_b")) and Time.get_ticks_msec() - t0 < 60000:
		await process_frame
		o.update(Vector3(100, 1100, 200))
	check(o.has_model("ent_a") and o.has_model("ent_b"), "the missing model is made and drawn (%d ms)" % (Time.get_ticks_msec() - t0))
	check(not o.has_model("ent_c"), "a building without a model stays a box")
	var dims: Array = ModelCatalog.preview_meta("house:" + unit)["dims"]
	var a := o.world_box("ent_a")
	var b := o.world_box("ent_b")
	check(absf(b.size.x - float(dims[0])) < 0.05 and absf(b.size.z - float(dims[2])) < 0.05 and absf(b.size.y - float(dims[1])) < 0.05,
		"true size: %.1f x %.1f m, %.1f m high" % [b.size.x, b.size.z, b.size.y])
	check(absf(a.size.x - b.size.z) < 0.05 and absf(a.size.z - b.size.x) < 0.05, "yaw 90 turns it")
	var tf := View3DObjects.world_transform(d, "ent_a", o.ground)
	check(tf.basis.x.is_equal_approx(Vector3(0, 0, -1)), "... +X to -Z, as the build does (location_clone.placement)")
	check(is_equal_approx(tf.origin.y, 1100.0), "it stands on the ground (its own height does not count)")
	check(is_equal_approx(b.position.y, 1040.5), "... or at its Pad height")
	var mesh: AABB = ModelPreview._aabb_of((o._nodes["ent_b"] as Node).get_node("model"))
	check(mesh.end.y > b.end.y - 0.05 and mesh.end.y < b.end.y + 0.05, "the mesh's top is the box's top (%.2f)" % mesh.end.y)
	o.free()
	ModelCatalog.use_previews_dir("")


func _copy_dir(from: String, to: String) -> void:
	DirAccess.make_dir_recursive_absolute(to)
	for f: String in DirAccess.get_files_at(from):
		DirAccess.copy_absolute(from.path_join(f), to.path_join(f))
	for d: String in DirAccess.get_directories_at(from):
		_copy_dir(from.path_join(d), to.path_join(d))


func _wipe(dir: String) -> void:
	if not DirAccess.dir_exists_absolute(dir):
		return
	for f: String in DirAccess.get_files_at(dir):
		DirAccess.remove_absolute(dir.path_join(f))
	for d: String in DirAccess.get_directories_at(dir):
		_wipe(dir.path_join(d))
		DirAccess.remove_absolute(dir.path_join(d))


func test_scene() -> void:
	print("The 3D view in the editor (S3D test project copy)")
	var src := Paths.workspace().path_join("build/s3d/projects/s3d_test.jc3proj")
	if not DirAccess.dir_exists_absolute(src):
		src = Paths.workspace().path_join("projects/hm_island.jc3proj")
	var dst := tmp.path_join("scene.jc3proj")
	_wipe(dst)
	_copy_dir(src, dst)
	var pj: Dictionary = JSON.parse_string(FileAccess.get_file_as_string(dst.path_join("project.json")))
	pj.erase("frozen")  # build.out is workspace-relative: the copy reads the original's build (read only)
	var fw := FileAccess.open(dst.path_join("project.json"), FileAccess.WRITE)
	fw.store_string(JSON.stringify(pj, "  "))
	fw.close()
	Engine.set_meta(BuildPlay.OPEN_META, dst)
	var h := Control.new()
	h.size = Vector2(1600, 900)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var shell: Shell = main.shell
	var acts: Actions = main.ctx.actions
	var v: View3D = main.view_3d
	check(v != null and shell.menus.item_action("View", "3D view") == "view.3d_view", "View > 3D view runs view.3d_view")
	check(main.ctx.shortcuts.conflicts().is_empty(), "no key conflicts (Ctrl+3)")
	check(acts.available("view3d.go_to_in_game")["reason"].begins_with("Needs the game"), "Go to in game greyed without a game")
	check(v.terrain.tile_count() == 0, "hidden: no tiles made")
	v.sculpt.out_root = tmp.path_join("sculpt")
	var btn: Button = shell.bar.get_node("view_3d")
	check(btn.get_index() + 1 == shell.bar.get_node("play").get_index() and btn.text == "3D" and not btn.button_pressed, "the 3D button stands left of Play")
	btn.pressed.emit()
	await process_frame
	await process_frame
	check(btn.button_pressed, "... and is pressed while the 3D view shows")
	check(shell.centre_view() == "3d" and v.is_visible_in_tree(), "the action shows the 3D view in the centre")
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < 20000:
		await process_frame
		if v.terrain.has_sources() and v.terrain.pending() == 0 and v.terrain.tile_count() > 0:
			break
	print("    tiles %d (shown %d), built %d in %d ms, last tile %.1f ms" % [v.terrain.tile_count(), v.terrain.shown_count(),
		v.terrain.built_count, Time.get_ticks_msec() - t0, v.terrain.last_build_ms])
	check(v.terrain.has_sources(), "the island layer's ground file is found: %s" % v.info.text)
	check(v.terrain.shown_count() > 0 and v.terrain.pending() == 0, "tiles are built and shown")
	var obj_ids := v.objects.ids()
	check(obj_ids.size() > 0, "objects are drawn (%d)" % obj_ids.size())
	check(v.roads.ids().size() > 0, "roads are drawn (%d)" % v.roads.ids().size())
	# selection: map -> 3D
	var some: String = ""
	for id: String in obj_ids:
		var e: Entity = main.doc.get_entity(id)
		if e.kind == "prop":
			some = id
			break
	if some == "":
		some = obj_ids[0]
	main.ctx.selection.set_single(some)
	await process_frame
	check(v.objects._wire.has(some), "a selection made elsewhere is outlined in 3D")
	var box := v.objects.world_box(some)
	check(box.size != Vector3.ZERO and absf(box.position.y - (v.probe.height(Vector2(box.get_center().x, box.get_center().z)))) < 30.0,
		"the object stands on the ground (%s)" % str(box))
	# 3D -> selection: frame it, click its middle
	acts.run("view3d.frame_selection")
	await process_frame
	await process_frame
	main.ctx.selection.clear()
	var at: Vector2 = v.camera.unproject_position(box.get_center()) * (v.container.size / Vector2(v.viewport.size))
	var got := v.click(at)
	check(got == some and main.ctx.selection.primary == some, "a click on it in 3D selects it (%s)" % got)
	var hit = v.ground_hit_at(v.container.size * Vector2(0.5, 0.75))
	check(hit is Vector3, "the ground under the cursor is found")
	check(v.click(Vector2(2, 2)) == "" and main.ctx.selection.is_empty(), "a click on the sky / empty ground clears")
	# game camera (a fake camera dictionary on the link)
	main.ctx.link.camera = {"pos": [100.0, 1200.0, 300.0], "yaw": 45.0, "pitch": -20.0, "fov": 35.0}
	check(v.camera_from_game() and v.cam.eye().is_equal_approx(Vector3(100, 1200, 300)), "Camera from game puts the eye where the game camera is")
	check(is_equal_approx(v.cam.fov, 35.0), "... with the game's FOV (35)")
	v.frame_home()
	check(is_equal_approx(v.cam.fov, View3DCamera.FOV), "Home gives the 3D view's own FOV back (%.0f)" % v.cam.fov)
	v.camera_from_game()
	check(v.go_to_line() == "cam goto 100.00 1200.00 300.00 45.0 -20.0", "Go to in game line: %s" % v.go_to_line())
	# the bar's "over the ground" = the ground under the eye: at (-10750, 6140) the build's bake sampler and the game both say 1419.87
	v.cam.set_eye(Vector3(-10750, 1481.87, 6140), 90.0, -30.0)
	await process_frame
	await process_frame
	check(v.info.text.contains("(62 m over the ground)"), "the bar's height over the ground is the ground under the eye (game: 1419.87): %s" % v.info.text)
	await _sculpt_checks(main, v)
	await _level_checks(main, v)
	acts.run("view3d.show_objects")
	check(not v.objects.visible and not v.show_objects, "Show objects in 3D toggles them")
	acts.run("view3d.show_objects")
	acts.run("view.3d_view")
	await process_frame
	await process_frame
	check(shell.centre_view() == "map" and not btn.button_pressed, "again: back to the map")
	h.queue_free()
	await process_frame


func _mouse(v: View3D, at: Vector2, kind: int) -> void:  # 0 press, 1 move, 2 release
	if kind == 1:
		var m := InputEventMouseMotion.new()
		m.position = at
		m.button_mask = MOUSE_BUTTON_MASK_LEFT
		v._on_input(m)
		return
	var b := InputEventMouseButton.new()
	b.button_index = MOUSE_BUTTON_LEFT
	b.pressed = kind == 0
	b.position = at
	v._on_input(b)


func _level_checks(main: Control, v: View3D) -> void:
	var doc: Document = main.doc
	var lid: String = doc.ids_of_kind("layer")[0]
	var o := Document.xz(doc.get_entity(lid).props["origin"])
	var y0 := snappedf(v.probe.height(o + Vector2(2000, 2000)) + 30.0, 0.1)
	var m0 := y0 - HeightField.SEA
	var a := doc.add_entity("water_box", lid, {"name": "l1", "pos": [2000.0, y0, 2000.0], "yaw": 0, "size": [80, 80], "depth": 5})
	var b := doc.add_entity("water_box", lid, {"name": "l2", "pos": [2080.0, y0, 2000.0], "yaw": 0, "size": [80, 80], "depth": 5})
	main.ctx.selection.set_single(a)
	await process_frame
	main.ctx.actions.run("view3d.frame_selection")
	await process_frame
	await process_frame
	check(v.water.selected == a, "a selected water box shows the level arrow")
	var sc := v.container.size / Vector2(v.viewport.size)
	var from := v.camera.unproject_position(v.water.handle_at()) * sc
	var to := v.camera.unproject_position(v.water.handle_at() + Vector3(0, 12, 0)) * sc
	for cancel in [true, false]:
		_mouse(v, from, 0)
		_mouse(v, from.lerp(to, 0.5), 1)
		_mouse(v, to, 1)
		var up := WaterCheck.surface(doc, a) - HeightField.SEA
		if cancel:
			var k := InputEventKey.new()
			k.keycode = KEY_ESCAPE
			k.pressed = true
			v._on_input(k)
			check(absf(up - m0 - 12.0) < 0.3 and absf(WaterCheck.surface(doc, a) - HeightField.SEA - m0) < 0.01, "Esc puts the level back (%.1f m)" % up)
		else:
			_mouse(v, to, 2)
	check(absf(WaterCheck.surface(doc, a) - HeightField.SEA - m0 - 12.0) < 0.3 and absf(WaterCheck.surface(doc, a) - WaterCheck.surface(doc, b)) < 0.01,
		"dragging the arrow sets the level of the whole lake (%.1f / %.1f m)" % [WaterCheck.surface(doc, a) - HeightField.SEA, WaterCheck.surface(doc, b) - HeightField.SEA])
	doc.undo(doc.scope_of(a))
	check(absf(WaterCheck.surface(doc, a) - HeightField.SEA - m0) < 0.01 and absf(WaterCheck.surface(doc, b) - HeightField.SEA - m0) < 0.01, "one undo step for both")
	await process_frame
	await process_frame
	main.ctx.selection.clear()
	var c := v.camera.unproject_position(v.water.handle_at() if v.water.selected != "" else Vector3(doc.world_pos(a).x, WaterCheck.surface(doc, a), doc.world_pos(a).y)) * sc
	check(v.click(c) == a, "a click on the water selects its box")
	doc.remove_entity(a)
	doc.remove_entity(b)


func _sculpt_checks(main: Control, v: View3D) -> void:
	var has_log := false
	for l: String in main.doc.sculpt3d:
		if not (main.doc.sculpt3d[l] as Sculpt3dStore).is_empty():
			has_log = true
	if not has_log:
		print("    (the test project has no 3D sculpt: sculpt checks skipped)")
		return
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < 60000 and v.sculpt.runs == 0:
		await process_frame
	print("    sculpt: %d runs in %d ms, %d meshes, %d chunk columns, %s" % [v.sculpt.runs, Time.get_ticks_msec() - t0, v.sculpt.mesh_count(),
		v.sculpt.chunk_count, v.sculpt.last_error])
	check(v.sculpt.runs > 0 and v.sculpt.last_error == "" and v.sculpt.mesh_count() > 0, "the 3D sculpt surface is meshed by the kernel and drawn")
	check(v.sculpt.chunk_count > 0 and v.terrain._holes.size() == v.sculpt.chunk_count, "its chunk columns are cut out of the ground tiles")
	check(v.sculpt.chunk_count == v.sculpt.mesh_count() * 256, "the build's mesher gives whole 512 m patches: all 256 columns of each are cut out")
	var c: Vector2i = v.terrain._holes.keys()[0]
	var w := (Vector2(c) + Vector2(0.5, 0.5)) * 32.0
	var fine := TerrainLod.rect_of(v.terrain.root, Vector3i(floori((w.x - v.terrain.root.position.x) / 128.0), floori((w.y - v.terrain.root.position.y) / 128.0), 0))
	var holes := v.terrain.holes_in(fine)
	check(holes.has(c), "a 128 m tile over it gets the hole")
	v.set_show("sculpt", false)
	check(v.terrain._holes.is_empty() and not v.sculpt.visible, "hiding the sculpt fills the ground again")
	v.set_show("sculpt", true)
	check(v.terrain._holes.size() == v.sculpt.chunk_count, "showing it cuts the holes again")
	var runs := v.sculpt.runs
	var st: Sculpt3dStore = main.doc.sculpt3d.values()[0]
	var rec: Dictionary = st.records[0].duplicate(true)
	rec.erase("n")
	var before := v.sculpt.chunk_count
	st.records.append(rec)  # (a direct append: the store's own stroke path is S3D-E's; the view only reads records)
	t0 = Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < 60000 and v.sculpt.runs == runs:
		await process_frame
	check(v.sculpt.runs == runs + 1, "a changed log is meshed again (chunks %d -> %d)" % [before, v.sculpt.chunk_count])
	st.records.pop_back()
