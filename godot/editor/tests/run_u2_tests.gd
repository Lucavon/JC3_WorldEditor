extends SceneTree
## U2 model preview tests. Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_u2_tests.gd
## Exit code 0 = all passed. Needs build/cache/model_catalog.json and the game archives (python makes the previews into a
## scratch folder under user://, deleted at the end; the real cache build/cache/previews is only read).

var fails := 0
var checks := 0

const SANDBAG := "models/jc_environments/structures/military/sandbags/sandbags_sandbag01.lod"
const PROJECTOR := "models/jc_environments/lights/industrial/industrial_wall_projector_light.lod"
const BUSH := "models/jc_environments/biome_global/bushes/wall_vegetation/wall_vegetation_bush_03.lod"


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
	Schemas.use_dir(JC3ProjLoader.new().schema_path())  # the real schema: plant / decal browser entries come from its options
	test_keys()
	await test_lazy_thumbs_and_preview()
	await test_cached_kinds()
	test_names_and_pieces()
	await test_browser_ux()
	await test_footprints()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func wait_until(cond: Callable, seconds: float) -> bool:
	var t0 := Time.get_ticks_msec()
	while not cond.call():
		if Time.get_ticks_msec() - t0 > seconds * 1000.0:
			return false
		await process_frame
	return true


func scratch() -> String:
	var d := OS.get_user_data_dir().path_join("u2_previews_test")
	if DirAccess.dir_exists_absolute(d):
		rm_rf(d)
	DirAccess.make_dir_recursive_absolute(d)
	return d


func rm_rf(d: String) -> void:
	for f in DirAccess.get_files_at(d):
		DirAccess.remove_absolute(d.path_join(f))
	DirAccess.remove_absolute(d)


func test_keys() -> void:
	print("U2: preview keys, files, size text")
	check(ModelCatalog.preview_key("prop", {"v": SANDBAG}) == SANDBAG, "prop: key = the .lod")
	check(ModelCatalog.preview_key("static", {"v": SANDBAG}) == SANDBAG, "static: key = the .lod")
	check(ModelCatalog.preview_key("plant", {"v": BUSH}) == BUSH, "plant: key = the species .lod")
	check(ModelCatalog.preview_key("building", {"v": "ridge_house"}) == "house:ridge_house", "building: house:<name>")
	check(ModelCatalog.shown_key("building", {"unit": "u_1"}, "") == "house:u_1", "a placed house shows its library unit")
	check(ModelCatalog.shown_key("building", {"name": "x"}, "") == "", "a building without unit or selection shows no model")
	var sel := {"source": "locations/a/b", "boxes": [[1, 2, 3, 4]], "match": "^x_", "src_axis": [[0, 0], [1.0, 0.0]], "ground_y": 12}
	var own := ModelCatalog.shown_key("building", sel, "")
	check(own.begins_with("house:{") and not own.contains("\n") and JSON.parse_string(own.trim_prefix("house:")) is Dictionary,
		"a selection of its own is its own key (one line of JSON)")
	for e: Dictionary in ModelCatalog.entries("building"):
		if e["v"] == "ridge_house":
			var p: Dictionary = (e["props"] as Dictionary).duplicate(true)
			p["ground_y"] = float(p["ground_y"])
			p["src_axis"] = [[0, 0], [1, 0]]  # a saved project may hold whole numbers as 0 or 0.0
			p["margin"] = 9.0
			check(ModelCatalog.shown_key("building", p, "") == "house:ridge_house", "a catalogue selection shows the catalogue's model")
	check(ModelCatalog.preview_key("decal", {"v": "a/b_dif.dds"}) == "a/b_dif.dds", "decal: the texture")
	check(ModelCatalog.preview_key("effect", {"v": "x.effc"}) == "" and ModelCatalog.preview_key("speaker", {"v": "x"}) == "",
		"effect / speaker: no preview")
	# same hash as model_previews.key_hash (md5 hex, first 16)
	check(ModelCatalog.preview_file(SANDBAG, ".png").get_file() == SANDBAG.md5_text().substr(0, 16) + ".png",
		"file name = md5(key)[:16]")
	check(ModelCatalog.dims_text({"dims": [0.47, 0.23, 0.98]}) == "0.47 x 0.98 m, 0.23 m high", "dims text (x, z, then y high)")
	check(ModelCatalog.dims_text({"dims": [34.32, 40.22, 120.0]}) == "34.3 x 120 m, 40.2 m high", "dims text rounds big sizes")
	check(ModelCatalog.dims_text({}) == "", "no dims, no text")


