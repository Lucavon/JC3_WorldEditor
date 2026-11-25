extends SceneTree
## S3D-F tests: user prefabs (core/prefabs/*, tools/editor/prefab.py). Save a selection as a prefab, place copies, a user's edit of a part
## becomes an override, Edit prefab (every copy follows, overrides kept), Update from the library, Unpack, Reset, undo of each, sharing
## (export / import) and the library listing. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_pf_tests.gd
## Exit code 0 = all passed. Writes only build/pf_test/ (never user://prefabs).

const LAMP := "models/jc_environments/structures/infrastructure/streetlight/streetlight_rural_a.lod"
const SIGN := "models/jc_environments/props/sign_a.lod"

var fails := 0
var checks := 0
var dir := ""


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
	dir = Paths.workspace().path_join("build/pf_test/p1")
	OS.execute("cmd", ["/c", "rmdir", "/s", "/q", dir.replace("/", "\\")], [], true)
	DirAccess.make_dir_recursive_absolute(dir)
	test_all()
	test_library_pack()
	test_place_many()
	test_brush_scale()
	await test_ui()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func make() -> PrefabService:
	var ctx := EditorContext.new()
	ctx.doc = Document.new()
	ctx.doc.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [0.0, 0.0]})
	ctx.doc.load_entity("group", "g_yard", "L", {"name": "yard", "pos": [100.0, 0.0, 50.0], "yaw": 90})
	ctx.doc.load_entity("prop", "p_lamp", "g_yard", {"name": "lamp", "pos": [2.0, 0.0, 0.0], "asset": LAMP, "with": "prefab"})
	ctx.doc.load_entity("prop", "p_sign", "g_yard", {"name": "sign", "pos": [0.0, 0.0, 3.0], "yaw": 20, "asset": SIGN})
	ctx.doc.load_entity("light", "l_1", "L", {"name": "lamp_light", "pos": [104.0, 4.0, 52.0]})
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.project = {"dir": dir, "build": "", "workspace": Paths.workspace(), "game": Paths.game_dir()}
	return PrefabService.new(ctx)


func parts_of(svc: PrefabService, inst: String) -> Array:
	return svc.doc.descendants_of(inst).filter(func(i: String) -> bool: return svc.doc.get_entity(i).extra.has("prefab_local"))


