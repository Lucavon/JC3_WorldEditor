extends SceneTree
## UX tests: the fixes after the independent role-play of the overnight features (build/reports/ux-night.md, build/reports/editor-gaps.md "UX fixes"): a search that finds nothing says what can
## be found; the import dialog says why there is no Roads box and takes a roads file the user picks; the ticks survive Undo ("do it again" finds them as they were); a big import has a
## progress card; the road check's marks have fix buttons and a real position; a double click finishes a road with the point it is on; the unticked boxes have a frame.
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_ux_tests.gd
## Writes only build/ux_test/.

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
	tmp = Paths.workspace().path_join("build/ux_test")
	var out: Array = []
	OS.execute(Paths.python(), ["-X", "utf8", "-E", "-P", Paths.workspace().path_join("tools/editor/test_earth_import.py"), "--fixture", tmp.path_join("fx")], out, true)
	var roads := tmp.path_join("fx/earth/t/roads.json")
	DirAccess.copy_absolute(roads, tmp.path_join("picked_roads.json"))  # the file the user "has"; the data folder itself has no roads
	DirAccess.remove_absolute(roads)
	OS.set_environment("JC3_EARTH_ROOT", tmp.path_join("fx/earth"))
	test_search()
	test_roads_missing()
	test_remembered()
	await test_card()
	await test_fixes()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _ctx(doc: Document) -> EditorContext:
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.messages = Messages.new()
	ctx.shortcuts = Shortcuts.new()
	ctx.actions = Actions.new(ctx.shortcuts)
	return ctx


func _dialog(proj: String) -> Array:
	var doc := JC3ProjLoader.new().load_project(proj)
	var ctx := _ctx(doc)
	var dlg := EarthImportDialog.new()
	root.add_child(dlg)
	dlg.setup(ctx, func() -> String: return proj)
	dlg._async = false
	return [dlg, ctx, doc]


# --- 1: a search that finds nothing -------------------------------------------------------------------------

func test_search() -> void:
	print("a search that finds nothing")
	var proj := tmp.path_join("fx/t.jc3proj")
	var doc := JC3ProjLoader.new().load_project(proj)
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.selection = Selection.new()
	ctx.selection.bind(doc)
	ctx.shortcuts = Shortcuts.new()
	var map := MapView.new()
	map.size = Vector2(1280, 720)
	root.add_child(map)
	map.setup(doc, ctx)
	var pal := AssetsPanel.new()
	root.add_child(pal)
	pal.setup(doc, map, "")
	var find := FinderPanel.new()
	root.add_child(find)
	find.setup(ctx, map, pal)
	find.search.text = "reykjavik"
	find.refresh()
	var kids := find._root.get_children()
	check(kids.size() == 1 and (kids[0].get_metadata(0) as Dictionary).get("type") == "hint", "a hint row, not a blank panel")
	var text: String = kids[0].get_text(0)
	check(text.begins_with("Nothing called 'reykjavik'") and text.contains("2 countries") and text.contains("2 cities"), "it says what can be found: " + text.left(140))
	check(not kids[0].is_selectable(0), "and it is not a result (it cannot be clicked into doing something)")
	var vdoc := Document.new()
	vdoc.meta = {"project": {"name": "v"}, "layer_dirs": {}}
	vdoc.load_entity("layer", "lay", "", {"name": "L", "kind": "island", "origin": [-16384, -16384]})
	check(EarthPlaces.new().empty_hint("x", false).contains("kinds, tools, models"), "a project without places: kinds, tools, models and objects")
	var e := EarthPlaces.for_world(Rect2(-27648, -39936, 65536, 65536))
	check(e.empty_hint("zürich").contains("%d countries" % 2) and e.empty_hint("x").contains("Other cities are not in the data yet"), "with places: the counts of the index and the honest limit")
	map.queue_free()
	find.queue_free()
	pal.queue_free()


# --- 2: roads missing ---------------------------------------------------------------------------------------

func test_roads_missing() -> void:
	print("no road data")
	var proj := tmp.path_join("fx/t.jc3proj")
	var s := _dialog(proj)
	var dlg: EarthImportDialog = s[0]
	check(dlg.open(), "the dialog opens")
	check(dlg.roads_check == null and dlg._choices.get_node_or_null("roads_missing") != null and (dlg._choices.get_node("roads_missing") as CheckBox).disabled, "no Roads box, but a greyed row that says so")
	check((dlg._choices.get_node("roads_missing") as CheckBox).tooltip_text.contains("roads.json") and dlg._choices.get_node_or_null("choose_roads") != null, "the reason is its tooltip, and there is a way to pick a file")
	check(not dlg.use_roads_file(tmp.path_join("fx/earth/t/capitals.json")) and dlg._roads_error.text.contains("has no roads"), "a file that is no road network: refused with the reason: " + dlg._roads_error.text)
	check(not dlg.use_roads_file(tmp.path_join("nothing.json")) and dlg._roads_error.text != "", "a file that is not there: refused")
	check(dlg.use_roads_file(tmp.path_join("picked_roads.json")) and dlg.roads_check != null and dlg.roads_check.text.begins_with("2 roads"), "a roads file made for this world: the Roads box appears")
	check(dlg.roads_check.button_pressed and int(dlg.plan["summary"]["kinds"]["road"]["added"]) == 2, "ticked, and the plan has the 2 roads")
	var cmd := dlg.do_import()
	check(cmd != null and int(EarthImport.imported(s[2], lid)["roads"]) == 2, "and Import brings them")
	dlg.hide()
	dlg.queue_free()


