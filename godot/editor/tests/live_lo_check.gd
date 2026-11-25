extends SceneTree
## Live check of location-native live adds (LO, docs/research/LO_live_objects.md) against a RUNNING game: the in-game place tool's click
## (`place pick` + `place at`, the editor's GamePlace path) -> LiveSpawn -> `lo add ... inst keep` -> a real object of island_props; a live move
## (the document, LiveObjects' obj move), a delete, stream-out / stream-in (the DLL's registry), then the settle chain the editor runs (save,
## `build.py build --sync-nav`, plan, `install --live`, `game_link.py sync --phase reload`, LiveSpawn.after_sync): the objects are file objects
## afterwards. No window, no input. [editor_link] + [place_tool] + [live_locations] on, the project installed = the project here.
## Run from workspace/godot/editor (orchestrator / LO session, game slot held):
##   ..\Godot_v4.7.2-stable_win64.exe --headless --path . -s res://tests/live_lo_check.gd -- --project=<copy> [--no-settle]
## Prints "LO PASS|FAIL <step>: <detail>"; exit 1 on a fail. Shots go to build/lo/e2e/.

const MODEL_A := "models/jc_environments/structures/industrial/cargo_container_a/cargo_container_a_full.lod"
const MODEL_B := "models/jc_environments/props/barrel/jc2_barrel_a.lod"
const SPOT := Vector3(-9790.0, 1182.0, 5300.0)  # Rico, next to the island's props
const P_A := Vector3(-9815.0, 1181.0, 5280.0)
const P_B := Vector3(-9808.0, 1181.2, 5296.0)
const P_C := Vector3(-9822.0, 1181.0, 5292.0)
const CAM := [-9830.0, 1188.0, 5262.0, 140.71, -11.92]  # yaw / pitch of `game.py cam look ... -9812 1182 5286`

var link: GameLink
var ctx: EditorContext
var live: LiveObjects
var spawner: LiveSpawn
var gs: GameSelection
var gp: GamePlace
var fails := 0
var ws := ""
var out_dir := ""
var said: Array = []


func _init() -> void:
	_run.call_deferred()


func _wait(sec: float) -> void:
	await create_timer(sec).timeout


func step(name: String, ok: bool, detail: String = "") -> void:
	if not ok:
		fails += 1
	print("LO %s %s: %s" % ["PASS" if ok else "FAIL", name, detail])


func cmd(line: String) -> Dictionary:
	return await link.call_async(line)


func shot(name: String) -> void:
	await cmd("cam fixed %s %s %s %s %s 50" % CAM)
	await _wait(1.0)
	await cmd("shot --scale 1 " + out_dir.path_join(name + ".png"))


func game_pos(key: String) -> Vector3:
	var r := await cmd("obj get " + key)
	var xf = r.get("xf")
	return Vector3(xf[12], xf[13], xf[14]) if r.get("found", false) and xf is Array and xf.size() == 16 else Vector3(NAN, NAN, NAN)


func found(key: String) -> bool:
	return bool((await cmd("obj get " + key)).get("found", false))


func props_loc_ptr() -> String:
	for l: Dictionary in (await cmd("loc list island_props")).get("locations", []):
		var lc = l.get("loc")
		if lc is Dictionary and int(lc.get("type", 0)) == 1 and str(l.get("title", "")).ends_with("/island_props"):
			return str(lc.get("ptr", ""))
	return ""


func new_props(before: Array) -> Array:
	return ctx.doc.ids_of_kind("prop").filter(func(i: String) -> bool: return not before.has(i))


func until_ok(cond: Callable, sec: float) -> bool:
	var t := 0.0
	while t < sec:
		if await cond.call():
			return true
		await _wait(0.25)
		t += 0.25
	return false


func py(args: Array) -> Array:  # [exit, last lines]
	var out: Array = []
	var code := OS.execute(Paths.python(), ["-E", "-P"] + args, out, true)
	var text := "".join(out)
	return [code, text.right(600)]


