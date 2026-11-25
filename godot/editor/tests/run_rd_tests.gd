extends SceneTree
## RD tests: RD-7 of docs/work-plans/europe-roads.md, the editor side of the road network: roads in the Earth import (File > Import Earth data: a Roads box, re-import by
## the earth_roads tag, a hand-drawn road never touched), the road layer (boxes built once, culled before any point list, one toggle that also stops picking), and the
## road check on a window (changed lines only, merged into the last answer; a real window check through road_window.py on a 2 x 2-cell fixture).
## Run (from workspace/godot/editor):  ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_rd_tests.gd
## Writes only build/rd_test/ and build/road_check/.

var fails := 0
var checks := 0
var tmp := ""
var lid := "lyr_00000000a001"
const EUROPE := {"size": 65536, "origin": [-27648, -39936]}


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _initialize() -> void:
	_run.call_deferred()


func _py(args: Array) -> String:
	var out: Array = []
	var a: Array = ["-X", "utf8", "-E", "-P"]
	a.append_array(args)
	OS.execute(Paths.python(), a, out, true)
	return "".join(PackedStringArray(out.map(func(x) -> String: return str(x)))).strip_edges()


func _run() -> void:
	tmp = Paths.workspace().path_join("build/rd_test")
	_py([Paths.workspace().path_join("tools/editor/test_earth_import.py"), "--fixture", tmp.path_join("earth_fx")])
	OS.set_environment("JC3_EARTH_ROOT", tmp.path_join("earth_fx/earth"))
	test_import()
	test_road_layer()
	test_polygon_layer()
	test_window_helpers()
	test_window_check()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _ctx(doc: Document) -> EditorContext:
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.messages = Messages.new()
	ctx.shortcuts = Shortcuts.new()
	ctx.actions = Actions.new(ctx.shortcuts)
	ctx.selection = Selection.new()
	ctx.selection.bind(doc)
	return ctx


# --- roads in the Earth import --------------------------------------------------------------------------

func test_import() -> void:
	print("roads in the Earth import")
	var proj := tmp.path_join("earth_fx/t.jc3proj")
	var doc := JC3ProjLoader.new().load_project(proj)
	var info := EarthImport.info(proj)
	var src: Dictionary = (info["sources"] as Array)[0]
	check(src["roads"] is Dictionary and int(src["roads"]["roads"]) == 2 and float(src["roads"]["km"]) > 1.5, "the data lists its roads: %s" % str(src["roads"]))
	var opts := {"regions": "", "capitals": "", "cities": [], "roads": src["roads"]["path"], "prune": true, "placeholders": true}
	var res := EarthImport.plan(proj, doc, lid, opts)
	check(bool(res["ok"]) and int(res["summary"]["kinds"]["road"]["added"]) == 2 and (res["summary"]["tags"] as Array) == ["earth_roads"], "roads only: 2 roads, the earth_roads tag, nothing else touched")
	check((EarthImport.table(res["summary"])[0] as Array)[0] == "Roads", "the table names them: Roads")
	var cmd := EarthImport.apply(doc, lid, res["entities"])
	check(cmd != null and int(EarthImport.imported(doc, lid)["roads"]) == 2, "applied: 2 imported roads")
	var mine := doc.add_entity("road", lid, {"name": "my_road", "pos": [0, 0, 0], "yaw": 0, "points": [[100.0, 1030.0, 100.0], [900.0, 1030.0, 100.0]], "segments": 1, "closed": false})
	var res2 := EarthImport.plan(proj, doc, lid, opts)
	check(not bool(res2["summary"]["changed_anything"]) and int(res2["summary"]["total"]["unchanged"]) == 2, "again: nothing to change, the hand-drawn road is not in the plan's totals")
	check(EarthImport.hand_made(doc, lid) == 4 and doc.has_entity(mine), "your own things are counted and kept (the placeholder pair, the lake, your road)")
	var ctx := _ctx(doc)
	var dlg := EarthImportDialog.new()
	root.add_child(dlg)
	dlg.setup(ctx, func() -> String: return proj)
	dlg._async = false
	check(dlg.open() and dlg.roads_check != null and dlg.roads_check.text == "2 roads, %s km" % str(src["roads"]["km"]), "the dialog has a Roads box: " + (dlg.roads_check.text if dlg.roads_check != null else ""))
	check(dlg.roads_check.button_pressed, "ticked: roads are already in the project (re-import refreshes them)")
	dlg.roads_check.button_pressed = false
	dlg.regions_check.button_pressed = false
	dlg.request_plan()
	check(bool(dlg.plan.get("none", false)) and dlg.get_ok_button().disabled, "roads and regions unticked: nothing is selected, the roads are left alone (not removed)")
	dlg.hide()
	dlg.queue_free()


