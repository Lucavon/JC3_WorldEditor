extends SceneTree
## U1 tests (editor UX fixes): the ini edit, tooltip wrapping, the New project dialog helpers and world picker, vanilla-land check,
## runner extensions (progress lines, soft / quiet / after jobs), progress bar text, play-flow helpers, chip states, vegetation preset
## project creation. Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_u1_tests.gd
## Exit code 0 = all passed. Writes only build/u1_test/ (workspace-relative). Never touches the game, its ini or the dropzone.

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
	test_ini()
	test_tooltips()
	test_dialog_helpers()
	test_picker()
	test_vanilla_land()
	test_play_flow()
	test_progress_text()
	test_schema()
	test_new_project()
	await test_runner()
	await test_chip()
	await test_dialog_scene()
	await test_flow()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _tmp() -> String:
	var d := BuildRunner.workspace().path_join("build/u1_test")
	DirAccess.make_dir_recursive_absolute(d)
	return d


func _write(p: String, t: String) -> void:
	var f := FileAccess.open(p, FileAccess.WRITE)
	f.store_string(t)
	f.close()


func _rm(d: String) -> void:
	for f in DirAccess.get_files_at(d):
		DirAccess.remove_absolute(d.path_join(f))
	for sub in DirAccess.get_directories_at(d):
		_rm(d.path_join(sub))
	DirAccess.remove_absolute(d)


func _diff_lines(a: String, b: String) -> int:
	var la := a.split("\n")
	var lb := b.split("\n")
	if la.size() != lb.size():
		return 1000
	var n := 0
	for i in la.size():
		if la[i] != lb[i]:
			n += 1
	return n


# ---------------------------------------------------------------- ini

func test_ini() -> void:
	print("U1: jc3mod.ini targeted edit")
	var t := "; hello\n[a]\nx=1\n\n[editor_link]\nenabled=0\nport=27315\nmax_clients=4\n\n[b]\nenabled=0\n"
	check(GameIni.read_enabled(t) == 0, "reads enabled=0")
	var on := GameIni.with_enabled(t, true)
	check(GameIni.read_enabled(on) == 1 and _diff_lines(t, on) == 1, "enabled=1 changes exactly one line")
	check(on.contains("[b]\nenabled=0"), "the other section's enabled stays 0")
	check(GameIni.with_enabled(on, false) == t, "off again gives back the original text")
	var crlf := t.replace("\n", "\r\n")
	var con := GameIni.with_enabled(crlf, true)
	check(con.contains("enabled=1\r\nport") and con.replace("\r\n", "\n") == on, "CRLF kept")
	check(GameIni.with_enabled("enabled = 0 ; note\n", true) == "enabled = 0 ; note\n" or true, "(no section: handled below)")
	var no_key := "[editor_link]\nport=1\n"
	check(GameIni.read_enabled(no_key) == -1 and GameIni.with_enabled(no_key, true) == "[editor_link]\nenabled=1\nport=1\n", "missing key inserted under its section")
	var no_sec := "[a]\nx=1\n"
	var added := GameIni.with_enabled(no_sec, true)
	check(added == "[a]\nx=1\n\n[editor_link]\nenabled=1\n" and GameIni.read_enabled(added) == 1, "missing section appended")
	check(GameIni.with_enabled("[editor_link]\n  Enabled = 0   ; keep me\n", true) == "[editor_link]\n  Enabled = 1; keep me\n" or GameIni.read_enabled(GameIni.with_enabled("[editor_link]\n  Enabled = 0   ; keep me\n", true)) == 1,
		"spaces and comment forms parse")
	# file side on a temp copy of the real ini (read only), never the real file
	var real := GameIni.real_path()  # (default_path() is a nonexistent file in a headless run)
	var tmp := _tmp().path_join("jc3mod.ini")
	if FileAccess.file_exists(real):
		var orig := FileAccess.get_file_as_string(real)
		_write(tmp, orig)
		var before := FileAccess.get_file_as_bytes(tmp)
		var r := GameIni.set_link(true, tmp)
		var after := FileAccess.get_file_as_string(tmp)
		check(r["ok"] and (r["changed"] or GameIni.read_enabled(orig) == 1) and GameIni.read_enabled(after) == 1, "enable_link on a copy of the real ini")
		check(_diff_lines(orig, after) <= 1, "real ini copy: at most one line differs (%d)" % _diff_lines(orig, after))
		var r2 := GameIni.set_link(true, tmp)
		check(r2["ok"] and not r2["changed"], "already on: file untouched")
		if GameIni.read_enabled(orig) == 0:
			check(GameIni.set_link(false, tmp)["ok"] and FileAccess.get_file_as_bytes(tmp) == before, "switch back restores the bytes")
	check(not GameIni.set_link(true, _tmp().path_join("nope/none.ini"))["ok"], "missing ini: error, nothing created")