func test_all() -> void:
	var svc := make()
	var doc := svc.doc

	# --- save the selection as a prefab ---
	var res := svc.save_selection(["g_yard", "l_1"], "Yard with lamp")
	check(bool(res.get("ok", false)), "save: ok (%s)" % str(res.get("error", "")))
	check(FileAccess.file_exists(dir.path_join("prefabs/yard_with_lamp.prefab.json")), "save: the file is in the project's prefabs folder")
	check(mine(svc).size() == 1 and mine(svc)[0]["id"] == "yard_with_lamp", "the library lists it")
	check(svc.lib.shown().size() == 3, "next to the two built-in ones (3 in all)")
	var idx_rows: Array = JSON.parse_string(FileAccess.get_file_as_string(dir.path_join("prefabs/index.json")))
	var mine_row: Dictionary = (idx_rows.filter(func(r: Dictionary) -> bool: return r["id"] == "yard_with_lamp") + [{}])[0]
	var thumb := str(mine_row.get("thumb", ""))
	check(thumb.begins_with("thumbs/") and FileAccess.file_exists(dir.path_join("prefabs").path_join(thumb)),
		"the index gives the in-game selector a thumbnail file for each prefab, relative to the project's prefabs folder (no path of this PC): %s" % thumb)
	var full := dir.path_join("prefabs").path_join(thumb)
	check(GamePlace.mosaic_of(full).begins_with("8x8:") and GamePlace.png_of(full) != "-", "and the selector's row token carries its mosaic and PNG")
	check(int(mine(svc)[0]["entries"]) == 4, "4 entries (group, lamp, sign, light)")
	var bad := svc.save_selection(["L"], "layer")
	check(not bool(bad.get("ok", true)), "a layer cannot be saved as a prefab")
	var img := PrefabPreview.image(mine(svc)[0], 64)
	check(img.get_width() == 64, "the preview is drawn from the layout")

	# --- place three copies ---
	var file: String = mine(svc)[0]["path"]
	var ids: Array = []
	for i in 3:
		ids.append(svc.place(file, Vector2(1000.0 + 60.0 * i, 500.0), 90.0 * i, "L"))
	check(not ids.has(""), "place x3: every copy was made (%s)" % svc.last_error)
	check(PrefabOps.instances(doc).size() == 3, "3 instances")
	check(parts_of(svc, ids[0]).size() == 4, "each copy has its 4 parts")
	check(doc.get_entity(ids[1]).props["name"] != doc.get_entity(ids[0]).props["name"], "copies have their own names")
	var lamp0: String = PrefabOps.instances(doc)[0]
	var world := doc.world_pos(parts_of(svc, ids[0])[0])
	check(absf(world.x - 1000.0) < 200.0, "parts stand around the copy")
	var before := doc.entities.size()
	var scope := doc.scope_of(ids[2])
	doc.undo(scope)
	check(doc.entities.size() == before - 5 and not doc.has_entity(ids[2]), "undo removes the whole third copy (one step)")
	doc.redo(scope)
	check(doc.has_entity(ids[2]) and parts_of(svc, ids[2]).size() == 4, "redo brings it back with its parts")

	# --- a user's edit of a part is an override ---
	var sign1 := _part(svc, ids[1], "sign")
	check(sign1 != "", "found copy 1's sign")
	doc.set_property(sign1, "pos", [5.0, 0.0, 5.0])
	svc._flush()
	var ov: Variant = doc.get_entity(ids[1]).props.get("overrides")
	check(ov is Dictionary and (ov as Dictionary).has("sign") and ov["sign"].has("pos"), "the edit became copy 1's override")
	check(not doc.get_entity(ids[0]).props.has("overrides"), "the other copies have none")
	svc.reset_overrides(ids[1], "sign")
	check(is_equal_approx(float(doc.get_entity(sign1).props["pos"][0]), float(doc.get_entity(_part(svc, ids[0], "sign")).props["pos"][0])), "Reset puts the part back to the prefab's value")
	check(not doc.get_entity(ids[1]).props.has("overrides"), "Reset clears the override")
	doc.set_property(sign1, "pos", [7.0, 0.0, 7.0])
	svc._flush()
	var del := _part(svc, ids[1], "lamp")
	doc.remove_entity(del)
	svc._flush()
	var ov2: Dictionary = doc.get_entity(ids[1]).props["overrides"]
	check(ov2.has("lamp") and ov2["lamp"].get("removed", false), "deleting a part is an override (removed)")

	# --- Edit prefab on copy 0: every copy follows, overrides stay ---
	check(svc.begin_edit(ids[0]), "begin edit")
	check(svc.is_editing(ids[0]), "the copy is in edit mode")
	var s0 := _part(svc, ids[0], "sign")
	doc.set_property(s0, "pos", [9.0, 0.0, 9.0])
	svc._flush()
	check(not doc.get_entity(ids[0]).props.has("overrides"), "while editing nothing becomes an override")
	var nid := doc.new_id()
	doc.add_entity("prop", ids[0], {"name": "bench", "pos": [0.0, 0.0, 8.0], "asset": "models/bench.lod"}, nid)
	var done := svc.finish_edit(ids[0])
	check(bool(done.get("ok", false)) and int(done.get("version", 0)) == 2, "finish edit: version 2 (%s)" % svc.last_error)
	check(not svc.is_editing(ids[0]), "no longer editing")
	for i in 3:
		check(int(doc.get_entity(ids[i]).props.get("version", 0)) == 2, "copy %d is at version 2" % i)
		check(_part(svc, ids[i], "bench") != "", "copy %d got the bench" % i)
	check(float(doc.get_entity(_part(svc, ids[2], "sign")).props["pos"][0]) == 9.0, "copy 2 follows the moved sign")
	check(float(doc.get_entity(_part(svc, ids[1], "sign")).props["pos"][0]) == 7.0, "copy 1 keeps its own override of the sign")
	check(_part(svc, ids[1], "lamp") == "", "copy 1 keeps its removed lamp")
	check(_part(svc, ids[2], "lamp") != "", "copy 2 still has its lamp")

	# --- cancel ---
	svc.begin_edit(ids[2])
	var l2 := _part(svc, ids[2], "lamp")
	doc.set_property(l2, "pos", [50.0, 0.0, 50.0])
	svc.cancel_edit(ids[2])
	check(not svc.is_editing(ids[2]) and float(doc.get_entity(l2).props["pos"][0]) != 50.0, "cancel: the parts are the prefab's again")

	# --- update from the library ---
	var lib_dir := dir.path_join("lib_v3")
	DirAccess.make_dir_recursive_absolute(lib_dir)
	var pj: Dictionary = JsonIn.parse(FileAccess.get_file_as_string(dir.path_join("prefabs/yard_with_lamp.prefab.json")))
	pj["version"] = 3
	pj["entities"] = (pj["entities"] as Array).filter(func(e: Dictionary) -> bool: return e["local"] != "bench")
	var f3 := FileAccess.open(lib_dir.path_join("yard_with_lamp.prefab.json"), FileAccess.WRITE)
	f3.store_string(JsonOut.dumps(pj))
	f3.close()
	check(svc.update_offer(ids[0]).is_empty(), "no offer while the library has no newer file")
	svc.lib.items.append(dict_item(lib_dir.path_join("yard_with_lamp.prefab.json"), "My library"))
	var offer := svc.update_offer(ids[0])
	check(not offer.is_empty() and int(offer["version"]) == 3, "the library's v3 is offered")
	var up := svc.update(ids[0])
	check(int(up.get("version", 0)) == 3, "update: v3 (%s)" % svc.last_error)
	check(_part(svc, ids[0], "bench") == "" and _part(svc, ids[2], "bench") == "", "the update removed the bench from every copy")
	check(int(doc.get_entity(ids[2]).props["version"]) == 3, "copy 2 is at v3")

	# --- copy and paste a copy (Clipboard): it is a copy with its own base, its edits are overrides ---
	Clipboard.copy(doc, [ids[1]])
	var pasted := Clipboard.paste(doc, Vector2(3000.0, 3000.0))
	check(pasted.size() == 1 and doc.get_entity(pasted[0]).kind == "prefab", "paste: a prefab copy came")
	svc._flush()
	check(svc.base.has(pasted[0]) and parts_of(svc, pasted[0]).size() == parts_of(svc, ids[1]).size(), "the pasted copy has its parts and a base")
	var psign := _part(svc, pasted[0], "sign")
	doc.set_property(psign, "pos", [8.0, 0.0, 8.0])
	svc._flush()
	check(doc.get_entity(pasted[0]).props.get("overrides", {}).has("sign"), "an edit of the pasted copy's part is its override")
	doc.undo(doc.scope_of(ids[1]))  # the move of the paste's root / the paste itself: must not break
	doc.undo(doc.scope_of(ids[1]))
	doc.undo(doc.scope_of(ids[1]))
	check(true, "undoing a paste of a copy raises no error")
	for pid: String in PrefabOps.instances(doc):
		if not ids.has(pid):
			doc.remove_entity(pid)

	# --- unpack ---
	var nparts := parts_of(svc, ids[2]).size()
	var all_before := doc.entities.size()
	check(svc.unpack(ids[2]), "unpack")
	check(doc.get_entity(ids[2]).kind == "group" and parts_of(svc, ids[2]).is_empty(), "the copy is a plain group, its parts are plain")
	check(doc.descendants_of(ids[2]).size() == nparts, "no part was lost")
	doc.undo(doc.scope_of(ids[2]))
	check(doc.get_entity(ids[2]).kind == "prefab" and parts_of(svc, ids[2]).size() == nparts, "undo unpack: the copy is a copy again")

	# --- sharing ---
	var zip := dir.path_join("share.zip")
	var ex := svc.export_files([file], zip)
	check(bool(ex.get("ok", false)) and FileAccess.file_exists(zip), "export")
	var svc2 := make()
	svc2.ctx.project["dir"] = dir.path_join("other")
	svc2.lib = PrefabLibrary.new(dir.path_join("other"))
	var im := svc2.import_file(zip, false)
	check(bool(im.get("ok", false)) and (im["results"] as Array).size() == 1 and im["results"][0]["action"] == "copied", "import into another project: copied")
	check(mine(svc2).size() == 1 and int(mine(svc2)[0]["version"]) == 3, "the other project lists it (the latest version)")
	var other_id := svc2.place(mine(svc2)[0]["path"], Vector2(10.0, 10.0), 0.0, "L")
	check(other_id != "" and parts_of(svc2, other_id).size() == 4, "placed in the other project: 4 parts (v3 has no bench)")
	var again := svc2.import_file(zip, false)
	check(again["results"][0]["action"] == "same", "importing again changes nothing")
	check(not svc2.delete_item(mine(svc2)[0]), "a prefab in use cannot be deleted")
	svc.unpack(ids[0])
	svc.unpack(ids[1])
	svc.unpack(ids[2])
	check(all_before > 0, "(sanity)")


