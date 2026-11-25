class_name PrefabActions
extends Node
## The actions of the prefab system (S3D-F; docs/ui-guidelines.md §2): every command is an action with a menu item, the Assets page and the
## Inspector block only call them. Dialogs live here (save, import, export, delete). The service does the work (core/prefabs/prefab_service.gd).
##   edit.save_prefab     Save selection as prefab...          file.import_prefab   Import prefab or library...
##   edit.edit_prefab     Edit prefab                          file.export_prefab   Export prefab...
##                                                             file.export_library  Export prefab library...
##   edit.finish_prefab   Finish editing prefab                edit.delete_prefab   Delete prefab (library item)
##   edit.cancel_prefab   Cancel editing prefab                edit.update_prefab   Update prefab copy
##   edit.unpack_prefab   Unpack prefab                        edit.reset_prefab    Reset this copy's changes

var ctx: EditorContext
var svc: PrefabService
var browser: PrefabBrowser
var save_dialog: PrefabSaveDialog
var import_dialog: FileDialog
var export_dialog: FileDialog
var pack_dialog: PrefabPackDialog
var pack_file_dialog: FileDialog
var delete_dialog: ConfirmationDialog
var _export_items: Array = []
var _delete_item: Dictionary = {}


func setup(p_ctx: EditorContext, p_svc: PrefabService, shell, p_browser: PrefabBrowser) -> void:
	ctx = p_ctx
	svc = p_svc
	browser = p_browser
	name = "prefab_actions"
	save_dialog = PrefabSaveDialog.new()
	save_dialog.confirmed.connect(_do_save)
	add_child(save_dialog)
	import_dialog = FileDialog.new()
	import_dialog.title = "Import prefab or library"
	import_dialog.file_mode = FileDialog.FILE_MODE_OPEN_FILES
	import_dialog.access = FileDialog.ACCESS_FILESYSTEM
	import_dialog.filters = PackedStringArray(["*.jc3prefabs, *.prefab.json, *.zip ; Prefab files and libraries"])
	import_dialog.files_selected.connect(_do_import)
	add_child(import_dialog)
	export_dialog = FileDialog.new()
	export_dialog.title = "Export prefab"
	export_dialog.file_mode = FileDialog.FILE_MODE_SAVE_FILE
	export_dialog.access = FileDialog.ACCESS_FILESYSTEM
	export_dialog.filters = PackedStringArray(["*.prefab.json ; Prefab file", "*.jc3prefabs ; Prefab library (with its models and textures)"])
	export_dialog.file_selected.connect(_do_export)
	add_child(export_dialog)
	pack_dialog = PrefabPackDialog.new()
	pack_dialog.confirmed.connect(_pack_choose_file)
	add_child(pack_dialog)
	pack_file_dialog = FileDialog.new()
	pack_file_dialog.title = "Export prefab library"
	pack_file_dialog.file_mode = FileDialog.FILE_MODE_SAVE_FILE
	pack_file_dialog.access = FileDialog.ACCESS_FILESYSTEM
	pack_file_dialog.filters = PackedStringArray(["*.jc3prefabs ; Prefab library"])
	pack_file_dialog.file_selected.connect(_do_export_pack)
	add_child(pack_file_dialog)
	delete_dialog = ConfirmationDialog.new()
	delete_dialog.title = "Delete prefab"
	delete_dialog.ok_button_text = "Delete"
	delete_dialog.confirmed.connect(_do_delete)
	add_child(delete_dialog)
	_bind(shell, "edit.save_prefab", "Save selection as prefab...", "Edit", _save_open, {
		"tooltip": "Keep the selected things (a house with its lamps and signs) as a prefab you can place again and again, in this project or any other",
		"keywords": ["prefab", "template", "blueprint", "save", "group", "reuse"], "available": _reason_save})
	_bind(shell, "edit.edit_prefab", "Edit prefab", "Edit", _edit, {
		"tooltip": "Change the prefab itself: move, add and remove its parts, then Finish: every copy follows. This copy's own changes are dropped first",
		"keywords": ["prefab", "edit", "change"], "available": _reason_edit})
	_bind(shell, "edit.finish_prefab", "Finish editing prefab", "Edit", _finish, {
		"tooltip": "Save the edited parts as the prefab's next version; every copy in this project follows",
		"keywords": ["prefab", "done", "save"], "available": _reason_finish})
	_bind(shell, "edit.cancel_prefab", "Cancel editing prefab", "Edit", _cancel, {
		"tooltip": "Throw the edit away: the parts go back to what the prefab says", "keywords": ["prefab", "cancel"], "available": _reason_finish})
	_bind(shell, "edit.unpack_prefab", "Unpack prefab", "Edit", _unpack, {
		"tooltip": "Turn this copy into plain objects in a group: they no longer follow the prefab", "keywords": ["prefab", "unpack", "break link"],
		"available": _reason_instance})
	_bind(shell, "edit.reset_prefab", "Reset this copy's changes", "Edit", _reset, {
		"tooltip": "Put every part of this copy back to what the prefab says (undoes what you moved or changed on this copy)", "keywords": ["prefab", "reset", "revert"],
		"available": _reason_reset})
	_bind(shell, "edit.update_prefab", "Update prefab copy", "Edit", _update, {
		"tooltip": "A newer version of this prefab is in your library: bring every copy in this project to it (your changes to parts stay)",
		"keywords": ["prefab", "update", "version"], "available": _reason_update})
	_bind(shell, "file.import_prefab", "Import prefab or library...", "File", _import_open, {
		"tooltip": "Add a prefab file (.prefab.json) or a whole library (.jc3prefabs: prefabs with the models and textures they use) to My library so you can place it in any project",
		"keywords": ["prefab", "import", "share", "open", "library", "pack", "jc3prefabs"]})
	_bind(shell, "file.export_prefab", "Export prefab...", "File", _export_open, {
		"tooltip": "Save the picked prefab as a file to give to someone (a .prefab.json, or a .jc3prefabs when it brings its own models or textures; they import it)",
		"keywords": ["prefab", "export", "share", "send"], "available": _reason_export})
	_bind(shell, "file.export_library", "Export prefab library...", "File", _pack_open, {
		"tooltip": "Pack several of your prefabs, with the models and textures they use, into one .jc3prefabs file with a name and a version to give to others",
		"keywords": ["prefab", "export", "share", "library", "pack", "send", "version"], "available": _reason_pack})
	_bind(shell, "edit.delete_prefab", "Delete prefab", "Edit", _delete_open, {
		"tooltip": "Remove the picked prefab from the library (copies already placed stay)", "keywords": ["prefab", "delete", "remove"], "available": _reason_delete})


