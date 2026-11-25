class_name PrefabService
extends RefCounted
## The prefab system of one open project (S3D-F; docs/editor-project-format.md "Prefabs", handbook "Prefabs"). An instance is an entity of
## kind `prefab`; its parts are ordinary entities marked `prefab_local` (tools/editor/prefab.py makes them). This service
##   - saves a selection as a prefab, places copies, updates / unpacks / edits them (all through prefab.py, one undo step each),
##   - turns the user's edits of a part into the copy's `overrides` (harvest: the part's values against the prefab's own, `base`), so a
##     prefab update keeps what the user changed on this copy and nothing needs a hook in the Inspector or on the map,
##   - shares prefabs as files (export / import).
## Errors of the last call: `last_error`.

signal changed  ## the library or a copy changed: panels refresh

static var current: PrefabService  ## the open project's service (PrefabOps.place, the in-game place tool, reaches it here)

var ctx: EditorContext
var doc: Document
var lib: PrefabLibrary
var base: Dictionary = {}  ## instance id -> {"base": {part id: its values from the prefab alone}, "locals": {part id: its local id}}
var last_error := ""
var _queued: Dictionary = {}
var _new: Dictionary = {}  ## copies that appeared without the service placing them (paste, duplicate, redo of a delete): synced once, not undoable
var _scheduled := false


func _init(p_ctx: EditorContext) -> void:
	ctx = p_ctx
	doc = ctx.doc
	lib = PrefabLibrary.new(project_dir())
	current = self
	changed.connect(write_index)
	doc.bus.entity_changed.connect(func(id: String, _p: Array) -> void: _on_part(id))
	doc.bus.entity_removed.connect(func(id: String) -> void: _on_part(id))
	doc.bus.entity_added.connect(func(id: String) -> void: _on_added(id))


func project_dir() -> String:
	return str(ctx.project.get("dir", "")) if ctx != null else ""


func _fail(text: String) -> bool:
	last_error = text
	return false


# --- opening -------------------------------------------------------------------------------------------

## After a project is opened: every copy gets the parts its prefab file says (a project edited by hand or a prefab file that changed on disk),
## and the harvest learns what each part is without overrides. Not an undo step. Returns how many copies changed.
func open_project() -> int:
	lib.reload()
	write_index()
	return sync([], false)


## `<project>/prefabs/index.json` = [{"id", "name", "category", "size_m": [x, y, z]}]: the prefabs the in-game place tool's selector lists
## (core/game_place.gd reads it; the game holds no library). Written only when it changed.
func write_index() -> void:
	var dir := project_dir()
	if dir == "":
		return
	var rows: Array = []
	for it: Dictionary in lib.shown():
		var s: Array = it.get("size_m", [10.0, 10.0])
		# the picture relative to <project>/prefabs (a project moves, is shared or published: no path of this PC in it; GamePlace resolves it)
		rows.append({"id": it["id"], "name": it["name"], "category": it["category"], "size_m": [float(s[0]), 4.0, float(s[1])],
			"thumb": "thumbs/" + _thumb_file(it).get_file()})
	var text := JSON.stringify(rows, "  ")
	var path := dir.path_join("prefabs/index.json")
	if FileAccess.file_exists(path) and FileAccess.get_file_as_string(path) == text:
		return
	if rows.is_empty() and not FileAccess.file_exists(path):
		return
	DirAccess.make_dir_recursive_absolute(dir.path_join("prefabs"))
	var f := FileAccess.open(path, FileAccess.WRITE)
	if f != null:
		f.store_string(text)
		f.close()


## The in-game selector's picture of a prefab: its plan (PrefabPreview) as `<project>/prefabs/thumbs/<id>_v<version>.png`, 128 px, made once per version.
func _thumb_file(it: Dictionary) -> String:
	var dir := project_dir().path_join("prefabs/thumbs")
	var path := dir.path_join("%s_v%d.png" % [str(it["id"]), int(it["version"])])
	if not FileAccess.file_exists(path):
		DirAccess.make_dir_recursive_absolute(dir)
		PrefabPreview.image(it, 128).save_png(path)
	return path


