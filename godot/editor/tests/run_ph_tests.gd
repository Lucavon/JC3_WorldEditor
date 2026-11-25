extends SceneTree
## PH tests: placement, LiveObjects and Follow take the ground as sculpted now (core/sculpt_ground.gd: source export +
## the sculpt store's deltas, unsaved ones included), else the baked heightmap. A tiny hand-made source export (16 x 16
## nodes at 2 m, 10 m high, floor 0) under build/ph_test/. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_ph_tests.gd
## Exit code 0 = all passed. Writes only build/ph_test/.

const LAYER := "lyr_ph"
const N := 16

var fails := 0
var checks := 0
var bdir := ""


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
	bdir = BuildRunner.workspace().path_join("build/ph_test")
	DirAccess.make_dir_recursive_absolute(bdir.path_join("editor"))
	write_export()
	test_sculpt_ground()
	test_users()
	EditorTeardown.run()
	print("%d checks, %d failed" % [checks, fails])
	quit(1 if fails > 0 else 0)


func write_npy(path: String, value: float) -> void:
	var header := "{'descr': '<f4', 'fortran_order': False, 'shape': (%d, %d), }" % [N, N]
	while (10 + header.length() + 1) % 64 != 0:
		header += " "
	header += "\n"
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_buffer(PackedByteArray([0x93]) + "NUMPY".to_ascii_buffer() + PackedByteArray([1, 0]))
	f.store_16(header.length())
	f.store_buffer(header.to_ascii_buffer())
	var data := PackedFloat32Array()
	data.resize(N * N)
	data.fill(value)
	f.store_buffer(data.to_byte_array())
	f.close()


func write_export() -> void:
	var f := FileAccess.open(bdir.path_join("editor").path_join(LAYER + ".json"), FileAccess.WRITE)
	f.store_string(JSON.stringify({"row0": "zmin", "rows": N, "cols": N, "origin": [1000.0, 2000.0], "base": "seabed", "lower": false,
		"fade": 0.0, "limits": [-1152.0, 3200.0], "key": "ph"}))
	f.close()
	write_npy(bdir.path_join("editor").path_join(LAYER + "_source.npy"), 10.0)
	write_npy(bdir.path_join("editor").path_join(LAYER + "_floor.npy"), 0.0)


func make_doc() -> Document:
	var d := Document.new()
	d.load_entity("layer", LAYER, "", {"name": "Island", "kind": "island", "origin": [1000.0, 2000.0], "cells": [1, 1]})
	d.meta["layer_dirs"] = {LAYER: "island"}
	d.dirty = false
	return d


## A stroke's result without the brush: delta `d` m at node (cx, cz) of tile (0, 0) (not saved).
func sculpt(doc: Document, cx: int, cz: int, d: float) -> void:
	var st := TileStore.of(doc, LAYER, "sculpt", TileStore.Format.F32, "")
	var data := PackedFloat32Array()
	data.resize(TileStore.N)
	data[cz * TileStore.TILE + cx] = d
	st.tiles[Vector2i(0, 0)] = data


func test_sculpt_ground() -> void:
	print("SculptGround")
	var doc := make_doc()
	var sg := SculptGround.new()
	sg.build_dir = bdir
	check(is_nan(sg.height(doc, Vector2(1010, 2010))), "never sculpted (no store, no sculpt folder): NAN, the baked map decides")
	sculpt(doc, 5, 5, 7.5)
	check(absf(sg.height(doc, Vector2(1010, 2010)) - 17.5) < 0.01, "a fresh, unsaved stroke: source 10 + delta 7.5 = %.2f" % sg.height(doc, Vector2(1010, 2010)))
	check(absf(sg.height(doc, Vector2(1020, 2010)) - 10.0) < 0.01, "beside the stroke: the source (10)")
	check(is_nan(sg.height(doc, Vector2(1500, 2500))), "outside the export: NAN")
	sculpt(doc, 5, 5, -15.0)
	check(absf(sg.height(doc, Vector2(1010, 2010))) < 0.01, "dug below the old floor: the bake's floor clamp (0)")
	var sg2 := SculptGround.new()
	check(is_nan(sg2.height(doc, Vector2(1010, 2010))), "no build (no source export): NAN")


func test_users() -> void:
	print("placement, LiveObjects, Follow")
	var doc := make_doc()
	sculpt(doc, 5, 5, 7.5)
	var t := PlaceTool.place(doc, "water_box", {}, "water")
	t.build_dir = bdir
	check(absf(t.ground(Vector2(1010, 2010)) - 17.5) < 0.01, "the placement tool's ground: the sculpted height (%.2f)" % t.ground(Vector2(1010, 2010)))
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.project = {"build": bdir, "dir": ""}
	var live := LiveObjects.new()
	live.ctx = ctx
	check(absf(live._ground(Vector2(1010, 2010)) - (HeightField.SEA + 17.5)) < 0.01, "LiveObjects: absolute y over the sculpted ground")
	var fol := GameFollow.new()
	fol.doc = doc
	fol.build_dir = func() -> String: return bdir
	check(absf(fol.ground_y(Vector2(1010, 2010)) - (HeightField.SEA + 17.5)) < 0.01, "Follow frames the sculpted ground")
	live.free()
	fol.free()
	# ONE shared lookup: the palette's tools, LiveObjects and Follow all use ctx.ground (the source export loads once)
	ctx.selection = Selection.new()
	ctx.selection.bind(doc)
	ctx.shortcuts = Shortcuts.new()
	var map := MapView.new()
	root.add_child(map)
	map.setup(doc, ctx)
	var pal := AssetsPanel.new()
	root.add_child(pal)
	pal.setup(doc, map, bdir, ctx)
	pal._on_chosen("prop", {"asset": "models/x.lod"}, "prop x")
	var t1 := map.tool as PlacementTool
	pal._on_chosen("prop", {"asset": "models/y.lod"}, "prop y")
	var t2 := map.tool as PlacementTool
	check(t1.sculpt == ctx.ground and t2.sculpt == ctx.ground, "every Add's tool uses ctx.ground (no reload per Add)")
	check(map.game_overlay.follow.sculpt == ctx.ground, "Follow uses ctx.ground")
	var src_before = ctx.ground._src.get(LAYER)
	t2.ground(Vector2(1010, 2010))
	check(src_before != null and ctx.ground._src.get(LAYER) == src_before, "the export stays loaded once")
	map.queue_free()
	pal.queue_free()
