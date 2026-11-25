extends SceneTree
## POP / I-FIT / curves tests: finishing a road or placing something only selects (no floating property window), the Inspector never needs more
## than a 340 px dock (vec rows stack their label above, drop-downs and slider give way), and the curve helpers live once in core/curves.gd.
## Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_pop_tests.gd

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
	await test_fit()  # first: test_curves builds a stub project, which switches the schemas to the built-in ones
	test_curves()
	test_drop_handlers()
	test_widget_registry()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_curves() -> void:
	print("Curves: one copy of the curve helpers")
	var doc: Document = StubProjectLoader.new().make_test_project()
	doc.load_entity("road", "t_r", "ent_island", {"name": "r", "pos": Vector2(0, 0), "points": [[0.0, 5.0, 0.0], [100.0, 5.0, 0.0], [100.0, 5.0, 100.0]], "closed": false})
	doc.load_entity("rail", "t_rail", "ent_island", {"name": "rail", "pos": Vector2(0, 0), "points": [[0.0, 5.0, 0.0], [10.0, 5.0, 0.0]]})
	doc.load_entity("patrol_path", "t_pp", "ent_island", {"name": "pp", "pos": Vector2(0, 0), "points": [[0.0, 5.0, 0.0], [10.0, 5.0, 0.0]]})
	doc.load_entity("region", "t_reg", "ent_island", {"name": "reg", "pos": Vector2(0, 0), "points": [[0.0, 0.0, 0.0], [50.0, 0.0, 0.0], [50.0, 0.0, 50.0], [0.0, 0.0, 50.0]]})
	check(Curves.is_curve(doc, "t_r") and not Curves.is_polygon(doc, "t_r"), "a road is a curve")
	check(Curves.is_polygon(doc, "t_reg") and not Curves.is_curve(doc, "t_reg"), "a region with points is a polygon")
	check(not Curves.is_curve(doc, "ent_church") and not Curves.is_curve(doc, "nope"), "a building / an unknown id is neither")
	check(Curves.CURVE_KINDS == Placement.CURVE_KINDS and "air_spline" in Curves.CURVE_KINDS, "Placement shares the kind list")
	check(not Curves.is_closed(doc, "t_r") and Curves.is_closed(doc, "t_rail") and not Curves.is_closed(doc, "t_pp") and Curves.is_closed(doc, "t_reg"),
		"closed: road with closed=false no, rail yes, patrol path never, polygon always")
	var wp := Curves.world_points(doc, "t_r")
	var o := doc.world_pos("ent_island")
	check(wp.size() == 3 and wp[1].is_equal_approx(o + Vector2(100, 0)), "world points are in the layer's frame: " + str(wp))
	check(Curves.world_points(doc, "ent_church").is_empty(), "no points for a building")
	var to_s := func(w: Vector2) -> Vector2: return w - o
	var to_w := func(s: Vector2) -> Vector2: return s + o
	var hit := Curves.nearest_on_line(doc, "t_r", Vector2(60, 7), to_s, to_w)
	check(absf(hit["dist"] - 7.0) < 0.001 and hit["index"] == 0 and (hit["point"] as Vector2).is_equal_approx(o + Vector2(60, 0)), "nearest point on the first segment")
	check(Curves.nearest_on_line(doc, "ent_church", Vector2.ZERO, to_s, to_w).is_empty(), "no line, no hit")
	var closing := Curves.nearest_on_line(doc, "t_rail", Vector2(5, 3), to_s, to_w)
	check(closing["index"] in [0, 1] and absf(closing["dist"] - 3.0) < 0.001, "a closed line has its closing edge")