func test_lazy_thumbs_and_preview() -> void:
	print("U2: browser thumbnails made in the background, 3D preview of the pick")
	var dir := scratch()
	ModelCatalog.use_previews_dir(dir)
	var b := ModelBrowser.new()
	b.size = Vector2(420, 900)
	root.add_child(b)
	b.show_kind("prop")
	b.search.text = "sandbags_sandbag01"
	b.refresh()
	check(b.list.item_count >= 1, "search lists the sandbag (%d)" % b.list.item_count)
	check(b.list.get_item_icon(0) == ModelBrowser.placeholder(), "placeholder icon until the thumbnail exists")
	check(b.thumbs_busy(), "thumbnails are being made in the background")
	var t0 := Time.get_ticks_msec()
	check(await wait_until(func(): return b.thumbs_waiting() == 0, 90.0), "thumbnails arrive (%.1f s)" % ((Time.get_ticks_msec() - t0) / 1000.0))
	check(b.list.get_item_icon(0) != ModelBrowser.placeholder() and b.list.get_item_icon(0) != null, "the list shows the thumbnail")
	check(FileAccess.file_exists(ModelCatalog.preview_file(SANDBAG, ".png")), "png in the scratch previews folder")
	check(await wait_until(func(): return not b.thumbs_busy(), 30.0), "background run finished")

	b.templates_only.button_pressed = false
	b.search.text = "industrial_wall_projector_light"
	b.refresh()
	check(b.choose_value(PROJECTOR), "pick the projector light")
	check(b.preview.visible and b.preview.title.text == "Industrial wall projector light   industrial_wall_projector_light",
		"preview panel shows the pick: " + b.preview.title.text)
	t0 = Time.get_ticks_msec()
	check(await wait_until(func(): return b.preview.has_model(), 60.0), "3D model loaded (%.1f s)" % ((Time.get_ticks_msec() - t0) / 1000.0))
	check(FileAccess.file_exists(ModelCatalog.preview_file(PROJECTOR, ".glb")), ".glb made")
	check(await wait_until(func(): return not b.preview.busy(), 30.0), "preview thread done")
	var m := ModelCatalog.preview_meta(PROJECTOR)
	check(str(m.get("status", "")) == "ok" and int(m.get("tris", 0)) > 0, "meta: ok, %d triangles" % int(m.get("tris", 0)))
	check(b.preview.info.text.contains("m high"), "size shown: " + b.preview.info.text.get_slice("\n", 0))
	check(int(m.get("children", 0)) > 0 and b.preview.info.text.contains("children"),
		"vanilla template children counted (%d)" % int(m.get("children", 0)))
	var meshes := b.preview.pivot.find_children("*", "MeshInstance3D", true, false)
	check(meshes.size() >= 1, "mesh instances in the viewport (%d)" % meshes.size())
	var before := b.preview.camera.position
	var ev := InputEventMouseMotion.new()
	ev.button_mask = MOUSE_BUTTON_MASK_LEFT
	ev.relative = Vector2(40, 0)
	b.preview._on_input(ev)
	check(b.preview.camera.position.distance_to(before) > 0.01, "dragging turns the view")

	b.queue_free()
	await process_frame
	await process_frame
	ModelCatalog.use_previews_dir("")
	rm_rf(dir)


func test_cached_kinds() -> void:
	print("U2: the catalogue cache (build/cache/previews: python tools/editor/model_previews.py batch)")
	var have := FileAccess.file_exists(ModelCatalog.previews_dir().path_join("summary.json"))
	if not have:
		print("  skip (no batch run yet)")
		return
	var b := ModelBrowser.new()
	root.add_child(b)
	for kind in ["prop", "static", "building", "plant", "decal"]:
		b.show_kind(kind)
		var n := mini(b.list.item_count, 40)
		var icons := 0
		for i in n:
			if b.list.get_item_icon(i) != null and b.list.get_item_icon(i) != ModelBrowser.placeholder():
				icons += 1
		check(n > 0 and icons == n, "%s: the first %d entries have thumbnails (%d)" % [kind, n, icons])
	b.show_kind("effect")
	check(b.list.item_count > 0 and b.list.get_item_icon(0) == null, "effect: no icons")
	var m := ModelCatalog.preview_meta("house:ridge_house")
	check(str(m.get("status", "")) == "ok" and int(m.get("instances", 0)) > 0, "building preview: ok, %d pieces" % int(m.get("instances", 0)))
	b.queue_free()
	await process_frame


func test_names_and_pieces() -> void:
	print("U2 / UX review: readable names, destruction pieces")
	check(ModelCatalog.pretty_name("industrial_wall_projector_light") == "Industrial wall projector light", "pretty: words")
	check(ModelCatalog.pretty_name("sandbags_sandbag01") == "Sandbags sandbag 01", "pretty: trailing number split")
	check(ModelCatalog.pretty_name("streetlight_rural_a") == "Streetlight rural A", "pretty: variant letter")
	check(ModelCatalog.pretty_name("walkway_railing_2m_railing_2m1_dest1") == "Walkway railing 2m 2m1 dest 1",
		"pretty: repeated word dropped (%s)" % ModelCatalog.pretty_name("walkway_railing_2m_railing_2m1_dest1"))
	for l in ["walkway_railing_2m_railing_2m1_dest1", "industrial_cover_box_debris_00", "industrial_catwalk_railing_light_1_dest",
			"farm_fence_beam_debris_1", "x_destroyed"]:
		check(ModelCatalog.is_piece({"label": l}), "piece: " + l)
	for l in ["sandbags_sandbag01", "industrial_wall_projector_light", "destroyer_corner_1", "desert_rock"]:
		check(not ModelCatalog.is_piece({"label": l}), "not a piece: " + l)
	var models := ModelCatalog.entries("prop")
	var top := ModelCatalog.filter(models, "", "", true, false, 20, true)
	check(top.size() == 20 and not top.any(func(e): return ModelCatalog.is_piece(e)), "hidden: no pieces in the first 20")
	check(ModelCatalog.filter(models, "", "", true, false, 20, false).any(func(e): return ModelCatalog.is_piece(e)),
		"shown when asked (vanilla ranks them high)")
	check(not ModelCatalog.filter(models, "projector light", "", true).is_empty(), "search matches the readable name")


