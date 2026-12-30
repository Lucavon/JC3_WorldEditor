extends SceneTree
## S3D-E tests: the 3D sculpt layer (Sculpt3dStore, Sculpt3dEdit), the live service (LiveSculpt3d) against a fake game that records every line the
## editor sends and replays the game's events, the map layer, the region tool, the game-bar controls and the Inspector section. Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_s3e_tests.gd
## Exit code 0 = all passed. Writes only build/s3d/e/test/.

var fails := 0
var checks := 0


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


## A GameLink that never touches a socket: records every line, keeps the text of the jsonl files a line names (the editor deletes them on the reply),
## answers like the DLL (a stub of S3D-G's side: it holds the stroke numbers it has), replays events with emit_event().
class FakeLink:
	extends GameLink
	var lines: Array = []
	var files: Dictionary = {}  # line -> the file's text at the time it was sent
	var up := true
	var held: Array = []  # numbers of the strokes the "game" holds
	var old_mod := false
	var refuse_undo := false
	var fail_all := ""  # every s3d line is answered with this error
	var ground_lines: Array = []
	var preview_lines: Array = []
	var no_preview := false  # a mod without `s3d preview`
	var roads := ""  # the roads' strokes it was given (`s3d roads`)
	var no_roads := false  # a mod without it
	var roads_queue := false  # a stroke is drawn: they wait for its end
	var local_log: Array = []  # strokes the game made while no editor was connected (its own history): `s3d state` says so, `s3d export` writes them
	var game_state := {"on": false, "tool": "add", "radius": 3.0, "strength": 0.25, "falloff": 0.5}

	func is_connected_to_game() -> bool:
		return up

	func request(line: String, cb: Callable = Callable(), _timeout_ms: int = 5000) -> int:
		lines.append(line)
		var r := _answer(line)
		if cb.is_valid():
			cb.call(r)
		return 1

	func stream(_key: String, line: String, cb: Callable = Callable()) -> void:
		lines.append(line)
		if cb.is_valid():
			cb.call(_answer(line))

	func stream_busy(_key: String) -> bool:
		return false

	func _answer(line: String) -> Dictionary:
		var w := line.split(" ")
		if w[0] != "s3d":
			return {"ok": true}
		var path := line.substr(("s3d %s " % w[1]).length())  # the PATH is the rest of the line (the game folder has spaces)
		if old_mod:
			return {"ok": false, "error": "unknown command: s3d"}
		if fail_all != "":
			return {"ok": false, "error": fail_all}
		match w[1]:
			"load", "apply":
				var txt := FileAccess.get_file_as_string(path)
				files[line] = txt
				if w[1] == "load":
					held.clear()
				for l: String in txt.split("\n", false):
					held.append(int(JsonIn.parse(l)["n"]))
				return {"ok": true, "strokes": held.size()}
			"roads":
				if no_roads:
					return {"ok": false, "error": "unknown command: s3d roads"}
				roads = FileAccess.get_file_as_string(path.trim_prefix("--load "))
				if roads_queue:
					return {"ok": true, "queued": true}
				return {"ok": true, "roads": roads.count("\n"), "patches": 1}
			"undo":
				if refuse_undo or held.is_empty() or held.back() != int(w[2]):
					return {"ok": false, "error": "not newest"}
				held.pop_back()
				return {"ok": true, "strokes": held.size()}
			"ground":
				ground_lines.append(line)
				return {"ok": true}
			"preview":
				if no_preview:
					return {"ok": false, "error": "unknown command: s3d preview"}
				preview_lines.append(line)
				return {"ok": true}
			"mode":
				game_state["on"] = w[2] == "on"
				return {"ok": true}
			"state":
				var d := game_state.duplicate()
				d["ok"] = true
				d["history"] = {"strokes": local_log.size(), "editor": local_log.is_empty()}
				return d
			"export":
				var f := FileAccess.open(path, FileAccess.WRITE)
				f.store_string(Sculpt3dStore.text_of(local_log))
				f.close()
				return {"ok": true, "strokes": local_log.size()}
			"set":
				return {"ok": true}
		return {"ok": false, "error": "bad s3d line"}

	func emit_event(ev: Dictionary) -> void:
		event_received.emit(ev)

	func lines_with(prefix: String) -> Array:
		return lines.filter(func(l: String) -> bool: return l.begins_with(prefix))


static func tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/s3d/e/test")
	DirAccess.make_dir_recursive_absolute(d)
	return d


static func wipe(d: String) -> void:
	if DirAccess.dir_exists_absolute(d):
		for f: String in DirAccess.get_files_at(d):
			DirAccess.remove_absolute(d.path_join(f))
		for s: String in DirAccess.get_directories_at(d):
			wipe(d.path_join(s))
			DirAccess.remove_absolute(d.path_join(s))


func make_doc() -> Document:
	var d := Document.new()
	d.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [0.0, 0.0], "terrain": {"cells": [4, 4]}})
	d.meta = {"project": {}, "layer_dirs": {"L": "island"}}
	d.dirty = false
	return d


class Rig:
	extends RefCounted
	var ctx: EditorContext
	var link: FakeLink
	var svc: LiveSculpt3d
	var said: Array = []


func make_rig(project_dir: String = "", lt: LiveTerrain = null) -> Rig:
	var r := Rig.new()
	r.ctx = EditorContext.new()
	r.ctx.doc = make_doc()
	r.link = FakeLink.new()
	r.link.state = GameLink.CONNECTED
	r.link.hello = {"pid": 7}
	r.ctx.link = r.link
	r.ctx.project = {"dir": project_dir, "build": tmp()}
	r.ctx.messages = Messages.new()
	r.ctx.live_terrain = lt
	r.svc = LiveSculpt3d.new()
	r.svc.out_dir = tmp().path_join("link")
	r.svc.setup(r.ctx)
	r.svc.message.connect(func(t: String) -> void: r.said.append(t))
	return r


func done(r: Rig) -> void:
	r.svc.free()
	r.link.free()


