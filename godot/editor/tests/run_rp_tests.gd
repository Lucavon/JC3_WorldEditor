extends SceneTree
## Restart points and roads (build/reports/rd-pilot.md finding 2, build/reports/editor-gaps.md "Restart points under road banks"): a road's bank buries a restart point at a fixed height
## (or the build refuses it on a steep bank). While the layer has a road, the restart points the Earth import owns follow the ground; the user's own are never touched but reported; the dialog
## says so before Import. The planner is tools/editor/earth_import.py (test_earth_import.py has its own 43 tests, the real data included); this suite drives the dialog and the undo step.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_rp_tests.gd
## Writes only build/rp_test/.

var fails := 0
var checks := 0
var tmp := ""
var lid := "lyr_00000000a001"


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
	tmp = Paths.workspace().path_join("build/rp_test")
	var out: Array = []
	OS.execute(Paths.python(), ["-X", "utf8", "-E", "-P", Paths.workspace().path_join("tools/editor/test_earth_import.py"), "--fixture", tmp.path_join("fx")], out, true)
	OS.set_environment("JC3_EARTH_ROOT", tmp.path_join("fx/earth"))
	test_together()
	test_switch_and_undo()
	test_users_point()
	test_real_data()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _dialog(proj: String) -> Array:
	var doc := JC3ProjLoader.new().load_project(proj)
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.messages = Messages.new()
	ctx.shortcuts = Shortcuts.new()
	ctx.actions = Actions.new(ctx.shortcuts)
	var dlg := EarthImportDialog.new()
	root.add_child(dlg)
	dlg.setup(ctx, func() -> String: return proj)
	dlg._async = false
	return [dlg, ctx, doc]


## The entity's project-file form ({name, pos, props...}) by name, {} when it is not there.
func _by_name(doc: Document, nm: String) -> Dictionary:
	for e: Entity in doc.entities.values():
		var j := JC3ProjLoader.entity_json(e)
		if str(j.get("name", "")) == nm:
			return j
	return {}


func _only(dlg: EarthImportDialog, regions: bool, roads: bool) -> void:
	dlg.regions_check.set_pressed_no_signal(regions)
	if dlg.roads_check != null:
		dlg.roads_check.set_pressed_no_signal(roads)
	for k: String in dlg.city_checks:
		(dlg.city_checks[k] as CheckBox).set_pressed_no_signal(false)
	dlg.plan_now()


## [points, switched] of a plan summary (the JSON numbers come back as floats).
func _rf(summary: Dictionary) -> Array:
	var r: Dictionary = summary.get("restart_follow", {})
	return [int(r.get("points", 0)), int(r.get("switched", 0))]


func _note(summary: Dictionary, level: String, part: String) -> String:
	for n: Dictionary in EarthImport.notes(summary):
		if str(n["level"]) == level and str(n["text"]).contains(part):
			return str(n["text"])
	return ""


# --- the regions and the roads in one import ---------------------------------------------------------------------

func test_together() -> void:
	print("regions and roads in one import")
	var s := _dialog(tmp.path_join("fx/t.jc3proj"))
	var dlg: EarthImportDialog = s[0]
	var doc: Document = s[2]
	check(dlg.open() and dlg.roads_check != null and not dlg.roads_check.button_pressed, "the dialog opens with the Roads box there, unticked: roads are opt-in")
	_only(dlg, true, true)
	var sm: Dictionary = dlg.plan["summary"]
	check(_rf(sm) == [1, 1], "the plan says: 1 restart point follows the ground, 1 switched now: " + str(_rf(sm)))
	var txt := _note(sm, "dim", "restart point follows the ground")
	check(txt != "" and txt.contains("buried or refused") and txt.contains("1 switches from a fixed height now"), "and the dialog says why before Import: " + txt)
	check(not dlg.get_ok_button().disabled, "Import is not blocked by it")
	dlg.do_import()
	var p := _by_name(doc, "rp_aaa")
	check(p["props"]["ground"] == true and absf(float(p["pos"][1]) - 0.3) < 1e-6 and absf(float(p["pos"][0]) - 21548.0) < 1e-3 and absf(float(p["pos"][2]) - 36886.0) < 1e-3, "rp_aaa follows the ground: y 0.3, x / z in the layer: " + str(p["pos"]))
	check(float(p["props"].get("ground_m", 0)) == 7.0, "the generator's own props stay")
	dlg.hide()
	dlg.open()
	_only(dlg, true, true)
	check(not bool(dlg.plan["summary"]["changed_anything"]), "importing it again changes nothing")
	dlg.hide()
	dlg.queue_free()


