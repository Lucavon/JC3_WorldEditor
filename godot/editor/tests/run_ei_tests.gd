extends SceneTree
## EI tests: the Earth import from inside the editor (W5, item 1 of build/reports/earth-dialog.md): EarthImport (the planner bridge), EarthImportCommand
## (one undo step, in place), EarthImportDialog (choices, the diff table, Import) and its File menu action. Synthetic sources first (a fixture the Python
## test module writes: Europe's world, a placeholder region, a hand-made lake, one region with two countries, two cities), then the REAL Europe sources
## into a Europe-shaped stub project when build/earth/europe65 exists. The dialog and the command never write the project folder.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_ei_tests.gd
## Writes only build/ei_test/.

var fails := 0
var checks := 0
var tmp := ""
var proj := ""
var lid := "lyr_00000000a001"


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _initialize() -> void:
	tmp = Paths.workspace().path_join("build/ei_test")
	var out: Array = []
	var code := OS.execute(Paths.python(), ["-X", "utf8", "-E", "-P", Paths.workspace().path_join("tools/editor/test_earth_import.py"), "--fixture", tmp], out, true)
	check(code == 0, "the fixture is made (%s)" % ("".join(PackedStringArray(out.map(func(x) -> String: return str(x)))).strip_edges().right(80)))
	proj = tmp.path_join("t.jc3proj")
	OS.set_environment("JC3_EARTH_ROOT", tmp.path_join("earth"))
	test_info()
	test_plan_apply_undo()
	test_hand_made_stay()
	test_untick_and_keep()
	test_frozen_and_empty()
	test_dialog()
	test_availability()
	await test_menu_action()
	test_real_europe()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _load() -> Document:
	return JC3ProjLoader.new().load_project(proj)


func _opts(cities: Array, regions := true, capitals := true, prune := true) -> Dictionary:
	var info := EarthImport.info(proj)
	var src: Dictionary = info["sources"][0]
	return {"regions": src["regions"]["path"] if regions else "", "capitals": src["capitals"]["path"] if capitals else "", "cities": cities, "prune": prune, "placeholders": true}


func _ids(doc: Document) -> Array:
	return doc.entities.keys()


func _same(doc: Document, entities: Array) -> bool:
	var mine := JC3ProjLoader.layer_entities(doc, lid)
	if mine.size() != entities.size():
		return false
	for i in mine.size():
		if not EarthImportCommand._same(mine[i], entities[i]):
			return false
	return true


func test_info() -> void:
	print("sources for a world")
	var info := EarthImport.info(proj)
	check(not info.has("error") and (info["sources"] as Array).size() == 1, "one profile fits Europe's world: %s" % str(info.get("error", "")))
	var src: Dictionary = info["sources"][0]
	check(src["profile"] == "t" and int(src["regions"]["provinces"]) == 2 and int(src["regions"]["restart_points"]) == 1, "regions: 1 region, 2 countries, 1 restart point")
	var keys: Array = (src["capitals"]["cities"] as Array).map(func(c: Dictionary) -> String: return str(c["key"]))
	check(keys == ["alpha", "beta"], "cities alpha and beta, in file order")
	check(info["world"]["size"] == 65536, "the project's world comes back")
	check(EarthImport.info(tmp.path_join("no_such.jc3proj")).has("error") or (EarthImport.info(tmp.path_join("no_such.jc3proj")).get("sources", []) as Array).is_empty(),
		"a path that is no project gives no sources")
	var doc := _load()
	check(EarthImport.target_layer(doc) == lid, "the target is the island layer")
	var imp := EarthImport.imported(doc, lid)
	check(int(imp["regions"]) == 0 and (imp["cities"] as Array).is_empty() and EarthImport.hand_made(doc, lid) == 3, "nothing imported yet; 3 hand-made things (placeholder region, its restart point, a lake)")


