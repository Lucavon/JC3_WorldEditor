extends SceneTree
## G4 tests (own file): the settlement kind and the Inspector blocks of settlements and chaos props. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_g4_tests.gd
## Exit code 0 = all passed.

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
	test_kind_and_placement()
	test_sections()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_kind_and_placement() -> void:
	print("G4: the settlement kind")
	check(Schemas.kinds().has("settlement"), "schema kind settlement exists")
	var types: Array = []
	for d: Dictionary in Schemas.kinds()["settlement"]["props"]:
		if d["name"] == "type":
			types = d["options"]
	check(types.size() == 27, "27 settlement types")
	check("settlement" in Placement.AREA_KINDS and "settlement" in Placement.ALWAYS_CLOSED, "drawn like a province: a closed border loop")
	check("settlement" in Curves.POLYGON_KINDS, "the map draws its border as a polygon")
	var ok := false
	for s: Array in Placement.SECTIONS:
		ok = ok or "settlement" in s[1]
	check(ok, "the palette offers it")
	var names: Array = []
	for d: Dictionary in Schemas.kinds()["prop"]["props"]:
		names.append(d["name"])
	check("chaos" in names, "prop has the chaos dict")


func test_sections() -> void:
	print("G4: settlement and chaos blocks")
	var doc: Document = JC3ProjLoader.new().load_project(JC3ProjLoader.new().default_path())
	var layer: String = doc.ids_of_kind("layer")[0]
	var sq := [[-90.0, 0.0, -70.0], [90.0, 0.0, -70.0], [90.0, 0.0, 70.0], [-90.0, 0.0, 70.0]]
	doc.load_entity("settlement", "t_set", layer, {"name": "Out", "label": "Outpost", "pos": [500.0, 0.0, 500.0], "type": 13, "points": sq})
	var s := SettlementSection.summary(doc, "t_set")
	check(s["warn"] and "no chaos object" in s["text"], "an empty counted settlement warns")
	doc.load_entity("prop", "t_p1", layer, {"name": "tank", "pos": [500.0, 0.0, 500.0], "asset": "x.lod", "chaos": {"type": "FUEL_TANK", "required": true}})
	doc.load_entity("prop", "t_p2", layer, {"name": "far", "pos": [900.0, 0.0, 900.0], "asset": "x.lod", "chaos": {"type": "FUEL_TANK"}})
	doc.load_entity("prop", "t_p3", layer, {"name": "plain", "pos": [500.0, 0.0, 510.0], "asset": "x.lod"})
	s = SettlementSection.summary(doc, "t_set")
	check(not s["warn"] and "1 chaos object" in s["text"] and "Military outpost" in s["text"], "one chaos prop inside is counted: " + s["text"])
	check(ChaosSection.settlement_of(doc, "t_p1") == "t_set", "the tank belongs to the settlement")
	check(ChaosSection.summary(doc, "t_p2")["warn"], "a chaos prop outside every settlement is flagged")
	check(not ChaosSection.summary(doc, "t_p1")["warn"], "the tank is fine")
	check(not ChaosSection.summary(doc, "t_p3")["warn"] and "plain prop" in ChaosSection.summary(doc, "t_p3")["text"], "a plain prop says so")
	doc.set_property("t_set", "counted", false)
	check(ChaosSection.summary(doc, "t_p1")["warn"], "inside an uncounted settlement the chaos does nothing: flagged")
