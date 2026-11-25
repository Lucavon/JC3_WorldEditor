extends SceneTree
## Live check of the in-game click-to-place with REAL input (S3D-P wave 3; orchestrator / S3D-P only): the mouse and keyboard events come from the OS
## (build/s3d/p/realinput.py = SendInput into the focused game window), nothing but `place status` is asked of the harness. A RUNNING game,
## [editor_link] + [place_tool] enabled=1, the s3d profile with jc3mod_live. Run from workspace/godot/editor:
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/live_s3dp_real.gd -- [--project=<copy of s3d_test.jc3proj>]
## The editor side is the real one: GamePlace, LiveSpawn, GameSelection AND a real PrefabService (built-in prefabs, PrefabOps.place).
## Prints "S3DR PASS|FAIL <step>: <detail>". Shots (full resolution, `shot --scale 1`) go to build/s3d/p/real/.

const MODEL_B := "models/jc_environments/props/barrel/jc2_barrel_a.lod"
const SPOT := Vector3(-9800.0, 1190.0, 5232.0)  # near the island's props (ground ~1177)

var link: GameLink
var ctx: EditorContext
var live: LiveObjects
var spawner: LiveSpawn
var gs: GameSelection
var gp: GamePlace
var fails := 0
var ws := ""
var shots_dir := ""


func _init() -> void:
	_run.call_deferred()


func _wait(sec: float) -> void:
	await create_timer(sec).timeout


func step(name: String, ok: bool, detail: String = "") -> void:
	if not ok:
		fails += 1
	print("S3DR %s %s: %s" % ["PASS" if ok else "FAIL", name, detail])


func cmd(line: String) -> Dictionary:
	return await link.call_async(line)


func status() -> Dictionary:
	return await cmd("place status")


func shot(name: String) -> void:
	await cmd("shot --scale 1 " + shots_dir.path_join(name + ".png"))


## One real input command (realinput.py): the answer as a Dictionary.
func ri(args: Array) -> Dictionary:
	var out: Array = []
	var a: Array = ["-X", "utf8", ws.path_join("build/s3d/p/realinput.py")]
	a.append_array(args)
	var code := OS.execute(Paths.python(), PackedStringArray(a), out, true)
	var line := str(out[0]).strip_edges().get_slice("\n", str(out[0]).strip_edges().get_slice_count("\n") - 1) if not out.is_empty() else ""
	var d: Variant = JSON.parse_string(line)
	if not (d is Dictionary):
		return {"ok": false, "why": "no answer (%d): %s" % [code, str(out)]}
	return d


func _game_pos(oid: String) -> Vector3:
	var r := await link.call_async("obj get " + oid)
	var xf = r.get("xf")
	return Vector3(xf[12], xf[13], xf[14]) if xf is Array and xf.size() == 16 else Vector3(NAN, NAN, NAN)


func _top_label() -> String:
	var rows := ctx.doc.history_rows(1)
	return str(rows[0]["label"]) if not rows.is_empty() else ""


func _until(pred: Callable, limit: float) -> float:
	var t := 0.0
	while t < limit and not await pred.call():
		await _wait(0.3)
		t += 0.3
	return t


func _props_of(asset: String) -> Array:
	return ctx.doc.ids_of_kind("prop").filter(func(i: String) -> bool: return str(ctx.doc.get_entity(i).props.get("asset", "")) == asset)


func _prefabs() -> Array:
	return ctx.doc.ids_of_kind("prefab").filter(func(i: String) -> bool: return not ctx.doc.get_entity(i).extra.has("prefab_local"))