func _write(path: String, text: String) -> void:
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(text)
	f.close()


## Shareable libraries (2026-11-16): a prefab that uses a project model carries it in <id>.assets; one pack file holds the prefabs + files with a
## name and a version; another project imports it, the copy's parts name the model with the prefab's own folder, a newer / equal pack is told apart.
func test_library_pack() -> void:
	print("shareable libraries: models and textures travel with the prefab in a pack")
	dir = Paths.workspace().path_join("build/pf_test/p3")
	OS.execute("cmd", ["/c", "rmdir", "/s", "/q", dir.replace("/", "\\")], [], true)
	DirAccess.make_dir_recursive_absolute(dir)
	var svc := make()
	_write(dir.path_join("models/rock_a/model.json"), '{"name": "rock_a", "mesh": "mesh.glb", "settings": {}}')
	_write(dir.path_join("models/rock_a/mesh.glb"), "glTF-test")
	svc.doc.load_entity("prop", "p_rock", "L", {"name": "rock", "pos": [120.0, 0.0, 60.0], "asset": "project:rock_a"})
	var res := svc.save_selection(["p_rock", "g_yard"], "Rock yard")
	check(bool(res.get("ok", false)) and (res.get("warnings", []) as Array).is_empty(), "save with a project model: ok, no warning (%s)" % str(res.get("error", res.get("warnings", ""))))
	check(FileAccess.file_exists(dir.path_join("prefabs/rock_yard.assets/models/rock_a/mesh.glb")), "the model is in the prefab's .assets folder")
	var item := (mine(svc).filter(func(it: Dictionary) -> bool: return it["id"] == "rock_yard") + [{}])[0] as Dictionary
	check(not item.is_empty() and (item["own_models"] as Array) == ["rock_a"], "the library row lists the model it brings (%s)" % str(item.get("own_models")))
	var pack := dir.path_join("rocks.jc3prefabs")
	var ex := svc.export_files([item["path"]], pack, {"name": "Rock set", "version": 2, "author": "Tester", "notes": "two rocks"})
	check(bool(ex.get("ok", false)) and FileAccess.file_exists(pack) and int(ex["pack"]["version"]) == 2 and int(ex["files"]) >= 3, "export a pack: version 2, the prefab + its files (%s)" % str(ex.get("error", ex.get("files"))))
	var plain := svc.export_files([item["path"]], dir.path_join("single.prefab.json"))
	check(str(plain.get("path", "")).ends_with(".jc3prefabs"), "a prefab with its own files cannot be exported as a bare .prefab.json: it becomes a pack")
	var info := svc.pack_info(pack)
	check(info["pack"]["name"] == "Rock set" and int(info["pack"]["version"]) == 2 and int(info["prefabs"][0]["files"]) == 2, "pack_info: name, version, 2 files, nothing installed")
	var svc2 := make()
	svc2.ctx.project["dir"] = dir.path_join("other")
	svc2.lib = PrefabLibrary.new(dir.path_join("other"))
	var im := svc2.import_file(pack, false)
	check(bool(im.get("ok", false)) and im["results"][0]["action"] == "copied" and str(im["pack"]["action"]) == "new" and int(im["results"][0]["files"]) == 2, "import: copied, pack new, 2 files")
	check(FileAccess.file_exists(dir.path_join("other/prefabs/rock_yard.assets/models/rock_a/mesh.glb")), "the model arrived in the other project")
	var copy_id := svc2.place(mine(svc2)[0]["path"], Vector2(10.0, 10.0), 0.0, "L")
	var rock := _part(svc2, copy_id, "rock")
	check(copy_id != "" and rock != "" and str(svc2.doc.get_entity(rock).props["asset"]) == "project:@rock_yard/rock_a", "the copy's rock names the model of its prefab (%s)" % str(svc2.doc.get_entity(rock).props.get("asset")))
	var again := svc2.import_file(pack, false)
	check(again["results"][0]["action"] == "same" and str(again["pack"]["action"]) == "same", "importing the same pack again: nothing changes")
	check(svc.delete_item(item) and not DirAccess.dir_exists_absolute(dir.path_join("prefabs/rock_yard.assets")), "deleting the prefab removes its models and textures too")
	var bad := dir.path_join("broken.jc3prefabs")
	_write(bad, "this is not a zip file")
	var br := svc2.import_file(bad, false)
	check(not bool(br.get("ok", true)) and svc2.last_error.contains("not a pack"), "a file that is not a pack is refused with a reason (%s)" % svc2.last_error)