# --- the road layer ---------------------------------------------------------------------------------------

func _europe_doc(n: int) -> Document:
	Schemas.use_builtin()
	var doc := Document.new()
	doc.meta = {"project": {"name": "t", "world": EUROPE}, "layer_dirs": {}}
	doc.load_entity("layer", "lay", "", {"name": "L", "kind": "island", "origin": [-27648, -39936], "terrain": {"cells": [16, 16]}})
	for i in n:
		var x := 1000.0 + float(i % 30) * 2000.0
		var z := 1000.0 + float(i / 30) * 2000.0
		doc.load_entity("road", "r%d" % i, "lay", {"name": "road_%d" % i, "pos": [0, 0, 0], "yaw": 0,
			"points": [[x, 1030.0, z], [x + 200.0, 1030.0, z + 100.0], [x + 400.0, 1030.0, z]], "segments": 2, "closed": false})
	return doc


func test_road_layer() -> void:
	print("the road layer")
	var doc := _europe_doc(600)
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.shortcuts = Shortcuts.new()
	ctx.project = {"dir": "", "build": ""}
	var map := MapView.new()
	map.size = Vector2(1280, 720)
	root.add_child(map)
	map.setup(doc, ctx)
	var rl := map.layer("roads") as RoadLayer
	check(rl != null and rl.toggle_label() == "Roads" and rl.visible and rl.z < (map.layer("entities") as MapLayer).z, "a Roads layer under the entities, switched by View > Layers > Roads")
	map.fit_world()
	var all := rl.visible_roads(map)
	check(all.size() == 600 and int(rl.stats["built"]) == 600, "the whole map: all 600 roads, 600 boxes built")
	rl.visible_roads(map)
	check(int(rl.stats["built"]) == 0, "asked again: no box is built again")
	map.focus_rect(Rect2(-27648 + 6000, -39936 + 6000, 4000, 4000))
	var near := rl.visible_roads(map)
	var want := 0
	var view := Rect2(map.screen_to_world(Vector2(-6, -6)), map.screen_to_world(map.size + Vector2(6, 6)) - map.screen_to_world(Vector2(-6, -6))).abs()
	for i in 600:
		var x := -27648.0 + 1000.0 + float(i % 30) * 2000.0
		var z := -39936.0 + 1000.0 + float(i / 30) * 2000.0
		if Rect2(x, z, 400, 100).grow(1.0).intersects(view):
			want += 1
	check(near.size() == want and want > 0 and want < 20, "zoomed on 4 km: only the %d roads in view are drawn (of 600)" % near.size())
	map.scale_px = map.min_scale()
	check(rl.visible_roads(map).is_empty(), "zoomed far out a 400 m road is under 2.5 px: none is drawn")
	map.fit_world()
	doc.set_prop_raw("lay", "origin", [-27648.0 + 30000.0, -39936.0])
	doc.bus.entity_changed.emit("lay", ["origin"])
	rl.visible_roads(map)
	check(int(rl.stats["built"]) == 600 and rl.box_of("r1").position == Vector2(-27648.0 + 30000.0 + 3000.0, -39936.0 + 1000.0), "the layer moved by 30 km: every box is built again, at its new place")
	doc.set_prop_raw("lay", "origin", [-27648.0, -39936.0])
	doc.bus.entity_changed.emit("lay", ["origin"])
	doc.remove_entity("r0")
	check(rl.visible_roads(map).size() == 599, "a removed road is gone from the list")
	doc.add_entity("road", "lay", {"name": "new_road", "pos": [0, 0, 0], "yaw": 0, "points": [[500.0, 1030.0, 500.0], [900.0, 1030.0, 500.0]], "segments": 1, "closed": false}, "rnew")
	check(rl.visible_roads(map).size() == 600, "an added road joins it")
	# picking follows the toggle
	var el := map.layer("entities") as EntityLayer
	var p := map.world_to_screen(Vector2(-27648.0 + 31200.0, -39936.0 + 3100.0))  # the middle of road r45 (x 31000, z 3000 in the layer frame), away from the layer's own marker
	var hit := el.pick(map, p)
	check(hit == "r45", "a click on the road picks it: " + hit)
	rl.visible = false
	check(el.pick(map, p) == "", "with the Roads layer off the road is not picked either")
	rl.visible = true
	# the geometry of a road: world points and junction nodes, kept (the drawing needs no per-point work in script)
	var g := rl.geo_of("r45")
	check((g["pts"] as PackedVector2Array).size() == 3 and (g["junc"] as PackedVector2Array).is_empty() and (g["box"] as Rect2).size == Vector2(400, 100), "a road's world points, junction nodes and box are kept")
	map.queue_free()


