extends SceneTree
## Live check of shareable prefab libraries against a RUNNING game (S3D-F / orchestrator only; [editor_link] + [place_tool] enabled=1, the s3d profile with jc3mod_live).
## Imports build/s3d/f/packs/yard_set_v1.jc3prefabs through the editor's own import action (PrefabActions), places a prefab from the IN-GAME selector with REAL
## input (build/s3d/p/realinput.py), places the second one through the hook, then imports version 2 and reads the message. From workspace/godot/editor:
##   Godot_v4.7.2-stable_win64.exe --headless --path . --log-file <ABS> -s res://tests/live_pf_pack.gd -- --project=<COPY of s3d_test.jc3proj>
## Prints "PFP PASS|FAIL <step>: <detail>". Shots (full resolution) go to build/s3d/f/pack/.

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


func _init() -> void:
	_run.call_deferred()


func _wait(sec: float) -> void:
	await create_timer(sec).timeout


func step(name: String, ok: bool, detail: String = "") -> void:
	if not ok:
		fails += 1
	print("PFP %s %s: %s" % ["PASS" if ok else "FAIL", name, detail])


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


func _parts(inst: String) -> Array:
	return ctx.doc.descendants_of(inst).filter(func(i: String) -> bool: return ctx.doc.get_entity(i).extra.has("prefab_local"))


func _part(inst: String, local: String) -> String:
	for id: String in _parts(inst):
		if str(ctx.doc.get_entity(id).extra.get("prefab_local", "")) == local:
			return id
	return ""


func _instances(pid: String) -> Array:
	return ctx.doc.ids_of_kind("prefab").filter(func(i: String) -> bool: return not ctx.doc.get_entity(i).extra.has("prefab_local") and str(ctx.doc.get_entity(i).props.get("prefab", "")) == pid)