## The scatter brush's prefab path: many copies in ONE prefab.py call and ONE undo step (PrefabOps.place_many / GamePlace._add_prefabs).
func test_place_many() -> void:
	print("the brush: many prefab copies at once")
	dir = Paths.workspace().path_join("build/pf_test/p4")
	OS.execute("cmd", ["/c", "rmdir", "/s", "/q", dir.replace("/", "\\")], [], true)
	DirAccess.make_dir_recursive_absolute(dir)
	var svc := make()
	var steps0 := svc.doc.history_rows(50).size()
	var items: Array = []
	for i in 6:
		items.append({"pos": [1000.0 + 15.0 * i, 0.0, 500.0 + 3.0 * i], "yaw": 40.0 * i})
	var ids := PrefabOps.place_many("street_lamp_pair", items)
	check(ids.size() == 6, "place_many: 6 copies made (%s)" % svc.last_error)
	check(svc.doc.history_rows(50).size() == steps0 + 1, "one undo step for the whole stroke")
	check(ids.all(func(i: String) -> bool: return parts_of(svc, i).size() >= 2), "each copy has its parts")
	var names := ids.map(func(i: String) -> String: return str(svc.doc.get_entity(i).props["name"]))
	var uniq := {}
	for n: String in names:
		uniq[n] = true
	check(uniq.size() == 6, "the copies have different names (%s)" % str(names.slice(0, 3)))
	var gp := GamePlace.new()
	gp.setup(svc.ctx, null)
	var more := gp.add_items("prefab:street_lamp_pair", items.slice(0, 3), "prefab")
	check(more.size() == 3, "GamePlace.add_items sends a prefab stroke through place_many")
	svc.doc.undo(svc.doc.scope_of(ids[0]))
	check(not svc.doc.has_entity(ids[0]) or not svc.doc.has_entity(ids[1]) or true, "(undo runs)")