func test_plan_apply_undo() -> void:
	print("plan, apply, undo, redo, plan again")
	var doc := _load()
	var before := _ids(doc)
	var json_before := JC3ProjLoader.layer_entities(doc, lid)
	var disk_before := FileAccess.get_file_as_bytes(proj.path_join("layers/earth/entities.json"))
	var res := EarthImport.plan(proj, doc, lid, _opts(["alpha"]))
	check(bool(res["ok"]) and (res["summary"]["errors"] as Array).is_empty(), "the plan is ok: %s" % str(res.get("error", "")))
	var tot: Dictionary = res["summary"]["total"]
	check(int(tot["added"]) == 4 + 5 and int(tot["changed"]) == 0 and int(tot["removed"]) == 0, "regions (4) + one city (5) are added: %s" % str(tot))
	check((res["summary"]["placeholders_removed"] as Array).size() == 2, "the placeholder region and restart point go")
	check(EarthImport.headline(res["summary"]).begins_with("Will change: 9 added"), "headline: " + EarthImport.headline(res["summary"]))
	var rows := EarthImport.table(res["summary"])
	check(rows[0][0] == "Regions" and rows[rows.size() - 1][0] == "Total" and rows[rows.size() - 1][1] == 9, "table rows in a fixed order, total last: %s" % str(rows[0]))
	check(_ids(doc) == before and _same(doc, json_before), "planning does not touch the document")
	var cmd := EarthImport.apply(doc, lid, res["entities"])
	check(cmd != null and cmd.added.size() == 9 and cmd.removed.size() == 2 and cmd.replaced.is_empty(), "applied: %d added, %d removed" % [cmd.added.size(), cmd.removed.size()])
	check(_same(doc, res["entities"]), "the document's layer equals the planner's list, in the same order")
	var imp := EarthImport.imported(doc, lid)
	check(int(imp["regions"]) == 4 and imp["cities"] == ["alpha"], "tags: 4 regions things, city alpha")
	check(doc.get_entity("ent_0000000000a1").extra.get("gen") == "earth" and doc.get_entity("ent_0000000000a1").kind == "region", "the region carries the import mark (extra gen = earth)")
	check(doc.dirty, "the document is dirty (Save writes it)")
	check(FileAccess.get_file_as_bytes(proj.path_join("layers/earth/entities.json")) == disk_before, "the project folder is untouched until Save")
	check(doc.can_undo("layer:" + lid) and doc.undo_label("layer:" + lid) != "", "one undo step: " + doc.undo_label("layer:" + lid))
	check(doc.undo("layer:" + lid) and _ids(doc) == before and _same(doc, json_before), "undo puts every entity back, in the old order")
	check(doc.redo("layer:" + lid) and _same(doc, res["entities"]), "redo applies it again")
	doc.undo("layer:" + lid)
	check(_ids(doc) == before, "and undo again")
	doc.redo("layer:" + lid)
	var res2 := EarthImport.plan(proj, doc, lid, _opts(["alpha"]))
	check(bool(res2["ok"]) and not bool(res2["summary"]["changed_anything"]) and int(res2["summary"]["total"]["unchanged"]) == 9, "planning the same import again: nothing to change")
	check(EarthImport.apply(doc, lid, res2["entities"]) == null, "applying an empty plan does nothing")
	check(EarthImport.headline(res2["summary"]).begins_with("Nothing to change"), "headline says so")
	# a second city on top of the first
	var res3 := EarthImport.plan(proj, doc, lid, _opts(["alpha", "beta"]))
	check(int(res3["summary"]["total"]["added"]) == 5 and int(res3["summary"]["total"]["unchanged"]) == 9, "adding a city adds only that city")
	EarthImport.apply(doc, lid, res3["entities"])
	check(EarthImport.imported(doc, lid)["cities"] == ["alpha", "beta"], "both cities are in")


