extends SceneTree
## DUP tests: Ctrl+D puts the copy beside the original by its width plus a gap (SelectionOps.side_offset): along the model's own +X
## (yaw, scale), along world +X for several roots, further on while the spot overlaps another footprint; without bounds the old
## small offset. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_dup_tests.gd

var fails := 0
var checks := 0
const ASSET := "models/test/box_4x2.lod"  # model bounds x -2..2, z -1..1 (seeded into the Footprint cache)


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
	test_offsets()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func make_doc() -> Document:
	var doc: Document = StubProjectLoader.new().make_test_project()
	doc.load_entity("prop", "ent_a", "ent_island", {"name": "a", "asset": ASSET, "pos": [300.0, 5.0, 400.0], "yaw": 0.0})
	doc.dirty = false
	Footprint.clear_cache()
	Footprint._rects[Footprint.entity_key(doc.get_entity("ent_a"))] = Rect2(-2, -1, 4, 2)
	return doc


func test_offsets() -> void:
	print("DUP: Ctrl+D offset by width")
	var doc := make_doc()
	var off := SelectionOps.side_offset(doc, ["ent_a"])
	check(off.is_equal_approx(Vector2(4.6, 0)), "4 m wide box: 4 m + 15 %% gap along +X (%s)" % str(off))
	doc.get_entity("ent_a").props["yaw"] = 90.0
	off = SelectionOps.side_offset(doc, ["ent_a"])
	var dir := Document.rot(Vector2.RIGHT, 90.0)
	check(off.is_equal_approx(dir * 4.6), "turned 90 deg: along its own +X (%s)" % str(off))
	doc.get_entity("ent_a").props["yaw"] = 0.0
	# a neighbour exactly where the first copy would go: one more step
	doc.load_entity("prop", "ent_b", "ent_island", {"name": "b", "asset": ASSET, "pos": [304.6, 5.0, 400.0], "yaw": 0.0})
	off = SelectionOps.side_offset(doc, ["ent_a"])
	check(off.is_equal_approx(Vector2(9.2, 0)), "the spot is taken: two widths (%s)" % str(off))
	# two roots side by side: their combined width along world +X
	off = SelectionOps.side_offset(doc, ["ent_a", "ent_b"])
	check(off.distance_to(Vector2(8.6 * 1.15, 0)) < 0.01, "two boxes 8.6 m across: that plus 15 %% (%s)" % str(off))
	# the real Ctrl+D path: the copy lands beside, and is selected
	var sel := Selection.new()
	sel.set_single("ent_b")
	var dup := SelectionOps.duplicate_selection(doc, sel, 0.5)
	check(dup.size() == 1 and (doc.world_pos(dup[0]) - doc.world_pos("ent_b")).distance_to(Vector2(4.6, 0)) < 0.01, "duplicate lands 4.6 m east of b: %s" % str(doc.world_pos(dup[0]) - doc.world_pos("ent_b") if dup.size() == 1 else dup))
	# no bounds: the old small offset
	doc.load_entity("prop", "ent_c", "ent_island", {"name": "c", "asset": "models/test/unknown.lod", "pos": [100.0, 5.0, 100.0], "yaw": 0.0})
	check(SelectionOps.side_offset(doc, ["ent_c"]) == Vector2.ZERO, "unknown model: no width offset")
	sel.set_single("ent_c")
	dup = SelectionOps.duplicate_selection(doc, sel, 0.5)
	check(dup.size() == 1 and (doc.world_pos(dup[0]) - doc.world_pos("ent_c")).is_equal_approx(Vector2(28, 28)), "unknown model: old 14 px offset (28 m at 0.5 px/m)")