# --- the road check on a window ---------------------------------------------------------------------------

func _line(doc: Document, id: String, nm: String, to: String = "") -> void:
	var props := {"name": nm, "pos": [0, 0, 0], "yaw": 0, "points": [[0.0, 1030.0, 0.0], [100.0, 1030.0, 0.0]], "segments": 1, "closed": false}
	if to != "":
		props["junctions"] = [{"at": "start", "to": {"road": to, "point": 1}}]
	doc.load_entity("road", id, "lay", props)


func test_window_helpers() -> void:
	print("window check helpers")
	var doc := _europe_doc(0)
	_line(doc, "r1", "a")
	_line(doc, "r2", "b", "a")
	_line(doc, "r3", "c")
	check(RoadCheck.use_window(doc) and not RoadCheck.use_window(Document.new()), "a project with its own world is checked on windows")
	var s0 := RoadCheck.signature(doc)
	check(s0 == RoadCheck.signature(doc) and s0 != "", "the signature is stable")
	doc.load_entity("building", "bld", "lay", {"name": "house", "pos": [5.0, 0.0, 5.0], "yaw": 0})
	check(RoadCheck.signature(doc) == s0, "a building does not change it")
	doc.set_prop_raw("r2", "points", [[0.0, 1030.0, 0.0], [100.0, 1030.0, 50.0]])
	check(RoadCheck.signature(doc) != s0, "a road's point does")
	doc.set_prop_raw("r2", "points", [[0.0, 1030.0, 0.0], [100.0, 1030.0, 0.0]])
	var known := RoadCheck.hashes(doc)
	check(RoadCheck.changed_ids(known, doc).is_empty(), "nothing changed since the snapshot")
	doc.set_prop_raw("r3", "points", [[0.0, 1030.0, 0.0], [100.0, 1030.0, 80.0]])
	check(RoadCheck.changed_ids(known, doc) == ["r3"], "a moved point: that road")
	_line(doc, "r4", "d")
	check((RoadCheck.changed_ids(known, doc) as Array).has("r4") and RoadCheck.changed_ids(known, doc).size() == 2, "a new road counts")
	doc.remove_entity("r1")
	var ch: Array = RoadCheck.changed_ids(known, doc)
	check(ch.has("r2"), "a road whose junction named the removed road 'a' is changed too: %s" % str(ch))
	# merging an answer of a window into the last one
	var old := RoadCheck.new()
	for e: Array in [["r1", "a"], ["r2", "b"], ["r3", "c"]]:
		var i := {"severity": "error", "rule": "FLAT", "kind": "road", "entity": e[0], "name": e[1], "msg": "old", "pos": null, "runs": [], "segments": [], "nodes": [], "also": false}
		old.issues.append(i)
	var nw := RoadCheck.new()
	nw.key = "k2"
	nw.window = {"cells": [0, 0, 1, 1], "seeds": 1, "lines": 2}
	nw.issues.append({"severity": "error", "rule": "WIDTH", "kind": "road", "entity": "r2", "name": "b", "msg": "new", "pos": null, "runs": [], "segments": [], "nodes": [], "also": false})
	nw.issues.append({"severity": "warning", "rule": "FLAT", "kind": "road", "entity": "r1", "name": "a", "msg": "neighbour", "pos": null, "runs": [], "segments": [], "nodes": [], "also": false})
	var m := nw.merged(old, ["r2"])
	var msgs: Array = m.issues.map(func(i: Dictionary) -> String: return "%s:%s" % [i["entity"], i["msg"]])
	msgs.sort()
	check(msgs == ["r1:neighbour", "r2:new", "r3:old"], "the seed and the neighbour it spoke of are replaced, the road it did not look at keeps its old row: %s" % str(msgs))
	check(m.errors == 2 and m.warnings == 1 and not m.ok and m.key == "k2" and m.by_entity.has("r3"), "counts, key and the per-entity index are rebuilt")
	check(nw.merged(null, ["r2"]) == nw, "no earlier answer: this one stands")