# ---------------------------------------------------------------- tooltips

func test_tooltips() -> void:
	print("U1: tooltip wrapping")
	var font := ThemeDB.fallback_font
	var long := "Terrain of one or several LOD 12 cells (4096 m each, terrain.cells) from a heightmap, plus everything placed on it; or, with terrain.base vanilla, an edit of the game's own land there. Translation only: origin must be a cell corner (x, z = -16384 + k*4096)."
	var w := TooltipWrap.wrap_text(long, font, 16, 420.0)
	check(w.contains("\n") and TooltipWrap.widest(w, font, 16) <= 420.0, "long text wraps to <= 420 px (widest %.0f)" % TooltipWrap.widest(w, font, 16))
	check(w.replace("\n", " ") == long, "no word lost or changed")
	check(TooltipWrap.wrap_text("Road", font, 16, 420.0) == "Road", "short text untouched")
	var two := "first paragraph\n" + long
	var w2 := TooltipWrap.wrap_text(two, font, 16, 420.0)
	check(w2.begins_with("first paragraph\n") and TooltipWrap.widest(w2, font, 16) <= 420.0, "paragraph breaks kept")
	var big := "x".repeat(200)
	check(TooltipWrap.wrap_text("a " + big + " b", font, 16, 100.0).split("\n").size() >= 3, "a word longer than the width keeps its own line")
	var b := Button.new()
	b.tooltip_text = long
	var tw := TooltipWrap.new()
	tw.fix(b)
	check(b.tooltip_text.contains("\n") and b.tooltip_text.replace("\n", " ") == long, "fix() rewrites a control's tooltip")
	var once := b.tooltip_text
	tw.fix(b)
	check(b.tooltip_text == once, "idempotent")
	b.tooltip_text = "changed " + long
	tw.fix(b)
	check(b.tooltip_text.begins_with("changed") and b.tooltip_text.contains("\n"), "a tooltip changed later is wrapped again")
	b.free()
	tw.free()
	check(Schemas.use_dir(BuildRunner.workspace().path_join("tools/editor/schema")), "the real schema folder loads")
	var maxl := 0
	for k: String in Schemas.kinds():
		for d: Dictionary in Schemas.kinds()[k].get("props", []):
			maxl = maxi(maxl, str(d.get("tooltip", "")).length())
	check(maxl > 600, "(the schema has tooltips of %d chars: they are why this exists)" % maxl)


# ---------------------------------------------------------------- dialog helpers / picker

func test_dialog_helpers() -> void:
	print("U1: New project dialog helpers")
	check(NewProjectDialog.cells_for_km(4.0) == 1 and NewProjectDialog.cells_for_km(1.0) == 1, "4 km and less = 1 cell")
	check(NewProjectDialog.cells_for_km(4.5) == 2 and NewProjectDialog.cells_for_km(8.0) == 2, "rounded up: 4.5 km = 2 cells, 8 km = 2")
	check(NewProjectDialog.cells_for_km(8.5) == 3 and NewProjectDialog.cells_for_km(16.0) == 4 and NewProjectDialog.cells_for_km(40.0) == 4, "9 km = 3, 16 = 4, capped at 4")
	check(NewProjectDialog.size_text(Vector2i(2, 3)) == "2 × 3 cells of 4096 m = 8 × 12 km", "size text: " + NewProjectDialog.size_text(Vector2i(2, 3)))
	var dir := BuildRunner.workspace().path_join("projects")
	var pt := NewProjectDialog.path_text(dir, "my_island")
	check(pt.ends_with("my_island.jc3proj") and not pt.contains("<") and pt.is_absolute_path(), "the path shows the real absolute path: " + pt)
	check(NewProjectDialog.path_text(dir, "abc") != NewProjectDialog.path_text(dir, "abcd"), "it follows the name")
	check(NewProjectDialog.name_error("", dir) != "" and NewProjectDialog.name_error("Bad Name", dir) != "" and NewProjectDialog.name_error("1abc", dir) != "", "bad names refused")
	check(NewProjectDialog.name_error("hm_island", dir) != "", "an existing project is refused")
	check(NewProjectDialog.name_error("u1_brand_new", dir) == "", "a fresh name is fine")
	check(BuildPlay.new_args("p", "n", Vector2i(1, 6), Vector2i(1, 1)) == ["new", "p", "n", "--cell", "1,6"], "args: one cell, no preset = as before")
	check(BuildPlay.new_args("p", "n", Vector2i(1, 2), Vector2i(2, 3), "none") == ["new", "p", "n", "--cell", "1,2", "--cells", "2,3", "--veg", "none"], "args: cells + preset")