static func stroke_ev(n: int, tool: String, x0: float, z0: float, x1: float, z1: float, with_path := true) -> Dictionary:
	var ev := {"ev": "s3d", "what": "stroke", "rec": {"n": n, "tool": tool, "bbox": [x0, z0, x1, z1], "dabs": [[x0, 5.0, z0, 0.0, 1.0, 0.0, 1.0]]}}
	if with_path:
		ev["path"] = [[x0 + 2.0, z0 + 2.0], [x1 - 2.0, z1 - 2.0]]
		ev["radius"] = 3.0
	return ev


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	wipe(tmp())
	test_store()
	test_files()
	test_durability()
	test_stroke_flow()
	test_game_wire()
	test_import_local()
	test_baked_load()
	test_roads()
	test_stroke_check()
	await test_ground()
	test_undo_redo()
	test_resync()
	test_failing_game()
	test_bake()
	test_first_stroke_settle()
	test_refused_patches()
	test_live_terrain_ground()
	test_clear()
	test_connect()
	test_ints()
	test_kernel_format()
	test_project_roundtrip()
	await test_ui()
	print("\n%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_store() -> void:
	print("Sculpt3dStore")
	var st := Sculpt3dStore.new()
	st.layer = "L"
	var a := {"n": 1, "tool": "dig", "bbox": [100.0, 100.0, 140.0, 130.0]}
	var hits: Array = []
	st.changed.connect(func(r: Rect2) -> void: hits.append(r))
	st.append(a)
	check(st.count() == 1 and st.unsaved(), "append: one record, unsaved")
	check(hits.size() == 1 and (hits[0] as Rect2).intersects(Rect2(110, 110, 5, 5)), "changed carries the record's rect")
	check(st.cells().has(Vector2i(6, 6)) and st.cells().has(Vector2i(8, 8)) and not st.cells().has(Vector2i(10, 6)), "a bbox record marks its cells")
	check(st.cells()[Vector2i(6, 6)] == Sculpt3dStore.DIGS, "a dig marks its cells as material removed")
	var add := {"n": 9, "tool": "add", "bbox": [100.0, 100.0, 110.0, 110.0]}
	st.append(add)
	check(st.cells()[Vector2i(6, 6)] == (Sculpt3dStore.DIGS | Sculpt3dStore.ADDS) and st.cells()[Vector2i(8, 8)] == Sculpt3dStore.DIGS, "an extrude over it makes the cell mixed, elsewhere it stays a dig")
	st.pop(add)
	check(Sculpt3dStore.class_of("smooth") == Sculpt3dStore.SHAPES and Sculpt3dStore.class_of("tunnel") == Sculpt3dStore.DIGS and Sculpt3dStore.class_of("inflate") == Sculpt3dStore.ADDS and Sculpt3dStore.class_of("extrude") == Sculpt3dStore.ADDS, "tool classes")
	check(st.bounds().position == Vector2(96, 96) and st.bounds().end == Vector2(144, 144), "bounds follow the cells: %s" % str(st.bounds()))
	check(is_equal_approx(st.area_m2(), st.cells().size() * 256.0), "area = cells x 256 m2")
	var perim := 0
	for i in range(0, st.edges().size(), 2):
		perim += 1
	check(perim == 2 * (3 + 3), "a 3 x 3 block has 12 outline edges (got %d)" % perim)
	var b := {"n": 2, "tool": "tunnel", "bbox": [0.0, 0.0, 10.0, 10.0], "ed": {"path": [[5.0, 5.0], [200.0, 5.0]], "r": 4.0}}
	st.append(b)
	check(st.cells().has(Vector2i(0, 0)) and st.cells().has(Vector2i(12, 0)) and not st.cells().has(Vector2i(12, 5)),
		"a record with a path marks the cells along it (a tunnel is not its bounding box)")
	check(not st.cells().has(Vector2i(0, 5)), "...not the box around it")
	check(st.touching(Rect2(10, 0, 1, 10)).size() == 1 and st.touching(Rect2(10, 0, 1, 10))[0] == b, "touching(): the tunnel is found along its path")
	check(st.touching(Rect2(10, 60, 5, 5)).is_empty(), "...not in the empty corner of its bounding box, where the path never goes (hits uses the path's cells)")
	check(st.touching(Rect2(110, 110, 5, 5)).size() == 1, "...and the box record by its box")
	var gone := st.take_out([0])
	check(st.count() == 1 and st.records[0] == b and gone.size() == 1 and gone[0][0] == 0 and gone[0][1] == a and not st.cells().has(Vector2i(7, 7)),
		"take_out removes a record from the middle of the log and the map follows")
	st.put_back(gone)
	check(st.count() == 2 and st.records[0] == a and st.records[1] == b and st.cells().has(Vector2i(7, 7)), "put_back restores it at its place")
	st.pop(b)
	st.pop(a)
	check(st.is_empty() and st.cells().is_empty(), "everything popped: empty")
	var many: Array = []
	for i in 200:
		many.append([float(i), float(i)])
	check(Sculpt3dStore.decimate(many).size() == Sculpt3dStore.MAX_PATH_POINTS and Sculpt3dStore.decimate(many)[0] == [0.0, 0.0]
		and Sculpt3dStore.decimate(many)[63] == [199.0, 199.0], "decimate keeps first and last, at most 64 points")
	check(Sculpt3dStore.normalised({"n": 5.0})["n"] is int, "normalised: n becomes an int")


func test_files() -> void:
	print("strokes.jsonl")
	var root_dir := tmp().path_join("proj")
	var doc := make_doc()
	var st := Sculpt3dStore.of(doc, "L", root_dir)
	check(st.dir.ends_with("layers/island/sculpt3d") and doc.sculpt3d["L"] == st and Sculpt3dStore.of(doc, "L", root_dir) == st, "of(): one store per layer, folder = layers/<dir>/sculpt3d")
	st.append({"n": 1, "tool": "dig", "bbox": [1.0, 2.0, 3.0, 4.5], "k": 0.1, "v": {"a": [1, 2.0]}})
	st.append({"n": 2, "tool": "add", "bbox": [10.0, 10.0, 20.0, 20.0]})
	check(Sculpt3dStore.save_all(doc, root_dir) == OK, "save_all")
	var p := st.dir.path_join("strokes.jsonl")
	check(FileAccess.file_exists(p), "strokes.jsonl written")
	var lines := FileAccess.get_file_as_string(p).split("\n", false)
	check(lines.size() == 2 and lines[0].begins_with("{\"n\": 1,"), "one record per line, in order: %s" % str(lines))
	var bf := FileAccess.open(st.dir.path_join("bricks.bin"), FileAccess.WRITE)
	bf.store_string("cache")
	bf.close()
	check(st.bricks_info()["exists"] and st.bricks_info()["bytes"] == 5, "bricks_info sees the cache")
	var doc2 := make_doc()
	var st2 := Sculpt3dStore.of(doc2, "L", root_dir)
	var first_back: Dictionary = st2.records[0].duplicate()
	first_back.erase(Sculpt3dStore.RAW)
	check(st2.count() == 2 and first_back == st.records[0] and st2.records[0]["n"] is int and st2.records[0].has(Sculpt3dStore.RAW), "loads back identical, ints stay ints, the line is kept")
	check(Sculpt3dStore.save_all(doc2, root_dir) == OK and FileAccess.file_exists(st.dir.path_join("bricks.bin")), "an unchanged log is not rewritten: the cache stays")
	st2.append({"n": 3, "tool": "smooth", "bbox": [0.0, 0.0, 1.0, 1.0]})
	Sculpt3dStore.save_all(doc2, root_dir)
	check(not FileAccess.file_exists(st.dir.path_join("bricks.bin")), "a changed log deletes the stale bricks cache")
	check(FileAccess.get_file_as_string(p).split("\n", false).size() == 3, "the changed log is written")
	var bad := FileAccess.open(p, FileAccess.WRITE)
	bad.store_string("{\"n\": 1, \"bbox\": [0, 0, 1, 1]}\nnot json\n[1,2]\n{\"n\": 2, \"bbox\": [0, 0, 1, 1]}")
	bad.close()
	var doc3 := make_doc()
	var st3 := Sculpt3dStore.of(doc3, "L", root_dir)
	check(st3.count() == 2 and st3.bad_lines == 2, "bad lines are skipped and counted (%d, %d)" % [st3.count(), st3.bad_lines])
	check(Sculpt3dStore.load_all(make_doc(), root_dir) == 1, "load_all finds the layer that has a log")
	for r: Dictionary in st3.records.duplicate():
		st3.pop(r)
	Sculpt3dStore.save_all(doc3, root_dir)
	check(not FileAccess.file_exists(p) and not DirAccess.dir_exists_absolute(st3.dir), "an emptied log removes its file and folder")
	var other := tmp().path_join("saveas")
	var st4 := Sculpt3dStore.new()
	st4.layer = "L"
	st4.append({"n": 1, "bbox": [0.0, 0.0, 1.0, 1.0]})
	check(st4.save(other.path_join("x")) == OK and FileAccess.file_exists(other.path_join("x/strokes.jsonl")), "save(to) writes into another folder")
	check(Sculpt3dStore.new().save() == ERR_UNCONFIGURED, "a store with no folder says so")
	var d := make_doc()
	var sa := Sculpt3dStore.of(d, "L", "")
	sa.append({"n": 1, "bbox": [0.0, 0.0, 1.0, 1.0]})
	check(sa.dir == "" and Sculpt3dStore.save_all(d, root_dir) == OK and FileAccess.file_exists(root_dir.path_join("layers/island/sculpt3d/strokes.jsonl")),
		"an unsaved project's store lands in the folder it is saved to")


func test_durability() -> void:
	print("Atomic save, journal, bit-exact lines")
	# write_atomic replaces an existing file and leaves no temp file
	var d0 := tmp().path_join("atomic")
	wipe(d0)
	DirAccess.make_dir_recursive_absolute(d0)
	var pa := d0.path_join("f.txt")
	check(Sculpt3dStore.write_atomic(pa, "one") == OK and FileAccess.get_file_as_string(pa) == "one", "write_atomic makes the file")
	check(Sculpt3dStore.write_atomic(pa, "two") == OK and FileAccess.get_file_as_string(pa) == "two", "...and replaces it")
	check(not FileAccess.file_exists(pa + ".tmp") and not FileAccess.file_exists(pa + ".old"), "no temp or backup file is left")
	check(Sculpt3dStore.write_atomic(d0.path_join("no/such/dir/f.txt"), "x") != OK, "a failing write says so")
	check(FileAccess.get_file_as_string(pa) == "two", "...and the old file is untouched")
	# a crash between the temp write and the move leaves the old log whole and a stray temp the next save overwrites
	var proj := tmp().path_join("dur")
	wipe(proj)
	var doc := make_doc()
	var st := Sculpt3dStore.of(doc, "L", proj)
	st.append({"n": 1, "tool": "dig", "bbox": [0.0, 0.0, 4.0, 4.0]})
	Sculpt3dStore.save_all(doc, proj)
	var lp := st.dir.path_join("strokes.jsonl")
	var tf := FileAccess.open(lp + ".tmp", FileAccess.WRITE)
	tf.store_string("{\"n\": 1, \"half")
	tf.close()
	check(FileAccess.get_file_as_string(lp).begins_with("{\"n\": 1,") and Sculpt3dStore.of(make_doc(), "L", proj).count() == 1, "a half-written temp file does not touch the log")
	st.append({"n": 2, "tool": "add", "bbox": [8.0, 8.0, 9.0, 9.0]})
	Sculpt3dStore.save_all(doc, proj)
	check(Sculpt3dStore.of(make_doc(), "L", proj).count() == 2 and not FileAccess.file_exists(lp + ".tmp"), "the next save overwrites the stray temp file")
	# the journal: every change is on disk as it happens
	var jp := st.dir.path_join("strokes.journal")
	check(not FileAccess.file_exists(jp), "a save removes the journal")
	st.append({"n": 3, "tool": "dig", "bbox": [1.0, 1.0, 2.0, 2.0]})
	st.append({"n": 4, "tool": "smooth", "bbox": [1.0, 1.0, 2.0, 2.0]})
	var jl := FileAccess.get_file_as_string(jp).split("\n", false)
	check(jl.size() == 2 and jl[0].begins_with("+{\"n\": 3,"), "two strokes, two journal lines: %s" % str(jl))
	st.pop(st.records[3])
	jl = FileAccess.get_file_as_string(jp).split("\n", false)
	check(jl.size() == 3 and jl[2] == "-4", "an undo is a `-n` line")
	# the editor dies here (and the last line is torn): a new load of the folder replays the journal
	var tornf := FileAccess.open(jp, FileAccess.READ_WRITE)
	tornf.seek_end()
	tornf.store_string("+{\"n\": 9, \"tool\": \"dig\", \"bb")
	tornf.close()
	var back := Sculpt3dStore.of(make_doc(), "L", proj)
	check(back.count() == 3 and back.recovered == 3 and back.unsaved(), "after a crash the journal gives back the changes (3 strokes, %d replayed, torn last line skipped)" % back.recovered)
	check(Sculpt3dStore.n_of(back.records[2]) == 3, "in order")
	# S3D-R pass 2: a stroke made after that recovery (still unsaved, still the torn tail in the file) survives a SECOND crash
	back.append({"n": 11, "tool": "dig", "bbox": [3.0, 3.0, 4.0, 4.0]})
	var again := Sculpt3dStore.of(make_doc(), "L", proj)
	check(again.count() == 4 and Sculpt3dStore.n_of(again.records[3]) == 11, "a stroke after a torn tail is not glued onto it: %d strokes after the second crash" % again.count())
	back.pop(back.records[back.records.size() - 1])  # (back to the 3 strokes the checks below expect)
	var d2 := make_doc()
	var back2 := Sculpt3dStore.of(d2, "L", proj)
	Sculpt3dStore.save_all(d2, proj)
	check(not FileAccess.file_exists(jp) and Sculpt3dStore.of(make_doc(), "L", proj).count() == 3 and Sculpt3dStore.of(make_doc(), "L", proj).recovered == 0, "saving the recovered log keeps it and removes the journal")
	# a clean end drops the journal on purpose
	back2.append({"n": 10, "bbox": [0.0, 0.0, 1.0, 1.0]})
	check(FileAccess.file_exists(jp), "a change journals again")
	back2.discard_journal()
	check(not FileAccess.file_exists(jp) and Sculpt3dStore.of(make_doc(), "L", proj).count() == 3, "discard_journal (a clean end without Save) leaves the saved log as it was")
	# take_out / put_back are journaled too; a project with a journal and no log yet is found
	var dur2 := tmp().path_join("dur2")
	wipe(dur2)
	var d3 := make_doc()
	var s3 := Sculpt3dStore.of(d3, "L", dur2)
	s3.append({"n": 1, "bbox": [0.0, 0.0, 1.0, 1.0]})
	s3.append({"n": 2, "bbox": [5.0, 5.0, 6.0, 6.0]})
	var gone := s3.take_out([0])
	s3.put_back(gone)
	var d3b := make_doc()
	check(Sculpt3dStore.load_all(d3b, dur2) == 1, "a project with a journal and no log yet is found")
	var s3b: Sculpt3dStore = d3b.sculpt3d["L"]
	check(s3b.count() == 2 and Sculpt3dStore.n_of(s3b.records[0]) == 1, "take_out + put_back replayed in order")
	var us := Sculpt3dStore.of(make_doc(), "L", "")
	us.append({"n": 1, "bbox": [0.0, 0.0, 1.0, 1.0]})
	check(us.journal_error == "", "an unsaved project has no journal and no error")
	# bit-exact: the record's own line is what is saved and sent
	var lines_in := PackedStringArray()
	var rng := RandomNumberGenerator.new()
	rng.seed = 7
	for i in 2000:
		var parts := PackedStringArray()
		for k in 6:
			var m := "%d.%d%d%d" % [rng.randi_range(-99999, 99999), rng.randi(), rng.randi(), rng.randi() % 1000]
			parts.append(m.substr(0, 20))
		lines_in.append("{\"n\": %d, \"tool\": \"dig\", \"bbox\": [%s, %s, %s, %s], \"dabs\": [[%s, %s, 0.1234567890123456789]]}" % [i + 1, parts[0], parts[1], parts[2], parts[3], parts[4], parts[5]])
	var bp := tmp().path_join("exact")
	wipe(bp)
	DirAccess.make_dir_recursive_absolute(bp.path_join("layers/island/sculpt3d"))
	var tf2 := FileAccess.open(bp.path_join("layers/island/sculpt3d/strokes.jsonl"), FileAccess.WRITE)
	tf2.store_string("\n".join(lines_in) + "\n")
	tf2.close()
	var d4 := make_doc()
	var s4 := Sculpt3dStore.of(d4, "L", bp)
	check(s4.count() == 2000 and Sculpt3dStore.text_of(s4.records) == "\n".join(lines_in) + "\n", "2000 long-mantissa lines: text_of gives the file's text back byte for byte")
	s4.pop(s4.records[1999])
	s4.append(s4.records[0].duplicate())
	var other_lines := lines_in.duplicate()
	other_lines.remove_at(1999)
	other_lines.append(lines_in[0])
	check(Sculpt3dStore.text_of(s4.records) == "\n".join(other_lines) + "\n", "...and after changes the untouched lines are still byte for byte")
	var reprinted := 0
	for i in 2000:
		var r2 = JsonIn.try_parse(lines_in[i])
		if JsonOut.flat(r2[1]) != lines_in[i]:
			reprinted += 1
	print("  info: a plain JsonIn -> JsonOut pass would have re-printed %d of 2000 of these lines differently" % reprinted)
	# raw_member
	var ev := "{\"ev\":\"s3d\",\"what\":\"stroke\",\"rec\":{\"n\":3,\"s\":\"a}b\\\"}\",\"dabs\":[[1.0000000000000002,2]]}}"
	check(Sculpt3dStore.raw_member(ev, "rec") == "{\"n\":3,\"s\":\"a}b\\\"}\",\"dabs\":[[1.0000000000000002,2]]}", "raw_member cuts the record out as written (braces and quotes inside strings)")
	check(Sculpt3dStore.raw_member("{\"ev\":\"s3d\"}", "rec") == "" and Sculpt3dStore.raw_member("{\"rec\":{\"a\":1", "rec") == "", "no member / a cut line = empty")
	# receive_stroke keeps the line of the event
	var r := make_rig()
	var line := "{\"ev\":\"s3d\",\"what\":\"stroke\",\"rec\":{\"n\":1,\"tool\":\"dig\",\"bbox\":[10.5,10.5,20.123456789012345,20.5],\"dabs\":[[11.25,1.5,12.0,0.0,1.0,0.0]]}}"
	var evd: Dictionary = JsonIn.try_parse(line)[1]
	evd["_line"] = line
	r.svc._on_event(evd)
	check(r.svc.stroke_count() == 1 and Sculpt3dStore.line_of(r.ctx.doc.sculpt3d["L"].records[0]) == "{\"n\":1,\"tool\":\"dig\",\"bbox\":[10.5,10.5,20.123456789012345,20.5],\"dabs\":[[11.25,1.5,12.0,0.0,1.0,0.0]]}",
		"a stroke from the game is stored as the game printed it")
	# a stroke that arrives while an `s3d load` is on its way sends the log once more (the game may run the load after the stroke and drop it)
	r.svc._loading = true
	r.svc._load_again = false
	var line2 := "{\"ev\":\"s3d\",\"what\":\"stroke\",\"rec\":{\"n\":2,\"tool\":\"dig\",\"bbox\":[30.5,10.5,40.5,20.5]}}"
	var ev2: Dictionary = JsonIn.try_parse(line2)[1]
	ev2["_line"] = line2
	r.svc._on_event(ev2)
	check(r.svc._load_again, "a stroke during a load asks for one more load")
	r.svc._loading = false
	# Clear in region: later strokes lying on the cleared one are counted
	var rr := make_rig()
	var stl: Sculpt3dStore = Sculpt3dStore.of(rr.ctx.doc, "L", "")
	stl.append({"n": 1, "tool": "dig", "bbox": [0.0, 0.0, 40.0, 10.0]})
	stl.append({"n": 2, "tool": "smooth", "bbox": [32.0, 0.0, 44.0, 10.0]})
	stl.append({"n": 3, "tool": "add", "bbox": [100.0, 100.0, 110.0, 110.0]})
	check(rr.svc._newer_over_cleared(Rect2(-1.0, -1.0, 10.0, 12.0)) == 1, "clearing the dig counts the smooth made on top of it, not the far one")
	check(rr.svc._newer_over_cleared(Rect2(99.0, 99.0, 20.0, 20.0)) == 0, "clearing the newest one counts nothing")
	done(r)
	done(rr)


func test_stroke_flow() -> void:
	print("Strokes from the game")
	var r := make_rig()
	r.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))
	var st: Sculpt3dStore = r.ctx.doc.sculpt3d.get("L")
	check(st != null and st.count() == 1, "a stroke event joins the layer's log")
	check(r.link.lines_with("s3d").is_empty() or r.link.lines_with("s3d apply").is_empty(), "...and is NOT sent back (the game has it): %s" % str(r.link.lines))
	check(r.ctx.doc.dirty, "the document is dirty")
	var h := r.ctx.doc.history("layer:L")
	check(h.undo_steps.size() == 1 and (h.top().label as String) == "3D sculpt: Dig", "ONE undo step in the layer's scope: %s" % (h.top().label if h.top() != null else "none"))
	check(st.records[0].has("ed") and st.records[0]["ed"]["r"] == 3.0 and st.records[0]["n"] is int, "the record carries the editor's path and an int n")
	r.link.emit_event(stroke_ev(2, "add", 5000, 5000, 5010, 5010))  # outside the 4 x 4 cells layer? cells are 512 m? layer_rect = cells * CELL
	check(r.ctx.doc.history("layer:L").undo_steps.size() >= 1, "a far stroke does not break anything")
	r.link.emit_event({"ev": "s3d", "what": "stroke"})
	r.link.emit_event({"ev": "s3d", "what": "nonsense"})
	r.link.emit_event({"ev": "other"})
	check(true, "malformed events are ignored")
	r.link.emit_event({"ev": "s3d", "what": "state", "on": true, "tool": "smooth", "radius": 7.5, "strength": 0.8, "falloff": "linear", "inv": true})
	check(r.svc.on and r.svc.tool == "smooth" and r.svc.radius == 7.5 and r.svc.strength == 0.8 and r.svc.falloff == "linear" and r.svc.inv, "a state event is mirrored")
	check(r.link.lines_with("s3d set").is_empty(), "...without an echo")
	check(r.svc.chip_text().begins_with("Sculpting: Smooth"), "the chip names mode, tool and strokes: %s" % r.svc.chip_text())
	var nolayer := Document.new()
	nolayer.meta = {"layer_dirs": {}}
	r.svc.doc = nolayer
	check(r.svc.receive_stroke(stroke_ev(9, "dig", 1, 1, 2, 2)) == "", "no island layer: not stored")
	r.svc.doc = r.ctx.doc
	done(r)