class FakeShell:
	extends RefCounted
	var ctx: EditorContext

	func bind_action(id: String, cb: Callable, opts: Dictionary = {}) -> void:
		ctx.actions.define(id, str(opts.get("label", "")), cb, opts)

	func add_action_item(_path: String, _text: String, _action: String) -> void:
		pass


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	ws = ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	shots_dir = ws.path_join("build/s3d/f/pack")
	DirAccess.make_dir_recursive_absolute(shots_dir)
	var dir := ws.path_join("build/s3d/f/projects/live_pack.jc3proj")
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--project="):
			dir = a.trim_prefix("--project=")
	ctx = EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(dir)
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.actions = Actions.new()
	ctx.shortcuts = Shortcuts.new()
	ctx.messages = Messages.new()
	ctx.set_project(dir)
	svc = PrefabService.new(ctx)
	ctx.prefabs = svc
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

	# --- import the library with the editor's own action ----------------------------------------------------------------------------------------
	var heard: Array = []
	ctx.messages.posted.connect(func(m: Dictionary) -> void: heard.append(str(m.get("text", ""))))
	var shell := FakeShell.new()
	shell.ctx = ctx
	var browser := PrefabBrowser.new()
	root.add_child(browser)
	browser.setup(ctx, svc)
	var act := PrefabActions.new()
	root.add_child(act)
	act.setup(ctx, svc, shell, browser)
	var pack1 := ws.path_join("build/s3d/f/packs/yard_set_v1.jc3prefabs")
	act._do_import(PackedStringArray([pack1]))
	var said := str(heard.back()) if not heard.is_empty() else ""
	step("the import action says what the library is and what came in", said.contains("Yard set") and said.contains("version 1") and said.contains("2 new") and said.contains("models and textures"), said)
	var idx_path := dir.path_join("prefabs/index.json")
	var idx: Variant = JSON.parse_string(FileAccess.get_file_as_string(idx_path)) if FileAccess.file_exists(idx_path) else null
	var names: Array = (idx as Array).map(func(r: Dictionary) -> String: return str(r["name"])) if idx is Array else []
	step("the selector's index lists the imported prefabs", names.has("Sandbag fort") and names.has("Rock yard"), str(names))
	step("their models and textures arrived in My library (the import action imports there)", FileAccess.file_exists("user://prefabs/rock_yard.assets/models/pack_rock/mesh.glb") and FileAccess.file_exists("user://prefabs/rock_yard.assets/files/checker.dds"), "")

	# --- place the fort from the in-game selector with real input ---------------------------------------------------------------------------------
	step("the OS input helper finds the game window", bool(ri(["rect"]).get("ok", false)), "")
	await cmd("ld on")
	await cmd("place reset")
	await cmd("foliage off")
	await cmd("time 12")
	await cmd("tp %s %s %s 0 load" % [SPOT.x, SPOT.y, SPOT.z])
	await _wait(4.0)
	await cmd("cam goto %s %s %s 0 -22" % [SPOT.x, SPOT.y + 6.0, SPOT.z + 14.0])
	await _wait(2.0)
	ri(["focus"])
	ri(["key", "o"])
	await _until(func() -> bool: return int((await cmd("place status")).get("list", 0)) > 0, 20.0)
	await _wait(1.5)
	ri(["type", "sandbag fort"])
	await _wait(2.0)
	var s := await cmd("place status")
	step("typing in the selector finds the imported prefab", str(s.get("search", "")) == "sandbag fort" and int(s.get("total", 0)) >= 1, "%s hits" % s.get("total"))
	await shot("p1_selector_search")
	var row: Array = s.get("row0", [0.1, 0.3])
	ri(["click", row[0], row[1]])
	await _until(func() -> bool: return str((await cmd("place status")).get("phase", "")) == "place", 8.0)
	s = await cmd("place status")
	step("a real click on its row picks it", str(s.get("phase", "")) == "place" and str(s.get("key", "")) == "prefab:sandbag_fort", str(s.get("key")))
	ri(["move", 0.55, 0.72])
	await _wait(1.2)
	ri(["click", 0.55, 0.72])
	await _until(func() -> bool: return not _instances("sandbag_fort").is_empty(), 20.0)
	var fort := str(_instances("sandbag_fort")[0]) if not _instances("sandbag_fort").is_empty() else ""
	var parts := _parts(fort) if fort != "" else []
	step("a real click placed the imported prefab with its 4 parts", fort != "" and parts.size() == 4, "%d parts" % parts.size())
	ri(["key", "esc"])
	await _until(func() -> bool: return parts.all(func(p: String) -> bool: return not ctx.objects.record(p).is_empty()), 60.0)
	var n_live := parts.filter(func(p: String) -> bool: return not ctx.objects.record(p).is_empty()).size()
	step("every part stands in the game", n_live == 4, "%d of 4 live" % n_live)
	if n_live != 4:  # diagnostics: where the player stands and what the DLL says about the location
		print("PFP (player %s; lo stats %s; spawner said %s)" % [str((await cmd("status")).get("pos")), JSON.stringify(await cmd("lo stats")).left(500), str(spawner._models.size())])
	await _wait(25.0)
	var centre := Vector3.ZERO
	for p: String in parts:
		var r := await cmd("obj get " + str(ctx.objects.record(p).get("oid", "")))
		var xf = r.get("xf")
		if xf is Array and xf.size() == 16:
			centre += Vector3(xf[12], xf[13], xf[14]) / 4.0
	await cmd("cam goto %s %s %s 0 -89" % [centre.x, centre.y + 14.0, centre.z])
	await _wait(2.0)
	await shot("p2_fort_above")
	await cmd("cam goto %s %s %s 0 -20" % [centre.x, centre.y + 7.0, centre.z + 16.0])
	await _wait(2.0)
	await shot("p3_fort_side")

	# --- the second prefab (own model + stored mesh + texture) through the hook ------------------------------------------------------------------
	var ry := PrefabOps.place("rock_yard", Vector3(SPOT.x - 12.0, SPOT.y, SPOT.z - 6.0), 0.0)
	var rparts := _parts(ry) if ry != "" else []
	var rock := _part(ry, "rock") if ry != "" else ""
	var arch := _part(ry, "arch") if ry != "" else ""
	step("the rock yard is placed with 3 parts", ry != "" and rparts.size() == 3, svc.last_error)
	step("its rock names the model of its own prefab folder", rock != "" and str(ctx.doc.get_entity(rock).props.get("asset", "")) == "project:@rock_yard/pack_rock", str(ctx.doc.get_entity(rock).props.get("asset", "")) if rock != "" else "")
	var mesh_rel := str(ctx.doc.get_entity(arch).props.get("mesh", "")) if arch != "" else ""
	var layer_dir := dir.path_join("layers/island")
	step("its stored mesh points at a file the builder finds", mesh_rel == "../../prefabs/rock_yard.assets/files/arch.npz" and FileAccess.file_exists(layer_dir.path_join(mesh_rel)), mesh_rel)
	await _wait(8.0)
	var barrel := _part(ry, "barrel")
	step("placing copied the models and textures into the project", FileAccess.file_exists(dir.path_join("prefabs/rock_yard.assets/models/pack_rock/mesh.glb")) and FileAccess.file_exists(dir.path_join("prefabs/rock_yard.assets/files/checker.dds")), "")
	step("its game-model barrel stands live, the Blender rock waits for Play", barrel != "" and not ctx.objects.record(barrel).is_empty() and ctx.objects.record(rock).is_empty(), "barrel live %s, rock live %s" % [str(barrel != "" and not ctx.objects.record(barrel).is_empty()), str(not ctx.objects.record(rock).is_empty())])

	# --- version 2 of the library ---------------------------------------------------------------------------------------------------------------------
	heard.clear()
	act._do_import(PackedStringArray([ws.path_join("build/s3d/f/packs/yard_set_v2.jc3prefabs")]))
	said = str(heard.back()) if not heard.is_empty() else ""
	step("importing version 2 says updated, you had version 1", said.contains("version 2") and said.contains("you had version 1") and said.contains("1 updated"), said)
	var offer := svc.update_offer(fort)
	step("the placed fort is offered version 2", not offer.is_empty() and int(offer["version"]) == 2, str(offer))
	var up := svc.update(fort)
	step("Update brings the fort to version 2 with the crate", int(up.get("version", 0)) == 2 and _part(fort, "crate") != "", str(up))
	await _until(func() -> bool: return not ctx.objects.record(_part(fort, "crate")).is_empty(), 40.0)
	step("the new crate stands in the game", not ctx.objects.record(_part(fort, "crate")).is_empty(), "")
	await _wait(6.0)
	await shot("p4_fort_v2")

	await cmd("place end")
	for id: String in ctx.doc.ids_of_kind("prop"):
		spawner.despawn(id)
	await cmd("sel clear")
	await cmd("ld off")
	await cmd("foliage on")
	for id: String in ["rock_yard", "sandbag_fort"]:  # the import went to the real My library: take the test prefabs out again
		PrefabOps.run(["remove", "--prefab", ProjectSettings.globalize_path("user://prefabs/%s.prefab.json" % id)])
	DirAccess.remove_absolute(ProjectSettings.globalize_path("user://prefabs/packs.json"))
	print("PFP done: %d failed" % fails)
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)
