extends SceneTree
## S1 tests: the Scatter brush (core/channels/scatter_channel.gd, ui/panels/scatter_options.gd): a set, a stroke = one Batch of
## members by Poisson-disc (spacing kept, density not exceeded on repainting), locked areas / slope limits skipped, erase and
## undo, 200 rocks in one stroke, the members' streamed location (512 m cells), the Brush panel's Scatter tab in the editor.
## Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_s1_tests.gd
## Exit code 0 = all passed. Writes nothing.

const ROCK := "models/jc_environments/biome_global/rocks/rocks_generic_02/rocks_generic_02_mdm_01.lod"
const BUSH := "models/jc_environments/biome_global/bushes/bush_a.lod"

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
	test_set_and_stroke()
	test_limits()
	test_big_stroke()
	await test_editor()
	EditorTeardown.run()
	print("%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)


func make() -> Array:
	var d := Document.new()
	d.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [1000.0, 2000.0]})
	var c := ScatterChannel.new()
	c.doc = d
	return [d, c]


func brush(r: float, strength: float = 0.5) -> Brush:
	var b := Brush.new()
	b.radius = r
	b.strength = strength
	return b


func stroke(d: Document, c: ScatterChannel, at: Vector2, b: Brush, mods: Dictionary = {}) -> Command:
	c.begin_stroke(mods, at)
	for p: Vector2 in b.begin(at):
		c.dab(p, b)
	var cmd := c.end_stroke()
	if cmd != null:
		d.execute(cmd)
	return cmd


func min_gap(d: Document, ids: Array) -> float:
	var best := INF
	for i in ids.size():
		for j in range(i + 1, ids.size()):
			best = minf(best, d.world_pos(ids[i]).distance_to(d.world_pos(ids[j])))
	return best


func test_set_and_stroke() -> void:
	print("a set and a stroke")
	var dc := make()
	var d: Document = dc[0]
	var c: ScatterChannel = dc[1]
	var g := ScatterChannel.new_set(d, "L", Vector2(1100, 2100), [{"asset": ROCK, "weight": 3.0}, {"asset": BUSH, "weight": 1.0}])
	c.set_id = g
	check(d.get_entity(g).kind == "group" and ScatterChannel.sets_of(d) == [g] and str(d.get_prop(g, "name")) == "scatter_1",
		"New set: a group scatter_1 with a scatter prop, one undo step (%s)" % d.undo_label(d.scope_of(g)))
	var cmd := stroke(d, c, Vector2(1100, 2100), brush(20.0))
	var m := c.members()
	check(cmd != null and m.size() >= 18 and m.size() <= 25, "one dab, 20 m brush, 2 per 100 m²: ~25 wanted, %d placed (spacing permitting)" % m.size())
	check(min_gap(d, m) >= 3.0 - 0.01, "no two closer than the 3 m spacing (%.2f)" % min_gap(d, m))
	var inside := m.all(func(id: String) -> bool: return d.world_pos(id).distance_to(Vector2(1100, 2100)) <= 20.01)
	check(inside, "all inside the brush")
	var e: Entity = d.get_entity(m[0])
	check(e.kind == "prop" and e.parent == g and str(e.props["location"]) == "scatter_scatter_1" and float(e.props["location_grid"]) == 512.0
		and e.props["ground"] == true, "members: props under the set, location scatter_scatter_1 in 512 m cells")
	var rocks := m.filter(func(id: String) -> bool: return d.get_prop(id, "asset") == ROCK).size()
	check(rocks > m.size() / 2, "weights: rocks (×3) outnumber bushes (×1): %d of %d" % [rocks, m.size()])
	var names := {}
	for id: String in m:
		names[str(d.get_prop(id, "name"))] = true
	check(names.size() == m.size(), "every member has its own name")
	var n1 := m.size()
	var sc := d.scope_of(g)
	var again := stroke(d, c, Vector2(1100, 2100), brush(20.0))
	check(c.members().size() - n1 <= 3, "painting the same spot again: the density holds (%d more)" % (c.members().size() - n1))
	if again != null:
		d.undo(sc)
	check(c.members().size() == n1, "one undo per stroke (a stroke that adds nothing makes no undo step)")
	c.mode = 1
	stroke(d, c, Vector2(1100, 2100), brush(10.0))
	var left := c.members().filter(func(id: String) -> bool: return d.world_pos(id).distance_to(Vector2(1100, 2100)) <= 10.0)
	check(left.is_empty() and c.members().size() < n1, "Erase: none left inside 10 m (%d of %d remain)" % [c.members().size(), n1])
	d.undo(sc)
	check(c.members().size() == n1, "undo brings them back")
	c.mode = 0
	stroke(d, c, Vector2(1100, 2100), brush(10.0), {"shift": true})
	check(c.members().filter(func(id: String) -> bool: return d.world_pos(id).distance_to(Vector2(1100, 2100)) <= 10.0).is_empty(),
		"Shift while painting = erase")