## A copy of the library prefab `id` at a world point (the in-game place tool; see PrefabOps.place).
func place_by_id(id: String, pos: Vector3, yaw: float) -> String:
	var item: Dictionary = {}
	for it: Dictionary in lib.shown():
		if it["id"] == id:
			item = it
			break
	if item.is_empty():
		_fail("There is no prefab %s in this project's library." % id)
		return ""
	var w := Vector2(pos.x, pos.z)
	var parent := Placement.parent_for(doc, "prefab", w, "")
	if parent == "":
		_fail(Placement.why("prefab"))
		return ""
	return place(str(item["path"]), w, yaw, parent)


## Many copies of the library prefab `id` in ONE call and ONE undo step (the in-game scatter brush). `items` = [{"pos": [x, y, z], "yaw": deg}]
## (world). Returns the new copies' ids ([] with last_error): one prefab.py process for all of them (place-many), not one per copy.
func place_many_by_id(id: String, items: Array) -> Array:
	var item: Dictionary = {}
	for it: Dictionary in lib.shown():
		if it["id"] == id:
			item = it
			break
	if item.is_empty():
		_fail("There is no prefab %s in this project's library." % id)
		return []
	if project_dir() == "":
		_fail("Save the project first: a prefab copy needs the project's folder.")
		return []
	var rows: Array = []
	var used: Dictionary = {}
	var first_parent := ""
	for raw: Dictionary in items:
		var p: Array = raw["pos"]
		var w := Vector2(float(p[0]), float(p[2]))
		var parent := Placement.parent_for(doc, "prefab", w, "")
		if parent == "":
			_fail(Placement.why("prefab"))
			continue
		var layer := doc.layer_of(parent)
		var base := Placement.ident(str(item["id"]))
		var nm := Placement.unique_name(doc, layer, base)
		var n := 2
		while used.has(nm):  # the batch's earlier copies are not in the document yet
			nm = "%s_%d" % [base, n]
			n += 1
		used[nm] = true
		var lp := Placement.local_pos(doc, "prefab", parent, w, NAN)
		rows.append({"id": doc.new_id(), "name": nm, "pos": [snappedf(lp.x, 0.001), snappedf(lp.y, 0.001), snappedf(lp.z, 0.001)], "yaw": snappedf(float(raw.get("yaw", 0.0)), 0.001), "parent": parent})
		if first_parent == "":
			first_parent = parent
	if rows.is_empty():
		return []
	DirAccess.make_dir_recursive_absolute("user://prefab_ops")
	var path := ProjectSettings.globalize_path("user://prefab_ops/items.json")
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(JsonOut.dumps(rows))
	f.close()
	var res := PrefabOps.run(["place-many", "--project", project_dir(), "--prefab", ProjectSettings.globalize_path(str(item["path"])), "--items", path])
	if not bool(res.get("ok", false)):
		_fail(str(res.get("error", "place failed")))
		return []
	var cmds: Array = []
	var ids: Array = []
	for r: Dictionary in res["results"]:
		cmds.append(PrefabOps.add_command(r["instance"]))
		for c: Dictionary in r["children"]:
			cmds.append(PrefabOps.add_command(c))
		base[str(r["instance"]["id"])] = {"base": r["base"], "locals": r["locals"]}
		ids.append(str(r["instance"]["id"]))
	doc.execute(Commands.Batch.new(cmds, "Place %d x prefab %s" % [ids.size(), item["name"]], doc.scope_of(first_parent)))
	lib.reload()
	changed.emit()
	return ids


# --- sync ------------------------------------------------------------------------------------------------

