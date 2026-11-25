extends SceneTree
## Live check (LO, docs/live-spawn.md "Where a location streams") of the EDITOR path for objects far from their location's built box and for
## lights / effects: a running game, the editor services headless (LiveObjects, LiveSpawn, GamePlace). The in-game place tool's click
## (`place pick` + `place at`) puts a container 1.5 km and 2.9 km from island_props' built box: LiveSpawn asks live_ee.py --where (title + row),
## the add waits (pending), LiveSpawn sends `world locbox`, island_props streams in there and the copy is created. Then a light and a fire
## effect entity are added in the document next to the island's yard (night shot). No window, no input.
##   ..\Godot_v4.7.2-stable_win64.exe --headless --path . -s res://tests/live_lo_far.gd -- --project=<copy of the installed project> --out=<dir>
## Prints "LOF PASS|FAIL <step>: <detail>"; exit 1 on a fail.

const MODEL := "models/jc_environments/structures/industrial/cargo_container_a/cargo_container_a_full.lod"
var spots: Array = [Vector2(-9800.0, 6460.0), Vector2(-9800.0, 7900.0)]  ## --spots=x,z;x,z (world) replaces them
var kinds := true  ## --no-kinds skips the light / effect part
const YARD := Vector3(-9812.0, 1181.2, 5284.0)

var link: GameLink
var ctx: EditorContext
var live: LiveObjects
var spawner: LiveSpawn
var gp: GamePlace
var fails := 0
var out_dir := ""
var said: Array = []


func _init() -> void:
	_run.call_deferred()


func _wait(sec: float) -> void:
	await create_timer(sec).timeout


func step(name: String, ok: bool, detail = "") -> void:
	if not ok:
		fails += 1
	print("LOF %s %s: %s" % ["PASS" if ok else "FAIL", name, str(detail).left(300)])


func cmd(line: String) -> Dictionary:
	return await link.call_async(line)


func until_ok(cond: Callable, sec: float) -> bool:
	var t := 0.0
	while t < sec:
		if await cond.call():
			return true
		await _wait(0.25)
		t += 0.25
	return false


func found(key: String) -> bool:
	return bool((await cmd("obj get " + key)).get("found", false))


func ground(x: float, z: float) -> float:
	for i in 20:
		var p: Dictionary = ((await cmd("ground %s %s" % [x, z])).get("points", [{}]) as Array)[0]
		if str(p.get("src", "")) == "ray":
			return float(p["y"])
		await _wait(1.0)
	return 1024.0


