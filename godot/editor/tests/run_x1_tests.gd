extends SceneTree
## X1 tests: the population kinds' Inspector section (PopulationSection): the summary text / warnings per kind, the cover point count
## against the builder's table (tests/fixtures/x1_cover_counts.json, written by tools/editor/test_x1.py), the palette entries.
## Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_x1_tests.gd

var fails := 0
var checks := 0

const FIXTURE := "res://tests/fixtures/x1_cover_counts.json"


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
	test_counts()
	test_summaries()
	test_palette()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_counts() -> void:
	print("X1: the cover count equals the builder's")
	var cases: Array = JSON.parse_string(FileAccess.get_file_as_string(FIXTURE))
	check(cases.size() >= 8, "fixture has %d cases" % cases.size())
	for c: Dictionary in cases:
		var got := PopulationSection.cover_count(c["props"])
		check(got == int(c["count"]), "%s with %d points: %d (builder %d)" % [c["props"]["shape"], (c["props"]["points"] as Array).size(), got, int(c["count"])])
	check(PopulationSection.cover_count({"shape": "line", "points": [[0, 0, 0]]}) == -1, "a line with one point: -1")


func _entity(doc: Document, kind: String, id: String, props: Dictionary) -> void:
	doc.load_entity(kind, id, "ent_island", dict_with_name(id, props))


func dict_with_name(id: String, props: Dictionary) -> Dictionary:
	var d := props.duplicate()
	d["name"] = id
	d["pos"] = Vector2(0, 0)
	return d


func test_summaries() -> void:
	print("X1: summaries and warnings")
	var doc: Document = StubProjectLoader.new().make_test_project()
	_entity(doc, "parked_vehicle", "car", {"chance": 0.5, "time": "day"})
	var s := PopulationSection.summary(doc, "car")
	check(not s["warn"] and "50 %" in s["text"] and "by day" in s["text"], "parked vehicle: %s" % s["text"])
	_entity(doc, "parked_vehicle", "car2", {"tags": " "})
	check(PopulationSection.summary(doc, "car2")["warn"], "empty tags warn")
	_entity(doc, "people_spot", "g1", {"role": "soldier", "behaviour": "stand", "activity": "pace"})
	check(not PopulationSection.summary(doc, "g1")["warn"], "soldier pacing is fine")
	_entity(doc, "people_spot", "g2", {"role": "civilian", "behaviour": "stand", "activity": "pace"})
	check(PopulationSection.summary(doc, "g2")["warn"], "a civilian does not pace like a guard")
	_entity(doc, "people_spot", "g3", {"role": "soldier", "behaviour": "patrol", "path": "route"})
	check(PopulationSection.summary(doc, "g3")["warn"], "patrol without the path entity warns")
	doc.load_entity("patrol_path", "pp", "ent_island", {"name": "route", "pos": Vector2(0, 0), "points": [[0.0, 5.0, 0.0], [10.0, 5.0, 0.0]]})
	check(not PopulationSection.summary(doc, "g3")["warn"], "patrol with its path is fine")
	_entity(doc, "people_spot", "g4", {"role": "civilian", "behaviour": "group"})
	check(PopulationSection.summary(doc, "g4")["warn"], "a civilian group warns")
	_entity(doc, "cover_point", "cv", {"shape": "line", "points": [[0.0, 0.0, 0.0], [12.0, 0.0, 0.0]]})
	check("20 cover points" in PopulationSection.summary(doc, "cv")["text"], "line of 12 m: 20 points")
	_entity(doc, "cover_point", "cv2", {"shape": "ring", "points": [[0.0, 0.0, 0.0]]})
	check(PopulationSection.summary(doc, "cv2")["warn"], "ring with one point warns")
	_entity(doc, "poi", "p", {})
	check(not PopulationSection.summary(doc, "p")["warn"], "poi")
	PopulationSection.register_once()
	for kind in PopulationSection.KINDS:
		check(InspectorSections.for_kind(kind).has(PopulationSection.build), "section registered for " + kind)


func test_palette() -> void:
	print("X1: palette entries")
	var kinds: Array = []
	for sec: Array in Placement.SECTIONS:
		if sec[0] == "Population":
			kinds = sec[1]
	check(kinds == ["parked_vehicle", "parking_lot", "people_spot", "cover_point", "poi"], "the Population section lists the five kinds (SP: + parking_lot)")