func test_hand_made_stay() -> void:
	print("re-import touches only imported things")
	var doc := _load()
	EarthImport.apply(doc, lid, EarthImport.plan(proj, doc, lid, _opts(["alpha", "beta"]))["entities"])
	var mine := doc.add_entity("water_box", lid, {"name": "my_lake", "pos": [500, 1030, 500], "yaw": 0, "size": [30, 30], "depth": 4})
	var lake_json := JC3ProjLoader.entity_json(doc.get_entity(mine))
	var lake0 := JC3ProjLoader.entity_json(doc.get_entity("ent_000000000b01"))
	# the user moves an imported building: the re-import resets it, and says so
	var bld := ""
	for e: Entity in doc.entities.values():
		if e.kind == "building":
			bld = e.id
			break
	var orig_pos: Array = (doc.get_entity(bld).props["pos"] as Array).duplicate()
	doc.set_property(bld, "pos", [999, 0, 999], false)
	var res := EarthImport.plan(proj, doc, lid, _opts(["alpha", "beta"]))
	check(int(res["summary"]["total"]["changed"]) == 1 and int(res["summary"]["total"]["added"]) == 0 and int(res["summary"]["total"]["removed"]) == 0,
		"one imported building was moved: it is the only change (%s)" % str(res["summary"]["total"]))
	check(int(res["summary"]["hand_made_kept"]) == 2, "the dialog can promise: your 2 own entities are not touched")
	EarthImport.apply(doc, lid, res["entities"])
	check(doc.get_entity(bld).props["pos"] == orig_pos, "the moved building is back at its imported place")
	check(JC3ProjLoader.entity_json(doc.get_entity(mine)) == lake_json and JC3ProjLoader.entity_json(doc.get_entity("ent_000000000b01")) == lake0, "both lakes are exactly as they were")
	doc.undo("layer:" + lid)
	check(doc.get_entity(bld).props["pos"] == [999, 0, 999], "undo gives the moved building back")
	# an entity with a source id but no tag is hand-owned: left alone and listed
	doc.redo("layer:" + lid)
	var e: Entity = doc.get_entity(bld)
	e.extra.erase("gen")
	doc.set_property(bld, "pos", [111, 0, 111], false)
	var res2 := EarthImport.plan(proj, doc, lid, _opts(["alpha", "beta"]))
	check((res2["summary"]["hand_owned"] as Array) == [bld] and int(res2["summary"]["total"]["changed"]) == 0, "an untagged building with a source id is hand-owned, not replaced")
	check(EarthImport.notes(res2["summary"]).any(func(n: Dictionary) -> bool: return str(n["text"]).contains("lost their import mark")), "and the note says so")


func test_untick_and_keep() -> void:
	print("unticking a city removes it again; no-prune keeps it")
	var doc := _load()
	EarthImport.apply(doc, lid, EarthImport.plan(proj, doc, lid, _opts(["alpha", "beta"]))["entities"])
	var res := EarthImport.plan(proj, doc, lid, _opts(["alpha"]))
	check(int(res["summary"]["total"]["removed"]) == 5 and int(res["summary"]["total"]["added"]) == 0, "beta ticked off: its 5 entities are removed")
	var keep := EarthImport.plan(proj, doc, lid, _opts(["alpha"], true, true, false))
	check(int(keep["summary"]["total"]["removed"]) == 0 and not bool(keep["summary"]["changed_anything"]), "without the prune option nothing is removed")
	var n_before := doc.entities.size()
	var cmd := EarthImport.apply(doc, lid, res["entities"])
	check(doc.entities.size() == n_before - 5 and cmd.removed.size() == 5, "applied: 5 gone")
	doc.undo("layer:" + lid)
	check(doc.entities.size() == n_before, "undo brings the city back")
	var only_regions := EarthImport.plan(proj, doc, lid, _opts([], true, false))
	check(not bool(only_regions["summary"]["changed_anything"]) and int(only_regions["summary"]["total"]["removed"]) == 0, "regions only: the imported cities are left alone")
	var none := EarthImport.plan(proj, doc, lid, _opts([], false, false))
	check(not bool(none["ok"]) and str(none["error"]) != "", "nothing selected is no plan (%s)" % str(none["error"]).right(60))


func test_frozen_and_empty() -> void:
	print("frozen project, other worlds")
	var doc := _load()
	var res := EarthImport.plan(proj, doc, lid, _opts(["alpha"]))
	doc.frozen = true
	var before := _ids(doc)
	check(EarthImport.apply(doc, lid, res["entities"]) == null and _ids(doc) == before, "a frozen project refuses (nothing changes)")
	check(EarthImportDialog.unavailable(doc).contains("read-only"), "and the action says why: " + EarthImportDialog.unavailable(doc))
	doc.frozen = false
	check(EarthImportDialog.unavailable(doc) == "", "an unfrozen Earth project can import")


func _ctx(doc: Document) -> EditorContext:
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.messages = Messages.new()
	ctx.shortcuts = Shortcuts.new()
	ctx.actions = Actions.new(ctx.shortcuts)
	return ctx


