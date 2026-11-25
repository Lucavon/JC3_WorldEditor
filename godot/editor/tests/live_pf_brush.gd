extends SceneTree
## Live check of the in-game SCATTER BRUSH with REAL input (S3D-F; orchestrator / S3D-F only; [editor_link] + [place_tool] enabled=1, the s3d profile with jc3mod_live).
## O opens the selector, a model is picked, P turns the brush on, a held left button dragged across the slope paints (build/s3d/p/realinput.py drag);
## the release sends the stroke to the editor as ONE undo step; LiveSpawn stands every object in the game; the same with a prefab. From workspace/godot/editor:
##   Godot_v4.7.2-stable_win64.exe --headless --path . --log-file <ABS> -s res://tests/live_pf_brush.gd -- --project=<COPY of s3d_test.jc3proj>
## Prints "PFB PASS|FAIL <step>: <detail>". Shots go to build/s3d/f/brush/.

const SPOT := Vector3(-9800.0, 1190.0, 5232.0)

var link: GameLink
var ctx: EditorContext
var live: LiveObjects
var spawner: LiveSpawn
var gs: GameSelection
var gp: GamePlace
var svc: PrefabService
var fails := 0
var ws := ""
var shots_dir := ""
var stage := "start"
var last_progress := 0


func _init() -> void:
	_run.call_deferred()
	_watch.call_deferred()


## A stage marker (printed) and a watchdog: no progress for 150 s = say where it stuck and quit, so a stalled run does not idle the game into its auto-close.
func mark(s: String) -> void:
	stage = s
	last_progress = Time.get_ticks_msec()
	print("PFB @ ", s)


func _watch() -> void:
	last_progress = Time.get_ticks_msec()
	while true:
		await create_timer(5.0).timeout
		if Time.get_ticks_msec() - last_progress > 150000:
			print("PFB FAIL watchdog: no progress for 150 s at stage '%s'" % stage)
			quit(3)
			return


func _wait(sec: float) -> void:
	await create_timer(sec).timeout


func step(name: String, ok: bool, detail: String = "") -> void:
	last_progress = Time.get_ticks_msec()
	stage = "after " + name
	if not ok:
		fails += 1
	print("PFB %s %s: %s" % ["PASS" if ok else "FAIL", name, detail])


func cmd(line: String) -> Dictionary:
	return await link.call_async(line)


func shot(name: String) -> void:
	await cmd("shot --scale 1 " + shots_dir.path_join(name + ".png"))


func ri(args: Array) -> Dictionary:
	var out: Array = []
	var a: Array = ["-X", "utf8", ws.path_join("build/s3d/p/realinput.py")]
	a.append_array(args)
	OS.execute(Paths.python(), PackedStringArray(a), out, true)
	var txt := str(out[0]).strip_edges() if not out.is_empty() else ""
	var d: Variant = JSON.parse_string(txt.get_slice("\n", txt.get_slice_count("\n") - 1))
	return d if d is Dictionary else {"ok": false, "why": txt}


func _until(pred: Callable, limit: float) -> void:
	var t := 0.0
	while t < limit and not await pred.call():
		await _wait(0.3)
		t += 0.3


## One harness pipe command through tools/game.py (`send`): the answer as a Dictionary ({} when there is none).
func _pipe(line: String) -> Dictionary:
	var out: Array = []
	OS.execute(Paths.python(), PackedStringArray(["-X", "utf8", ws.path_join("tools/game.py"), "send", line]), out, true)
	var txt := "".join(out).strip_edges()
	var d: Variant = JSON.parse_string(txt.get_slice(char(10), txt.get_slice_count(char(10)) - 1))
	return d if d is Dictionary else {}


func _top_label() -> String:
	var rows := ctx.doc.history_rows(1)
	return str(rows[0]["label"]) if not rows.is_empty() else ""


func _props_of(asset_part: String) -> Array:
	return ctx.doc.ids_of_kind("prop").filter(func(i: String) -> bool: return str(ctx.doc.get_entity(i).props.get("asset", "")).contains(asset_part) and not ctx.doc.get_entity(i).extra.has("prefab_local"))