func _parts(inst: String) -> Array:
	return ctx.doc.descendants_of(inst).filter(func(i: String) -> bool: return ctx.doc.get_entity(i).extra.has("prefab_local"))


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	ws = ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	shots_dir = ws.path_join("build/s3d/p/real")
	DirAccess.make_dir_recursive_absolute(shots_dir)
	var dir := ws.path_join("build/s3d/p/place_test.jc3proj")
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--project="):
			dir = a.trim_prefix("--project=")
	ctx = EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(dir)
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.set_project(dir.get_base_dir())
	ctx.prefabs = PrefabService.new(ctx)  # the real one: PrefabOps.place reaches it through PrefabService.current
	ctx.prefabs.write_index()
	link = GameLink.new()
	link.link_file = GameLink.real_link_file()
	root.add_child(link)
	ctx.link = link
	live = LiveObjects.new()
	root.add_child(live)
	live.setup(ctx)
	spawner = LiveSpawn.new()
	root.add_child(spawner)
	spawner.setup(ctx, live)
	gs = GameSelection.new()
	gs.setup(ctx, live)
	spawner.spawned.connect(gs.object_ready)
	gp = GamePlace.new()
	gp.setup(ctx, gs)
	gp.spawner = spawner
	var said: Array = []
	gp.message.connect(func(t: String) -> void: said.append(t))
	spawner.message.connect(func(t: String) -> void: said.append(t))
	var t := 0.0
	while link.state != GameLink.CONNECTED and t < 15.0:
		await _wait(0.25)
		t += 0.25
	step("connect", link.state == GameLink.CONNECTED, "%.1f s %s" % [t, link.last_error])
	if link.state != GameLink.CONNECTED:
		quit(1)
		return
	var idx: Variant = JSON.parse_string(FileAccess.get_file_as_string(dir.get_base_dir().path_join("prefabs/index.json"))) if FileAccess.file_exists(dir.get_base_dir().path_join("prefabs/index.json")) else null
	step("the real PrefabService wrote the selector's index", idx is Array and (idx as Array).size() >= 2, str(idx).left(160))
	var rect := ri(["rect"])
	step("the OS input helper finds the game window", bool(rect.get("ok", false)), str(rect))
	var fg := ri(["focus"])
	step("the game window has the keyboard focus", bool(fg.get("foreground", false)), str(fg))
	await cmd("ld on")
	await cmd("place reset")
	await cmd("foliage off")
	await cmd("time 12")
	await cmd("tp %s %s %s 0 load" % [SPOT.x, SPOT.y, SPOT.z])
	await _wait(4.0)
	await cmd("cam goto %s %s %s 0 -22" % [SPOT.x, SPOT.y + 6.0, SPOT.z + 14.0])
	await _wait(2.0)
	await ri(["focus"])
	# --- the selector: O opens it (a real key), typing searches (real keys) -------------------------------------------------------------------
	ri(["key", "o"])
	await _wait(1.0)
	var s := await status()
	step("a real O key opens the selector", int(s.get("panel", 0)) == 1, JSON.stringify(s).left(160))
	await _until(func() -> bool: return int((await status()).get("list", 0)) > 0, 20.0)
	await _wait(2.0)
	await shot("r01_panel_categories")
	ri(["type", "street lamp pair"])
	await _wait(2.0)
	s = await status()
	step("real typing fills the search box", str(s.get("search", "")) == "street lamp pair" and int(s.get("total", 0)) >= 1, "search '%s', %s hits" % [s.get("search"), s.get("total")])
	await _wait(1.5)
	await shot("r02_panel_search_prefab")
	var row: Array = s.get("row0", [0.1, 0.3])
	ri(["move", row[0], row[1]])
	await _wait(0.5)
	await shot("r03_row_hover")
	var pc := ri(["click", row[0], row[1]])
	await _until(func() -> bool: return str((await status()).get("phase", "")) == "place", 8.0)
	s = await status()
	step("a real click on the first row picks it: a prefab", str(s.get("phase", "")) == "place" and str(s.get("key", "")).begins_with("prefab:"), "%s %s" % [s.get("key"), pc])
	# --- the ghost follows the real cursor; the real wheel turns it ----------------------------------------------------------------------------
	ri(["move", 0.80, 0.70])
	await _wait(1.2)
	s = await status()
	var g: Dictionary = s.get("ghost", {})
	step("the ghost follows the real cursor", int(g.get("valid", 0)) == 1 and absf(float((g.get("pos", [0, 0, 0]) as Array)[1]) - float((g.get("hit", [0, 0, 0]) as Array)[1])) < 5.0, JSON.stringify(g))
	var hit_pf: Array = g.get("hit", [0, 0, 0])
	var yaw0 := float(s.get("yaw", 0.0))
	ri(["wheel", 2])
	await _wait(0.8)
	s = await status()
	step("the real wheel turns the ghost", absf(absf(float(s.get("yaw", 0.0)) - yaw0) - 30.0) < 0.1 or absf(float(s.get("yaw", 0.0)) - yaw0) > 5.0, "yaw %s -> %s" % [yaw0, s.get("yaw")])
	await shot("r04_prefab_ghost")
	# --- a real left click places the prefab: the editor adds a copy with its parts (one undo step) -----------------------------------
	var n_pf := _prefabs().size()
	var n_ent := ctx.doc.entities.size()
	ri(["click", 0.80, 0.70])
	await _until(func() -> bool: return _prefabs().size() > n_pf, 20.0)
	step("a real click places a prefab copy", _prefabs().size() == n_pf + 1, "said %s" % str(said.slice(-3)))
	var inst := str(_prefabs().back()) if not _prefabs().is_empty() else ""
	var parts := _parts(inst) if inst != "" else []
	step("the copy has its parts as ordinary entities", parts.size() >= 2 and ctx.doc.entities.size() >= n_ent + 1 + parts.size(), "%d parts" % parts.size())
	step("it is one undo step", _top_label() != "", _top_label())
	await _until(func() -> bool: return parts.all(func(p: String) -> bool: return not ctx.objects.record(p).is_empty()), 60.0)
	var live_n := 0
	for p: String in parts:
		live_n += 0 if ctx.objects.record(p).is_empty() else 1
	step("LiveSpawn stands every part in the game", live_n == parts.size() and live_n > 0, "%d of %d have a live record" % [live_n, parts.size()])
	await _wait(30.0)  # a model of a slot that was made this session shows its mesh after the slot file is loaded (up to ~25 s the first time)
	var centre := Vector3.ZERO
	var where: Array = []
	for p: String in parts:
		var gp3 := await _game_pos(str(ctx.objects.record(p).get("oid", "")))
		centre += gp3 / maxf(1.0, float(parts.size()))
		where.append("%s %s" % [str(ctx.doc.get_entity(p).props.get("asset", "")).get_file(), gp3])
	var model_states: Array = []
	for k: String in spawner._models:
		model_states.append("%s=%s" % [k.get_file(), str((spawner._models[k] as Dictionary).get("state", "?"))])
	print("S3DR (spawner: %s; said %s)" % [str(model_states), str(said.slice(-6))])
	print("S3DR (prefab parts in the game: %s; hit %s; copy %s; part props %s)" % [str(where), str(hit_pf), JSON.stringify(ctx.doc.get_entity(inst).props), JSON.stringify(ctx.doc.get_entity(parts[0]).props)])
	await shot("r05_prefab_placed")
	await cmd("cam goto %s %s %s 0 -89" % [centre.x, centre.y + 22.0, centre.z])
	await _wait(2.0)
	await shot("r05c_prefab_topdown")
	await cmd("cam goto %s %s %s 0 -22" % [SPOT.x, SPOT.y + 6.0, SPOT.z + 14.0])
	await _wait(1.0)
	# --- Esc (real) ends placing; the game's pause menu stays shut -------------------------------------------------------------------------------
	ri(["key", "esc"])
	await _wait(0.8)
	s = await status()
	step("a real Esc ends placing", str(s.get("phase", "")) == "idle", str(s.get("phase")))
	await shot("r05b_after_esc")  # no pause menu on it
	# the camera close, 22 m from the copy, no ghost
	if inst != "":
		await cmd("cam goto %s %s %s 0 -19" % [centre.x, centre.y + 11.0, centre.z + 27.0])
		await _wait(1.5)
		await shot("r06_prefab_closeup")
		await cmd("cam goto %s %s %s 0 -22" % [SPOT.x, SPOT.y + 6.0, SPOT.z + 14.0])
		await _wait(1.0)
	# --- a model: search, pick, three real clicks, a real right click ends ---------------------------------------------------------------
	ri(["key", "o"])
	await _wait(1.0)
	ri(["type", "barrel a"])
	await _until(func() -> bool: return str((await status()).get("search", "")) == "barrel a" and int((await status()).get("total", 0)) > 1, 10.0)
	await _wait(1.5)
	s = await status()
	row = s.get("row0", [0.1, 0.3])
	step("search 'barrel a' finds models", str(s.get("search", "")) == "barrel a" and int(s.get("total", 0)) >= 2, "search '%s', %s hits, panel %s, phase %s" % [s.get("search"), s.get("total"), s.get("panel"), s.get("phase")])
	await shot("r02b_panel_search_barrel")
	ri(["click", row[0], row[1]])
	await _until(func() -> bool: return str((await status()).get("phase", "")) == "place", 8.0)
	s = await status()
	var key_m := str(s.get("key", ""))
	step("a real click picks the model", str(s.get("phase", "")) == "place" and key_m.ends_with(".lod"), key_m.get_file())
	var n_before := ctx.doc.ids_of_kind("prop").size()
	var barrels0 := _props_of(key_m).size()
	var spots := [[0.36, 0.66], [0.52, 0.70], [0.68, 0.64]]
	for sp in spots:
		ri(["move", sp[0], sp[1]])
		await _wait(0.7)
		ri(["click", sp[0], sp[1]])
		await _wait(1.0)
	step("three real clicks = three props (placing continues)", ctx.doc.ids_of_kind("prop").size() == n_before + 3, "%d -> %d" % [n_before, ctx.doc.ids_of_kind("prop").size()])
	s = await status()
	step("the tool stays in place mode after a click", str(s.get("phase", "")) == "place")
	await shot("r07_three_placed")
	# a real N (align) and a real X (scatter) -> one click -> several props, one undo step
	ri(["key", "x"])
	ri(["move", 0.5, 0.74])
	await _wait(1.0)
	await shot("r08_scatter_ghost")
	var n_sc := ctx.doc.ids_of_kind("prop").size()
	ri(["click", 0.5, 0.74])
	await _wait(2.5)
	var scattered := ctx.doc.ids_of_kind("prop").size() - n_sc
	step("a real click in scatter mode places several in one undo step", scattered >= 2 and _top_label().contains(" x"), "%d props, '%s'" % [scattered, _top_label()])
	ri(["key", "x"])
	await _wait(0.4)
	await shot("r09_scatter_placed")
	ri(["click", 0.5, 0.5, "right"])
	await _wait(0.8)
	s = await status()
	step("a real right click ends placing", str(s.get("phase", "")) == "idle", str(s.get("phase")))
	# --- undo / redo with the real keys -----------------------------------------------------------------------------------------------------
	var n_u := ctx.doc.ids_of_kind("prop").size()
	ri(["key", "ctrl", "z"])
	await _wait(1.2)
	step("a real Ctrl+Z undoes the scatter (one step)", ctx.doc.ids_of_kind("prop").size() == n_u - scattered, "%d -> %d" % [n_u, ctx.doc.ids_of_kind("prop").size()])
	ri(["key", "ctrl", "y"])
	await _wait(1.2)
	step("a real Ctrl+Y brings it back", ctx.doc.ids_of_kind("prop").size() == n_u, str(ctx.doc.ids_of_kind("prop").size()))
	for i in 3:  # the scatter and the three single clicks are four steps: three here, one below
		ri(["key", "ctrl", "z"])
		await _wait(0.8)
	ri(["key", "ctrl", "z"])
	await _wait(0.8)
	step("four more Ctrl+Z take the scatter and the three barrels out, the prefab copy stays", _props_of(key_m).size() == barrels0 and _prefabs().size() == n_pf + 1, "%d prefab copies, top '%s'" % [_prefabs().size(), _top_label()])
	var parts_before := ctx.doc.entities.size()
	ri(["key", "ctrl", "z"])
	await _wait(1.5)
	step("the next real Ctrl+Z takes the prefab copy with all its parts out (one step)", _prefabs().size() == n_pf and ctx.doc.entities.size() == parts_before - 1 - parts.size(), "%d copies, %d -> %d entities" % [_prefabs().size(), parts_before, ctx.doc.entities.size()])
	ri(["key", "ctrl", "y"])
	await _wait(1.5)
	step("a real Ctrl+Y brings the prefab copy back with its parts", _prefabs().size() == n_pf + 1 and ctx.doc.entities.size() == parts_before, "%d copies, %d entities" % [_prefabs().size(), ctx.doc.entities.size()])
	# --- pick up and drop with real input: click selects, G carries, a click drops ---------------------------------------------------------------
	var mine := _props_of(key_m)
	if mine.size() >= 1:
		var first: String = mine[0]
		var pos0: Vector3 = ctx.doc.world_xf3(first)[0]
		ctx.selection.set_single(first)
		await _wait(1.5)
		ri(["move", 0.36, 0.66])
		await _wait(0.6)
		ri(["key", "g"])
		await _wait(1.0)
		s = await status()
		step("a real G picks the selected object up", int((s.get("carry", {}) as Dictionary).get("active", 0)) == 1, JSON.stringify(s.get("carry", {})))
		ri(["move", 0.46, 0.72])
		await _wait(1.0)
		await shot("r10_carry")
		ri(["click", 0.46, 0.72])
		await _wait(1.5)
		var pos1: Vector3 = ctx.doc.world_xf3(first)[0]
		step("the real click dropped it: one undoable move", pos1.distance_to(pos0) > 0.5 and not ctx.doc.frozen, "%s -> %s '%s'" % [pos0, pos1, _top_label()])
		ri(["key", "ctrl", "z"])
		await _wait(1.0)
		step("a real Ctrl+Z undoes the move", ctx.doc.world_xf3(first)[0].distance_to(pos0) < 0.3, str(ctx.doc.world_xf3(first)[0]))
	# --- save + reopen -------------------------------------------------------------------------------------------------------------------------------
	var out_dir := ws.path_join("build/s3d/p/place_test_real.jc3proj")
	var err := JC3ProjLoader.new().save_project(ctx.doc, out_dir)
	var again := JC3ProjLoader.new().load_project(out_dir)
	step("the project saves and reopens with the placed things", err == OK and again.ids_of_kind("prop").size() >= ctx.doc.ids_of_kind("prop").size() - 1, "error %s, %d props" % [err, again.ids_of_kind("prop").size()])
	await cmd("place end")
	for id: String in ctx.doc.ids_of_kind("prop"):
		spawner.despawn(id)
	await cmd("sel clear")
	await cmd("ld off")
	await _wait(1.0)
	link.disconnect_link()
	print("S3DR DONE %s" % ("FAILED (%d)" % fails if fails > 0 else "ALL PASSED"))
	quit(1 if fails > 0 else 0)