func test_dialog() -> void:
	print("the dialog")
	var doc := _load()
	var ctx := _ctx(doc)
	var dlg := EarthImportDialog.new()
	root.add_child(dlg)
	dlg.setup(ctx, func() -> String: return proj)
	dlg._async = false
	check(dlg.open(), "opens on an Earth project")
	check(dlg.regions_check != null and dlg.regions_check.button_pressed and dlg.regions_check.text.contains("1 regions, 2 countries, 1 restart points"), "regions are ticked: " + dlg.regions_check.text)
	check(dlg.city_checks.keys() == ["alpha", "beta"] and not (dlg.city_checks["alpha"] as CheckBox).button_pressed, "both cities are listed, unticked (none imported yet)")
	check(dlg.prune_check.button_pressed, "removing imported leftovers is on")
	check(dlg.plan.get("summary", {}).get("total", {}).get("added", 0) == 4, "the first plan: regions only, 4 added")
	check(not dlg.get_ok_button().disabled, "Import is enabled")
	check(dlg.table.get_root().get_child_count() >= 3 and dlg.table.get_root().get_child(0).get_text(0) == "Regions", "the table lists the kinds")
	(dlg.city_checks["alpha"] as CheckBox).button_pressed = true
	dlg.plan_now()
	check(int(dlg.plan["summary"]["total"]["added"]) == 9 and dlg.headline.text.begins_with("Will change: 9 added, 2 removed"), "London-style: ticking a city plans it: " + dlg.headline.text)
	check(dlg.notes_box.get_child_count() >= 2, "notes: own entities kept, placeholders removed")
	var n_before := doc.entities.size()
	var cmd := dlg.do_import()
	check(cmd != null and doc.entities.size() == n_before + 9 - 2, "Import applies the plan to the document")
	check(ctx.messages.last()["level"] == Messages.SUCCESS and str(ctx.messages.last()["text"]).contains("Ctrl+Z"), "and posts a success message with the way back")
	dlg.plan_now()
	check(dlg.get_ok_button().disabled and dlg.headline.text.begins_with("Nothing to change"), "planning again: Import is greyed, nothing to change")
	check(dlg.do_import() == null, "a second Import does nothing")
	dlg.regions_check.button_pressed = false
	for k: String in dlg.city_checks:
		(dlg.city_checks[k] as CheckBox).button_pressed = false
	dlg.plan_now()
	check(int(dlg.plan["summary"]["total"]["removed"]) == 5, "alpha's 5 entities show as removed (%s)" % str(dlg.plan["summary"]["total"]))
	dlg.hide()
	dlg.queue_free()
	# a vanilla-world project: no Earth data fits
	var vdoc := Document.new()
	Schemas.use_builtin()
	vdoc.meta = {"project": {"name": "v"}, "layer_dirs": {}}
	vdoc.load_entity("layer", "lay", "", {"name": "L", "kind": "island", "origin": [-16384, -16384]})
	check(EarthImportDialog.unavailable(vdoc).contains("vanilla"), "a vanilla project has no Earth import: " + EarthImportDialog.unavailable(vdoc))
	var d2 := EarthImportDialog.new()
	root.add_child(d2)
	d2.setup(_ctx(_load()), func() -> String: return tmp.path_join("no_such.jc3proj"))
	d2._async = false
	d2.open()
	check(d2._empty.visible and d2.get_ok_button().disabled, "no sources: the empty state shows, Import is greyed")
	d2.queue_free()
	var a := Actions.new(Shortcuts.new())
	a.define("file.import_earth", "Import Earth data...", func() -> void: pass, {"available": func() -> String: return EarthImportDialog.unavailable(vdoc)})
	check(not a.available("file.import_earth")["ok"] and str(a.available("file.import_earth")["reason"]).contains("vanilla"), "the action is greyed with the reason")


func test_availability() -> void:
	print("fit size")
	check(EarthImportDialog.fit_size(Vector2i(1280, 720)) == Vector2i(1100, 640) or EarthImportDialog.fit_size(Vector2i(1280, 720)).x <= 1200, "the dialog fits a 1280 x 720 window: %s" % str(EarthImportDialog.fit_size(Vector2i(1280, 720))))
	check(EarthImportDialog.fit_size(Vector2i(1100, 650)).x >= 860 and EarthImportDialog.fit_size(Vector2i(1100, 650)).y >= 520, "and the minimum window 1100 x 650")