func test_browser_ux() -> void:
	print("U2 / UX review: pieces toggle, building note, own window with a grid")
	var holder := VBoxContainer.new()
	root.add_child(holder)
	var b := ModelBrowser.new()
	holder.add_child(b)
	b.show_kind("prop")
	check(b.pieces.visible and not b.pieces.button_pressed and b.hiding_pieces(), "prop: pieces hidden by default")
	check(not b._shown.any(func(e): return ModelCatalog.is_piece(e)), "no piece listed")
	b.search.text = "debris"
	b.refresh()
	check(not b.hiding_pieces() and b._shown.size() > 0, "a search for 'debris' lists them (%d)" % b._shown.size())
	b.search.text = ""
	b.refresh()
	check(b.list.get_item_text(0).begins_with(ModelCatalog.pretty_name(str(b._shown[0]["label"]))) and
		b.list.get_item_text(0).contains(str(b._shown[0]["label"])), "list text: readable name, then the file name: " + b.list.get_item_text(0))
	b.show_kind("building")
	check(b.note.visible and b.note.text.contains("Static model"), "building browser says what its entries are and where single parts are (UI-10: the stale '5 buildings' left)")
	b.show_kind("plant")
	check(not b.note.visible, "no note for plants")
	b.show_kind("prop")
	b.set_windowed(true, false)
	await process_frame
	check(b.window != null and b.get_window() == b.window and b.list.max_columns == 0 and not b.body.vertical,
		"Window: own window, grid, preview beside the list")
	check(b._dock_stub != null and b._dock_stub.get_parent() == holder, "a dock-back button stays in the palette")
	check(b.list.get_item_text(0) == ModelCatalog.pretty_name(str(b._shown[0]["label"])), "grid text: the readable name")
	b.visible = false
	check(not b.window.visible, "hiding the browser hides its window")
	b.visible = true
	b.set_windowed(false, false)
	await process_frame
	check(b.window == null and b.get_parent() == holder and b.list.max_columns == 1 and b.body.vertical, "docked back")
	holder.queue_free()
	await process_frame


func test_footprints() -> void:
	print("U2 / UX review 1d: model footprints on the map")
	Footprint.clear_cache()
	var rock := "models/jc_environments/biome_global/rocks/rock_boulders/rock_boulder_03.lod"
	var r = Footprint.model_rect(rock)
	check(r != null and (r as Rect2).size.x > 0.5, "rock bounds from its preview meta (%s)" % str(r))
	var w0 := Footprint.world_points(SANDBAG, Vector2(100, 200), 0.0)
	var w90 := Footprint.world_points(SANDBAG, Vector2(100, 200), 90.0)
	check(w0.size() == 6 and w90.size() == 6, "4 corners + facing tick")
	var ext0 := Rect2(w0[0], Vector2.ZERO)
	var ext90 := Rect2(w90[0], Vector2.ZERO)
	for i in 4:
		ext0 = ext0.expand(w0[i])
		ext90 = ext90.expand(w90[i])
	check(absf(ext0.size.x - ext90.size.y) < 0.01 and absf(ext0.size.y - ext90.size.x) < 0.01, "yaw 90 swaps width and depth")
	check(w90[5].y < w90[4].y - 0.1, "facing tick: local +X turned to -Z (north) by yaw 90")
	check(Footprint.world_points("models/none.lod", Vector2.ZERO, 0.0).is_empty(), "no meta, no footprint")
	var doc := Document.new()
	var id := "ent_rock"
	doc.load_entity("prop", id, "", {"name": "rock", "pos": [300.0, 0.0, -200.0], "yaw": 30.0, "asset": rock})
	var map := MapView.new()
	map.size = Vector2(1000, 800)
	root.add_child(map)
	map.setup(doc)
	map.center = doc.world_pos(id)
	map.scale_px = 0.05
	check(Footprint.screen_points(map, id).is_empty(), "zoomed out: only the dot")
	map.scale_px = 20.0
	var fp := Footprint.screen_points(map, id)
	check(fp.size() == 6 and fp[0].distance_to(fp[2]) > 20.0, "zoomed in: the rock's footprint (%.0f px across)" % (fp[0].distance_to(fp[2]) if fp.size() == 6 else 0.0))
	map.queue_redraw()
	await process_frame
	map.queue_free()
	await process_frame