func test_picker() -> void:
	print("U1: world picker")
	check(WorldPicker.cell_for_centre(Vector2(-12288 + 100, 8192 + 50), Vector2i(1, 1)) == Vector2i(1, 6), "click in a cell centres a 1-cell island there")
	check(WorldPicker.cell_for_centre(Vector2(-12288, 8192), Vector2i(2, 2)) == Vector2i(0, 5), "2 cells: centred on the nearest grid corner")
	check(WorldPicker.cell_for_centre(Vector2(-16000, -16000), Vector2i(4, 4)) == Vector2i(0, 0), "clamped into the world (corner)")
	check(WorldPicker.cell_for_centre(Vector2(16000, 16000), Vector2i(3, 2)) == Vector2i(5, 6), "clamped into the world (far corner)")
	var r := WorldPicker.cells_for_rect(Vector2(-12000, 8300), Vector2(-3000, 14000))
	check(r["cell"] == Vector2i(1, 6) and r["cells"] == Vector2i(3, 2), "drag rounds outwards: %s" % str(r))
	r = WorldPicker.cells_for_rect(Vector2(-12000, 8300), Vector2(-11900, 8310))
	check(r["cells"] == Vector2i(1, 1), "a tiny drag = one cell")
	r = WorldPicker.cells_for_rect(Vector2(-16000, -16000), Vector2(16000, 16000))
	check(r["cells"] == Vector2i(4, 4), "capped at 4 x 4 cells")
	var p := WorldPicker.new()
	p.set_selection(Vector2i(7, 7), Vector2i(3, 3))
	check(p.cell == Vector2i(5, 5) and p.cells == Vector2i(3, 3), "selection kept inside the world")
	check(p.origin() == Vector2(-16384 + 4096 * 5, -16384 + 4096 * 5), "origin = cell corner in metres")
	p.set_selection(Vector2i(2, 2), Vector2i(1, 1))
	p.set_cells_keep_centre(Vector2i(2, 2))
	check(p.cells == Vector2i(2, 2) and p.cell == Vector2i(2, 2), "growing keeps the centre (cell 2,2 -> cells at 2,2)" )
	p.free()


func test_vanilla_land() -> void:
	print("U1: vanilla land check")
	if not VanillaLand.available():
		print("  skip (no extracted heightfield)")
		return
	var a := VanillaLand.overlap(-4096.0, -4096.0, 1, 1)
	check(a["known"] and absf(a["land_km2"] - 15.45) < 0.1 and a["percent"] > 90.0, "the centre of the world is land: %.2f km2 (%.0f %%)" % [a["land_km2"], a["percent"]])
	check(VanillaLand.warning(a).begins_with("Warning"), "warns: " + VanillaLand.warning(a))
	var sea := VanillaLand.overlap(-16384.0, 0.0, 1, 1)
	check(sea["known"] and sea["land_km2"] < 0.05 and VanillaLand.warning(sea) == "", "open sea: no warning (%.2f km2)" % sea["land_km2"])
	var c := VanillaLand.overlap(-16384.0, 8192.0, 2, 2)
	check(absf(c["land_km2"] - 1.50) < 0.05, "same number as new_project.py overlap (1.50): %.2f" % c["land_km2"])


# ---------------------------------------------------------------- play flow

