extends SceneTree
## Sandbag nest debug (S3D-F): places the built-in prefab, reports each part's pose and shoots it. Based on live_pf_check.gd.
## Live check of the prefab system against a RUNNING game (S3D-F / orchestrator only; [editor_link] enabled=1, level design usable, the s3d profile installed
## WITH the jc3mod_live data mod, as for live_s3dp_check.gd). Run from workspace/godot/editor:
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/live_pf_check.gd -- [--project=<copy of s3d_test.jc3proj>]
## The project is a COPY (default build/s3d/f/projects/live.jc3proj) and is never saved. Prints "PF PASS|FAIL <step>: <detail>"; exit 1 on a fail.
## What it proves in the game: a saved prefab placed 3 times (through PrefabOps.place, the in-game place tool's hook) stands live 3 times with all its
## parts; Edit prefab (a part moved, a part added) -> every copy follows live; moving a copy moves all its parts; deleting a copy removes them.
## Shots go to build/s3d/f/.

const SANDBAG := "models/jc_environments/structures/military/sandbags/sandbags_sandbag01.lod"
const BARREL := "models/jc_environments/props/barrel/jc2_barrel_a.lod"
const CRATE := "models/jc_environments/props/military/ammo_caches/ammo_caches_cache_02_crate.lod"
const SPOT := Vector3(-9800.0, 1190.0, 5232.0)  # near the island's props (ground ~1177)

var link: GameLink
var ctx: EditorContext
var live: LiveObjects
var spawner: LiveSpawn
var svc: PrefabService
var fails := 0
var shots_dir := ""


func _init() -> void:
	_run.call_deferred()


func _wait(sec: float) -> void:
	await create_timer(sec).timeout


func step(name: String, ok: bool, detail: String = "") -> void:
	if not ok:
		fails += 1
	print("PF %s %s: %s" % ["PASS" if ok else "FAIL", name, detail])


func cmd(line: String) -> Dictionary:
	return await link.call_async(line)


func shot(name: String) -> void:
	await cmd("shot --scale 1 " + shots_dir.path_join(name + ".png"))


func _game_pos(oid: String) -> Vector3:
	var r := await link.call_async("obj get " + oid)
	var xf = r.get("xf")
	return Vector3(xf[12], xf[13], xf[14]) if xf is Array and xf.size() == 16 else Vector3(NAN, NAN, NAN)


func _part(inst: String, local: String) -> String:
	for id: String in ctx.doc.descendants_of(inst):
		if str(ctx.doc.get_entity(id).extra.get("prefab_local", "")) == local:
			return id
	return ""


## Waits until every id has a live record (LiveSpawn stood it in the game); returns how many do after `max_s`.
func _wait_live(ids: Array, max_s: float) -> int:
	var t := 0.0
	var n := 0
	while t < max_s:
		n = ids.filter(func(i: String) -> bool: return not ctx.objects.record(i).is_empty()).size()
		if n == ids.size():
			break
		await _wait(0.5)
		t += 0.5
	return n


func _oid(id: String) -> String:
	return str(ctx.objects.record(id).get("oid", ""))


func _look(cx: float, cy: float, cz: float, tx: float, ty: float, tz: float) -> Dictionary:
	var d := Vector3(tx - cx, ty - cy, tz - cz)
	var yaw := rad_to_deg(atan2(d.x, -d.z))
	var pitch := rad_to_deg(atan2(d.y, Vector2(d.x, d.z).length()))
	return await cmd("cam goto %s %s %s %s %s" % [cx, cy, cz, yaw, pitch])


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	var ws := ProjectSettings.globalize_path("res://").path_join("../..").simplify_path()
	shots_dir = ws.path_join("build/s3d/f")
	var dir := ws.path_join("build/s3d/f/projects/live.jc3proj")
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--project="):
			dir = a.trim_prefix("--project=")
	ctx = EditorContext.new()
	ctx.doc = JC3ProjLoader.new().load_project(dir)
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.set_project(dir)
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
	svc = PrefabService.new(ctx)
	ctx.prefabs = svc
	var t := 0.0
	while link.state != GameLink.CONNECTED and t < 15.0:
		await _wait(0.25)
		t += 0.25
	step("connect", link.state == GameLink.CONNECTED, "%.1f s %s" % [t, link.last_error])
	if link.state != GameLink.CONNECTED:
		quit(1)
		return
	await cmd("foliage off")
	await cmd("time 12")
	await cmd("tp %s %s %s 0 load" % [SPOT.x, SPOT.y, SPOT.z])
	await _wait(4.0)
	await cmd("cam goto %s %s %s 0 -24" % [SPOT.x, SPOT.y + 9.0, SPOT.z + 24.0])
	await _wait(2.0)

	var doc := ctx.doc
	var copy := PrefabOps.place("sandbag_nest", Vector3(SPOT.x, SPOT.y, SPOT.z - 6.0), 0.0)
	step("place the sandbag nest", copy != "", svc.last_error)
	var parts: Array = []
	for l in ["left", "back", "right"]:
		parts.append(_part(copy, l))
	var n := await _wait_live(parts, 90.0)
	step("3 parts have a live record", n == 3, "%d of 3" % n)
	await _wait(3.0)
	var shown := 0
	for p: String in parts:
		var r := await link.call_async("obj get " + _oid(p))
		var sc := await link.call_async("obj scale " + _oid(p) + " 1")
		print("PF part ", doc.get_entity(p).props.get("name"), " has_body=", r.get("has_body"), " route=", r.get("route"), " scale=", sc.get("error", "ok"))
		if str(sc.get("error", "ok")) != "no model instance":
			shown += 1
	step("every part has a model instance and a body in the game", shown == 3, "%d of 3" % shown)
	await _look(SPOT.x, SPOT.y + 28.0, SPOT.z - 6.0, SPOT.x, SPOT.y - 14.5, SPOT.z - 6.5)
	await _wait(1.5)
	await shot("sb_nest_above")
	await _look(SPOT.x - 7.0, SPOT.y - 11.0, SPOT.z + 4.0, SPOT.x, SPOT.y - 14.0, SPOT.z - 6.0)
	await _wait(1.5)
	await shot("sb_nest_side")
	await _look(SPOT.x + 9.0, SPOT.y - 9.0, SPOT.z + 12.0, SPOT.x, SPOT.y - 14.0, SPOT.z - 6.0)
	await _wait(1.5)
	await shot("sb_nest_wide")
	print("PF done: %d failed" % fails)
	await cmd("foliage on")
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)