# --- the roads come after the regions: the points already in the layer switch, and Undo puts them back ----------

func test_switch_and_undo() -> void:
	print("roads after regions, then Undo")
	var s := _dialog(tmp.path_join("fx/t.jc3proj"))
	var dlg: EarthImportDialog = s[0]
	var doc: Document = s[2]
	dlg.open()
	_only(dlg, true, false)
	check(_rf(dlg.plan["summary"]) == [0, 0] and _note(dlg.plan["summary"], "dim", "follow") == "", "regions alone: no road, the points keep the generator's fixed height, nothing is said")
	dlg.do_import()
	var fixed := _by_name(doc, "rp_aaa")
	check(fixed["props"]["ground"] == false and absf(float(fixed["pos"][1]) - 1031.3) < 1e-6, "installed state: fixed height 1031.3")
	dlg.hide()
	dlg.open()
	_only(dlg, false, true)
	var sm: Dictionary = dlg.plan["summary"]
	check(int(sm["kinds"]["road"]["added"]) == 2 and int(sm["kinds"]["restart_point"]["changed"]) == 1, "now only the roads: 2 roads added, and the restart point of the regions is changed")
	check(_note(sm, "dim", "1 switches from a fixed height now") != "", "the preview says so")
	check(not dlg.get_ok_button().disabled, "Import is on")
	dlg.do_import()
	var p := _by_name(doc, "rp_aaa")
	check(p["props"]["ground"] == true and absf(float(p["pos"][1]) - 0.3) < 1e-6, "the point switched to the ground")
	check(int(EarthImport.imported(doc, lid)["roads"]) == 2, "with the roads in")
	doc.undo("layer:" + lid)
	var back := _by_name(doc, "rp_aaa")
	check(back["props"]["ground"] == false and absf(float(back["pos"][1]) - 1031.3) < 1e-6 and int(EarthImport.imported(doc, lid)["roads"]) == 0, "Ctrl+Z: the roads are gone and the point is at its fixed height again, exactly")
	dlg.hide()
	dlg.open()
	_only(dlg, false, true)
	check(_rf(dlg.plan["summary"]) == [1, 1], "and doing it again brings the same switch")
	dlg.hide()
	dlg.queue_free()


# --- the user's own restart point ----------------------------------------------------------------------------------