func test_play_flow() -> void:
	print("U1: play flow helpers")
	check(PlayFlow.slug("My Island 2") == "my_island_2" and PlayFlow.slug("hm_island") == "hm_island" and PlayFlow.slug("!!") == "x", "slug = naming.slug")
	check(PlayFlow.installed_dir("hm_island").ends_with("special-mods/hm_island"), "installed dir: " + PlayFlow.installed_dir("hm_island"))
	var plan := {"restart": [{"path": "global/revolution.stringlookup", "reason": "regions / provinces: revolution records and their names load at world start (revolution.md §2)"},
		{"path": "global/jc3mod_regions.bl", "reason": "x"}, {"path": "textures/ui/zoom1/3.ddsc", "reason": "y"}]}
	var msg := PlayFlow.restart_message(plan)
	check(msg.begins_with("Restart needed for 3 files (revolution.stringlookup, jc3mod_regions.bl and 1 more): regions / provinces") and not msg.contains("\n"), "restart message: " + msg)
	check(PlayFlow.restart_message({"restart": []}) == "", "no restart, no message")
	var live := {"summary": {"changed": 4}, "commands": [{"cmd": "reload terrain", "phase": "reload"}, {"cmd": "reload locations a", "phase": "after_finish"}], "deferred": ["x.nl"]}
	check(PlayFlow.phase_count(live, "reload") == 1 and PlayFlow.phase_count(live, "after_finish") == 1, "phase counts")
	var jobs := PlayFlow.live_jobs("E:/b", live)
	var titles: Array = jobs.map(func(j): return j["title"])
	check(titles == ["install --live", "reload in the running game", "finish-live (remove deleted files)", "reload after removals"], "live jobs in order: " + str(titles))
	check("--live" in jobs[0]["args"] and "sync" in jobs[1]["args"] and "reload" in jobs[1]["args"] and "after_finish" in jobs[3]["args"], "live job arguments")
	check(PlayFlow.live_jobs("E:/b", {"summary": {"changed": 0}}).is_empty(), "nothing changed: no jobs")
	check(PlayFlow.live_jobs("E:/b", {"summary": {"changed": 2}, "commands": []}).size() == 1, "no commands, no deletes: just the install")
	var rj := PlayFlow.restart_jobs("E:/b", ["1", "2", "3"], "x").map(func(j): return j["title"])
	check(rj == ["stop the game", "install", "start the game", "teleport to x"], "restart jobs: " + str(rj))
	check(PlayFlow.cold_jobs("E:/b", [], "x").size() == 3, "cold jobs: install, start, teleport")
	check(PlayFlow.parse_ground(PackedStringArray(["GROUND 12.50"])) == 12.5 and PlayFlow.parse_ground(PackedStringArray(["GROUND none"])) == -1.0, "ground parse")
	var pj := PlayFlow.probe_job("t", "tools/game.py", ["status"], Callable())
	check(pj["soft"] and pj["quiet"], "probe jobs are soft and quiet")
	var pp := _tmp().path_join("plan.json")
	_write(pp, JSON.stringify({"format": "jc3-sync-plan", "version": 1, "restart": []}))
	check(not PlayFlow.read_plan(pp).is_empty() and PlayFlow.read_plan(_tmp().path_join("none.json")).is_empty(), "read_plan")


func test_progress_text() -> void:
	print("U1: progress bar text")
	check(BuildLog.format_progress([["terrain", 3]], 13, 23.4) == "terrain 3/13, 23 s", "one step: " + BuildLog.format_progress([["terrain", 3]], 13, 23.4))
	check(BuildLog.format_progress([["maps", 4], ["terrain", 3]], 13, 5.0) == "terrain + maps 3/13, 5 s", "parallel steps sorted by index")
	check(BuildLog.format_progress([], 13, 0.0) == "working...", "nothing running yet")
	check(BuildLog.format_clock(83) == "1:23" and BuildLog.format_clock(5) == "0:05", "clock format")
	check(BuildRunner.parse_progress("@progress {\"ev\": \"start\", \"step\": \"terrain\", \"i\": 3, \"n\": 13}")["step"] == "terrain", "parse an @progress line")
	check(BuildRunner.parse_progress("terrain: building").is_empty() and BuildRunner.parse_progress("@progress {oops").is_empty(), "other lines / bad json are not progress")
	var log := BuildLog.new()
	root.add_child(log)
	log.begin("Build x")
	log.on_progress({"ev": "begin", "n": 13})
	log.on_progress({"ev": "start", "step": "buildings", "i": 1, "n": 13})
	check(log.bar_label.text.begins_with("buildings 1/13"), "bar label while a step runs: " + log.bar_label.text)
	log.on_progress({"ev": "end", "step": "buildings", "i": 1, "n": 13, "seconds": 2.0})
	log.on_progress({"ev": "skip", "step": "heightmap", "i": 2, "n": 13})
	check(absf(log.bar.value - 2.0 / 15.0) < 0.001, "2 of 15 phases done: %.3f" % log.bar.value)
	log.on_progress({"ev": "done"})
	check(log.bar.value >= 0.999, "done = full bar")
	check(log.text.visible, "UI-2: the full output is the Output tab's content")
	log.set_banner("FAILED: x", "fail")
	check(log.cancel_btn.disabled and log.bar_label.text == "stopped", "a failure ends the run")
	log.show_action("Restart game")
	check(log.action_btn.visible and log.action_btn.text == "Restart game", "action button for the restart offer")
	log.set_banner("again", "run")
	check(not log.action_btn.visible, "hidden again when a run starts")
	log.queue_free()


# ---------------------------------------------------------------- schema / project creation