func _bind(shell, id: String, label: String, menu: String, cb: Callable, opts: Dictionary) -> void:
	var o := opts.duplicate()
	o["label"] = label
	shell.bind_action(id, cb, o)
	shell.add_action_item(menu, label, id)


# --- what is selected ------------------------------------------------------------------------------------

## The copy the selection is (or is part of); "" when none.
func selected_instance() -> String:
	var id := ctx.selection.primary
	if id == "" or not ctx.doc.has_entity(id):
		return ""
	if PrefabOps.is_instance(ctx.doc, id):
		return id
	return PrefabOps.instance_of(ctx.doc, id)


func _roots() -> Array:
	return ctx.selection.roots(ctx.doc).filter(func(i: String) -> bool: return ctx.doc.get_entity(i).kind != "layer")


func _reason_save() -> String:
	return "" if not _roots().is_empty() else "Select what should become the prefab first (click it on the map, Shift+click to add more)"


func _reason_instance() -> String:
	return "" if selected_instance() != "" else "Select a prefab copy (or one of its parts) first"


func _reason_edit() -> String:
	var r := _reason_instance()
	if r != "":
		return r
	return "This copy is already being edited" if svc.is_editing(selected_instance()) else ""


func _reason_finish() -> String:
	var i := selected_instance()
	if i == "":
		return "Select the prefab copy that is being edited"
	return "" if svc.is_editing(i) else "This copy is not being edited (Edit > Edit prefab starts it)"


func _reason_reset() -> String:
	var i := selected_instance()
	if i == "":
		return "Select a prefab copy (or one of its parts) first"
	return "" if svc.override_count(i) > 0 else "This copy has no changes of its own"


func _reason_update() -> String:
	var i := selected_instance()
	if i == "":
		return "Select a prefab copy (or one of its parts) first"
	return "" if not svc.update_offer(i).is_empty() else "This copy is up to date (no newer version in your library)"


func _reason_export() -> String:
	return "" if not _export_candidates().is_empty() else "Pick a prefab in the Assets first (or select a copy of it)"


