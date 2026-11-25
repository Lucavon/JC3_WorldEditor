extends SceneTree
## SP tests: the parking lot on the map (Parking = a port of population_place.lot_slots) against the builder's own slot table
## (tests/fixtures/sp_lot_slots.json, written by tools/editor/test_sp.py), the car rectangle, the Inspector summary, the palette entry.
## Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_sp_tests.gd

var fails := 0
var checks := 0

const FIXTURE := "res://tests/fixtures/sp_lot_slots.json"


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
	Schemas.use_dir(JC3ProjLoader.new().schema_path())  # the real schema (tools/editor/schema): parking_lot.json
	test_slots()
	test_car()
	test_summary()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_slots() -> void:
	print("SP: the map's slots equal the builder's")
	var cases: Array = JSON.parse_string(FileAccess.get_file_as_string(FIXTURE))
	check(cases.size() >= 5, "fixture has %d cases" % cases.size())
	for c: Dictionary in cases:
		var p: Dictionary = c["props"]
		var got := Parking.slots(p, Vector2(100, 200), float(p.get("yaw", 0.0)))
		var want: Array = c["slots"]
		var same := got.size() == want.size()
		for i in mini(got.size(), want.size()):
			var g: Vector2 = got[i][0]
			var w: Array = want[i]
			var dy := absf(fposmod(float(got[i][1]) - float(w[2]) + 180.0, 360.0) - 180.0)
			if g.distance_to(Vector2(float(w[0]), float(w[1]))) > 0.01 or dy > 0.01:
				same = false
		check(same, "%s %s: %d slots as the builder" % [c["name"], JSON.stringify(p), got.size()])
	check(Parking.slots({"slots": 25, "rows": 2}, Vector2.ZERO, 0.0).is_empty(), "50 slots: none (the build refuses)")
	check(Parking.slots({"layout": "diagonal"}, Vector2.ZERO, 0.0).is_empty(), "unknown layout: none")


func test_car() -> void:
	print("SP: the car rectangle")
	var c := Parking.car_corners(Vector2(10, 20), 0.0)
	check(c.size() == 4 and c[2].is_equal_approx(Vector2(11.1, 22.3)), "yaw 0: front right corner at +x / +z (%s)" % str(c[2]))
	var c90 := Parking.car_corners(Vector2.ZERO, 90.0)
	var front := (c90[2] + c90[3]) / 2.0
	check(front.is_equal_approx(Vector2(2.3, 0.0)), "yaw 90: the nose points to +x (local +Z, Transforms.rot) (%s)" % str(front))


func test_summary() -> void:
	print("SP: Inspector summary and palette")
	var doc: Document = StubProjectLoader.new().make_test_project()
	doc.load_entity("parking_lot", "lot", "ent_island", {"name": "lot", "pos": Vector2(0, 0), "slots": 4, "rows": 2, "chance": 0.5})
	var s := PopulationSection.summary(doc, "lot")
	check(not s["warn"] and "8 slots" in s["text"] and "50 %" in s["text"], "lot: %s" % s["text"])
	doc.load_entity("parking_lot", "lot2", "ent_island", {"name": "lot2", "pos": Vector2(0, 0), "vehicles": "military", "status": "follow"})
	check(PopulationSection.summary(doc, "lot2")["warn"], "follow needs civilian cars")
	doc.load_entity("parking_lot", "lot3", "ent_island", {"name": "lot3", "pos": Vector2(0, 0), "vehicles": "custom"})
	check(PopulationSection.summary(doc, "lot3")["warn"], "custom without tags warns")
	doc.load_entity("parking_lot", "lot4", "ent_island", {"name": "lot4", "pos": Vector2(0, 0), "status": "follow"})
	check(not PopulationSection.summary(doc, "lot4")["warn"] and "two rules" in PopulationSection.summary(doc, "lot4")["text"], "follow: two rules per slot")
	check(Parking.entity_slots(doc, "lot").size() == 8, "entity_slots of the lot: 8")
	PopulationSection.register_once()
	check(InspectorSections.for_kind("parking_lot").has(PopulationSection.build), "section registered for parking_lot")
	Schemas.use_dir(JC3ProjLoader.new().schema_path())  # make_test_project switched to the stub schemas
	var found := false
	for sec: Array in Placement.SECTIONS:
		if sec[0] == "Population" and "parking_lot" in sec[1]:
			found = true
	check(found and Placement.kind_available("parking_lot"), "palette offers parking_lot")