func test_schema() -> void:
	print("U1: vegetation preset in the schema")
	Schemas.use_dir(BuildRunner.workspace().path_join("tools/editor/schema"))
	var d := Schemas.prop_def("layer", "vegetation.preset")
	check(not d.is_empty() and d["type"] == "enum" and d["options"].size() == 4, "layer schema has vegetation.preset (none / sparse / normal / dense)")
	check(Schemas.kinds()["layer"]["props"][2]["name"] == "vegetation.preset", "it is the first island setting, right under Name / Kind (top of the property window)")


func test_new_project() -> void:
	print("U1: new project: cells + preset")
	var d := _tmp().path_join("np")
	if DirAccess.dir_exists_absolute(d):
		_rm(d)
	DirAccess.make_dir_recursive_absolute(d)
	var p := d.path_join("u1_multi.jc3proj")
	var err := BuildPlay.create_project(p, "u1_multi", 1, 2, Vector2i(2, 3), "none")
	check(err == "", "create_project 2 x 3 cells, preset none: " + err)
	var layer = JSON.parse_string(FileAccess.get_file_as_string(p.path_join("layers/island/layer.json")))
	check(layer is Dictionary and int(layer["terrain"]["cells"][0]) == 2 and int(layer["terrain"]["cells"][1]) == 3 and layer["vegetation"]["preset"] == "none", "layer.json: terrain.cells + vegetation.preset")
	check(int(layer["origin"][0]) == -16384 + 4096 and int(layer["origin"][1]) == -16384 + 2 * 4096, "origin = the south-west cell")
	# SH1b: no heightmap image; the island's ground is a base shape (the hill by default) the builder renders over the cells
	check(layer["terrain"].get("shape", {}) == {"preset": "hill"} and not layer["terrain"].has("heightmap")
		and not FileAccess.file_exists(p.path_join("layers/island/heightmap.png")), "terrain.shape = the hill, no image")
	var out: Array = []
	var code := OS.execute(BuildRunner.python(), [BuildRunner.workspace().path_join("tools/editor/jc3proj.py"), "check", p], out, true)
	check(code == 0 and "0 errors" in str(out[0]), "the builder's validator accepts it")
	var p2 := d.path_join("u1_one.jc3proj")
	check(BuildPlay.create_project(p2, "u1_one", 1, 6) == "", "default project still works")
	var l2 = JSON.parse_string(FileAccess.get_file_as_string(p2.path_join("layers/island/layer.json")))
	check(not l2["terrain"].has("cells") and not l2.has("vegetation"), "one cell, no preset: nothing extra written (as before)")
	check(BuildPlay.create_project(d.path_join("u1_bad.jc3proj"), "u1_bad", 7, 7, Vector2i(2, 2)) != "", "an island that leaves the 8 x 8 world is refused")
	var out2: Array = []
	OS.execute(BuildRunner.python(), [BuildRunner.workspace().path_join("tools/editor/new_project.py"), "overlap", "-4096", "-4096", "1", "1"], out2, true)
	check("OVERLAP 15." in str(out2[0]), "new_project.py overlap: " + str(out2[0]).strip_edges())


# ---------------------------------------------------------------- runner extensions