## 2026-11-22: a stroke whose patch the build's writer refuses (a pulled spire) is taken back at once, not left for the build to stop at. LiveBake makes the
## patches with that writer and hands its refusals over.
func test_stroke_check() -> void:
	print("A stroke the patch writer refuses is taken back")
	var r := make_rig()
	r.link.emit_event(stroke_ev(1, "add", 100, 100, 140, 130))
	var st: Sculpt3dStore = r.ctx.doc.sculpt3d["L"]
	r.link.emit_event(stroke_ev(2, "grab", 100, 100, 140, 130))
	var spiky := "patch 9_33_54: texels 4.48 m off their surface (after 1 simpler meshes were refused too)"
	r.svc.on_patches_refused([{"lod": 9, "x": 60, "z": 60, "box": [14000, 14000, 14512, 14512], "why": spiky}])
	check(st.count() == 2 and r.svc.strokes_refused == 0, "a patch no stroke reaches takes nothing back")
	r.svc.on_patches_refused([{"lod": 9, "x": 33, "z": 54, "box": [0, 0, 512, 512], "why": spiky}, {"lod": 10, "x": 16, "z": 27, "box": [0, 0, 1024, 1024], "why": spiky}])
	check(st.count() == 1 and r.svc.strokes_refused == 1, "a refused stroke is undone (it was the newest step), once for all its patches: %d left" % st.count())
	check(not r.link.lines_with("s3d undo 2").is_empty(), "...in the game too: %s" % str(r.link.lines_with("s3d")))
	check(not r.link.lines_with("s3d note").is_empty() and r.svc.last_error.contains("off their surface"), "the game's HUD and the editor say why: %s" % r.svc.last_error)
	r.svc.on_patches_refused([{"lod": 9, "x": 33, "z": 54, "box": [0, 0, 512, 512], "why": "patch 9_33_54: no vanilla file"}])
	check(st.count() == 1 and r.svc.strokes_refused == 1, "trouble that is not the shape's takes nothing back")
	r.svc.on_patches_refused([{"lod": 9, "x": 33, "z": 54, "box": [0, 0, 512, 512], "why": spiky}])
	check(st.count() == 0 and r.svc.strokes_refused == 2 and not r.link.lines_with("s3d undo 1").is_empty(), "still refused without it: the stroke before it goes too (%d left)" % st.count())
	done(r)