func test_users_point() -> void:
	print("a restart point of the user's")
	var s := _dialog(tmp.path_join("fx/t.jc3proj"))
	var dlg: EarthImportDialog = s[0]
	var doc: Document = s[2]
	dlg.open()
	_only(dlg, true, false)
	dlg.do_import()
	dlg.hide()
	var prov := _by_name(doc, "Province_AAA")
	var near := {"id": "ent_00000000e001", "kind": "restart_point", "name": "mine_near", "parent": prov["id"], "pos": [21848.0, 1031.0, 36936.0], "yaw": 0, "props": {"ground": false}}
	var far := {"id": "ent_00000000e002", "kind": "restart_point", "name": "mine_far", "parent": prov["id"], "pos": [24648.0, 1031.0, 36936.0], "yaw": 0, "props": {"ground": false}}
	doc.insert_raw(JC3ProjLoader.entity_from_json(near))
	doc.insert_raw(JC3ProjLoader.entity_from_json(far))
	dlg.open()
	_only(dlg, false, true)
	var sm: Dictionary = dlg.plan["summary"]
	var w := _note(sm, "warn", "keep a fixed height")
	check(w.contains("mine_near") and not w.contains("mine_far") and w.contains("Ground"), "the dialog warns about the point that has a road 200 m away, and only that one: " + w.left(150))
	check(not dlg.get_ok_button().disabled, "a warning does not block the import")
	dlg.do_import()
	var n := _by_name(doc, "mine_near")
	check(n["props"]["ground"] == false and float(n["pos"][1]) == 1031.0 and _by_name(doc, "mine_far")["props"]["ground"] == false, "the user's points are as they were")
	check(_by_name(doc, "rp_aaa")["props"]["ground"] == true, "the importer's own point follows the ground")
	dlg.hide()
	dlg.queue_free()


# --- the real regions and the real tier M network in a Europe-shaped project ------------------------------------------

func test_real_data() -> void:
	print("the real regions and the real tier M network")
	var ws := Paths.workspace()
	var regions := ws.path_join("build/earth/europe65/regions.json")
	var roads := ws.path_join("build/overnight/rd-net/tierM/roads.json")
	if not FileAccess.file_exists(regions) or not FileAccess.file_exists(roads):
		print("  (no real regions / tier M roads on this machine: skipped)")
		return
	var root := tmp.path_join("real/earth/real")
	DirAccess.make_dir_recursive_absolute(root)
	DirAccess.copy_absolute(regions, root.path_join("regions.json"))
	DirAccess.copy_absolute(roads, root.path_join("roads.json"))
	OS.set_environment("JC3_EARTH_ROOT", tmp.path_join("real/earth"))
	var s := _dialog(tmp.path_join("fx/t.jc3proj"))
	var dlg: EarthImportDialog = s[0]
	var doc: Document = s[2]
	dlg.open()
	check(dlg.regions_check != null and dlg.roads_check != null, "the dialog lists the real regions and the roads")
	_only(dlg, true, false)
	dlg.do_import()
	var fixed := 0
	for e: Entity in doc.entities.values():
		if e.kind == "restart_point" and JC3ProjLoader.entity_json(e).get("gen", "") == "earth" and not bool(e.props.get("ground", true)):
			fixed += 1
	check(fixed == 55, "the installed state: all 55 restart points at a fixed height (%d)" % fixed)
	dlg.hide()
	dlg.open()
	_only(dlg, false, true)
	var sm: Dictionary = dlg.plan["summary"]
	check(_rf(sm) == [55, 55] and int(sm["kinds"]["restart_point"]["changed"]) == 55, "the network switches all 55: " + str(_rf(sm)))
	check(int(sm["kinds"]["road"]["added"]) > 100 and sm["errors"] == [] and sm["warnings"] == [], "with %d roads, no error, no warning" % int(sm["kinds"]["road"]["added"]))
	dlg.do_import()
	var follow := 0
	for e: Entity in doc.entities.values():
		var j := JC3ProjLoader.entity_json(e)
		if e.kind == "restart_point" and j.get("gen", "") == "earth" and bool(e.props.get("ground", true)) and absf(float(j["pos"][1]) - 0.3) < 1e-6:
			follow += 1
	check(follow == 55, "after the import: 55 follow the ground (%d)" % follow)
	doc.undo("layer:" + lid)
	fixed = 0
	for e: Entity in doc.entities.values():
		if e.kind == "restart_point" and JC3ProjLoader.entity_json(e).get("gen", "") == "earth" and not bool(e.props.get("ground", true)):
			fixed += 1
	check(fixed == 55 and int(EarthImport.imported(doc, lid)["roads"]) == 0, "Ctrl+Z puts all 55 back at their fixed height and takes the roads out")
	dlg.hide()
	dlg.queue_free()