# --- 3: the ticks survive Undo ------------------------------------------------------------------------------

func test_remembered() -> void:
	print("Undo, then do it again")
	var proj := tmp.path_join("fx/t.jc3proj")
	var s := _dialog(proj)
	var dlg: EarthImportDialog = s[0]
	var doc: Document = s[2]
	dlg.open()
	check(dlg.use_roads_file(tmp.path_join("picked_roads.json")), "roads picked")
	(dlg.city_checks["alpha"] as CheckBox).button_pressed = true
	dlg.plan_now()
	var first := int(dlg.plan["summary"]["total"]["added"])
	check(first == 4 + 5 + 2, "regions (4) + the city alpha (5) + the roads (2) = %d" % first)
	var cmd := dlg.do_import()
	check(cmd != null, "imported")
	dlg.hide()
	doc.undo("layer:" + lid)
	check(EarthImport.imported(doc, lid)["roads"] == 0, "Ctrl+Z took it all back")
	dlg.open()  # the real second opening of the dialog
	check((dlg.city_checks["alpha"] as CheckBox).button_pressed and dlg.roads_check != null and dlg.roads_check.button_pressed and dlg.regions_check.button_pressed, "the dialog opens with the same ticks: the city and the roads are still ticked")
	check(int(dlg.plan["summary"]["total"]["added"]) == first, "and the plan brings the same %d things, not the regions alone" % first)
	(dlg.city_checks["alpha"] as CheckBox).button_pressed = false
	dlg.hide()
	dlg.open()
	check(not (dlg.city_checks["alpha"] as CheckBox).button_pressed, "an unticking is remembered too")
	check(dlg.regions_check.has_theme_stylebox_override("normal") and (dlg.city_checks["alpha"] as CheckBox).has_theme_stylebox_override("normal"), "every choice has a visible frame (an unticked box was a dark square on a dark panel)")
	dlg.hide()
	dlg.queue_free()


# --- 4: the progress card --------------------------------------------------------------------------------------

func test_card() -> void:
	print("the progress card")
	var proj := tmp.path_join("fx/t.jc3proj")
	var s := _dialog(proj)
	var dlg: EarthImportDialog = s[0]
	var ctx: EditorContext = s[1]
	var doc: Document = s[2]
	dlg.open()
	dlg.use_roads_file(tmp.path_join("picked_roads.json"))
	dlg.plan_now()
	var before := doc.entities.size()
	var seen: Array = []
	ctx.messages.job_changed.connect(func(j: Dictionary) -> void: seen.append(str(j.get("title", ""))))
	dlg._on_confirmed()
	check(doc.entities.size() == before, "Import starts the card first: nothing is applied in the same frame")
	for i in 4:
		await process_frame
	check(doc.entities.size() > before, "then the import runs")
	check(seen.has("Importing Earth data"), "a progress card 'Importing Earth data' was shown: " + str(seen.slice(0, 3)))
	var last: String = str(ctx.messages.last()["text"])
	check(last.begins_with("Imported ") and last.length() < 80 and last.contains("Save"), "it ends with a short message that keeps the Save advice in view: '%s' (%d characters)" % [last, last.length()])
	dlg.hide()
	dlg.queue_free()


# --- 5: road marks ---------------------------------------------------------------------------------------------