func place(model: String, at: Vector3, yaw: float) -> void:
	await cmd("place pick " + model)
	var ok := await until_ok(func() -> bool: return str((await cmd("place status")).get("phase", "")) == "place", 15.0)
	step("place pick %s" % model.get_file(), ok)
	await cmd("place at %s %s %s %s" % [at.x, at.y, at.z, yaw])


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	ws = ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	out_dir = ws.path_join("build/lo/e2e")
	var dir := ws.path_join("build/lo/e2e/proj.jc3proj")
	var settle := true
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--project="):
			dir = a.trim_prefix("--project=")
		if a == "--no-settle":
			settle = false
	ctx = EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(dir)
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.set_project(dir)
	var bd := str(ctx.project["build"])
	ctx.objects.load_file(ObjectsMap.path_in(bd))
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
	gp.message.connect(func(t: String) -> void: said.append(t))
	spawner.message.connect(func(t: String) -> void: said.append(t))
	var t := 0.0
	while link.state != GameLink.CONNECTED and t < 15.0:
		await _wait(0.25)
		t += 0.25
	step("connect", link.state == GameLink.CONNECTED, "%.1f s %s; objects.json %d entities" % [t, link.last_error, ctx.objects.entities.size()])
	if link.state != GameLink.CONNECTED:
		quit(1)
		return
	await _wait(1.0)  # LiveSpawn's first-connection `lo clear`
	await cmd("ld on")
	await cmd("place reset")
	await cmd("foliage off")
	await cmd("time 12")
	await cmd("weather clear")
	await cmd("tp %s %s %s load 225" % [SPOT.x, SPOT.y, SPOT.z])
	await _wait(5.0)
	await cmd("invisible on")
	# --- place three things with the in-game place tool (the editor's GamePlace path) ------------------------------------------------
	var before := ctx.doc.ids_of_kind("prop")
	await place(MODEL_A, P_A, 0.0)
	await place(MODEL_B, P_B, 0.0)
	await place(MODEL_B, P_C, 45.0)
	await cmd("place end")
	var ok := await until_ok(func() -> bool:
		var ids := new_props(before)
		return ids.size() == 3 and ids.all(func(i: String) -> bool: return not ctx.objects.record(i).is_empty()), 40.0)
	var ids := new_props(before)
	step("three placements = three prop entities with live records", ok, "%d new; said %s" % [ids.size(), str(said.slice(-4))])
	if ids.size() < 3:
		quit(1)
		return
	var ida := ""
	var idb := ""
	var idc := ""
	for i: String in ids:
		var e: Entity = ctx.doc.get_entity(i)
		var w := ctx.doc.world_pos(i)
		if str(e.props.get("asset", "")) == MODEL_A:
			ida = i
		elif w.distance_to(Vector2(P_B.x, P_B.z)) < 2.0:
			idb = i
		else:
			idc = i
	var ka := str(ctx.objects.record(ida).get("oid", ""))
	var kb := str(ctx.objects.record(idb).get("oid", ""))
	var kc := str(ctx.objects.record(idc).get("oid", ""))
	step("records hold instance keys (16 digits)", ka.length() == 16 and kb.length() == 16 and kc.length() == 16 and ka != kb, "%s %s %s" % [ka, kb, kc])
	step("all three stand in the game", await found(ka) and await found(kb) and await found(kc))
	var lo := await cmd("loc objects island_props 400")
	var mine := 0
	for L: Dictionary in lo.get("locations", []):
		for o: Dictionary in L.get("list", []):
			if [ka, kb, kc].any(func(k: String) -> bool: return ObjectsMap.oid48_of_key(k) == str(o.get("oid", "")) and bool(o.get("owner_ok", false)) and str(o.get("in_map", "")) == "self"):
				mine += 1
	step("they are top-level objects of island_props, owned by it, in the object map", mine >= 3, "%d matches" % mine)
	var reg := await cmd("lo list")
	var tags := (reg.get("registry", []) as Array).map(func(r: Dictionary) -> String: return str(r.get("tag", "")))
	step("each is registered under its entity id", tags.has(ida) and tags.has(idb) and tags.has(idc), str(tags))
	await shot("e01_placed")
	# --- move A (the document; LiveObjects sends obj move) ------------------------------------------------------------------------
	var pa: Variant = (ctx.doc.get_entity(ida) as Entity).props.get("pos", [0.0, 0.0, 0.0])
	ctx.doc.execute(Commands.SetProperty.new(ida, "pos", [float(pa[0]) + 6.0, float(pa[1]), float(pa[2]) - 4.0]))
	var want := live.pose_now(ida, null).origin
	ok = await until_ok(func() -> bool: return (await game_pos(ka)).distance_to(want) < 0.1, 10.0)
	step("a document move goes live", ok, "game %s want %s" % [await game_pos(ka), want])
	await shot("e02_moved")
	# --- delete C ---------------------------------------------------------------------------------------------------------------------
	ctx.doc.execute(Commands.RemoveEntity.new(idc))
	ok = await until_ok(func() -> bool: return not await found(kc), 10.0)
	step("delete removes it from the game", ok)
	reg = await cmd("lo list")
	step("and from the registry", not (reg.get("registry", []) as Array).any(func(r: Dictionary) -> bool: return str(r.get("tag", "")) == idc))
	await shot("e03_deleted")
	# --- stream out and back in -----------------------------------------------------------------------------------------------------
	await cmd("cam off")
	await cmd("ld off")  # in level design a tp moves only the fly camera, and a fixed camera keeps the island streamed
	await cmd("tp -6000 1400 2000 load 0")
	ok = await until_ok(func() -> bool: return not await found(ka), 40.0)
	step("stream-out takes them with the location", ok)
	await cmd("tp %s %s %s load 225" % [SPOT.x, SPOT.y, SPOT.z])
	ok = await until_ok(func() -> bool: return await found(ka) and await found(kb), 40.0)
	step("stream-in brings them back under the same keys", ok)
	await cmd("ld on")
	step("A at its moved pose", (await game_pos(ka)).distance_to(want) < 0.1, str(await game_pos(ka)))
	await _wait(2.0)
	await cmd("invisible on")
	await shot("e04_back_after_stream_in")
	if not settle:
		quit(1 if fails > 0 else 0)
		return
	# --- the settle chain: save, build --sync-nav, plan, install --live, reload, after_sync -------------------------------------------
	var err := JC3ProjLoader.new().save_project(ctx.doc, dir)
	step("save", err == OK)
	spawner.begin_build()  # (LiveTerrain.build_began in the editor)
	var loc_before := await props_loc_ptr()
	var t0 := Time.get_ticks_msec()
	var r := py([ws.path_join("tools/editor/build.py"), "build", dir, "--out", bd, "--sync-nav", "--priority", "below"])
	step("build --sync-nav", int(r[0]) == 0, "%.0f s; %s" % [(Time.get_ticks_msec() - t0) / 1000.0, str(r[1]).right(200)])
	var installed := PlayFlow.installed_dir(str(ctx.doc.meta.get("project", {}).get("name", "")))
	var plan := PlayFlow.plan_path(bd)
	var held := spawner.plan_args(bd)  # (PlayFlow.before_plan in the editor)
	step("the props location changed only by live copies: plan --live", held.size() == 2 and str(held[1]).contains("island_props.nl="), str(held))
	r = py([ws.path_join("tools/editor/build.py"), "plan", installed, bd, "--json", plan, "--quiet"] + held)
	var pj := PlayFlow.read_plan(plan)
	var unless := (pj.get("commands", []) as Array).filter(func(c: Dictionary) -> bool: return str(c["cmd"]).contains("island_props") and c.has("unless"))
	step("its reload is planned 'unless live'", unless.size() == 1, str(unless))
	step("plan", int(r[0]) == 0 and not pj.is_empty(), "commands %s; restart %s" % [str((pj.get("commands", []) as Array).map(func(c: Dictionary) -> String: return str(c["cmd"]))), str(pj.get("restart", []))])
	var inst = JSON.parse_string(FileAccess.get_file_as_string(ws.path_join("../special-mods/_state/installed.json")))
	var profile := str((inst as Dictionary).get("profile", "editor")) if inst is Dictionary else "editor"  # the profile the game runs (the editor's settle uses `editor`)
	r = py([ws.path_join("tools/editor/build.py"), "install", bd, "--live", "--profile", profile])
	step("install --live", int(r[0]) == 0, str(r[1]).right(160))
	r = py([ws.path_join("tools/game_link.py"), "sync", plan, "--phase", "reload"])
	step("sync reload", int(r[0]) == 0, str(r[1]).right(200))
	step("the settle took", true, "%.0f s from save to reloaded" % ((Time.get_ticks_msec() - t0) / 1000.0))
	var loc_after := await props_loc_ptr()
	step("island_props was NOT reloaded (same CLocation, no blink)", loc_before != "" and loc_before == loc_after, "%s -> %s" % [loc_before, loc_after])
	ctx.objects.load_file(ObjectsMap.path_in(bd))
	spawner.after_sync()
	await _wait(2.0)
	var ra := ctx.objects.record(ida)
	var rb := ctx.objects.record(idb)
	step("A and B are built now (objects.json), no live record", ctx.objects.entities.has(ida) and ctx.objects.entities.has(idb) and not ctx.objects.live.has(ida),
		"A %s B %s" % [ra.get("oid"), rb.get("oid")])
	step("the game has the file objects under the build ids", await found(str(ra.get("oid", "-"))) and await found(str(rb.get("oid", "-"))))
	step("A's file object is at the moved pose", (await game_pos(str(ra.get("oid", "-")))).distance_to(want) < 0.5, str(await game_pos(str(ra.get("oid", "-")))))
	step("the live keys are gone (the copies took the build's keys)", not await found(ka) and not await found(kb))
	reg = await cmd("lo list")
	step("registry empty", (reg.get("registry", []) as Array).is_empty(), str(reg.get("registry")))
	await cmd("invisible on")
	await shot("e05_after_settle")
	print("LO built oids: A %s B %s" % [ra.get("oid"), rb.get("oid")])
	quit(1 if fails > 0 else 0)