func test_window_check() -> void:
	print("a window check through road_window.py")
	var pdir := _py([Paths.workspace().path_join("tools/editor/test_road_window.py"), "--fixture", tmp.path_join("win")])
	if not FileAccess.file_exists(pdir.path_join("project.json")):
		print("  skip (fixture not made: %s)" % pdir.right(80))
		return
	var doc := JC3ProjLoader.new().load_project(pdir)
	var e_id := "ent_000000000005"
	var t0 := Time.get_ticks_msec()
	var r := RoadCheck.run_sync(pdir, doc, "k", [e_id])
	var ms := Time.get_ticks_msec() - t0
	print("  window check took %d ms" % ms)
	check(r != null and not r.window.is_empty() and int(r.window["seeds"]) == 1, "answered by the window check: %s" % (str(r.window) if r != null else "no answer"))
	check(r != null and not r.ok and r.has_errors(e_id) and (r.issues_of(e_id)[0] as Dictionary)["rule"] == "NETWORK", "road e (its junction to b is 200 m off) has the builder's NETWORK error")
	var whole := RoadCheck.run_sync(pdir, doc, "k")
	check(whole != null and whole.window.is_empty() and whole.has_errors(e_id) and whole.errors == r.errors, "the whole-layer check says the same (%d error)" % whole.errors)
	var none := RoadCheck.run_sync(pdir, doc, "k", ["ent_0000000000ff"])
	check(none != null and none.ok and none.issues.is_empty(), "a changed id that is no road: nothing to check, ok")


# --- the polygon layer (Europe's 36,754 border points) ---------------------------------------------------

func _ring(n: int, r: float, noise: float, cx: float, cz: float, seed_: int) -> Array:
	var rng := RandomNumberGenerator.new()
	rng.seed = seed_
	var out: Array = []
	for i in n:
		var a := TAU * float(i) / float(n)
		var rr := r + (rng.randf_range(-noise, noise) if noise > 0.0 else 0.0)
		out.append([cx + cos(a) * rr, 0.0, cz + sin(a) * rr])
	return out