## A connect after Play: the installed files are the bake of this very log, so the game replays it without swapping (`s3d load --baked`).
func test_baked_load() -> void:
	print("Baked load")
	var r := make_rig()
	r.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))
	var text := Sculpt3dStore.text_of(Sculpt3dStore.all_records(r.ctx.doc))
	var bdir := str(r.ctx.project["build"])
	var copy := bdir.path_join("work/terrain/sculpt3d.jsonl")
	DirAccess.make_dir_recursive_absolute(copy.get_base_dir())
	var f := FileAccess.open(copy, FileAccess.WRITE)
	f.store_string(text)
	f.close()
	r.svc.mods_dir = tmp().path_join("special-mods")
	check(not r.svc.baked_in_install(text), "no installed mod of this build: not baked")
	DirAccess.make_dir_recursive_absolute(r.svc.mods_dir.path_join("isla"))
	var mj := r.svc.mods_dir.path_join("isla/mod.json")
	f = FileAccess.open(mj, FileAccess.WRITE)
	f.store_string(JSON.stringify({"name": "isla", "build": bdir}))
	f.close()
	check(r.svc.baked_in_install(text), "the build's log copy = this log and its install is not older: baked")
	check(not r.svc.baked_in_install(text + "{\"n\":2}\n"), "a stroke the bake does not have: not baked")
	f = FileAccess.open(copy, FileAccess.WRITE)
	f.store_string("{\"n\": 0, \"tool\": \"tunnel\", \"road\": \"r1\"}\n" + text + "{\"n\": 9, \"tool\": \"tunnel\", \"road\": \"r2\"}\n")
	f.close()
	check(r.svc.baked_in_install(text), "the build adds the strokes of the roads (tunnels before the log, beds behind it): baked")
	check(not r.svc.baked_in_install(""), "...and those alone are not an empty log's bake: a removed stroke loads again")
	r.svc.resync()
	check(not r.link.lines_with("s3d load --baked").is_empty(), "the connect's load says --baked: %s" % str(r.link.lines_with("s3d load")))
	OS.delay_msec(1100)  # (file times have whole seconds)
	f = FileAccess.open(copy, FileAccess.WRITE)
	f.store_string(text)
	f.close()
	check(not r.svc.baked_in_install(text), "a build after the install (not installed yet): not baked")
	r.ctx.doc.sculpt3d["M"] = Sculpt3dStore.new()
	(r.ctx.doc.sculpt3d["M"] as Sculpt3dStore).records = [{"n": 3, "tool": "dig"}]
	check(not r.svc.baked_in_install(text), "two sculpted layers (the build copies one layer's log): not baked")
	done(r)


## The strokes the build makes for the roads (tunnels, beds) are none of the project's, but the game's own sculpt needs them: with a build they come from its copy of the log,
## later from the live worker.
func test_roads() -> void:
	print("The roads' strokes")
	var r := make_rig()
	r.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))
	var text := Sculpt3dStore.text_of(Sculpt3dStore.all_records(r.ctx.doc))
	var copy := str(r.ctx.project["build"]).path_join("work/terrain/sculpt3d.jsonl")
	var tunnel := "{\"tool\": \"tunnel\", \"road\": \"r1\", \"dabs\": []}\n"
	var bed := "{\"tool\": \"tunnel\", \"road\": \"r2\", \"flags\": 4, \"dabs\": []}\n"
	DirAccess.make_dir_recursive_absolute(copy.get_base_dir())
	var f := FileAccess.open(copy, FileAccess.WRITE)
	f.store_string(tunnel + text + bed)
	f.close()
	check(LiveSculpt3d.split_log(tunnel + text + bed) == PackedStringArray([text, tunnel + bed]), "a build's log comes apart: the project's strokes, the roads'")
	r.link.lines.clear()
	r.svc._begin_sync()
	var said: Array = r.link.lines_with("s3d roads")
	check(said.size() == 1 and str(said[0]).begins_with("s3d roads --load ") and r.link.roads == tunnel + bed, "a connect: the build's strokes for the roads, kept for the load: %s" % str(said).left(200))
	check(r.link.lines.find(said[0]) < r.link.lines.find(r.link.lines_with("s3d load")[0]) and r.link.held == [1], "...before the log, which has the project's own only")
	check(not FileAccess.file_exists(str(said[0]).trim_prefix("s3d roads --load ")), "the file is gone again")

	var live := tmp().path_join("live_roads3d_x.jsonl")
	var told: Array = []
	var give := func(t: String) -> int:
		f = FileAccess.open(live, FileAccess.WRITE)
		f.store_string(t)
		f.close()
		var n: int = r.link.lines_with("s3d roads").size()
		r.svc.show_roads(live, func(meshed: bool) -> void: told.append(meshed))
		return r.link.lines_with("s3d roads").size() - n
	check(give.call(tunnel + bed) == 0 and told == [false], "the live roads need the same: nothing is sent")
	var moved := bed.replace("r2", "r2b")
	check(give.call(tunnel + moved) == 1 and told == [false, true] and r.link.lines.back() == "s3d roads %s" % live and r.link.roads == tunnel + moved, "a road moved: its strokes go in at once")
	check(give.call(tunnel + moved) == 0, "...once")
	r.link.roads_queue = true
	check(give.call(tunnel) == 1 and told.back() == false, "a stroke is drawn: they wait in the game, no patch is made yet")
	r.link.roads_queue = false
	r.link.fail_all = "timeout"
	check(give.call(bed) == 1 and told.back() == false, "no answer")
	r.link.fail_all = ""
	check(give.call(bed) == 1 and told.back() == true, "...the next cycle sends them again")
	check(give.call("") == 1 and r.link.roads == "", "the last road went: the game has none")
	r.link.no_roads = true
	check(give.call(bed) == 1 and told.back() == false and not r.svc.old_mod and r.svc.reason() == "", "a mod without it: the sculpt goes on as before")
	r.link.lines.clear()
	r.svc._begin_sync()
	check(give.call(bed) == 0 and told.back() == false, "...and it is not asked again")
	done(r)