## Re-syncs copies with their prefab files (`only` = instance ids, [] = all). `undoable` false (opening) applies without a history step.
## Returns how many copies changed, -1 when the tool failed (last_error).
func sync(only: Array = [], undoable: bool = true) -> int:
	if not _queued.is_empty() or not _new.is_empty():
		_flush()  # the user's last edits become overrides before the parts are recomputed
	var list: Array = PrefabOps.instances(doc) if only.is_empty() else only
	if list.is_empty() or project_dir() == "":
		return 0
	var args: Array = ["sync", "--project", project_dir(), "--entities", PrefabOps.entities_file(doc), "--base"]
	if not only.is_empty():
		args.append_array(["--only", ",".join(PackedStringArray(only))])
	var res := PrefabOps.run(args)
	if not bool(res.get("ok", false)):
		_fail(str(res.get("error", "sync failed")))
		return -1
	var by_scope: Dictionary = {}
	var n := 0
	for iid: String in res.get("instances", {}):
		if not doc.has_entity(iid):
			continue
		var rep: Dictionary = res["instances"][iid]
		base[iid] = {"base": rep.get("base", {}), "locals": rep.get("locals", {})}
		var e: Entity = doc.get_entity(iid)
		var parts_differ: bool = not (rep["added"] as Array).is_empty() or not (rep["removed"] as Array).is_empty() or not (rep["changed"] as Array).is_empty()
		if not parts_differ and int(e.props.get("version", 0)) == int(rep["version"]) and str(e.props.get("uid", "")) == str(rep["uid"]):
			continue
		n += 1
		var cmd := PrefabOps.apply_command(iid, rep)
		var scope := doc.scope_of(iid)
		if not by_scope.has(scope):
			by_scope[scope] = []
		by_scope[scope].append(cmd)
	for scope: String in by_scope:
		var cmds: Array = by_scope[scope]
		if not undoable:
			for c: Command in cmds:
				c.do(doc)
			doc.dirty = true
		elif cmds.size() == 1:
			doc.execute(cmds[0])
		else:
			doc.execute(Commands.Batch.new(cmds, "Update %d prefab copies" % cmds.size(), scope))
	if n > 0:
		changed.emit()
	return n


# --- the user's edits become overrides -----------------------------------------------------------------------

## A copy appeared that nobody placed here (Ctrl+V, Ctrl+D): its parts are the clipboard's copies; one sync gives it its base values (and puts its
## parts right if the prefab changed meanwhile). Not an undo step: undoing the paste removes the copy with whatever parts it has.
func _on_added(id: String) -> void:
	if PrefabCommands.busy > 0:
		return
	if PrefabOps.is_instance(doc, id) and not base.has(id):
		_new[id] = true
		if not _scheduled:
			_scheduled = true
			_flush.call_deferred()
		return
	_on_part(id)


func _on_part(id: String) -> void:
	if PrefabCommands.busy > 0 or base.is_empty():
		return
	var inst := ""
	if doc.has_entity(id):
		inst = PrefabOps.instance_of(doc, id)
	else:
		for k: String in base:
			if (base[k]["locals"] as Dictionary).has(id):
				inst = k
				break
	if inst == "" or not base.has(inst):
		return
	_queued[inst] = true
	if not _scheduled:
		_scheduled = true
		_flush.call_deferred()


func _flush() -> void:
	_scheduled = false
	var q := _queued.keys()
	_queued.clear()
	var fresh := _new.keys().filter(func(i: String) -> bool: return doc.has_entity(i) and not base.has(i))
	_new.clear()
	for inst: String in q:
		harvest(inst)
	if not fresh.is_empty():
		sync(fresh, false)


## The copy's overrides = what its parts differ in from the prefab alone (a part that is gone = removed). Written raw: it follows the parts, so
## undo / redo of the user's edit needs no step of its own. Not while the copy is being edited (Edit prefab).
func harvest(inst: String) -> void:
	if not doc.has_entity(inst) or not base.has(inst):
		base.erase(inst)
		return
	var e: Entity = doc.get_entity(inst)
	if bool(e.props.get("editing", false)):
		return
	var info: Dictionary = base[inst]
	var ov: Dictionary = {}
	for pid: String in info["base"]:
		var local: String = info["locals"][pid]
		if not doc.has_entity(pid):
			ov[local] = {"removed": true}
			continue
		var part: Entity = doc.get_entity(pid)
		var want: Dictionary = info["base"][pid]
		var d: Dictionary = {}
		for k: String in part.props:
			var v: Variant = Placement.plain(part.props[k])
			if not want.has(k) or not _same(v, want[k]):
				d[k] = v
		for k: String in want:
			if not part.props.has(k):
				d[k] = {"__unset": true}
		if not d.is_empty():
			ov[local] = d
	var old: Variant = e.props.get("overrides", {})
	if not _same(old, ov):
		PrefabCommands.busy += 1
		doc.set_prop_raw(inst, "overrides", ov if not ov.is_empty() else Absent.instance)
		PrefabCommands.busy -= 1
		doc.dirty = true
		changed.emit()