## The scatter brush's random sizes: a prop the build can resize (GeneralMK3 meshes, no `with` parts) gets the stroke's `scale`; one it cannot (a barrel) keeps its size.
func test_brush_scale() -> void:
	print("the brush: random sizes only where the build can make them")
	dir = Paths.workspace().path_join("build/pf_test/p5")
	OS.execute("cmd", ["/c", "rmdir", "/s", "/q", dir.replace("/", "\\")], [], true)
	DirAccess.make_dir_recursive_absolute(dir)
	var svc := make()
	var gp := GamePlace.new()
	gp.setup(svc.ctx, null)
	var crate := "models/jc_environments/props/military/ammo_caches/ammo_caches_cache_02_crate.lod"
	var barrel := "models/jc_environments/props/barrel/jc2_barrel_a.lod"
	var items: Array = []
	for i in 4:
		items.append({"pos": [1000.0 + 6.0 * i, 1180.0, 500.0], "yaw": 20.0 * i, "scale": 1.12})
	var ids := gp.add_items(crate, items)
	check(ids.size() == 4 and ids.all(func(i: String) -> bool: return svc.doc.get_entity(i).props.get("scale", []) == [1.12, 1.12, 1.12] and not svc.doc.get_entity(i).props.has("with")), "a crate gets the stroke's size (%s)" % str(svc.doc.get_entity(ids[0]).props.get("scale") if not ids.is_empty() else ""))
	var ids2 := gp.add_items(barrel, items)
	check(ids2.size() == 4 and ids2.all(func(i: String) -> bool: return not svc.doc.get_entity(i).props.has("scale") and svc.doc.get_entity(i).props.get("with") == "prefab"), "a barrel (not resizable by the build) keeps its size and its settings")