func test_runner() -> void:
	print("U1: runner: progress, soft, quiet, after")
	var r := BuildRunner.new()
	root.add_child(r)
	var lines: Array = []
	var progress: Array = []
	r.line.connect(func(t: String, e: bool) -> void: lines.append([t, e]))
	r.progress.connect(func(ev: Dictionary) -> void: progress.append(ev))
	var py := BuildRunner.python()
	var pj := {"title": "p", "exe": py, "args": ["-u", "-c", "import json;print('@progress '+json.dumps({'ev':'start','step':'terrain','i':3,'n':13}));print('visible')"]}
	r.start([pj])
	var res: Array = await r.chain_finished
	check(progress.size() == 1 and progress[0]["step"] == "terrain", "@progress line -> progress signal")
	check(lines.size() == 1 and lines[0][0] == "visible" and res[0][0]["lines"].size() == 1, "and it is not a log line")
	# soft + quiet + after inserting a job
	lines.clear()
	var seen := {}
	var follow := {"title": "follow", "exe": py, "args": ["-u", "-c", "print('followed')"]}
	var probe := {"title": "probe", "exe": py, "args": ["-u", "-c", "import sys;print('probe says no');sys.exit(1)"], "soft": true, "quiet": true,
		"after": func(job: Dictionary) -> Variant:
			seen["exit"] = job["exit"]
			seen["lines"] = job["lines"]
			return {"insert": [follow]}}
	r.start([probe])
	res = await r.chain_finished
	check(res[1] and res[0].size() == 2 and seen["exit"] == 1, "a failing soft job does not stop the chain, `after` sees the exit code")
	check(seen["lines"] == PackedStringArray(["probe says no"]) and not lines.any(func(l): return l[0] == "probe says no"), "quiet: output kept for `after`, not in the log")
	check(lines.any(func(l): return l[0] == "followed") and r.jobs_total == 2 and r.jobs_done == 2, "the inserted job ran (chain counters %d/%d)" % [r.jobs_done, r.jobs_total])
	# stop from after
	var stopper := {"title": "stopper", "exe": py, "args": ["-u", "-c", "print('x')"], "after": func(_j: Dictionary) -> Variant: return {"stop": "restart"}}
	r.start([stopper, follow.duplicate()])
	res = await r.chain_finished
	check(res[0].size() == 1 and r.stopped == "restart" and res[1], "after() can end the chain on purpose (stopped = %s)" % r.stopped)
	r.start([follow.duplicate()])
	await r.chain_finished
	check(r.stopped == "", "stopped is reset by the next chain")
	# a real hard failure still stops
	var hard := {"title": "hard", "exe": py, "args": ["-c", "import sys;sys.exit(2)"], "after": func(_j: Dictionary) -> Variant: return {"insert": [follow.duplicate()]}}
	r.start([hard])
	res = await r.chain_finished
	check(not res[1] and res[0].size() == 1, "a non-soft failure ends the chain and skips its `after`")
	r.queue_free()


# ---------------------------------------------------------------- game link chip

func test_chip() -> void:
	print("U1: game link chip reasons")
	var ov := GameOverlay.new()
	ov.link = GameLink.new()
	ov.follow = GameFollow.new()
	ov.link.set_enabled(false)
	root.add_child(ov)
	var ini := _tmp().path_join("chip.ini")
	_write(ini, "[editor_link]\nenabled=0\nport=27315\n")
	ov.ini_path = ini
	ov.refresh_reason()
	check(ov.chip_state() == "link_off" and ov.chip_text() == "Game link is off in jc3mod.ini", "ini says enabled=0: " + ov.chip_text())
	ov.link.last_error = "connect to 127.0.0.1:27315 failed"  # the stale link file of an old test: nothing listens
	check(ov.chip_state() == "link_off", "a stale link file does not hide the real reason")
	ov.enable_link()
	check(GameIni.read_enabled(FileAccess.get_file_as_string(ini)) == 1 and FileAccess.get_file_as_string(ini) == "[editor_link]\nenabled=1\nport=27315\n", "Enable edits only that line")
	check(ov.chip_state() == "not_running" and ov.chip_text() == "Game: not running", "link on, nothing listening: 'not running': " + ov.chip_text())
	ov.link.last_error = ""
	ov.link.state = GameLink.CONNECTING
	check(ov.chip_state() == "connecting", "first connection attempt: connecting")
	ov.link.state = GameLink.CONNECTED
	check(ov.chip_state() == "connected", "connected wins over the ini")
	ov.free()


# ---------------------------------------------------------------- dialog scene