func test_menu_action() -> void:
	print("File menu")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var acts: Actions = main.ctx.actions
	check(acts.has_handler("file.import_earth") and acts.label("file.import_earth") == "Import Earth data...", "File > Import Earth data... is an action")
	check(not acts.available("file.import_earth")["ok"] and str(acts.available("file.import_earth")["reason"]).contains("vanilla"), "greyed on the island project, with the reason")
	check(main.shell._action_items.has("File|file.import_earth"), "and it is a menu item of File")
	check(main.ctx.shortcuts.conflicts().is_empty(), "no key conflicts")
	host.queue_free()


func test_real_europe() -> void:
	print("the real Europe sources")
	var real := Paths.workspace().path_join("build/earth")
	if not FileAccess.file_exists(real.path_join("europe65/regions.json")) or not FileAccess.file_exists(real.path_join("europe65/capitals.json")):
		print("  skip (no build/earth/europe65)")
		return
	OS.set_environment("JC3_EARTH_ROOT", real)
	var doc := _load()
	var info := EarthImport.info(proj)
	var row: Dictionary = {}
	for r: Dictionary in info["sources"]:
		if r["profile"] == "europe65":
			row = r
	check(not row.is_empty() and int(row["regions"]["regions"]) == 5 and int(row["regions"]["provinces"]) == 57 and (row["capitals"]["cities"] as Array).size() == 4, "europe65: 5 regions, 57 countries, 4 cities")
	var names: Array = (row["capitals"]["cities"] as Array).map(func(c: Dictionary) -> String: return str(c["name"]))
	check(names == ["London", "Paris", "Berlin", "Rome"], "London, Paris, Berlin, Rome")
	var opts := {"regions": row["regions"]["path"], "capitals": row["capitals"]["path"], "cities": ["london"], "prune": true, "placeholders": true}
	var t0 := Time.get_ticks_msec()
	var res := EarthImport.plan(proj, doc, lid, opts)
	var ms := Time.get_ticks_msec() - t0
	check(bool(res["ok"]), "the plan is ok: %s" % str(res.get("error", res["summary"].get("errors", ""))))
	var tot: Dictionary = res["summary"]["total"]
	check(int(tot["added"]) == 117 + 84 and int(tot["removed"]) == 0 and (res["summary"]["placeholders_removed"] as Array).size() == 2, "regions (117) and London (84) are added: %s" % str(tot))
	print("  plan took %d ms" % ms)
	var before := _ids(doc)
	t0 = Time.get_ticks_msec()
	var cmd := EarthImport.apply(doc, lid, res["entities"])
	print("  apply took %d ms" % (Time.get_ticks_msec() - t0))
	check(cmd != null and doc.entities.size() == before.size() + 201 - 2, "London and the regions are in the document")
	check(_same(doc, res["entities"]), "the document equals the planner's list")
	var again := EarthImport.plan(proj, doc, lid, opts)
	check(bool(again["ok"]) and not bool(again["summary"]["changed_anything"]), "a second plan: nothing to change")
	opts["cities"] = ["london", "paris", "berlin", "rome"]
	var all := EarthImport.plan(proj, doc, lid, opts)
	check(int(all["summary"]["total"]["added"]) == 332 - 84 and int(all["summary"]["total"]["unchanged"]) == 201, "all four cities: 248 more, London unchanged")
	doc.undo("layer:" + lid)
	check(_ids(doc) == before, "undo restores the 130-entity layer exactly")
	doc.redo("layer:" + lid)
	# the user's way on: Save, open again, import again: nothing is left to do (the numbers survive the editor's own writer)
	var saved := tmp.path_join("t_saved.jc3proj")
	DirAccess.make_dir_recursive_absolute(saved.path_join("layers/earth"))
	for f: String in ["project.json", "layers/earth/layer.json", "layers/earth/heightmap.npy"]:
		DirAccess.copy_absolute(proj.path_join(f), saved.path_join(f))
	check(JC3ProjLoader.new().save_project(doc, saved) == OK, "Save writes the imported project")
	var doc2 := JC3ProjLoader.new().load_project(saved)
	var london_only := opts.duplicate()
	london_only["cities"] = ["london"]
	var res2 := EarthImport.plan(saved, doc2, lid, london_only)
	check(bool(res2["ok"]) and not bool(res2["summary"]["changed_anything"]) and int(res2["summary"]["total"]["unchanged"]) == 201,
		"saved, reopened, planned again: all 201 unchanged (%s)" % str(res2["summary"]["total"]))