func _reason_pack() -> String:
	return "" if not _pack_candidates().is_empty() else "Save a prefab first (Edit > Save selection as prefab...): the library holds none of your own yet"


func _pack_candidates() -> Array:
	return svc.lib.shown().filter(func(it: Dictionary) -> bool: return not bool(it.get("builtin", false)))


func _reason_delete() -> String:
	var it := browser.selected_item()
	if it.is_empty():
		return "Pick a prefab in the Assets first"
	return "Built-in prefabs stay" if bool(it.get("builtin", false)) else ""


func _export_candidates() -> Array:
	var it := browser.selected_item()
	if not it.is_empty():
		return [it]
	var i := selected_instance()
	if i != "":
		var c := svc.lib.project_copy(str(ctx.doc.get_entity(i).props.get("prefab", "")))
		if not c.is_empty():
			return [c]
	return []


# --- handlers --------------------------------------------------------------------------------------------

func _say(level: int, text: String) -> void:
	ctx.messages.post(level, text)


func _save_open() -> void:
	var roots := _roots()
	var suggestion := ""
	if roots.size() == 1:
		suggestion = str(ctx.doc.get_entity(roots[0]).props.get("name", "")).replace("_", " ").capitalize()
	save_dialog.open_for(roots.size(), suggestion)


func _do_save() -> void:
	var res := svc.save_selection(_roots(), save_dialog.prefab_name(), save_dialog.to_user(), save_dialog.prefab_category())
	if not bool(res.get("ok", false)):
		_say(Messages.ERROR, "Could not save the prefab: %s" % svc.last_error)
		return
	var msg := "Saved prefab %s (%d parts). Place it from Assets > Prefab." % [save_dialog.prefab_name(), int(res.get("entries", 0))]
	for w: String in res.get("warnings", []):
		msg += " " + w + "."
	_say(Messages.SUCCESS if (res.get("warnings", []) as Array).is_empty() else Messages.WARNING, msg)


func _edit() -> void:
	var i := selected_instance()
	if svc.begin_edit(i):
		_say(Messages.INFO, "Editing prefab %s: change its parts, then Edit > Finish editing prefab (every copy follows)." % str(ctx.doc.get_entity(i).props.get("prefab", "")))


func _finish() -> void:
	var res := svc.finish_edit(selected_instance())
	if res.is_empty():
		_say(Messages.ERROR, "Could not finish: %s" % svc.last_error)
		return
	var d: Dictionary = res.get("diff", {})
	_say(Messages.SUCCESS, "Prefab %s is now version %d: %d parts added, %d removed, %d changed. Every copy follows." % [res["id"], int(res["version"]),
		(d.get("added", []) as Array).size(), (d.get("removed", []) as Array).size(), (d.get("changed", []) as Array).size()])


func _cancel() -> void:
	if svc.cancel_edit(selected_instance()):
		_say(Messages.INFO, "Edit cancelled: the parts are the prefab's again.")


func _unpack() -> void:
	if svc.unpack(selected_instance()):
		_say(Messages.INFO, "Unpacked: the parts are plain objects in a group now (Ctrl+Z undoes it).")


func _reset() -> void:
	svc.reset_overrides(selected_instance())
	_say(Messages.INFO, "This copy is the prefab again.")


func _update() -> void:
	var res := svc.update(selected_instance())
	if res.is_empty():
		_say(Messages.ERROR, svc.last_error)
		return
	_say(Messages.SUCCESS, "Updated to version %d (%d copies changed)." % [int(res["version"]), int(res["copies"])])


func _import_open() -> void:
	import_dialog.popup_centered_ratio(0.6)


func _do_import(paths: PackedStringArray) -> void:
	var failed: Array = []
	for p: String in paths:
		var res := svc.import_file(p, true)
		if not bool(res.get("ok", false)):
			failed.append("%s: %s" % [p.get_file(), svc.last_error])
			continue
		var counts := {"copied": 0, "replaced": 0, "same": 0, "kept_newer": 0, "renamed": 0}
		var files := 0
		var made := 0
		for r: Dictionary in res.get("results", []):
			if bool(r.get("ok", false)):
				made += 1
				counts[str(r.get("action", "copied"))] = int(counts.get(str(r.get("action", "copied")), 0)) + 1
				files += int(r.get("files", 0))
			else:
				failed.append("%s: %s" % [str(r.get("file", "")), str(r.get("error", ""))])
		if made > 0:
			_say(Messages.SUCCESS, _import_summary(p, res, counts, files))
	if not failed.is_empty():
		_say(Messages.ERROR, "Could not import: " + "; ".join(PackedStringArray(failed)))