static func _same(a: Variant, b: Variant) -> bool:
	if (a is int or a is float) and (b is int or b is float):
		return is_equal_approx(float(a), float(b))
	if a is Array and b is Array:
		if (a as Array).size() != (b as Array).size():
			return false
		for i in (a as Array).size():
			if not _same(a[i], b[i]):
				return false
		return true
	if a is Dictionary and b is Dictionary:
		if (a as Dictionary).size() != (b as Dictionary).size():
			return false
		for k in a:
			if not (b as Dictionary).has(k) or not _same(a[k], b[k]):
				return false
		return true
	return typeof(a) == typeof(b) and a == b


## How many parts of the copy differ from its prefab (what the Inspector says).
func override_count(inst: String) -> int:
	var ov: Variant = doc.get_entity(inst).props.get("overrides", {})
	return (ov as Dictionary).size() if ov is Dictionary else 0


## Puts a copy's parts back to the prefab's values (one part: its local id; "" = all). One undo step.
func reset_overrides(inst: String, local: String = "") -> bool:
	if not doc.has_entity(inst):
		return false
	var ov: Dictionary = (doc.get_entity(inst).props.get("overrides", {}) as Dictionary).duplicate(true)
	if local == "":
		ov = {}
	else:
		ov.erase(local)
	doc.begin_interaction("Reset prefab changes")
	doc.execute(Commands.SetProperty.new(inst, "overrides", ov if not ov.is_empty() else Absent.instance))
	sync([inst])  # the parts still carry the changed values: the sync finds them different from what the smaller overrides say and puts them back
	doc.end_interaction()
	changed.emit()
	return true


# --- save / place ------------------------------------------------------------------------------------------

## Saves the entities (ids: the selected roots) as a prefab file in the project's folder or My library. Returns prefab.py's answer.
func save_selection(ids: Array, p_name: String, to_user: bool = false, category: String = "My prefabs") -> Dictionary:
	var dir := lib.save_dir(to_user)
	DirAccess.make_dir_recursive_absolute(dir)
	var res := PrefabOps.run(["save", "--project", project_dir(), "--entities", PrefabOps.entities_file(doc), "--ids", ",".join(PackedStringArray(ids)), "--name", p_name,
		"--category", category, "--to", ProjectSettings.globalize_path(dir)])  # --project: the models / textures the parts use travel with the prefab
	if bool(res.get("ok", false)):
		lib.reload()
		changed.emit()
	else:
		last_error = str(res.get("error", ""))
	return res


## Places a copy of the prefab file at world point `w` (one undo step). Returns the instance id, "" with last_error.
func place(file: String, w: Vector2, yaw: float, parent: String) -> String:
	var dir := project_dir()
	if dir == "":
		_fail("Save the project first: a prefab copy needs the project's folder.")
		return ""
	var item := PrefabLibrary.read_item(file)
	if item.is_empty():
		_fail("%s is not a prefab file." % file.get_file())
		return ""
	var iid := doc.new_id()
	var layer := doc.layer_of(parent)
	var nm := Placement.unique_name(doc, layer, Placement.ident(str(item["id"])))
	var lp := Placement.local_pos(doc, "prefab", parent, w, NAN)
	var res := PrefabOps.run(["place", "--project", dir, "--prefab", ProjectSettings.globalize_path(file), "--instance-id", iid, "--name", nm,
		"--pos", "%.3f" % lp.x, "%.3f" % lp.y, "%.3f" % lp.z, "--yaw", "%.3f" % yaw, "--parent", parent])
	if not bool(res.get("ok", false)):
		_fail(str(res.get("error", "place failed")))
		return ""
	var cmds: Array = [PrefabOps.add_command(res["instance"])]
	for r: Dictionary in res["children"]:
		cmds.append(PrefabOps.add_command(r))
	base[iid] = {"base": res["base"], "locals": res["locals"]}
	doc.execute(Commands.Batch.new(cmds, "Place prefab %s" % item["name"], doc.scope_of(parent)))
	lib.reload()
	changed.emit()
	return iid


# --- copy operations -------------------------------------------------------------------------------------------