func test_limits() -> void:
	print("locked areas, slope, empty set")
	var dc := make()
	var d: Document = dc[0]
	var c: ScatterChannel = dc[1]
	c.set_id = ScatterChannel.new_set(d, "L", Vector2(1100, 2100), [{"asset": ROCK}])
	c.locked = func(w: Vector2) -> int: return 1 if w.x > 1100.0 else 0  # a pad east of x 1100
	stroke(d, c, Vector2(1100, 2100), brush(20.0))
	var m := c.members()
	check(not m.is_empty() and m.all(func(id: String) -> bool: return d.world_pos(id).x <= 1100.0), "nothing on the locked half (%d placed west)" % m.size())
	c.locked = Callable()
	c.ground = func(w: Vector2) -> float: return w.x * 2.0  # 63° everywhere
	var before := c.members().size()
	stroke(d, c, Vector2(1300, 2300), brush(20.0))
	check(c.members().size() == before and c.readout(Vector2(1300, 2300)).contains("too steep"), "a 63° slope (limit 35°): none, and the readout says why")
	c.ground = Callable()
	var g2 := ScatterChannel.new_set(d, "L", Vector2(1500, 2500), [])
	c.set_id = g2
	check(stroke(d, c, Vector2(1500, 2500), brush(20.0)) == null and c.readout(Vector2(1500, 2500)).contains("no models"), "a set without models: nothing, says so")


func test_big_stroke() -> void:
	print("200 rocks in one stroke")
	var dc := make()
	var d: Document = dc[0]
	var c: ScatterChannel = dc[1]
	c.set_id = ScatterChannel.new_set(d, "L", Vector2(1200, 2200), [{"asset": ROCK}])
	var t0 := Time.get_ticks_msec()
	var b := brush(60.0)
	c.begin_stroke({}, Vector2(1200, 2200))
	for p: Vector2 in b.begin(Vector2(1200, 2200)) + b.dabs_along(Vector2(1200, 2200), Vector2(1260, 2200)):
		c.dab(p, b)
	var cmd := c.end_stroke()
	d.execute(cmd)
	var n := c.members().size()
	check(n >= 200, "one stroke: %d rocks in %d ms" % [n, Time.get_ticks_msec() - t0])
	check(d.undo_label(d.scope_of(c.set_id)).contains("Scatter %d" % n), "one undo step: " + d.undo_label(d.scope_of(c.set_id)))
	d.undo(d.scope_of(c.set_id))
	check(c.members().is_empty(), "one undo removes all of them")


func test_editor() -> void:
	print("UI-5: Scatter mode in the editor (declared sections)")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 6:
		await process_frame
	var bp = main.shell.tab_control("brush")
	check(bp is BrushPanel and bp.channel("scatter") is ScatterChannel and bp.channel_ids().has("scatter"), "the Tool panel has a Scatter channel")
	main.shell.run_action("tool.scatter")
	await process_frame
	var w: Node = bp.tool_panel.find_child("scatter_set", true, false)
	check(w != null, "its Set section shows (the scatter_set widget)")
	ModelPrefs.remember("prop", {"asset": ROCK}, "prop rocks_generic_02_mdm_01")
	var g: String = bp.data_sets.new_set()
	var ch: ScatterChannel = bp.channel("scatter")
	await process_frame
	check(g != "" and main.doc.has_entity(g) and (ch.settings()["models"] as Array).size() == 1, "New set: with the Models tab's last pick")
	var setp: PropertyPanel = null
	for pp: PropertyPanel in bp.tool_panel.panels:
		if pp.source is NestedSource:
			setp = pp
	check(setp != null and setp.editors.has("density") and setp.find_child("scatter_models", true, false) != null, "the selected set's section: models and rules")
	(setp.editors["density"] as PropEditor).edited.emit(5.0)
	check(float(ch.settings()["density"]) == 5.0, "density 5 /100 m² stored on the set")
	main.doc.undo(main.doc.scope_of(g))
	check(float(ch.settings()["density"]) == 2.0, "one undo: back to 2")
	check(bp.tool_of("scatter").status().contains("0 members"), "the tool's status: the set and its members: " + bp.tool_of("scatter").status())
	host.queue_free()
	await process_frame