func test_fixes() -> void:
	print("the road check's marks")
	var out: Array = []
	OS.execute(Paths.python(), ["-X", "utf8", "-E", "-P", Paths.workspace().path_join("tools/editor/test_road_window.py"), "--fixture", tmp.path_join("rw")], out, true)
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var ctx: EditorContext = main.ctx
	var doc: Document = main.doc
	var acts: Actions = ctx.actions
	check(acts.has_handler("road.set_graded") and acts.has_handler("road.snap_to_ground"), "both fixes are actions")
	var layer := EarthImport.target_layer(doc)
	var props := {"name": "ux_road", "pos": [0, 0, 0], "yaw": 0, "points": [[0.0, 1100.0, 0.0], [200.0, 1130.0, 0.0], [400.0, 1100.0, 0.0]], "segments": 2, "closed": false, "terrain": "follow"}
	var id := doc.add_entity("road", layer, props)
	ctx.selection.set_single(id)
	check(acts.available("road.set_graded")["ok"], "Set Terrain to graded is offered for a road that follows the ground")
	acts.run("road.set_graded")
	check(str(doc.get_prop(id, "terrain")) == "graded" and not acts.available("road.set_graded")["ok"] and str(acts.available("road.set_graded")["reason"]).contains("points on the ground"), "it grades the road, then says the next step: put the points on the ground")
	var before: Array = (doc.get_prop(id, "points") as Array).duplicate(true)
	var n := FixActions.snap_road_to_ground(ctx, id)
	var after: Array = doc.get_prop(id, "points")
	check(n == 3 and after.size() == 3 and (after[0] as Array)[0] == before[0][0] and (after[1] as Array)[1] != before[1][1], "the points keep their place and take the ground's height (%d points)" % n)
	doc.undo("layer:" + layer)
	check(doc.get_prop(id, "points") == before, "one undo step")
	# the rows carry the fixes and a real place
	var rc: RoadCheckLayer = main.map.layer("road_check")
	rc.model = RoadCheck.parse('{"ok": false, "errors": 1, "warnings": 0, "roads": 1, "issues": [{"severity": "error", "rule": "WIDTH", "kind": "road", "entity": "%s", "name": "ux_road", "msg": "road ux_road is not flat across at (1009, 341): steep", "pos": [1009.0, 341.0], "runs": [], "segments": [], "nodes": [0], "also": false}]}' % id)
	rc.publish()
	var rows: Array = ctx.validator.problems().filter(func(p: Dictionary) -> bool: return str(p["rule"]) == "road.width")
	check(rows.size() == 1 and (rows[0]["fixes"] as Array) == ["road.set_graded", "road.snap_to_ground"] and rows[0]["pos"] is Vector2, "the Problems row has both fix buttons and a place to go to: %s" % str(rows[0]["pos"] if not rows.is_empty() else ""))
	# the Python side: a mark at "(0, 0)" gets the real place
	var py: Array = []
	var code := OS.execute(Paths.python(), ["-X", "utf8", "-E", "-P", "-c", _PY_ZERO.replace("%PROJ%", tmp.path_join("rw/rw.jc3proj").replace("\\", "/")).replace("%WS%", Paths.workspace().replace("\\", "/"))], py, true)
	var txt := "".join(PackedStringArray(py.map(func(x) -> String: return str(x)))).strip_edges()
	check(code == 0 and txt.contains("OK") and not txt.contains("(0, 0)"), "a WIDTH mark the build places at (0, 0) is reported at the failing stretch: " + txt.right(120))
	# a double click finishes a road WITH the point it is on (two presses; a lone press flagged as a double click adds nothing)
	main.palette.start("road")
	var map: MapView = main.map
	var o := doc.world_pos(layer)
	map.focus_rect(Rect2(o + Vector2(500, 500), Vector2(1200, 900)))
	await process_frame
	var press := func(w: Vector2, dbl: bool) -> void:
		var e := InputEventMouseButton.new()
		e.button_index = MOUSE_BUTTON_LEFT
		e.position = map.world_to_screen(w)
		e.double_click = dbl
		e.pressed = true
		map._gui_input(e)
		e.pressed = false
		e.double_click = false
		map._gui_input(e)
	var pts := [o + Vector2(700, 700), o + Vector2(900, 800), o + Vector2(1100, 800)]
	for p: Vector2 in pts:
		press.call(p, false)
	var count0 := doc.ids_of_kind("road").size()
	press.call(o + Vector2(1300, 900), false)
	press.call(o + Vector2(1300, 900), true)
	var roads := doc.ids_of_kind("road")
	check(roads.size() == count0 + 1 and ((doc.get_prop(roads[roads.size() - 1], "points") as Array).size() == 4), "3 clicks and a double click (two presses) on the 4th place: a road of 4 points, the first click after Add > Road is not lost: %d" % (doc.get_prop(roads[roads.size() - 1], "points") as Array).size())
	host.queue_free()


const _PY_ZERO := """
import sys
sys.path.insert(0, r'%WS%/tools/editor')
import road_check as rc
import road_rules
def fake(hm, sites, cvs, nets, classes, spans=None, *a, **k):
    spans.append({'road': 'a', 'rule': 'WIDTH', 'runs': [[[-11100.0, 4600.0], [-11090.0, 4620.0]]]})
    return ['road a is not flat across at (0, 0): the ground is too steep'], [], 1
road_rules.check_network = fake      # what road_check.check_layer runs (through road_window.window) since RL-2
import test_road_window as T
import tempfile, os, json
ents = [e for e in json.load(open(r'%PROJ%/layers/earth/entities.json'))['entities'] if e['name'] == 'a']
r = rc.check_project(r'%PROJ%', {'entities': ents})
msgs = [i['msg'] for i in r['issues']]
pos = [i['pos'] for i in r['issues']]
print('OK' if msgs and '(0, 0)' not in msgs[0] and pos[0] != [0.0, 0.0] else 'BAD ' + str(msgs) + str(pos))
"""