func _prefabs() -> Array:
	return ctx.doc.ids_of_kind("prefab").filter(func(i: String) -> bool: return not ctx.doc.get_entity(i).extra.has("prefab_local"))


func _pick(search: String) -> Dictionary:
	mark("pick %s: key o" % search)
	ri(["key", "o"])
	for i in 60:  # (explicit loop with a marker per try: a stall shows which call it is in)
		mark("pick %s: place status try %d (link state %d)" % [search, i, link.state])
		var st := await cmd("place status")
		if int(st.get("list", 0)) > 0:
			break
		mark("pick %s: list empty (panel %s, phase %s, reply %s)" % [search, str(st.get("panel")), str(st.get("phase")), JSON.stringify(st).left(100)])
		await _wait(0.5)
	await _wait(1.0)
	mark("pick %s: typing" % search)
	ri(["type", search])
	await _wait(2.5)
	mark("pick %s: clicking the row" % search)
	var s := await cmd("place status")
	var row: Array = s.get("row0", [0.1, 0.3])
	ri(["click", row[0], row[1]])
	await _until(func() -> bool: return str((await cmd("place status")).get("phase", "")) == "place", 8.0)
	return await cmd("place status")


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	ws = ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	shots_dir = ws.path_join("build/s3d/f/brush")
	DirAccess.make_dir_recursive_absolute(shots_dir)
	var dir := ws.path_join("build/s3d/f/projects/live_brush.jc3proj")
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--project="):
			dir = a.trim_prefix("--project=")
	ctx = EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(dir)
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.set_project(dir)
	svc = PrefabService.new(ctx)
	ctx.prefabs = svc
	svc.write_index()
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
	var t := 0.0
	while link.state != GameLink.CONNECTED and t < 15.0:
		await _wait(0.25)
		t += 0.25
	step("connect", link.state == GameLink.CONNECTED, "%.1f s %s" % [t, link.last_error])
	if link.state != GameLink.CONNECTED:
		quit(1)
		return
	await cmd("ld on")
	await cmd("place reset")
	await cmd("foliage off")
	await cmd("time 12")
	await cmd("tp %s %s %s 0 load" % [SPOT.x, SPOT.y, SPOT.z])
	await _wait(4.0)
	await cmd("cam goto %s %s %s 0 -38" % [SPOT.x, SPOT.y + 22.0, SPOT.z + 26.0])
	await _wait(2.0)
	ri(["focus"])

	# --- a prop: pick a barrel, P, drag ---------------------------------------------------------------------------------------------------------
	var s := await _pick("barrel a")
	var key := str(s.get("key", ""))
	step("a barrel is picked in the selector", str(s.get("phase", "")) == "place" and key.ends_with(".lod"), key.get_file())
	ri(["key", "p"])
	await _wait(0.6)
	s = await cmd("place status")
	step("a real P key turns the brush on", int(s.get("brush", 0)) == 1 and int(s.get("scatter", 1)) == 0, JSON.stringify(s).left(120))
	ri(["move", 0.30, 0.66])
	await _wait(1.0)
	await shot("b1_brush_ring")
	var n0 := _props_of(key.get_file().get_basename()).size()
	var steps0 := ctx.doc.history_rows(50).size()
	ri(["drag", 0.30, 0.66, 0.70, 0.66, 14, 160])
	await _wait(1.5)
	var added := _props_of(key.get_file().get_basename())
	var n_new := added.size() - n0
	step("a held left button painted a stroke: several objects, no stroke left open", n_new >= 8 and int((await cmd("place status")).get("stroke", 9)) == 0, "%d new, %s" % [n_new, _top_label()])
	step("the whole stroke is ONE undo step", ctx.doc.history_rows(50).size() == steps0 + 1 and _top_label().contains("x%d" % n_new), "%d -> %d steps, '%s'" % [steps0, ctx.doc.history_rows(50).size(), _top_label()])
	# spacing, sizes, yaws
	var min_d := 1e9
	var scales: Dictionary = {}
	var yaws: Dictionary = {}
	for i in added.size():
		var a: Entity = ctx.doc.get_entity(str(added[i]))
		var pa: Vector3 = ctx.doc.world_xf3(str(added[i]))[0]
		var sc: Array = a.props.get("scale", [1.0, 1.0, 1.0])
		scales[snappedf(float(sc[0]), 0.01)] = true
		yaws[roundi(float(a.props.get("yaw", 0.0)) / 30.0)] = true
		for j in range(i + 1, added.size()):
			var pb: Vector3 = ctx.doc.world_xf3(str(added[j]))[0]
			min_d = minf(min_d, Vector2(pa.x - pb.x, pa.z - pb.z).length())
	step("no two objects closer than the spacing (2 m)", min_d >= 1.9, "closest %.2f m" % min_d)
	step("random turns; a barrel cannot be resized by the build, so it keeps its size", scales.size() == 1 and yaws.size() >= 4, "%d sizes %s, %d yaw buckets" % [scales.size(), str(scales.keys()), yaws.size()])
	await _until(func() -> bool: return added.slice(n0).all(func(i: String) -> bool: return not ctx.objects.record(i).is_empty()), 90.0)
	var n_live := added.slice(n0).filter(func(i: String) -> bool: return not ctx.objects.record(i).is_empty()).size()
	step("every painted object stands in the game (LO's path)", n_live == n_new, "%d of %d live" % [n_live, n_new])
	await _wait(20.0)
	# they sit on the surface: the base of 8 painted objects (the game's own position) against the harness's ground ray at that spot
	var off := 0.0
	var sampled := 0
	var shown := 0
	for i in range(n0, mini(added.size(), n0 + 8)):
		var rec: Dictionary = ctx.objects.record(str(added[i]))
		var reply: Dictionary = {}
		var cands: Array = []
		if str(rec.get("oid", "")) != "":
			cands = [ObjectsMap.oid48_of_key(str(rec["oid"])), str(rec["oid"])]  # `obj get` takes the 12 hex digit objectid48
		for cand: String in cands:
			if not (reply.get("xf") is Array):
				reply = _pipe("obj get " + cand)  # the harness pipe: the link answers `obj get` / `ground` too late while the burst of live adds runs
		var xf = reply.get("xf")
		if not (xf is Array and xf.size() == 16):
			if shown < 2:
				print("PFB (no position for %s: oid %s -> reply %s)" % [str(added[i]), str(rec.get("oid", "")), JSON.stringify(reply).left(200)])
				shown += 1
			continue
		var p := Vector3(xf[12], xf[13], xf[14])  # where the game put it
		var g: Dictionary = _pipe("ground %s %s" % [p.x, p.z])
		var gtxt := JSON.stringify(g)
		var pts: Array = g.get("points", [])
		if pts.is_empty():
			if shown < 2:
				print("PFB (no ground reply for %s: %s)" % [str(p), gtxt.left(160)])
				shown += 1
			continue
		off = maxf(off, absf(float((pts[0] as Dictionary).get("y", p.y)) - p.y))
		sampled += 1
	step("they stand on the ground under them", sampled >= 5 and off < 1.2, "%d sampled, worst %.2f m off the ground ray" % [sampled, off])
	await cmd("cam goto %s %s %s 0 -55" % [SPOT.x, SPOT.y + 30.0, SPOT.z + 18.0])
	await _wait(2.0)
	await shot("b2_painted_props")
	mark("esc after the barrel stroke")
	ri(["key", "esc"])
	await _wait(0.5)

	# --- a model the build CAN resize: random sizes in a few steps, each size a live bundle ----------------------------------------------------
	s = await _pick("cache 02 crate")
	var key2 := str(s.get("key", ""))
	step("an ammo crate (a model the build can resize) is picked", key2.ends_with("cache_02_crate.lod"), key2.get_file())
	if int((await cmd("place status")).get("brush", 0)) == 0:
		ri(["key", "p"])
		await _wait(0.5)
	var m0 := _props_of("cache_02_crate").size()
	ri(["drag", 0.30, 0.74, 0.70, 0.74, 12, 160])
	await _wait(2.0)
	var added2 := _props_of("cache_02_crate")
	var sizes: Dictionary = {}
	for i in range(m0, added2.size()):
		sizes[snappedf(float((ctx.doc.get_entity(str(added2[i])).props.get("scale", [1.0]) as Array)[0]), 0.01)] = true
	step("the stroke gives the crates a few random sizes", added2.size() - m0 >= 5 and sizes.size() >= 2 and sizes.size() <= 4, "%d pieces, sizes %s" % [added2.size() - m0, str(sizes.keys())])
	await _until(func() -> bool: return added2.slice(m0).all(func(i: String) -> bool: return not ctx.objects.record(i).is_empty()), 120.0)
	var live2 := added2.slice(m0).filter(func(i: String) -> bool: return not ctx.objects.record(i).is_empty()).size()
	if live2 != added2.size() - m0:
		var st: Array = []
		for k: String in spawner._models:
			st.append("%s=%s %s" % [k.get_file().left(40), str((spawner._models[k] as Dictionary).get("state")), str((spawner._models[k] as Dictionary).get("res")).left(120)])
		print("PFB (spawner models: %s; sample entity props %s)" % [str(st), JSON.stringify(ctx.doc.get_entity(str(added2[m0])).props).left(300)])
	step("the resized crates stand in the game", live2 == added2.size() - m0, "%d of %d live" % [live2, added2.size() - m0])
	await _wait(10.0)
	await shot("b2b_painted_walls")
	ri(["key", "esc"])
	await _wait(0.5)

	# --- a prefab: street lamp pair, brush on stays or is switched on again --------------------------------------------------------------------
	s = await _pick("street lamp pair")
	step("a prefab is picked", str(s.get("key", "")).begins_with("prefab:"), str(s.get("key")))
	if int((await cmd("place status")).get("brush", 0)) == 0:
		ri(["key", "p"])
		await _wait(0.5)
	var np := _prefabs().size()
	var t0 := Time.get_ticks_msec()
	ri(["drag", 0.34, 0.70, 0.64, 0.70, 10, 160])
	await _until(func() -> bool: return _prefabs().size() > np, 30.0)
	await _wait(1.0)
	var made := _prefabs().size() - np
	step("the brush paints prefab copies (capped, one call)", made >= 2 and made <= 24, "%d copies in %.1f s, '%s'" % [made, (Time.get_ticks_msec() - t0) / 1000.0, _top_label()])
	step("the prefab stroke is one undo step", _top_label().contains("%d x prefab" % made) or made == 1, _top_label())
	var parts := _prefabs().slice(np).map(func(i: String) -> int: return ctx.doc.descendants_of(i).size())
	var live_parts := 0
	var all_parts := 0
	await _until(func() -> bool:
		for i in _prefabs().slice(np):
			for p: String in ctx.doc.descendants_of(i):
				if ctx.doc.get_entity(p).kind in ["prop", "light"] and ctx.objects.record(p).is_empty():
					return false
		return true, 90.0)
	for i in _prefabs().slice(np):
		for p: String in ctx.doc.descendants_of(i):
			if ctx.doc.get_entity(p).kind in ["prop", "light"]:
				all_parts += 1
				live_parts += 0 if ctx.objects.record(p).is_empty() else 1
	step("their parts stand in the game", all_parts > 0 and live_parts == all_parts, "%d of %d (parts per copy %s)" % [live_parts, all_parts, str(parts.slice(0, 3))])
	await _wait(15.0)
	await shot("b3_painted_prefabs")
	mark("undo / redo of the prefab stroke")
	ri(["key", "ctrl", "z"])
	await _until(func() -> bool: return _prefabs().size() == np, 15.0)
	step("one real Ctrl+Z takes the whole stroke back", _prefabs().size() == np, "%d copies left" % (_prefabs().size() - np))
	ri(["key", "ctrl", "y"])
	await _until(func() -> bool: return _prefabs().size() == np + made, 15.0)
	step("Ctrl+Y brings it back", _prefabs().size() == np + made, "%d of %d copies" % [_prefabs().size() - np, made])
	ri(["key", "esc"])
	await cmd("place end")
	for id: String in ctx.doc.ids_of_kind("prop"):
		spawner.despawn(id)
	await cmd("sel clear")
	await cmd("ld off")
	await cmd("foliage on")
	print("PFB done: %d failed" % fails)
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)