func unpack(inst: String) -> bool:
	if not PrefabOps.is_instance(doc, inst):
		return _fail("That is not a prefab copy.")
	if not _queued.is_empty() or not _new.is_empty():
		_flush()
	var nested: Array = doc.descendants_of(inst).filter(func(i: String) -> bool: return doc.get_entity(i).kind == "prefab")
	doc.begin_interaction("Unpack prefab")
	doc.execute(PrefabCommands.Unpack.new(inst))
	base.erase(inst)
	if not nested.is_empty():
		sync(nested)  # a nested copy is a copy of its own now: its parts get their own ids
	doc.end_interaction()
	changed.emit()
	return true


## Is a newer version of the copy's prefab in the library? {} or the library item.
func update_offer(inst: String) -> Dictionary:
	var e: Entity = doc.get_entity(inst)
	if e == null or e.kind != "prefab":
		return {}
	return lib.newer_for(str(e.props.get("uid", "")), int(e.props.get("version", 1)))


## Copies the library's newer version into the project and brings every copy of the prefab to it (one undo step). Returns {added, removed, changed} counts.
func update(inst: String) -> Dictionary:
	var offer := update_offer(inst)
	if offer.is_empty():
		_fail("There is no newer version of this prefab in your library.")
		return {}
	var res := PrefabOps.run(["install", "--project", project_dir(), "--prefab", ProjectSettings.globalize_path(str(offer["path"]))])
	if not bool(res.get("ok", false)):
		_fail(str(res.get("error", "update failed")))
		return {}
	var pid := str(doc.get_entity(inst).props.get("prefab", ""))
	doc.begin_interaction("Update prefab")
	var n := sync(copies_of(pid))
	doc.end_interaction()
	lib.reload()
	return {"copies": n, "version": int(offer["version"])}


func copies_of(prefab_id: String) -> Array:
	return PrefabOps.instances(doc).filter(func(i: String) -> bool: return str(doc.get_entity(i).props.get("prefab", "")) == prefab_id)


func is_editing(inst: String) -> bool:
	return doc.has_entity(inst) and bool(doc.get_entity(inst).props.get("editing", false))


## Edit prefab: this copy's parts become editable (its own changes are dropped first, so what is edited is the prefab). Done saves them as
## the next version for every copy; Cancel puts them back.
func begin_edit(inst: String) -> bool:
	if not PrefabOps.is_instance(doc, inst):
		return _fail("That is not a prefab copy.")
	doc.begin_interaction("Edit prefab")
	if override_count(inst) > 0:
		reset_overrides(inst)
	doc.execute(Commands.SetProperty.new(inst, "editing", true, false))
	doc.end_interaction()
	changed.emit()
	return true


func finish_edit(inst: String) -> Dictionary:
	if not is_editing(inst):
		_fail("This copy is not being edited.")
		return {}
	var dir := project_dir()
	var res := PrefabOps.run(["capture", "--project", dir, "--entities", PrefabOps.entities_file(doc), "--instance", inst, "--to",
		dir.path_join("prefabs")])
	if not bool(res.get("ok", false)):
		_fail(str(res.get("error", "could not save the prefab")))
		return {}
	var pid := str(doc.get_entity(inst).props.get("prefab", ""))
	doc.begin_interaction("Finish editing prefab")
	doc.execute(Commands.SetProperty.new(inst, "editing", Absent.instance, false))
	sync(copies_of(pid))
	doc.end_interaction()
	lib.reload()
	changed.emit()
	return res


func cancel_edit(inst: String) -> bool:
	if not is_editing(inst):
		return false
	doc.begin_interaction("Cancel editing prefab")
	doc.execute(Commands.SetProperty.new(inst, "editing", Absent.instance, false))
	_resync_parts(inst)
	doc.end_interaction()
	changed.emit()
	return true


## The copy's parts exactly as the prefab file says (the edit session is thrown away): a sync that also replaces what the user moved.
func _resync_parts(inst: String) -> void:
	var res := PrefabOps.run(["sync", "--project", project_dir(), "--entities", _file_without_parts(inst), "--only", inst, "--base"])
	if not bool(res.get("ok", false)):
		_fail(str(res.get("error", "")))
		return
	var rep: Dictionary = res["instances"].get(inst, {})
	if rep.is_empty():
		return
	base[inst] = {"base": rep.get("base", {}), "locals": rep.get("locals", {})}
	doc.execute(PrefabOps.apply_command(inst, _full_replace(inst, rep)))