func test_polygon_layer() -> void:
	print("the polygon layer")
	check(PolygonLayer.tolerance_for(0.0104) == 256.0 and PolygonLayer.tolerance_for(0.3) == 8.0 and PolygonLayer.tolerance_for(5.0) == 1.0, "tolerance: 256 m for the whole map, 8 m at 0.3 px/m, 1 m from 1 px a metre on")
	var circle := PackedVector2Array()
	for p: Array in _ring(2000, 1000.0, 0.0, 0.0, 0.0, 1):
		circle.append(Vector2(p[0], p[2]))
	var simp := PolygonLayer.simplify_ring(circle, 8.0)
	var worst := 0.0
	for q in circle:
		var best := INF
		for i in simp.size():
			var a := simp[i]
			var b := simp[(i + 1) % simp.size()]
			var ab := b - a
			var l2 := ab.length_squared()
			var d := q.distance_to(a + ab * clampf((q - a).dot(ab) / l2, 0.0, 1.0)) if l2 > 0.000001 else q.distance_to(a)
			best = minf(best, d)
		worst = maxf(worst, best)
	check(simp.size() < 120 and simp.size() >= 8 and worst <= 8.01, "a 2000-point circle at 8 m: %d points, no original point more than %.2f m from the outline" % [simp.size(), worst])
	var few := PackedVector2Array([Vector2(0, 0), Vector2(100, 0), Vector2(100, 100), Vector2(0, 100)])
	check(PolygonLayer.simplify_ring(few, 256.0) == few, "a small ring is left as it is")
	var doc := _europe_doc(0)
	doc.load_entity("region", "reg", "lay", {"name": "r", "label": "R", "pos": [0, 0, 0], "yaw": 0, "points": _ring(2000, 3000.0, 0.0, 20000.0, 20000.0, 2)})
	doc.load_entity("province", "prov", "reg", {"name": "p", "label": "P", "pos": [0, 0, 0], "yaw": 0, "points": _ring(2000, 800.0, 0.0, 20000.0, 20000.0, 3)})
	doc.load_entity("province", "wild", "reg", {"name": "w", "label": "W", "pos": [0, 0, 0], "yaw": 0, "points": _ring(2000, 700.0, 60.0, 26000.0, 20000.0, 4)})
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.shortcuts = Shortcuts.new()
	ctx.project = {"dir": "", "build": ""}
	var map := MapView.new()
	map.size = Vector2(1280, 720)
	root.add_child(map)
	map.setup(doc, ctx)
	var pl := map.polygon_layer
	var e1 := pl.entry(map, "prov")
	check(int(pl.stats["built"]) == 1 and (e1["pts"] as PackedVector2Array).size() == 2000 and (e1["box"] as Rect2).size.is_equal_approx(Vector2(1600, 1600)), "an entry: its world points and box, made once")
	pl.entry(map, "prov")
	check(int(pl.stats["built"]) == 1, "asked again: not made again")
	var l := pl.lod(e1, 256.0)
	check((l["pts"] as PackedVector2Array).size() < 40 and l["mesh"] is ArrayMesh, "the whole-map level: a few corners and a tint mesh (%d corners)" % (l["pts"] as PackedVector2Array).size())
	var lw := pl.lod(pl.entry(map, "wild"), 1.0)
	check((lw["pts"] as PackedVector2Array).size() > PolygonLayer.FILL_MAX and lw["mesh"] == null, "a ragged 2000-point border at 1 m keeps its corners and is drawn without the tint (%d corners)" % (lw["pts"] as PackedVector2Array).size())
	check(pl.lod(e1, 256.0) == l, "a level is kept")
	doc.set_prop_raw("prov", "points", _ring(2000, 900.0, 0.0, 20000.0, 20000.0, 3))
	doc.bus.entity_changed.emit("prov", ["points"])
	pl.entry(map, "reg")
	pl.stats["built"] = 0
	var e2 := pl.entry(map, "prov")
	pl.entry(map, "reg")
	pl.entry(map, "wild")
	check(e2["box"] != e1["box"] and int(pl.stats["built"]) == 1, "a changed border is made again, the others are not (%d made, %s -> %s)" % [int(pl.stats["built"]), str(e1["box"]), str(e2["box"])])
	pl.stats["built"] = 0
	pl.entry(map, "reg")
	doc.set_prop_raw("lay", "origin", [-27648.0 + 1000.0, -39936.0])
	doc.bus.entity_changed.emit("lay", ["origin"])
	pl.entry(map, "reg")
	check(int(pl.stats["built"]) == 1, "the layer moved: everything under it is made again (%d made)" % int(pl.stats["built"]))
	check(pl.pick_polygon(map, Vector2(-27648.0 + 1000.0 + 20000.0, -39936.0 + 20000.0)) == "prov", "a click inside a province picks the province, not its region (through the boxes)")
	check(pl.pick_polygon(map, Vector2(-27648.0 + 1000.0 + 20000.0 + 2000.0, -39936.0 + 20000.0)) == "reg", "and inside only the region: the region")
	map.queue_free()