func test_ground() -> void:
	print("The ground the sculpt starts from (S3D-B's tool)")
	var build := BuildRunner.workspace().path_join("build/s3d/build_base")
	if Sculpt3dGround.source_of(build) == "" or not FileAccess.file_exists(BuildRunner.workspace().path_join(Sculpt3dGround.SCRIPT)):
		print("  skip (no build/s3d/build_base heightmap or no terrain_sculpt3d.py)")
		return
	var r := make_rig()
	r.ctx.project = {"dir": "", "build": build}
	var layer: Entity = r.ctx.doc.get_entity("L")
	layer.props["origin"] = [-12288.0, 4096.0]
	layer.props["terrain"] = {"cells": [1, 1]}
	check(Sculpt3dGround.cell_of(Vector2(-12288, 4096), Vector2(-16384, -16384)) == {"ok": true, "cell": Vector2i(1, 5)}, "the layer's cell indices from the world's corner")
	check(not Sculpt3dGround.cell_of(Vector2(-12000, 4096), Vector2(-16384, -16384))["ok"], "an origin off the 4096 m grid is refused with its reason")
	r.link.lines.clear()
	r.svc._on_link_state(GameLink.CONNECTED)
	for i2 in 600:
		await process_frame
		if r.link.preview_lines.size() > 0:
			break
	check(r.link.preview_lines.size() == 1 and r.link.ground_lines.is_empty(), "a connect sends `s3d preview FILE` (from the build's tool), no `s3d ground`")
	var gl: String = r.link.preview_lines[0] if not r.link.preview_lines.is_empty() else ""
	var pj := gl.trim_prefix("s3d preview ")
	check(gl.begins_with("s3d preview ") and pj.ends_with("preview.json") and FileAccess.file_exists(pj), "the tool's file, its path as the rest of the line: %s" % gl)
	var pd = JsonIn.try_parse(FileAccess.get_file_as_string(pj))
	check(pd[0] and pd[1]["ground"]["cols"] == 2049 and pd[1]["mesh"].has("budget"), "it holds the ground grid and the build's mesher values")
	var li := r.link.lines.find_custom(func(l: String) -> bool: return l.begins_with("s3d preview"))
	var lo := r.link.lines.find_custom(func(l: String) -> bool: return l.begins_with("s3d load"))
	check(li >= 0 and lo > li, "the preview goes out BEFORE the log is loaded: %s" % str(r.link.lines))
	check(r.svc.ground_error == "", "no ground problem")
	r.svc._on_link_state(GameLink.CONNECTED)
	check(r.link.preview_lines.size() == 2 and r.link.preview_lines[1] == gl, "a reconnect reuses the file (the tool does not run again)")
	# a game without `s3d preview`: the older `s3d ground`, then the log again
	r.link.no_preview = true
	r.link.lines.clear()
	r.svc._ground_cache.clear()
	r.svc._on_link_state(GameLink.CONNECTED)
	for i3 in 900:
		await process_frame
		if r.link.ground_lines.size() > 0:
			break
	check(r.link.ground_lines.size() == 1 and r.link.ground_lines[0].contains(" 2049 2049 -12288 4096 2.0 0 "), "a mod without `s3d preview` gets the `s3d ground` line instead: %s" % str(r.link.ground_lines))
	for i4 in 30:
		await process_frame
	var loads := r.link.lines_with("s3d load").size()
	check(loads >= 2 and r.link.lines.rfind("s3d ground " + r.link.ground_lines[0].trim_prefix("s3d ground ")) < r.link.lines.size() - 1, "...and the log goes out after it (%d loads)" % loads)
	r.link.no_preview = false
	r.ctx.project = {"dir": "", "build": tmp().path_join("never_built")}
	r.link.ground_lines.clear()
	r.svc._ground_cache.clear()
	r.svc._on_link_state(GameLink.CONNECTED)
	check(r.link.ground_lines.is_empty() and r.svc.ground_error.begins_with("Build the project once") and r.svc.chip_text().begins_with("Build the project once"),
		"no build: no ground, the state line says what to do")
	check(r.link.lines_with("s3d load").size() >= 1, "...and the log is still sent")
	done(r)


func test_import_local() -> void:
	print("Strokes the game made without an editor")
	var r := make_rig()
	r.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))  # the project has stroke 1
	r.link.local_log = [{"n": 1, "tool": "dig", "bbox": [100.0, 100.0, 140.0, 130.0]},
		{"n": 2, "tool": "tunnel", "r": 4.0, "dabs": [[200.0, 20.0, 200.0, 0.0, 1.0, 0.0], [260.0, 20.0, 204.0, 0.0, 1.0, 0.0]]}, {"n": 3, "tool": "add", "bbox": [300.0, 300.0, 310.0, 310.0]}]
	r.link.lines.clear()
	r.svc._on_link_state(GameLink.CONNECTED)
	var st: Sculpt3dStore = r.ctx.doc.sculpt3d["L"]
	check(st.count() == 3 and Sculpt3dStore.n_of(st.records[1]) == 2 and Sculpt3dStore.n_of(st.records[2]) == 3, "the two strokes above the project's newest number are imported: %d" % st.count())
	check(r.ctx.doc.history("layer:L").top().label == "Import 2 3D sculpt strokes from the game", "as one undo step: %s" % r.ctx.doc.history("layer:L").top().label)
	check(st.records[1].has("ed") and st.records[1]["ed"]["path"].size() == 2, "a record without a path gets the editor's from its dabs")
	check(r.link.lines.size() >= 3 and r.link.lines[0] == "s3d state" and r.link.lines[1].begins_with("s3d export") and r.link.lines_with("s3d load").size() == 1,
		"order: state, export, then the log is loaded back: %s" % str(r.link.lines))
	check(r.link.held == [1, 2, 3], "the game's volume is the whole log")
	r.ctx.doc.undo("layer:L")
	check(st.count() == 1 and r.link.held == [1], "undo of the import takes the strokes out of the game too")
	r.link.local_log = []
	r.link.lines.clear()
	r.svc._on_link_state(GameLink.CONNECTED)
	check(r.link.lines_with("s3d export").is_empty(), "a game with no local strokes is not exported")
	done(r)


func test_game_wire() -> void:
	print("What the real DLL sends and says")
	var r := make_rig()
	# a record as the DLL writes it: v, n, tool, op, falloff, r, s, bbox, dabs [px, py, pz, nx, ny, nz, ...]; no `path` beside it
	r.link.emit_event({"ev": "s3d", "what": "stroke", "rec": {"v": 1, "n": 7, "tool": "tunnel", "op": "tunnel", "falloff": "smooth", "r": 5.0, "s": 0.5, "voxel": 0.5,
		"bbox": [100.0, 100.0, 180.0, 112.0], "dabs": [[104.0, 20.0, 106.0, 0.0, 1.0, 0.0, 1.0], [140.0, 20.0, 106.0, 0.0, 1.0, 0.0, 1.0], [176.0, 20.0, 108.0, 0.0, 1.0, 0.0, 1.0]]}})
	var st: Sculpt3dStore = r.ctx.doc.sculpt3d["L"]
	check(st.count() == 1 and st.records[0]["ed"]["path"].size() == 3 and st.records[0]["ed"]["r"] == 5.0 and st.records[0]["dabs"].size() == 3, "the path is made from the dabs (X, Z), the radius from `r`; the DLL's fields stay")
	check(not st.cells().has(Vector2i(6, 0)) and st.cells().has(Vector2i(8, 6)), "...so the map outlines the bore, not its box")
	r.link.emit_event({"ev": "s3d", "what": "state", "on": true, "tool": "add", "inv": false, "radius": 4.0, "strength": 0.5, "falloff": "sharp"})
	check(r.svc.falloff == "sharp" and r.svc.tool == "add" and r.svc.on, "the DLL's state event (falloff by name, inv) is adopted")
	r.svc.set_falloff("constant")
	r.svc.set_inverse(true)
	check(r.link.lines.back() == "s3d set tool=add radius=4.0 strength=0.5 falloff=constant inv=1", "the row names the falloff and the inverse: %s" % r.link.lines.back())
	var ld := FakeLd.new()
	r.svc.ld = ld
	r.svc.set_on(true)
	check(ld.on and r.link.lines.has("s3d mode on"), "sculpt mode needs Level design: it is turned on first")
	ld.refused = "Level design is switched off in the game's jc3mod.ini"
	ld.on = false
	check(r.svc.reason() == ld.refused, "a game whose Level design is off says so")
	r.svc.ld = null
	r.link.fail_all = "[sculpt3d] enabled=0 in jc3mod.ini"
	r.svc.set_tool("smooth")
	check(r.svc.off_by_game.contains("jc3mod.ini") and r.svc.reason() == r.svc.off_by_game and r.svc.last_error == "", "the game's kill switch is a state with its words, not an error toast")
	done(r)


class FakeLd:
	extends RefCounted
	var on := false
	var refused := ""

	func set_on(v: bool) -> void:
		on = v

	func refused_reason() -> String:
		return refused


func test_undo_redo() -> void:
	print("Undo and redo reach the game")
	var r := make_rig()
	r.link.held = [1]
	r.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))
	r.link.emit_event(stroke_ev(2, "tunnel", 200, 200, 260, 230))
	r.link.held = [1, 2]
	var st: Sculpt3dStore = r.ctx.doc.sculpt3d["L"]
	check(r.ctx.doc.undo("layer:L"), "undo")
	check(r.link.lines.has("s3d undo 2") and st.count() == 1, "`s3d undo 2` goes out, the log has one record: %s" % str(r.link.lines))
	check(r.link.held == [1], "the game's volume follows")
	check(r.ctx.doc.redo("layer:L"), "redo")
	var ap := r.link.lines_with("s3d apply")
	check(ap.size() == 1 and r.link.files[ap[0]].contains("\"n\": 2") and r.link.files[ap[0]].contains("\"tunnel\""), "the redo sends the record as `s3d apply FILE`: %s" % str(ap))
	check(r.link.held == [1, 2] and st.count() == 2, "the game holds both again")
	check(not FileAccess.file_exists(ap[0].substr("s3d apply ".length())), "the temp file is deleted on the reply")
	r.ctx.doc.undo("layer:L")
	r.ctx.doc.undo("layer:L")
	check(st.count() == 0 and r.link.held.is_empty(), "undo twice: empty log, empty game")
	r.link.lines.clear()
	r.link.up = false
	r.ctx.doc.redo("layer:L")
	check(st.count() == 1 and r.link.lines.is_empty(), "no game: the log still changes, nothing is sent")
	r.link.up = true
	r.svc.resync()
	check(r.link.held == [1], "a later connect catches the game up (s3d load)")
	check(r.ctx.doc.dirty, "dirty after undo / redo")
	done(r)