func shot(name: String, at: Vector3) -> void:
	await cmd("cam fixed %s %s %s 135 -20 50" % [at.x - 12.0, at.y + 6.0, at.z - 12.0])
	await _wait(1.0)
	await cmd("shot --scale 1 " + out_dir.path_join(name + ".png"))
	await cmd("cam off")


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	var ws := ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	var dir := ws.path_join("build/lo/w/proj.jc3proj")
	out_dir = ws.path_join("build/lo/far")
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--project="):
			dir = a.trim_prefix("--project=")
		if a.begins_with("--out="):
			out_dir = a.trim_prefix("--out=")
		if a.begins_with("--spots="):
			spots = []
			for xz: String in a.trim_prefix("--spots=").split(";"):
				spots.append(Vector2(float(xz.get_slice(",", 0)), float(xz.get_slice(",", 1))))
		if a == "--no-kinds":
			kinds = false
	DirAccess.make_dir_recursive_absolute(out_dir)
	ctx = EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(dir)
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.set_project(dir)
	ctx.objects.load_file(ObjectsMap.path_in(str(ctx.project["build"])))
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
	var gs := GameSelection.new()
	gs.setup(ctx, live)
	gp = GamePlace.new()
	gp.setup(ctx, gs)
	gp.spawner = spawner
	gp.message.connect(func(t: String) -> void: said.append(t))
	spawner.message.connect(func(t: String) -> void: said.append(t))
	var t := 0.0
	while link.state != GameLink.CONNECTED and t < 15.0:
		await _wait(0.25)
		t += 0.25
	step("connect", link.state == GameLink.CONNECTED, "objects.json %d entities" % ctx.objects.entities.size())
	if link.state != GameLink.CONNECTED:
		quit(1)
		return
	await _wait(1.5)
	for line in ["place reset", "foliage off", "time 12", "weather clear"]:
		await cmd(line)
	var i := 0
	for s: Vector2 in spots:
		i += 1
		await cmd("ld off")
		await cmd("tp %s 1300 %s load 225" % [s.x + 25.0, s.y + 25.0])
		await _wait(5.0)
		var y := maxf(await ground(s.x, s.y), 1024.0)
		var before := ctx.doc.ids_of_kind("prop")
		await cmd("ld on")
		await cmd("place pick " + MODEL)
		await until_ok(func() -> bool: return str((await cmd("place status")).get("phase", "")) == "place", 20.0)
		await cmd("place at %s %s %s 0" % [s.x, y, s.y])
		await cmd("place end")
		var ok := await until_ok(func() -> bool:
			return ctx.doc.ids_of_kind("prop").filter(func(p: String) -> bool: return not before.has(p)).size() == 1, 20.0)
		var id: String = ctx.doc.ids_of_kind("prop").filter(func(p: String) -> bool: return not before.has(p))[0] if ok else ""
		step("spot %d: the place tool's click made a prop entity (game ground y %.2f)" % [i, y], ok, str(said.slice(-2)))
		if id == "":
			continue
		ok = await until_ok(func() -> bool: return ctx.objects.live.has(id), 30.0)
		var key := str(ctx.objects.live.get(id, {}).get("oid", ""))
		step("spot %d: LiveSpawn placed it (live record, key %s)" % [i, key], ok, str(said.slice(-2)))
		ok = await until_ok(func() -> bool: return key != "" and await found(key), 40.0)
		step("spot %d (%s): the copy stands in the game (its location streamed in there)" % [i, str(s)], ok,
			"locbox sent: %s" % str(spawner._row_sent.values()).left(220))
		await cmd("invisible on")
		await shot("lof_spot%d" % i, Vector3(s.x, y, s.y))
		await cmd("invisible off")
	if not kinds:
		await cmd("ld off")
		await cmd("lo clear")
		quit(1 if fails > 0 else 0)
		return
	# lights and effects as live objects, near the yard
	await cmd("ld off")
	await cmd("tp -9790 1182 5300 load 225")
	await _wait(5.0)
	var layer := ""
	for e: String in ctx.doc.ids_of_kind("layer"):
		layer = e
	var yg := await ground(YARD.x, YARD.z)
	var org = ctx.doc.get_entity(layer).props.get("origin", [0.0, 0.0])  # entity positions are local to the layer's origin (x, z)
	var ox := float(org[0]) if org is Array else float(org.x)
	var oz := float(org[1]) if org is Array else float(org.y)
	var lid := ctx.doc.add_entity("light", layer, {"name": "lof_light", "pos": [YARD.x - ox, 3.0, YARD.z - oz], "spot": true, "pitch": -60.0,
		"radius": 10.0, "multiplier": 1.5, "color": [1.0, 0.4, 0.2], "ground": true})
	var fid := ctx.doc.add_entity("effect", layer, {"name": "lof_fire", "pos": [YARD.x + 5.0 - ox, 0.0, YARD.z + 4.0 - oz], "ground": true})
	for pair in [["light", lid], ["effect", fid]]:
		var ok := await until_ok(func() -> bool: return ctx.objects.live.has(pair[1]) and await found(str(ctx.objects.live[pair[1]].get("oid", ""))), 70.0)
		step("a %s entity stands in the game as a live object" % pair[0], ok, str(said.slice(-2)))
	await cmd("time 21")
	await cmd("invisible on")
	await _wait(1.0)
	await shot("lof_light_fire_night", Vector3(YARD.x, yg, YARD.z))
	await cmd("time 12")
	await cmd("lo clear")
	print("LOF said: ", said)
	quit(1 if fails > 0 else 0)
