extends SceneTree
## FO tests: the Find tab (ui/panels/finder_panel.gd): models (catalogue, favourites ★, recent) -> placing, the project's entities
## -> select + frame, vanilla objects near the view -> shown and described, a model dragged onto the map -> placed there, Ctrl+F in
## the real editor. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_fo_tests.gd
## Exit code 0 = all passed. Writes nothing (favourites stay in memory in a headless run). Model / vanilla checks are skipped
## without the model catalogue / the vanilla index.

const LAMP := Vector3(9890.3604, 1127.1055, 9140.376)

var fails := 0
var checks := 0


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
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	var ui := make_ui()
	test_entities(ui)
	test_models(ui)
	await test_vanilla(ui)
	(ui["map"] as Node).queue_free()
	(ui["pal"] as Node).queue_free()
	(ui["find"] as Node).queue_free()
	await test_shell()
	EditorTeardown.run((ui["ctx"] as EditorContext).vanilla_index)
	print("%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)


func make_ui() -> Dictionary:
	var ctx := EditorContext.new()
	ctx.doc = Document.new()
	ctx.doc.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [9800.0, 9100.0]})
	ctx.doc.load_entity("building", "ent_church", "L", {"name": "island_church", "pos": [40.0, 0.0, 20.0], "yaw": 0.0})
	ctx.doc.load_entity("prop", "ent_crate", "L", {"name": "crate_1", "pos": [10.0, 0.0, 10.0], "yaw": 0.0,
		"asset": "models/jc_environments/props/crates/crate_wood_01.lod"})
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.shortcuts = Shortcuts.new()
	var map := MapView.new()
	map.size = Vector2(1000, 700)
	root.add_child(map)
	map.setup(ctx.doc, ctx)
	var pal := AssetsPanel.new()
	root.add_child(pal)
	pal.setup(ctx.doc, map, "")
	var find := FinderPanel.new()
	root.add_child(find)
	find.setup(ctx, map, pal)
	return {"ctx": ctx, "map": map, "pal": pal, "find": find}


func section(find: FinderPanel, prefix: String) -> TreeItem:
	for s in find._root.get_children():
		if s.get_text(0).begins_with(prefix):
			return s
	return null


func type_in(find: FinderPanel, text: String) -> void:
	find.search.text = text
	find.refresh()


func test_entities(ui: Dictionary) -> void:
	print("the project's objects")
	var find: FinderPanel = ui["find"]
	var ctx: EditorContext = ui["ctx"]
	type_in(find, "church")
	var s := section(find, "In this project")
	check(s != null and s.get_child_count() == 1 and s.get_child(0).get_text(0).begins_with("island_church"), "'church': the church")
	find.activate(s.get_child(0))
	check(ctx.selection.primary == "ent_church", "a click selects it (and frames it)")
	type_in(find, "crate wood")
	s = section(find, "In this project")
	check(s != null and s.get_child(0).get_text(0).begins_with("crate_1"), "by its model too ('crate wood')")
	type_in(find, "nothing_like_this_xyz")
	check(find._root.get_child_count() == 1 and (find._root.get_child(0).get_metadata(0) as Dictionary).get("type") == "hint", "no match: one hint row saying what can be found")


func test_models(ui: Dictionary) -> void:
	print("models")
	var find: FinderPanel = ui["find"]
	var map: MapView = ui["map"]
	var ctx: EditorContext = ui["ctx"]
	if ModelCatalog.entries("prop").is_empty():
		print("  skip  no model catalogue")
		return
	type_in(find, "cargo container")
	var s := section(find, "Models")
	check(s != null and s.get_child_count() > 0, "'cargo container': models (%d)" % (s.get_child_count() if s != null else 0))
	var first := s.get_child(0)
	var m: Dictionary = first.get_metadata(0)
	find.activate(first)
	check(map.tool is PlaceTool and (map.tool as PlaceTool).preset.get("asset", "") == m["preset"]["asset"], "a click: placing that model")
	# drag onto the map: one placed where it is dropped
	var data = find._drag_from_tree(find.tree.get_item_area_rect(first).get_center())
	check(data is Dictionary and data.has("finder_model") and find._can_drop_on_map(Vector2.ZERO, data), "a model drags onto the map")
	var n0 := ctx.doc.ids_of_kind("prop").size()
	find._drop_on_map(map.world_to_screen(Vector2(9900, 9150)), data)
	check(ctx.doc.ids_of_kind("prop").size() == n0 + 1 and ctx.doc.world_pos(ctx.selection.primary).distance_to(Vector2(9900, 9150)) < 0.5,
		"dropped: one placed there")
	# favourites and recent: listed with an empty search
	find._on_star(first, 1, 0, MOUSE_BUTTON_LEFT)
	check(ModelPrefs.is_favourite(str(m["kind"]), str(m["label"])), "★ starred")
	type_in(find, "")
	s = section(find, "Favourite and recent")
	var labels: Array = []
	for it in s.get_children() if s != null else []:
		labels.append(str(it.get_metadata(0)["label"]))
	check(labels.has(str(m["label"])), "an empty search lists favourites and recent picks")
	ModelPrefs.set_favourite(str(m["kind"]), str(m["label"]), {}, false)
	check(not ModelPrefs.is_favourite(str(m["kind"]), str(m["label"])), "unstarred")


func test_vanilla(ui: Dictionary) -> void:
	print("vanilla near the view")
	var find: FinderPanel = ui["find"]
	var map: MapView = ui["map"]
	var ctx: EditorContext = ui["ctx"]
	if not ctx.vanilla_index.load_manifest():
		print("  skip  no vanilla index")
		return
	map.center = Vector2(LAMP.x, LAMP.z)
	map.scale_px = 2.0
	for t: String in ctx.vanilla_index.tiles_in(Rect2(map.center - Vector2(400, 400), Vector2(800, 800))):
		ctx.vanilla_index.load_now(t)
	type_in(find, "streetlight")
	var s := section(find, "Vanilla near the view")
	check(s != null and s.get_child_count() > 0 and s.get_child(0).get_text(0).begins_with("Streetlight"), "'streetlight' near the farm: %s" % (
		s.get_child(0).get_text(0) if s != null and s.get_child_count() > 0 else "none"))
	var vl = map.layer("vanilla")
	vl.cats = ctx.vanilla_index.default_categories()
	map.queue_redraw()
	await process_frame
	find.activate(s.get_child(0))
	await process_frame
	check(not vl.described.is_empty() and str(vl.described["model"]).contains("streetlight"), "a click: the map shows it and its box describes it")
	check(not ctx.doc.dirty or ctx.doc.ids_of_kind("edit").is_empty(), "nothing changed in the project")


func test_shell() -> void:
	print("Ctrl+F in the editor")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	check(not main.shell.has_tab("find") and main.palette.search != null and main.ctx.shortcuts.has_action("find.focus"), "UI-6: the search is the Assets' (no Find tab), Ctrl+F registered")
	main.shell.show_tab("tree")
	check(main.shell.run_action("find.focus") and main.shell.current_tab("left") == "add", "Ctrl+F shows the Assets")
	host.queue_free()
	await process_frame