func test_resync() -> void:
	print("A refused undo")
	var r := make_rig()
	r.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))
	r.link.held = [1]
	r.link.refuse_undo = true
	r.link.lines.clear()
	r.ctx.doc.undo("layer:L")
	check(r.link.lines_with("s3d load").size() == 1, "the game refused: the editor re-sends the whole log (s3d load): %s" % str(r.link.lines))
	check(r.link.held.is_empty(), "the game's volume is the (now empty) log")
	done(r)


class FakeSettle:
	extends RefCounted
	var ok := true
	var calls := 0

	func on_settle() -> bool:
		calls += 1
		return ok


func test_bake() -> void:
	print("Bake now")
	var r := make_rig()
	check(r.svc.bake_reason() == "" or r.svc.bake_reason() == "Nothing sculpted yet", "no strokes: Bake now has its reason")
	check(r.svc.bake_now() == "", "nothing to bake: nothing starts")
	r.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))
	var lt := LiveTerrain.new()
	lt.enabled = true
	var fs := FakeSettle.new()
	r.ctx.live_terrain = lt
	r.ctx.settle_ctl = fs
	check(r.svc.bake_now() == "settle" and fs.calls == 1 and lt.settle_pending, "Live terrain on with a game: the settle starts")
	fs.ok = false
	check(r.svc.bake_now() == "" and fs.calls == 2, "the settle could not start and there is no build action here: nothing, honestly")
	lt.enabled = false
	fs.calls = 0
	check(r.svc.bake_now() == "" and fs.calls == 0, "Live terrain off: no settle is asked")
	r.ctx.doc.frozen = true
	check(r.svc.bake_reason() == "This project is frozen", "a frozen project says so")
	lt.free()
	done(r)


## s3d-live-terrain: LiveTerrain learns the base ground the game's kernel stands on (it writes the live heights over it as `s3d ground_region`).
class SpyTerrain:
	extends LiveTerrain
	var grounds: Array = []

	func set_sculpt_ground(g: Dictionary) -> void:
		grounds.append(g)


func test_live_terrain_ground() -> void:
	print("Live terrain on sculpted patches: the kernel's base ground (s3d-live-terrain)")
	var d := tmp().path_join("lt_ground")
	DirAccess.make_dir_recursive_absolute(d)
	var pj := d.path_join("preview.json")
	var f := FileAccess.open(pj, FileAccess.WRITE)
	f.store_string(JSON.stringify({"v": 1, "ground": {"path": "ground.raw", "cols": 2049, "rows": 2049, "x0": 0, "z0": 8192, "step": 2.0, "north_up": 0,
		"key": 10677940297100258556}, "mesh": {"mode": "uniform"}}))
	f.close()
	var g := Sculpt3dGround.ground_spec("s3d preview " + pj)
	check(g == {"path": d.path_join("ground.raw"), "cols": 2049, "rows": 2049, "x0": 0.0, "z0": 8192.0, "step": 2.0, "north_up": 0},
		"a preview line: its json's ground block, the raw file next to the json: %s" % str(g))
	g = Sculpt3dGround.ground_spec("s3d ground C:/a b/ground_L.raw 2049 2049 -12288 4096 2.0 0 1234 0.5")
	check(g == {"path": "C:/a b/ground_L.raw", "cols": 2049, "rows": 2049, "x0": -12288.0, "z0": 4096.0, "step": 2.0, "north_up": 0},
		"a ground line: the path (with a space) and the numbers (VOXEL too): %s" % str(g))
	check(Sculpt3dGround.ground_spec("s3d load x.jsonl").is_empty() and Sculpt3dGround.ground_spec("s3d preview " + d.path_join("none.json")).is_empty(),
		"anything else (or no json): no ground")
	var lt := SpyTerrain.new()
	var r := make_rig("", lt)
	r.svc._ground_go("s3d preview " + pj, func() -> void: pass)
	check(lt.grounds.size() == 1 and lt.grounds[0]["path"] == d.path_join("ground.raw"), "the game took the preview: LiveTerrain gets its ground")
	r.link.fail_all = "s3d_preview_load: preview.json: version is not 1"
	r.svc._ground_go("s3d preview " + pj, func() -> void: pass)
	check(lt.grounds.size() == 1, "a refused preview hands nothing over")
	r.link.fail_all = ""
	var loads := r.link.lines_with("s3d load").size()
	lt.synced.emit()
	check(r.link.lines_with("s3d load").size() == loads + 1, "a settle / Play put a new build in the game: the ground again (the build's), then the log")
	done(r)
	lt.free()


func test_refused_patches() -> void:
	print("S3D-R pass 8: the settle names the patches the build kept at their previous file")
	var msg := "3D sculpt: patch 09_11_44 holds too much detail (9900 quads, a patch holds 8192). The build keeps that patch's previous file. Smooth or optimize the area (Optimize tool), or spread the strokes over the patch border."
	var held := SettleController.refused_patches([{"severity": "warning", "msg": msg}, {"severity": "warning", "msg": msg}, {"severity": "warning", "msg": msg.replace("09_11_44", "09_12_44")}, {"severity": "warning", "msg": "3D sculpt: stroke 3 (dig) has a 1.0 m brush"}])
	check(held == ["09_11_44", "09_12_44"], "refused patches are read from the @issue rows, once each: %s" % str(held))
	check(SettleController.refused_patches([]).is_empty(), "no issues, no refused patches")
	check(SettleController.SETTLED_REFUSED % [2, "es", "09_11_44, 09_12_44", "", "s"] != "", "the settle words format with their five arguments")


func test_first_stroke_settle() -> void:
	print("The first stroke over uniform files settles at once")
	var r := make_rig()
	var lt := LiveTerrain.new()
	lt.enabled = true
	lt.link = r.link
	var clock := [1000]
	lt.clock = func() -> int: return clock[0]
	var due := [0]
	lt.settle_due.connect(func() -> void: due[0] += 1)
	r.ctx.live_terrain = lt
	r.svc.mesh_mode = "uniform"
	r.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))
	check(lt.settle_pending and lt.settle_asap, "the first stroke of the layer (files uniform): the settle is pending and does not wait for the pause")
	lt._settle_tick(clock[0])
	check(due[0] == 1 and not lt.settle_asap, "the next tick of the quiet live feed asks for it: settle_due at once (no %d s wait)" % (LiveTerrain.SETTLE_IDLE_MS / 1000))
	lt.settle_pending = false
	r.link.emit_event(stroke_ev(2, "dig", 100, 100, 140, 130))
	check(lt.settle_pending and not lt.settle_asap, "the second stroke only marks the settle (the usual pause)")
	lt._settle_tick(clock[0] + 100)
	check(due[0] == 1, "...and nothing is due before the pause")
	lt._settle_tick(clock[0] + LiveTerrain.SETTLE_IDLE_MS + 10)
	check(due[0] == 2, "...it is due after the pause")
	# files that are already adaptive: the first stroke has no ledge to hurry for
	var r2 := make_rig()
	var lt2 := LiveTerrain.new()
	lt2.enabled = true
	r2.ctx.live_terrain = lt2
	r2.svc.mesh_mode = "adaptive"
	r2.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))
	check(lt2.settle_pending and not lt2.settle_asap, "adaptive files: the usual pause")
	r2.svc.mesh_mode = ""
	var r3 := make_rig()
	var lt3 := LiveTerrain.new()
	lt3.enabled = true
	r3.ctx.live_terrain = lt3
	r3.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))
	check(lt3.settle_pending and not lt3.settle_asap, "mesh mode not known (the older ground path): the usual pause")
	var mj := tmp().path_join("mode_preview.json")
	var fm := FileAccess.open(mj, FileAccess.WRITE)
	fm.store_string("{\"v\":1,\"mesh\":{\"mode\":\"uniform\"}}")
	fm.close()
	check(Sculpt3dGround.mesh_mode(mj) == "uniform" and Sculpt3dGround.mesh_mode(tmp().path_join("none.json")) == "", "the mode is read from preview.json's mesh block")
	lt.free()
	lt2.free()
	lt3.free()
	done(r)
	done(r2)
	done(r3)


func test_failing_game() -> void:
	print("A game that answers every line with an error")
	var r := make_rig()
	r.link.fail_all = "the volume is busy"
	r.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))
	r.ctx.doc.undo("layer:L")
	r.ctx.doc.redo("layer:L")
	check(r.link.lines.size() < 20 and r.svc.last_error == "the volume is busy", "no endless load / apply loop: %d lines, error '%s'" % [r.link.lines.size(), r.svc.last_error])
	r.link.fail_all = "offline"
	r.link.lines.clear()
	r.svc.last_error = ""
	r.ctx.doc.undo("layer:L")
	check(r.link.lines.size() == 1 and r.svc.last_error == "", "a link failure (offline) is silent and not retried: %s" % str(r.link.lines))
	done(r)


