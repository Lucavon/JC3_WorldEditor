extends SceneTree
## SB tests (gz-scale-build): the `scale` property of props and statics in the editor: schema field, inspector row (vec3 that also shows a
## stored single number), map footprint. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_sb_tests.gd
## Exit code 0 = all passed. Writes nothing.

var fails := 0
var checks := 0

const SANDBAG := "models/jc_environments/structures/military/sandbags/sandbags_sandbag01.lod"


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
	test_schema()
	test_editor_row()
	test_footprint()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_schema() -> void:
	print("SB: schema")
	for kind in ["prop", "static"]:
		var def := {}
		for d: Dictionary in Schemas.props_of(kind):
			if d["name"] == "scale":
				def = d
		check(not def.is_empty() and def["type"] == "vec3" and def.get("optional", false), "%s has an optional vec3 `scale`" % kind)
		check(Schemas.same(def.get("default"), [1, 1, 1]) and float(def.get("min", 0.0)) > 0.0, "%s: default 1 1 1, guarded above 0" % kind)


func test_editor_row() -> void:
	print("SB: inspector row")
	var def := {}
	for d: Dictionary in Schemas.props_of("prop"):
		if d["name"] == "scale":
			def = d
	var ed := PropEditor.new(def)
	root.add_child(ed)
	var got: Array = []
	ed.edited.connect(func(v) -> void: got.append(v))
	ed.set_value(2.0)  # the gizmo stores a uniform scale as one number
	check(ed._spins.size() == 3 and ed._spins[0].value == 2.0 and ed._spins[1].value == 2.0 and ed._spins[2].value == 2.0, "a stored number shows on all three boxes")
	ed._spins[1].value = 3.0
	check(got.size() == 1 and got[0] is Array and Schemas.same(got[0], [2.0, 3.0, 2.0]), "editing one axis writes [x, y, z] (%s)" % str(got))
	ed.set_value([1.0, 2.0, 0.5])
	check(ed._spins[2].value == 0.5, "a stored array shows per axis")
	ed.queue_free()


func test_footprint() -> void:
	print("SB: footprint")
	Footprint.clear_cache()
	var a := Footprint.world_points(SANDBAG, Vector2(100, 200), 0.0)
	var b := Footprint.world_points(SANDBAG, Vector2(100, 200), 0.0, Vector2(2, 3))
	check(a.size() == 6 and b.size() == 6, "scaled footprint has the same 6 points")
	if a.size() == 6 and b.size() == 6:
		var ax := a[0].distance_to(a[1])
		var az := a[1].distance_to(a[2])
		check(absf(b[0].distance_to(b[1]) - ax * 2.0) < 0.01 and absf(b[1].distance_to(b[2]) - az * 3.0) < 0.01, "x doubled, z tripled (%.2f x %.2f -> %.2f x %.2f)" % [ax, az, b[0].distance_to(b[1]), b[1].distance_to(b[2])])
	check(Footprint.world_points(SANDBAG, Vector2(100, 200), 0.0, Vector2.ONE) == a, "scale 1 = the old points")