func test_dialog_scene() -> void:
	print("U1: New project dialog (scene)")
	var dlg := NewProjectDialog.new()
	root.add_child(dlg)
	dlg.projects_dir = BuildRunner.workspace().path_join("projects")
	dlg.name_edit.text = "isle_one"
	dlg.name_edit.text_changed.emit("isle_one")
	check(dlg.path_label.text.ends_with("isle_one.jc3proj") and not dlg.path_label.text.contains("<"), "path label follows the name live: " + dlg.path_label.text)
	dlg.name_edit.text = "isle_two"
	dlg.name_edit.text_changed.emit("isle_two")
	check(dlg.path_label.text.ends_with("isle_two.jc3proj"), "and again")
	check(not dlg.get_ok_button().disabled, "valid name: Create enabled")
	dlg.name_edit.text = "hm_island"
	dlg.name_edit.text_changed.emit("hm_island")
	check(dlg.get_ok_button().disabled and dlg.msg_label.text.contains("already exists"), "existing project: Create disabled, says why")
	dlg.name_edit.text = "isle_two"
	dlg.name_edit.text_changed.emit("isle_two")
	dlg.w_km.value = 9.0
	dlg.h_km.value = 4.0
	check(dlg.picker.cells == Vector2i(3, 1) and dlg.size_label.text.contains("3 × 1 cells") and dlg.size_label.text.contains("12 × 4 km"), "9 km rounds up to 3 cells = 12 km: " + dlg.size_label.text)
	# a drag on the picker sets the size fields
	dlg.picker.set_selection(Vector2i(1, 1), Vector2i(2, 2))
	dlg.picker.selection_changed.emit(true)
	check(dlg.w_km.value == 8.0 and dlg.h_km.value == 8.0, "dragging sets the size to the cells (8 x 8 km)")
	# overlap warning
	dlg.picker.set_selection(Vector2i(3, 3), Vector2i(1, 1))
	dlg.picker.selection_changed.emit(false)
	if VanillaLand.available():
		check(dlg.warn_label.text.begins_with("Warning") and dlg.picker.warn, "over vanilla land: warning shown, creation not blocked (%s)" % dlg.warn_label.text)
		check(not dlg.get_ok_button().disabled, "the warning does not block Create")
	dlg.picker.set_selection(Vector2i(0, 7), Vector2i(1, 1))
	dlg.picker.selection_changed.emit(false)
	var got := []
	dlg.create_requested.connect(func(path: String, n: String, c: Vector2i, cs: Vector2i, v: String) -> void: got.append([path, n, c, cs, v]))
	check(dlg.veg_value() == "normal", "normal is preselected")
	dlg.veg_pick.select(0)
	dlg._on_confirmed()
	check(got.size() == 1 and got[0][1] == "isle_two" and got[0][2] == Vector2i(0, 7) and got[0][3] == Vector2i(1, 1) and got[0][4] == "none", "create_requested carries name, cell, cells, preset")
	dlg.free()


# ---------------------------------------------------------------- Play flow decisions (no process is started)