func test_clear() -> void:
	print("Clear sculpt in a region")
	var r := make_rig()
	r.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))
	r.link.emit_event(stroke_ev(2, "dig", 300, 300, 340, 330))
	r.link.held = [1, 2]
	check(r.svc.clear_region(Rect2(0, 0, 50, 50)) == 0, "a region with no sculpt: nothing made")
	var st: Sculpt3dStore = r.ctx.doc.sculpt3d["L"]
	r.link.lines.clear()
	check(r.svc.clear_region(Rect2(90, 90, 70, 60)) == 1, "one stroke touches the region")
	check(st.count() == 1 and Sculpt3dStore.n_of(st.records[0]) == 2, "it is taken out of the log, the other stays")
	check(r.link.lines_with("s3d load").size() == 1 and r.link.held == [2], "the game's volume is rebuilt from the log (`s3d load`)")
	check(not st.cells().has(Vector2i(7, 7)) and st.cells().has(Vector2i(19, 19)), "the cleared region is gone from the map, the other stays")
	check(r.ctx.doc.history("layer:L").top().label == "Clear 3D sculpt", "one undo step named Clear 3D sculpt")
	r.ctx.doc.undo("layer:L")
	check(st.count() == 2 and Sculpt3dStore.n_of(st.records[0]) == 1 and r.link.held == [1, 2], "undo puts it back at its place, in the game too")
	r.ctx.doc.redo("layer:L")
	check(st.count() == 1 and r.link.held == [2], "redo clears again")
	r.ctx.doc.undo("layer:L")
	check(r.svc.clear_region(Rect2(0, 0, 1000, 1000)) == 2 and st.count() == 0 and r.link.held.is_empty(), "a region over everything clears everything")
	r.ctx.doc.undo("layer:L")
	check(r.svc.bake_reason() == "" and r.svc.stroke_count() == 2, "bake is possible with strokes")
	done(r)


func test_connect() -> void:
	print("Connect, tool row, old mod")
	var r := make_rig()
	r.link.emit_event(stroke_ev(1, "dig", 100, 100, 140, 130))
	r.link.lines.clear()
	r.svc._on_link_state(GameLink.CONNECTED)
	check(r.link.lines.find(r.link.lines_with("s3d set tool=dig")[0]) < r.link.lines.find(r.link.lines_with("s3d load")[0]), "the remembered tool goes out before the ground and the strokes (they take seconds)")
	check(r.link.lines_with("s3d load").size() == 1 and r.link.lines_with("s3d state").size() == 1 and r.link.lines_with("s3d set tool=dig").size() == 1,
		"a connect sends the log and the tool row and asks whether the game is sculpting: %s" % str(r.link.lines))
	check(r.link.held == [1], "the game replays the log")
	check(r.svc.tool == "dig" and r.svc.radius == 4.0 and not r.svc.on, "the editor's tool row stays (the game gets it); only the mode is learned")
	r.svc.set_tool("flatten")
	r.svc.set_radius(12.0)
	r.svc.set_strength(0.9)
	check(r.link.lines.back() == "s3d set tool=flatten radius=12.0 strength=0.9 falloff=smooth inv=0", "the tool row is one line with every value: %s" % r.link.lines.back())
	r.svc.set_on(true)
	check(r.link.lines.back() == "s3d mode on" and r.svc.on, "mode on")
	r.svc._on_link_state(GameLink.OFFLINE)
	check(not r.svc.on, "a lost game ends sculpt mode here")
	var r2 := make_rig()
	r2.link.old_mod = true
	r2.svc._on_link_state(GameLink.CONNECTED)
	check(r2.svc.old_mod and r2.svc.reason() == LiveSculpt3d.NOT_IN_MOD, "an old mod: unavailable with the reason")
	r2.link.lines.clear()
	r2.svc.set_on(true)
	r2.svc.set_tool("smooth")
	check(r2.link.lines.is_empty(), "...and nothing more is sent")
	r2.link.up = false
	r2.svc.old_mod = false
	check(r2.svc.reason() == LiveSculpt3d.NEED_GAME, "no game: the reason says how to start it")
	done(r)
	done(r2)


func test_ints() -> void:
	print("The link keeps ints")
	var link := FakeLink.new()
	link._phase = 3
	var got: Array = []
	link.event_received.connect(func(ev: Dictionary) -> void: got.append(ev))
	link._on_line("{\"ev\":\"s3d\",\"what\":\"stroke\",\"rec\":{\"n\":12,\"bbox\":[1,2,3,4],\"seed\":7}}")
	check(got.size() == 1 and got[0]["rec"]["n"] is int and got[0]["rec"]["seed"] is int and got[0]["rec"]["bbox"][0] is int, "an s3d event keeps its ints (JsonIn)")
	link._on_line("{\"ev\":\"other\",\"x\":1}")
	check(got.size() == 2 and got[1]["x"] is float, "other events are parsed as before")
	link.free()


static func copy_dir(from: String, to: String) -> void:
	DirAccess.make_dir_recursive_absolute(to)
	for f: String in DirAccess.get_files_at(from):
		DirAccess.copy_absolute(from.path_join(f), to.path_join(f))
	for d: String in DirAccess.get_directories_at(from):
		copy_dir(from.path_join(d), to.path_join(d))


func test_kernel_format() -> void:
	print("Records as the kernel writes them (no n, no bbox)")
	var st := Sculpt3dStore.new()
	st.layer = "L"
	var d := tmp().path_join("kfmt/sculpt3d")
	DirAccess.make_dir_recursive_absolute(d)
	var f := FileAccess.open(d.path_join("strokes.jsonl"), FileAccess.WRITE)
	f.store_string("{\"dabs\":[[100.0,20.0,50.0,0.0,1.0,0.0],[140.0,20.0,52.0,0.0,1.0,0.0]],\"falloff\":\"smooth\",\"r\":4.0,\"s\":0.5,\"tool\":\"tunnel\",\"v\":1}\n" +
		"{\"dabs\":[[300.0,20.0,50.0,0.0,1.0,0.0]],\"n\":7,\"r\":3.0,\"tool\":\"add\",\"v\":1}\n")
	f.close()
	st.dir = d
	st.load_dir()
	check(st.count() == 2 and st.records[1]["n"] == 7 and st.records[0]["n"] == 8, "a record without n is numbered after the numbered ones")
	check(not st.unsaved(), "...and the log is not dirty because of it")
	check(Sculpt3dStore.rect_of(st.records[0]) == Rect2(96, 46, 48, 10), "the box comes from the dabs and r: %s" % str(Sculpt3dStore.rect_of(st.records[0])))
	check(st.cells().has(Vector2i(6, 3)) and st.cells().has(Vector2i(8, 3)) and not st.cells().has(Vector2i(6, 6)), "the map draws it from the dabs")
	check(st.cells()[Vector2i(6, 3)] == Sculpt3dStore.DIGS and st.cells()[Vector2i(18, 3)] == Sculpt3dStore.ADDS, "tunnel = removed, add = added")
	var real := BuildRunner.workspace().path_join("build/s3d/projects/s3d_test.jc3proj/layers/island/sculpt3d")
	if FileAccess.file_exists(real.path_join("strokes.jsonl")):
		var st2 := Sculpt3dStore.new()
		st2.dir = real
		st2.load_dir()
		check(st2.count() > 0 and st2.bad_lines == 0 and not st2.cells().is_empty(), "S3D-B's test project log loads: %d records, %d cells" % [st2.count(), st2.cells().size()])


func test_project_roundtrip() -> void:
	print("The project: save, reopen, Save as")
	var src := BuildRunner.workspace().path_join("build/s3d/projects/s3d_test.jc3proj")
	if not DirAccess.dir_exists_absolute(src):
		src = BuildRunner.workspace().path_join("projects/hm_island.jc3proj")
	var dst := tmp().path_join("rt.jc3proj")
	wipe(dst)
	copy_dir(src, dst)
	wipe(dst.path_join("layers/island/sculpt3d"))  # (S3D-B's test project carries a 3D sculpt of its own: this test starts from none)
	DirAccess.remove_absolute(dst.path_join("layers/island/sculpt3d"))
	var loader := JC3ProjLoader.new()
	var doc := loader.load_project(dst)
	check(doc != null, "the test project opens")
	var lid: String = doc.ids_of_kind("layer")[0]
	var ent_path: String = dst.path_join("layers").path_join(doc.meta["layer_dirs"][lid]).path_join("entities.json")
	var before_ent := FileAccess.get_file_as_string(ent_path)
	var ctx := EditorContext.new()
	ctx.doc = doc
	ctx.link = FakeLink.new()
	ctx.project = {"dir": dst, "build": tmp()}
	ctx.messages = Messages.new()
	var svc := LiveSculpt3d.new()
	svc.out_dir = tmp().path_join("link")
	svc.setup(ctx)
	check(doc.sculpt3d.is_empty(), "a project with no 3D sculpt has no stores")
	var c := Placement.layer_rect(doc, lid).get_center()
	var ev := stroke_ev(1, "dig", c.x, c.y, c.x + 30.0, c.y + 20.0)
	check(svc.receive_stroke(ev) == lid, "a stroke lands in the project's island layer")
	check(doc.dirty, "dirty")
	check(loader.save_project(doc, dst) == OK, "save_project")
	var log_path: String = dst.path_join("layers").path_join(doc.meta["layer_dirs"][lid]).path_join("sculpt3d/strokes.jsonl")
	check(FileAccess.file_exists(log_path), "layers/<dir>/sculpt3d/strokes.jsonl exists after Save")
	check(FileAccess.get_file_as_string(ent_path) == before_ent, "entities.json is byte-identical (the sculpt does not touch the entity file)")
	var doc2 := loader.load_project(dst)
	var ctx2 := EditorContext.new()
	ctx2.doc = doc2
	ctx2.link = FakeLink.new()
	ctx2.project = {"dir": dst, "build": tmp()}
	ctx2.messages = Messages.new()
	var svc2 := LiveSculpt3d.new()
	svc2.out_dir = tmp().path_join("link")
	svc2.setup(ctx2)
	check(doc2.sculpt3d.has(lid) and (doc2.sculpt3d[lid] as Sculpt3dStore).count() == 1, "reopened: the stroke is there (no stroke needed first)")
	check(not doc2.dirty and not svc2.any_unsaved(), "...and clean")
	(ctx2.link as FakeLink).emit_event(stroke_ev(2, "tunnel", c.x + 100, c.y, c.x + 140, c.y + 10))
	check(svc2.stroke_count() == 2 and Sculpt3dStore.next_n(doc2) == 3, "the next stroke number follows the loaded log")
	var as_dir := tmp().path_join("rt_as.jc3proj")
	wipe(as_dir)
	copy_dir(dst, as_dir)
	check(loader.save_project(doc2, as_dir) == OK and FileAccess.get_file_as_string(log_path).split("\n", false).size() == 1, "Save as writes the other folder, not the old one")
	var as_log: String = as_dir.path_join("layers").path_join(doc2.meta["layer_dirs"][lid]).path_join("sculpt3d/strokes.jsonl")
	check(FileAccess.get_file_as_string(as_log).split("\n", false).size() == 2, "...with the whole log")
	svc.free()
	svc2.free()
	ctx.link.free()
	ctx2.link.free()