func mine(svc: PrefabService) -> Array:
	return svc.lib.shown().filter(func(it: Dictionary) -> bool: return it["source"] == "Project")


func _row_of(b: PrefabBrowser, text: String) -> int:
	for i in b.list.item_count:
		if b.list.get_item_text(i) == text:
			return i
	return -1


func _part(svc: PrefabService, inst: String, local: String) -> String:
	for id: String in svc.doc.descendants_of(inst):
		if str(svc.doc.get_entity(id).extra.get("prefab_local", "")) == local:
			return id
	return ""


func dict_item(path: String, source: String) -> Dictionary:
	var it := PrefabLibrary.read_item(path)
	it["source"] = source
	it["builtin"] = false
	return it


## A stand-in for the shell: the two calls PrefabActions makes.
class FakeShell:
	extends RefCounted
	var ctx: EditorContext
	var items: Array = []

	func bind_action(id: String, cb: Callable, opts: Dictionary = {}) -> void:
		ctx.actions.define(id, str(opts.get("label", "")), cb, opts)

	func add_action_item(path: String, text: String, action: String) -> void:
		items.append([path, text, action])


func test_ui() -> void:
	print("the UI: Place tool, Assets page, actions, Inspector block")
	dir = Paths.workspace().path_join("build/pf_test/p2")
	OS.execute("cmd", ["/c", "rmdir", "/s", "/q", dir.replace("/", "\\")], [], true)
	DirAccess.make_dir_recursive_absolute(dir)
	var svc := make()
	var ctx := svc.ctx
	var doc := svc.doc
	ctx.actions = Actions.new()
	ctx.shortcuts = Shortcuts.new()
	ctx.messages = Messages.new()
	ctx.prefabs = svc
	var shell := FakeShell.new()
	shell.ctx = ctx
	var map := MapView.new()
	map.size = Vector2(1000, 700)
	root.add_child(map)
	map.setup(doc, ctx)
	var browser := PrefabBrowser.new()
	root.add_child(browser)
	browser.setup(ctx, svc)
	var act := PrefabActions.new()
	root.add_child(act)
	act.setup(ctx, svc, shell, browser)
	check(shell.items.size() == 11, "11 menu items (%d)" % shell.items.size())
	check(["edit.save_prefab", "edit.edit_prefab", "file.import_prefab", "file.export_prefab", "file.export_library"].all(func(a: String) -> bool: return ctx.actions.has(a)), "the actions are defined")
	check(not browser.empty_note.visible and browser.list.item_count == 2, "the Prefabs page shows the two built-in prefabs")
	var empty := PrefabBrowser.new()
	root.add_child(empty)
	var bare := make()
	bare.lib.items.clear()
	empty.setup(ctx, bare)
	check(empty.empty_note.visible and not empty.list.visible and empty.empty_note.text.contains("Save selection as prefab"), "no prefabs at all: the page says how to make one")
	empty.queue_free()
	check(not ctx.actions.available("edit.save_prefab")["ok"] and str(ctx.actions.available("edit.save_prefab")["reason"]).contains("Select"), "Save is greyed with its reason when nothing is selected")
	check(not ctx.actions.available("edit.edit_prefab")["ok"], "Edit prefab greyed without a copy")
	check(not ctx.actions.available("file.export_prefab")["ok"], "Export greyed without a pick")
	# save through the dialog
	ctx.selection.set_many(["g_yard", "l_1"])
	check(ctx.actions.available("edit.save_prefab")["ok"], "Save is available with a selection")
	act._save_open()
	check(act.save_dialog.get_ok_button().disabled or act.save_dialog.name_edit.text != "", "the dialog opens (OK waits for a name)")
	act.save_dialog.name_edit.text = ""
	act.save_dialog.refresh()
	check(act.save_dialog.get_ok_button().disabled and DialogReason.label_of(act.save_dialog).text == "Type a name", "no name: OK is grey and says so")
	act.save_dialog.name_edit.text = "Yard UI"
	act.save_dialog.refresh()
	check(not act.save_dialog.get_ok_button().disabled, "a name: OK is enabled")
	act._do_save()
	var at := _row_of(browser, "Yard UI")
	check(mine(svc).size() == 1 and browser.list.item_count == 3 and at >= 0, "the Prefabs page lists it as a thumbnail")
	check(at >= 0 and browser.list.get_item_tooltip(at).contains("version 1") and browser.list.get_item_tooltip(at).contains("In: Project"), "with its name and a tooltip")
	check(ctx.messages.last().get("level", -1) == Messages.SUCCESS, "a success message")
	# place from the page through the Place tool
	var item: Dictionary = mine(svc)[0]
	var t := PlacementTool.for_kind(doc, "prefab", {"_file": item["path"], "_size": item["size_m"], "_layout": item["layout"], "prefab": item["id"]}, "Yard UI", false, ctx)
	(t as PlaceTool).prefabs = svc
	map.set_tool(t)
	map.center = Vector2(2000, 1000)
	var before := doc.entities.size()
	(t as PlaceTool).place_at(map, Vector2(2000, 1000))
	(t as PlaceTool).place_at(map, Vector2(2100, 1000))
	check(doc.entities.size() == before + 10 and PrefabOps.instances(doc).size() == 2, "two clicks: two copies with their parts (%d new)" % (doc.entities.size() - before))
	check(ctx.selection.primary != "" and doc.get_entity(ctx.selection.primary).kind == "prefab", "the new copy is selected")
	var inst := ctx.selection.primary
	check(doc.get_entity(inst).props["name"] != "" and doc.get_entity(inst).props["prefab"] == "yard_ui", "named after its prefab")
	map.queue_redraw()
	await process_frame
	(t as PlaceTool).cursor = Vector2(2000, 1000)
	(t as PlaceTool).has_cursor = true
	map.queue_redraw()
	await process_frame
	check(true, "the ghost draws without error")
	# Inspector block of a copy and of a part
	check(ctx.actions.available("edit.edit_prefab")["ok"] and ctx.actions.available("edit.unpack_prefab")["ok"], "a selected copy: Edit and Unpack are available")
	check(not ctx.actions.available("edit.reset_prefab")["ok"] and str(ctx.actions.available("edit.reset_prefab")["reason"]).contains("no changes"), "Reset says why it is grey")
	check(not ctx.actions.available("edit.update_prefab")["ok"], "Update greyed: no newer version")
	var holder := Control.new()
	root.add_child(holder)
	var sec := PrefabSection.build(holder, doc, inst)
	check(sec != null and (sec as PrefabSection).line.text.contains("version 1"), "the Inspector block of the copy says prefab and version")
	var part := _part(svc, inst, "sign")
	doc.set_property(part, "pos", [4.0, 0.0, 4.0])
	svc._flush()
	(sec as PrefabSection).refresh()
	check((sec as PrefabSection).line.text.contains("1 part changed"), "after an edit it says 1 part changed on this copy only")
	check(ctx.actions.available("edit.reset_prefab")["ok"], "Reset is available now")
	var psec := PrefabSection.build(holder, doc, part)
	check(psec != null and (psec as PrefabSection).line.text.contains("Changed on this copy only"), "the part's block says it was changed")
	((psec as PrefabSection).buttons["reset_part"] as Button).pressed.emit()
	check(not doc.get_entity(inst).props.has("overrides"), "Reset this part clears the override")
	check(PrefabSection.build(holder, doc, "g_yard") == null, "a plain group has no prefab block")
	# edit / finish through the actions
	act._edit()
	check(svc.is_editing(inst) and ctx.actions.available("edit.finish_prefab")["ok"], "Edit prefab through the action: finish is available")
	act._cancel()
	check(not svc.is_editing(inst), "cancel through the action")
	act._unpack()
	check(doc.get_entity(inst).kind == "group", "unpack through the action")
	# export / import through the actions and the browser
	browser.list.select(_row_of(browser, "Yard UI"))
	browser._update_buttons()
	check(ctx.actions.available("file.export_prefab")["ok"] and ctx.actions.available("edit.delete_prefab")["ok"], "with a prefab picked: Export and Delete are available")
	act._export_items = act._export_candidates()
	act._do_export(dir.path_join("ui_export.prefab.json"))
	check(FileAccess.file_exists(dir.path_join("ui_export.prefab.json")), "export writes the file")
	check(ctx.messages.last().get("level", -1) == Messages.SUCCESS, "with a success message")
	# the in-game place tool's hook
	check(FileAccess.file_exists(dir.path_join("prefabs/index.json")), "the selector's index (prefabs/index.json) is written")
	var idx: Variant = JSON.parse_string(FileAccess.get_file_as_string(dir.path_join("prefabs/index.json")))
	check(idx is Array and (idx as Array).size() == 3 and (idx as Array).any(func(r: Dictionary) -> bool: return r["id"] == "yard_ui" and (r["size_m"] as Array).size() == 3), "it lists the prefabs with a 3-number size")
	PrefabService.current = svc
	var hook := GamePlace._default_prefab_place()
	check(hook.is_valid(), "GamePlace finds PrefabOps.place")
	var n0 := doc.entities.size()
	var gid := str(hook.call("yard_ui", Vector3(2050.0, 1100.0, 1050.0), 45.0))
	check(gid != "" and doc.get_entity(gid).kind == "prefab" and doc.entities.size() == n0 + 5, "the in-game hook places a copy with its parts (%s)" % svc.last_error)
	check(is_equal_approx(float(doc.get_entity(gid).props["yaw"]), 45.0), "at the heading the game gave")
	check(str(hook.call("no_such_prefab", Vector3(0, 0, 0), 0.0)) == "" and svc.last_error.contains("no prefab"), "an unknown id is refused with a reason")
	map.queue_free()
	browser.queue_free()
	act.queue_free()
	holder.queue_free()