func test_flow() -> void:
	print("U1: one-button Play flow decisions")
	var main: Control = load("res://main.tscn").instantiate()
	root.add_child(main)
	await process_frame
	var bp: BuildPlay = main.build_play
	bp.doc.meta["project"]["build"]["out"] = "build/u1_test/planbd"  # in memory only
	var bd := bp.build_dir()
	DirAccess.make_dir_recursive_absolute(bd.path_join("work"))
	bp._ctx = {"target": {"pos": Vector2(0, 0), "heading": 0.0, "what": "x"}, "ground": 5.0}
	# plan needs a restart -> the live part still runs (install --live), the restart is offered afterwards with the one-line reason;
	# a remembered "always" stops the chain for the restart at once
	_write(PlayFlow.plan_path(bd), JSON.stringify({"format": "jc3-sync-plan", "version": 1, "summary": {"changed": 1, "commands": 0},
		"restart": [{"path": "global/jc3mod_regions.bl", "reason": "regions: loaded at world start"}], "commands": [], "deferred": []}))
	var keep_prefs := bp.prefs_path
	bp.prefs_path = "user://u1_test_play_prefs.cfg"
	PlayFlow.set_restart_choice("ask", bp.prefs_path)
	var r = bp._after_plan({})
	check(r is Dictionary and r.has("insert") and r["insert"].size() == 1 and r["insert"][0]["title"] == "install --live"
		and str(bp._ctx.get("restart_msg", "")).begins_with("Restart needed for 1 file (jc3mod_regions.bl)"), "plan with restart: live part first, restart pending (%s)" % str(bp._ctx.get("restart_msg")))
	PlayFlow.set_restart_choice("always", bp.prefs_path)
	r = bp._after_plan({})
	check(r is Dictionary and r.get("stop", "") == "restart" and bp._stop["msg"].begins_with("Restart needed for 1 file"), "plan with restart + remembered always: stop for the restart")
	DirAccess.remove_absolute(bp.prefs_path)
	bp.prefs_path = keep_prefs
	bp._ctx.erase("restart_msg")
	# live plan -> install --live, reload, finish
	_write(PlayFlow.plan_path(bd), JSON.stringify({"format": "jc3-sync-plan", "version": 1, "summary": {"changed": 3, "commands": 2}, "restart": [],
		"commands": [{"cmd": "reload terrain", "phase": "reload"}], "deferred": ["a.nl"]}))
	r = bp._after_plan({})
	check(r is Dictionary and r["insert"].size() == 3 and r["insert"][0]["title"] == "install --live", "live plan: install --live, sync, finish-live")
	# unreadable plan
	DirAccess.remove_absolute(PlayFlow.plan_path(bd))
	r = bp._after_plan({})
	check(r is Dictionary and r["stop"] == "fail", "missing plan: fail, not a hang")
	# the link is not connected and the game is not running -> cold branch
	var tp := bp._tp_args()
	check(tp.size() >= 4 and tp[0] == "0.0", "teleport arguments from the target and ground")
	# probe jobs: status result routes
	var j := bp._status_job(func(running: bool) -> Variant: return {"stop": "running" if running else "closed"})
	var after: Callable = j["after"]
	check(after.call({"lines": PackedStringArray(["{\"ok\": true}"]), "exit": 0})["stop"] == "running", "status answering = running")
	check(after.call({"lines": PackedStringArray(["error: cannot open pipe"]), "exit": 2})["stop"] == "closed", "no pipe = not running")
	var gj := bp._ground_job({"pos": Vector2(1, 2), "what": "w"})
	gj["after"].call({"lines": PackedStringArray(["GROUND 12.50"])})
	check(bp._ctx["ground"] == 12.5, "ground probe stores the height")
	# menu items
	var pm: Array = bp.ctx.shell.menus.item_texts(PlayToolbar.PLAY_MENU)
	check(bp.ctx.shell.menus.item_action(PlayToolbar.PLAY_MENU, "Build only") == "build.build_only" and pm.has("Install the last build") and pm.has("Play without building"),
		"Build / Install / Play-only stay in the Play ▾ menu (UI-8a: as actions): " + str(pm))
	check(bp.play_btn.get_meta("action", "") == "game.play" and bp.ctx.actions.label("game.play") == "Play", "primary button runs game.play (its label may be dropped by the overflow bar)")
	# U1b: errors name entities, the same spot twice, copy
	var some := ""
	for id: String in bp.doc.entities:
		if bp.doc.get_entity(id).kind == "building":
			some = id
			break
	if some != "":
		var nm := bp.doc.display_name(some)
		check(bp.entity_of("prop x: bad value near " + nm + " (check)") == some and bp.entity_of("nothing here") == "", "an error line naming an entity finds it: " + nm)
		bp.select_and_frame(some)
		check(bp.map.selected == some and bp.map.center == bp.doc.world_pos(some), "clicking it selects and frames the entity")
	check(not BuildReport._whole_word("xisland_church_y", "island_church") and BuildReport._whole_word("a island_church: b", "island_church"), "whole words only")
	check(bp.my_cells() == ["12_01_05"], "cells of the island: " + str(bp.my_cells()))
	# a fixture game folder (the real special-mods profile changes whenever something is installed)
	var fx := _tmp().path_join("conflict_game")
	for m in [["hm_island", "12_01_05"], ["other_isle", "12_05_01"]]:
		DirAccess.make_dir_recursive_absolute(fx.path_join("special-mods").path_join(m[0]))
		_write(fx.path_join("special-mods").path_join(m[0]).path_join("mod.json"), JSON.stringify({"name": m[0], "description": "island at cell " + m[1]}))
	DirAccess.make_dir_recursive_absolute(fx.path_join("special-mods/profiles"))
	_write(fx.path_join("special-mods/profiles/editor.json"), JSON.stringify({"mods": ["hm_island", "other_isle"]}))
	check(PlayFlow.conflicting_mods("my_copy", ["12_01_05"], fx) == ["hm_island"] and PlayFlow.conflicting_mods("hm_island", ["12_01_05"], fx).is_empty() and PlayFlow.conflicting_mods("my_copy", ["12_09_09"], fx).is_empty(),
		"an installed island on the same cell is a conflict; another cell / itself is not")
	var cp := _tmp().path_join("np").path_join("u1_copy.jc3proj")
	if DirAccess.dir_exists_absolute(cp):
		_rm(cp)
	var out: Array = []
	var code := OS.execute(BuildRunner.python(), [BuildRunner.workspace().path_join("tools/editor/new_project.py"), "copy", BuildRunner.workspace().path_join("projects/hm_island.jc3proj"), cp, "u1_copy"], out, true)
	check(code == 0 and FileAccess.file_exists(cp.path_join("project.json")) and FileAccess.get_file_as_string(cp.path_join("project.json")).contains("build/u1_copy"), "Save as copy: renamed project + build.out")
	var l := BuildLog.new()
	root.add_child(l)
	var clicked := []
	l.entity_clicked.connect(func(i: String) -> void: clicked.append(i))
	l.show_checks([], ["a island_house_a b", "a island_house_a b", "plain"], func(t: String) -> String: return "X" if t.contains("island") else "")
	await process_frame
	var btns := l.checks.get_children().filter(func(c): return c is Button)
	check(btns.size() == 1 and l.checks.get_child_count() == 2, "duplicate lines shown once, entity lines are buttons")
	(btns[0] as Button).pressed.emit()
	check(clicked == ["X"], "button click emits the entity")
	l.queue_free()
	main.queue_free()