func test_fit() -> void:
	print("I-FIT / POP: the Inspector at 340 px")
	var host := Control.new()
	host.custom_minimum_size = Vector2(1280, 800)
	root.add_child(host)
	var main: Control = load("res://main.tscn").instantiate()
	host.add_child(main)
	for i in 8:
		await process_frame
	main.shell.set_dock_width("right", 340)
	for i in 10:
		await process_frame
	var doc: Document = main.doc
	var seen := {}
	var worst := 0.0
	var worst_kind := ""
	var stacked := true
	for id in doc.entities:
		var k: String = doc.get_entity(id).kind
		if seen.has(k):
			continue
		seen[k] = true
		main.map.selection.set_single(id)
		await process_frame
		await process_frame
		var pn: PropertyPanel = main.inspector.panel
		var w := pn.get_combined_minimum_size().x
		if w > main.inspector.size.x - 14.0:
			_dump(pn, 0)
		if w > worst:
			worst = w
			worst_kind = k
		for r: String in pn.rows:
			var d: Dictionary = pn.editors[r].def
			if PropEditor.wants_full_width(d) and not ((pn.rows[r] as Control).get_child(0) is VBoxContainer):
				stacked = false
	var avail: float = main.inspector.size.x - 14.0
	check(seen.size() >= 6 and worst <= avail, "every kind's rows fit the dock without scrolling sideways: widest %d px (%s) of %d px" % [int(worst), worst_kind, int(avail)])
	check(stacked, "vec2 / vec3 rows and tables have their label above the boxes")
	# a position row shows all three numbers at the dock width
	var bs: Array = doc.ids_of_kind("building")
	if not bs.is_empty():
		main.map.selection.set_single(bs[0])
		await process_frame
		await process_frame
		var pe: PropEditor = main.inspector.panel.editors["pos"]
		var right: float = 0.0
		for s: SpinBox in pe._spins:
			right = maxf(right, s.global_position.x + s.size.x)
		check(right <= main.inspector.global_position.x + main.inspector.size.x, "pos x / y / z end inside the dock (z is not cut off)")
	# POP: nothing opened a property window on its own
	var wins := 0
	for kk in main.wm._windows:
		if str(kk).begins_with(WindowManager.PROPERTY_KIND):
			wins += 1
	check(wins == 0, "no property window is open unless asked for")
	host.queue_free()
	await process_frame


## Prints the controls that make a panel too wide (the failure message names only the kind).
func _dump(n: Control, depth: int) -> void:
	if depth > 6:
		return
	print("    ".repeat(depth), n.get_class(), " ", n.name, " min.x ", n.get_combined_minimum_size().x, " ", n.get_script().resource_path if n.get_script() else "")
	for c in n.get_children():
		if c is Control and (c as Control).visible and (c as Control).get_combined_minimum_size().x > 300:
			_dump(c, depth + 1)


func test_drop_handlers() -> void:
	print("MapView.add_drop_handler: first can_drop wins")
	var map := MapView.new()
	var got: Array = []
	map.add_drop_handler(func(_p, d) -> bool: return d == "a", func(_p, d) -> void: got.append(["first", d]))
	map.add_drop_handler(func(_p, d) -> bool: return d in ["a", "b"], func(_p, d) -> void: got.append(["second", d]))
	check(map._can_drop_data(Vector2.ZERO, "a") and map._can_drop_data(Vector2.ZERO, "b") and not map._can_drop_data(Vector2.ZERO, "c"), "can_drop is true when any handler accepts")
	map._drop_data(Vector2(3, 4), "a")
	map._drop_data(Vector2(3, 4), "b")
	map._drop_data(Vector2(3, 4), "c")
	check(got == [["first", "a"], ["second", "b"]], "the first handler that accepts gets the drop, none for 'c': " + str(got))
	map.free()


func test_widget_registry() -> void:
	print("InspectorWidgets: a registered special widget replaces the plain one")
	InspectorWidgets.register("fake", "res://tests/fake_widget.gd")
	var def := {"name": "origin", "type": "vec2", "widget": "fake"}
	var ed := PropEditor.new(def)
	root.add_child(ed)
	var got: Array = []
	ed.edited.connect(func(v) -> void: got.append(v))
	ed.set_value(Vector2(1, 2))
	check(ed._custom != null and ed._custom.get("shown") == Vector2(1, 2) and ed._spins.is_empty(), "the model's value goes into the widget")
	(ed._custom as Button).pressed.emit()
	check(got == [42], "its edits come out as the row's edit")
	var plain := PropEditor.new({"name": "o", "type": "vec2", "widget": "unknown"})
	check(plain._custom == null and plain._spins.size() == 2, "an unregistered widget name falls back to the plain row")
	InspectorWidgets.reset()
	ed.queue_free()
	plain.free()