## An entities file in which the copy's parts are missing, so the sync reports every part as added; only the parts of the copy are dropped.
func _file_without_parts(inst: String) -> String:
	var all := {}
	var parts := {}
	for id: String in doc.descendants_of(inst):
		if doc.get_entity(id).extra.has("prefab_local"):
			parts[id] = true
	for lid: String in doc.ids_of_kind("layer"):
		all[lid] = JC3ProjLoader.layer_entities(doc, lid).filter(func(r: Dictionary) -> bool: return not parts.has(r["id"]))
	DirAccess.make_dir_recursive_absolute("user://prefab_ops")
	var path := ProjectSettings.globalize_path("user://prefab_ops/entities_clean.json")
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(JsonOut.dumps(all))
	f.close()
	return path


## Turns a report in which every part is "added" into one that replaces the parts the document has now.
func _full_replace(inst: String, rep: Dictionary) -> Dictionary:
	var out := rep.duplicate()
	var added: Array = []
	var changed_parts: Array = []
	for r: Dictionary in rep.get("added", []):
		if doc.has_entity(r["id"]):
			changed_parts.append(r)
		else:
			added.append(r)
	var gone: Array = []
	var keep := {}
	for r: Dictionary in rep.get("added", []):
		keep[r["id"]] = true
	for id: String in doc.descendants_of(inst):
		if doc.get_entity(id).extra.has("prefab_local") and not keep.has(id):
			gone.append(id)
	out["added"] = added
	out["changed"] = changed_parts
	out["removed"] = gone
	return out


# --- sharing --------------------------------------------------------------------------------------------------------

## Writes the prefab files (library item paths) to `dst`: one .prefab.json, or a pack (.jc3prefabs: the prefabs + the models and textures they use, a
## version and a checksum per file) for several or for one that has files of its own. `pack` = {name, version, author, notes} (all optional).
## Returns prefab.py's answer ({path: the file written, count, files, bytes, pack}).
func export_files(paths: Array, dst: String, pack: Dictionary = {}) -> Dictionary:
	var args: Array = ["export", "--to", dst]
	for p: String in paths:
		args.append_array(["--prefab", ProjectSettings.globalize_path(p)])
	if not pack.is_empty():
		args.append_array(["--name", str(pack.get("name", "")), "--pack-version", str(int(pack.get("version", 1))), "--author", str(pack.get("author", "")),
			"--notes", str(pack.get("notes", ""))])
	var res := PrefabOps.run(args)
	if not bool(res.get("ok", false)):
		last_error = str(res.get("error", ""))
	return res


## What a pack file holds, nothing installed: {pack: {id, name, version, author, notes} | null, prefabs: [{id, name, version, files}]}.
func pack_info(src: String) -> Dictionary:
	var res := PrefabOps.run(["pack-info", "--from", src])
	if not bool(res.get("ok", false)):
		last_error = str(res.get("error", ""))
	return res


## Imports a .prefab.json, a pack (.jc3prefabs) or a plain .zip into the project's prefabs or My library. Returns prefab.py's answer
## ({results: [{file, ok, action, id, name, version, files}], pack: {name, version, action: new|updated|same|older, from_version} | null}).
func import_file(src: String, to_user: bool) -> Dictionary:
	var dir := lib.save_dir(to_user)
	DirAccess.make_dir_recursive_absolute(dir)
	var res := PrefabOps.run(["import", "--from", src, "--to", ProjectSettings.globalize_path(dir)])
	if bool(res.get("ok", false)):
		lib.reload()
		changed.emit()
	else:
		last_error = str(res.get("error", ""))
	return res


func delete_item(it: Dictionary) -> bool:
	if it.is_empty() or bool(it.get("builtin", false)):
		return _fail("A built-in prefab cannot be deleted.")
	if it["source"] == "Project" and not copies_of(str(it["id"])).is_empty():
		return _fail("%d copies in this project still use it: unpack or delete them first." % copies_of(str(it["id"])).size())
	var ok := lib.delete(it)
	changed.emit()
	return ok