## One line for the import of a file: the pack (name, version, what changed), the prefabs (new / updated / already there / yours is newer), files.
func _import_summary(path: String, res: Dictionary, counts: Dictionary, files: int) -> String:
	var parts: Array = []
	if int(counts["copied"]) > 0:
		parts.append("%d new" % int(counts["copied"]))
	if int(counts["replaced"]) > 0:
		parts.append("%d updated" % int(counts["replaced"]))
	if int(counts["renamed"]) > 0:
		parts.append("%d added under a new name (the id was taken by a different prefab)" % int(counts["renamed"]))
	if int(counts["same"]) > 0:
		parts.append("%d already there" % int(counts["same"]))
	if int(counts["kept_newer"]) > 0:
		parts.append("%d not replaced (yours is newer)" % int(counts["kept_newer"]))
	var what := ", ".join(PackedStringArray(parts)) if not parts.is_empty() else "nothing new"
	var tail := (" Their %d models and textures came along." % files) if files > 0 else ""
	var pack: Variant = res.get("pack")
	if pack is Dictionary:
		var head := "Library \"%s\" version %d" % [str(pack["name"]), int(pack["version"])]
		match str(pack["action"]):
			"updated":
				head += " (you had version %d)" % int(pack["from_version"])
			"same":
				head += " (already imported)"
			"older":
				head += " is older than the version %d you have: your newer prefabs stay" % int(pack["from_version"])
		return "%s: %s.%s They are in My library; place them from Assets > Prefab." % [head, what, tail]
	return "%s: %s.%s" % [path.get_file(), what, tail]


func _export_open() -> void:
	_export_items = _export_candidates()
	var own := (_export_items[0].get("own_models", []) as Array).size() + (_export_items[0].get("own_files", []) as Array).size()
	export_dialog.current_file = "%s%s" % [str(_export_items[0]["id"]), ".jc3prefabs" if own > 0 else ".prefab.json"]
	export_dialog.popup_centered_ratio(0.6)


func _do_export(path: String) -> void:
	var paths: Array = _export_items.map(func(it: Dictionary) -> String: return str(it["path"]))
	var res := svc.export_files(paths, path)
	if bool(res.get("ok", false)):
		_say(Messages.SUCCESS, "Exported to %s. Send the file; they use File > Import prefab or library." % str(res.get("path", path)).get_file())
	else:
		_say(Messages.ERROR, "Could not export: %s" % svc.last_error)


func _delete_open() -> void:
	_delete_item = browser.selected_item()
	delete_dialog.dialog_text = "Delete the prefab \"%s\" from %s?\nCopies already placed stay as they are." % [_delete_item["name"], str(_delete_item["source"]).to_lower()]
	delete_dialog.popup_centered()


func _do_delete() -> void:
	if svc.delete_item(_delete_item):
		_say(Messages.INFO, "Deleted prefab %s." % str(_delete_item["name"]))
	else:
		_say(Messages.WARNING, svc.last_error)


func _pack_open() -> void:
	pack_dialog.open_for(_pack_candidates())


func _pack_choose_file() -> void:
	pack_file_dialog.current_file = "%s.jc3prefabs" % str(pack_dialog.pack()["name"]).to_lower().strip_edges().replace(" ", "_").validate_filename()
	pack_file_dialog.popup_centered_ratio(0.6)


func _do_export_pack(path: String) -> void:
	var paths: Array = pack_dialog.picked().map(func(it: Dictionary) -> String: return str(it["path"]))
	var res := svc.export_files(paths, path, pack_dialog.pack())
	if bool(res.get("ok", false)):
		_say(Messages.SUCCESS, "Library \"%s\" version %d: %d prefabs, %d files (%.1f MB) in %s. Send the file; they use File > Import prefab or library." % [
			str(pack_dialog.pack()["name"]), int(pack_dialog.pack()["version"]), int(res.get("count", 0)), int(res.get("files", 0)),
			float(res.get("bytes", 0)) / 1048576.0, str(res.get("path", path)).get_file()])
	else:
		_say(Messages.ERROR, "Could not export: %s" % svc.last_error)
