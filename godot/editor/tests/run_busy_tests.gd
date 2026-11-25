extends SceneTree
## S1: the map backdrop shows a working state (status text, badge + busy cursor on the map after 0.3 s) until the island relief
## has been redrawn; the island image decode runs on a worker. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_busy_tests.gd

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


func _wait_ms(ms: int) -> void:
	var t0 := Time.get_ticks_msec()
	while Time.get_ticks_msec() - t0 < ms:
		await process_frame


func _run() -> void:
	print("S1: busy state of the map backdrop")
	var doc: Document = JC3ProjLoader.new().load_project(JC3ProjLoader.new().default_path())
	var map := MapView.new()
	map.size = Vector2(900, 700)
	map.setup(doc)
	root.add_child(map)
	var bd: MapBackdrop = map.backdrop
	var ov := map.get_node_or_null("BusyOverlay") as Control
	check(ov != null and not ov.visible, "the busy overlay exists on the map and starts hidden")
	check(ov != null and ov.mouse_default_cursor_shape == Control.CURSOR_BUSY, "the overlay carries the busy cursor")
	check(ov != null and ov.mouse_filter == Control.MOUSE_FILTER_PASS, "the overlay lets the map keep its input")
	check(not bd.is_busy(), "idle at the start")

	bd._begin_busy("Generating the map relief…")
	check(bd.is_busy() and bd.status == "Generating the map relief…", "begin: busy, status text set at once")
	await process_frame
	check(not bd.busy_shown(), "no badge for work shorter than 0.3 s")
	await _wait_ms(MapBackdrop.BUSY_SHOW_MS + 100)
	check(bd.busy_shown(), "the badge shows once the work took more than 0.3 s")
	bd._end_busy()
	check(not bd.is_busy() and not bd.busy_shown() and bd.status == "", "end: badge gone, status cleared")

	# a layer's terrain edit starts the wait at once (the 0.8 s debounce is part of it)
	var lid: String = doc.ids_of_kind("layer")[0]
	doc.bus.entity_changed.emit(lid, ["terrain"])
	check(bd.is_busy(), "a terrain edit shows the working state before the generator even starts")
	bd._end_busy()

	# async island load: busy until the textures exist and a redraw was queued
	var cache := bd.out_dir().path_join("projects")
	if DirAccess.dir_exists_absolute(cache) and not bd._islands.is_empty() or _has_cache(bd, doc):
		bd._islands.clear()
		bd._begin_busy("test")
		bd._load_cached(true)
		check(bd._island_pending > 0 and bd._islands.is_empty(), "async: decode started, no texture on the main thread yet")
		var t0 := Time.get_ticks_msec()
		while bd.is_busy() and Time.get_ticks_msec() - t0 < 20000:
			await process_frame
		check(not bd.is_busy() and not bd._islands.is_empty(), "async: textures made, busy state ended")
	else:
		print("  skip no island cache (python tools/editor/backdrop.py ensure ...)")

	map.queue_free()
	await process_frame
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _has_cache(bd: MapBackdrop, doc: Document) -> bool:
	bd._load_cached()
	return not bd._islands.is_empty()