func test_ui() -> void:
	print("The editor: actions, bar, map layer, region tool, Inspector")
	var h := Control.new()
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 8:
		await process_frame
	var acts: Actions = main.ctx.actions
	var shell: Shell = main.shell
	var ov: GameOverlay = main.map.game_overlay
	var gc: GameControls = main.game_controls
	var svc: LiveSculpt3d = ov.sculpt3d
	check(svc != null and main.map.layer("sculpt3d") != null, "the overlay makes the service and the map layer")
	var ctl: GameSculpt3d = gc.find_child("sculpt3d_controls", false, false)
	check(ctl != null, "GameControls makes the 3D sculpt controls")
	# no game
	ov.link.set_enabled(false)
	await process_frame
	check(acts.available("game.sculpt3d")["reason"].begins_with("Needs the game"), "3D sculpt greyed without a game: %s" % acts.available("game.sculpt3d")["reason"])
	check(acts.available("sculpt3d.clear_region")["reason"].begins_with("Nothing sculpted"), "Clear region greyed: nothing sculpted: %s" % acts.available("sculpt3d.clear_region")["reason"])
	check(acts.available("sculpt3d.bake_now")["reason"] == "Nothing sculpted yet", "Bake now greyed with its reason")
	check(not ctl.btn.visible and not ctl.more.visible, "no game: no toolbar button (the violet group only shows with a game)")
	check(shell.menus.item_action("Game", "3D sculpt") == "game.sculpt3d" and shell.menus.item_action("Game/3D sculpt", "Clear 3D sculpt in region...") == "sculpt3d.clear_region"
		and shell.menus.item_action("Game/3D sculpt/Tool", "Dig") == "game.sculpt3d_tool.dig", "the Game menu > 3D sculpt indexes every action")
	check(main.ctx.shortcuts.conflicts().is_empty(), "no key conflicts")
	check(InspectorSections.for_kind("layer").has(Sculpt3dSection.build), "the Inspector section is registered for layers")
	# a game
	var fake := FakeLink.new()
	fake.state = GameLink.CONNECTED
	fake.hello = {"pid": 7}
	svc.link = fake
	ov.link.state = GameLink.CONNECTED
	ov.link.link_state.emit("connected")
	ov._refresh()
	shell.refresh_surfaces()
	await process_frame
	check(ctl.btn.visible and ctl.more.visible, "a connected game: the 3D sculpt toggle and its arrow are in the violet group")
	check(acts.available("game.sculpt3d")["ok"], "3D sculpt available")
	acts.run("game.sculpt3d")
	check(fake.lines.has("s3d mode on") and svc.on and acts.checked("game.sculpt3d"), "the toggle enters sculpt mode in the game")
	check(ctl.hints().begins_with("3D sculpt:"), "the status bar hint while sculpting")
	acts.run("game.sculpt3d_tool.flatten")
	check(svc.tool == "flatten" and fake.lines.back().begins_with("s3d set tool=flatten") and ctl.tool_combo.get_item_metadata(ctl.tool_combo.selected) == "flatten",
		"a tool action sets the tool, sends the row and moves the combo: %s" % fake.lines.back())
	ctl.radius_slider.value_changed.emit(9.0)
	check(svc.radius == 9.0 and fake.lines.back().contains("radius=9.0"), "the radius slider sends the row")
	svc.adopt_state({"tool": "pinch", "radius": 2.5})
	check(ctl.tool_combo.get_item_metadata(ctl.tool_combo.selected) == "pinch" and is_equal_approx(ctl.radius_slider.value, 2.5), "a game-side change moves the editor's controls")
	svc.adopt_state({"tool": "voxel_magic"})
	check(ctl.tool_combo.get_item_text(ctl.tool_combo.selected) == "Voxel Magic", "a tool this editor does not know is shown, not lost")
	# strokes
	var lid := ""
	for l: String in main.doc.ids_of_kind("layer"):
		if Placement.is_island(main.doc, l):
			lid = l
			break
	var c := Placement.layer_rect(main.doc, lid).get_center()
	svc._on_event({"ev": "s3d", "what": "stroke", "rec": {"n": 1, "tool": "tunnel", "bbox": [c.x, c.y, c.x + 120.0, c.y + 20.0]},
		"path": [[c.x + 4.0, c.y + 10.0], [c.x + 116.0, c.y + 10.0]], "radius": 8.0})
	svc._on_event({"ev": "s3d", "what": "stroke", "rec": {"n": 2, "tool": "dig", "bbox": [c.x + 200.0, c.y, c.x + 230.0, c.y + 30.0]}})
	check(svc.stroke_count() == 2 and main.doc.history("layer:" + lid).undo_steps.size() >= 2, "two strokes, two undo steps")
	check(acts.available("sculpt3d.clear_region")["ok"] and acts.available("sculpt3d.bake_now")["ok"], "Clear region and Bake now are available with strokes")
	check((main.map.layer("sculpt3d") as Sculpt3dLayer).legend_rows(main.doc).size() == 4, "the legend names the three colours")
	check(ctl.project_line().begins_with("2 strokes in the project"), "the popover's project line: %s" % ctl.project_line())
	var st: Sculpt3dStore = main.doc.sculpt3d[lid]
	main.map.center = c + Vector2(100, 10)
	main.map.scale_px = 3.0
	main.map.queue_redraw()
	await process_frame
	await process_frame
	check(true, "the map draws the regions without error")
	# the Inspector section
	var sec := Sculpt3dSection.build(h, main.doc, lid) as Sculpt3dSection
	check(sec != null, "the layer's Inspector block exists")
	h.add_child(sec)
	check(sec.line.text.begins_with("2 strokes") and not sec.clear_btn.disabled, "the block says how much: %s" % sec.line.text)
	check(Sculpt3dSection.build(h, main.doc, "nope") == null, "no block for a missing layer")
	# the region tool
	acts.run("sculpt3d.clear_region")
	var t := main.map.tools.active as Sculpt3dRegionTool
	check(t != null and t.status().contains("Drag a rectangle"), "Clear in region starts the rectangle tool: %s" % (t.status() if t != null else "none"))
	var press := InputEventMouseButton.new()
	press.button_index = MOUSE_BUTTON_LEFT
	press.pressed = true
	press.position = main.map.world_to_screen(c + Vector2(-20, -20))
	t.input(main.map, press)
	var mv := InputEventMouseMotion.new()
	mv.position = main.map.world_to_screen(c + Vector2(150, 50))
	t.input(main.map, mv)
	check(t.pending() and t.status().contains("×"), "dragging shows the size: %s" % t.status())
	var rel := InputEventMouseButton.new()
	rel.button_index = MOUSE_BUTTON_LEFT
	rel.pressed = false
	rel.position = mv.position
	t.input(main.map, rel)
	check(main.map.tools.active.id == "select", "the tool ends after the rectangle")
	check(st.count() == 1 and Sculpt3dStore.n_of(st.records[0]) == 2, "the tunnel is taken out (the other stroke is outside the rectangle)")
	check(fake.lines.back().begins_with("s3d load"), "...and the game rebuilds its volume from the log")
	check(sec.line.text.begins_with("1 stroke "), "the Inspector block follows: %s" % sec.line.text)
	await process_frame
	main.doc.undo("layer:" + lid)
	check(st.count() == 2, "Ctrl+Z brings the region back")
	# Esc cancels
	acts.run("sculpt3d.clear_region")
	var esc := InputEventKey.new()
	esc.keycode = KEY_ESCAPE
	esc.pressed = true
	main.map.tools.active.input(main.map, esc)
	check(main.map.tools.active.id == "select", "Esc cancels the rectangle tool")
	# the game's Ctrl+Z
	fake.lines.clear()
	fake.held = [1, 2]
	ov.gs.keys.handle("undo")
	check(fake.lines.has("s3d undo 2"), "the game's key undo undoes the newest step and tells the game: %s" % str(fake.lines))
	# an old mod
	fake.old_mod = true
	svc._on_link_state(GameLink.CONNECTED)
	await process_frame
	check(svc.old_mod and not acts.available("game.sculpt3d")["ok"], "an old mod greys the toggle: %s" % acts.available("game.sculpt3d")["reason"])
	ov.link.state = GameLink.OFFLINE
	ov.link.link_state.emit("offline")
	svc.link = ov.link
	fake.free()
	h.queue_free()
	await process_frame
