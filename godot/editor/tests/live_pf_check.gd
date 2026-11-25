extends SceneTree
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

	# --- build the thing once: a group with a sandbag wall piece and a barrel -------------------------------------
	var doc := ctx.doc
	var layer: String = doc.ids_of_kind("layer")[0]
	var lp := Placement.local_pos(doc, "group", layer, Vector2(SPOT.x, SPOT.z - 40.0), NAN)
	var gid := doc.new_id()
	doc.add_entity("group", layer, {"name": "live_yard", "pos": [lp.x, 0.0, lp.z], "yaw": 0}, gid)
	doc.add_entity("prop", gid, {"name": "sandbag", "pos": [0.0, 0.0, 0.0], "yaw": 0, "asset": SANDBAG}, doc.new_id())
	doc.add_entity("prop", gid, {"name": "barrel", "pos": [3.0, 0.0, 0.0], "yaw": 0, "asset": BARREL}, doc.new_id())
	var saved := svc.save_selection([gid], "Live yard", false, "Test")
	step("save the group as a prefab", bool(saved.get("ok", false)) and int(saved.get("entries", 0)) == 3, str(saved.get("error", saved)).left(200))
	doc.remove_entity(gid)  # the original group goes: only copies stand in the game
	await _wait(1.0)

	# --- three copies through the in-game place tool's hook ---------------------------------------------------------
	var copies: Array = []
	for i in 3:
		var c := PrefabOps.place("live_yard", Vector3(SPOT.x - 9.0 + 9.0 * i, SPOT.y, SPOT.z - 4.0), 30.0 * i)
		copies.append(c)
	step("place 3 copies", not copies.has("") and PrefabOps.instances(doc).size() == 3, "%s %s" % [str(copies), svc.last_error])
	var parts: Array = []
	for c: String in copies:
		for l in ["sandbag", "barrel"]:
			parts.append(_part(c, l))
	var n_live := await _wait_live(parts, 60.0)
	step("every part of the 3 copies stands in the game", n_live == 6, "%d of 6 have a live record" % n_live)
	await _wait(1.5)
	await shot("pf_1_three_copies")
	var barrel_before: Array = []
	for c: String in copies:
		barrel_before.append(await _game_pos(_oid(_part(c, "barrel"))))

	# --- move a copy: all its parts follow live ------------------------------------------------------------------------
	var c1 := copies[1] as String
	var sand_before := await _game_pos(_oid(_part(c1, "sandbag")))
	var pos_now: Array = doc.get_entity(c1).props["pos"]
	doc.set_property(c1, "pos", [float(pos_now[0]), float(pos_now[1]), float(pos_now[2]) + 6.0])
	await _wait(2.0)
	var sand_after := await _game_pos(_oid(_part(c1, "sandbag")))
	var barrel_after1 := await _game_pos(_oid(_part(c1, "barrel")))
	step("moving a copy moves its parts in the game", absf((sand_after - sand_before).z - 6.0) < 0.6 and absf((barrel_after1 - barrel_before[1]).z - 6.0) < 0.6,
		"sandbag moved %s, barrel moved %s" % [str(sand_after - sand_before), str(barrel_after1 - barrel_before[1])])
	doc.set_property(c1, "pos", pos_now)
	await _wait(1.5)
	barrel_before[1] = await _game_pos(_oid(_part(c1, "barrel")))

	# --- change the prefab: every copy follows live --------------------------------------------------------------------------
	step("edit prefab starts", svc.begin_edit(copies[0]), svc.last_error)
	var b0 := _part(copies[0], "barrel")
	var bp: Array = doc.get_entity(b0).props["pos"]
	doc.set_property(b0, "pos", [float(bp[0]), float(bp[1]), float(bp[2]) + 4.0])
	doc.add_entity("prop", copies[0], {"name": "crate", "pos": [0.0, 0.0, -3.0], "yaw": 0, "asset": CRATE}, doc.new_id())
	var done := svc.finish_edit(copies[0])
	step("finish edit: version 2", bool(done.get("ok", false)) and int(done.get("version", 0)) == 2, str(done.get("error", svc.last_error)).left(200))
	var crates: Array = copies.map(func(c: String) -> String: return _part(c, "crate"))
	step("every copy got the crate", not crates.has(""), str(crates))
	var n2 := await _wait_live(crates, 60.0)
	step("the 3 new crates stand in the game", n2 == 3, "%d of 3 have a live record" % n2)
	await _wait(2.0)
	var moved_ok := 0
	var details: Array = []
	for i in 3:
		var after := await _game_pos(_oid(_part(copies[i], "barrel")))
		var d: Vector3 = after - (barrel_before[i] as Vector3)
		details.append(str(d))
		if absf(d.length() - 4.0) < 0.8:
			moved_ok += 1
	step("the barrel of every copy moved 4 m live (the game follows the new version)", moved_ok == 3, "deltas %s" % str(details))
	await shot("pf_2_after_edit")
	await cmd("cam goto %s %s %s 0 -30" % [SPOT.x, SPOT.y + 14.0, SPOT.z + 34.0])
	await _wait(1.5)
	await shot("pf_2b_after_edit_wide")

	# --- delete a copy: its parts leave the game ----------------------------------------------------------------------------------
	var gone: Array = [_part(copies[2], "sandbag"), _part(copies[2], "barrel"), _part(copies[2], "crate")]
	var scope := doc.scope_of(copies[2])
	doc.remove_entity(copies[2])
	await _wait(2.0)
	step("deleting a copy removes its parts from the game", gone.all(func(i: String) -> bool: return ctx.objects.record(i).is_empty()), "live records left: %d" % gone.filter(func(i: String) -> bool: return not ctx.objects.record(i).is_empty()).size())
	doc.undo(scope)
	await _wait(1.0)
	var back := _part(copies[2], "sandbag")
	step("undo brings the copy back", doc.has_entity(copies[2]) and back != "", "")
	var nb := await _wait_live([back, _part(copies[2], "barrel")], 40.0)
	step("and its parts stand in the game again", nb == 2, "%d of 2" % nb)
	await shot("pf_3_after_undo")

	print("PF done: %d failed" % fails)
	await cmd("foliage on")
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)
