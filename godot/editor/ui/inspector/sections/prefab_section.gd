class_name PrefabSection
extends VBoxContainer
## S3D-F: the Inspector block of a prefab copy and of its parts (a section provider, docs/editor-architecture.md §12.5).
## Copy: which prefab and version, how many parts differ from it, and the buttons Edit prefab / Update / Reset / Unpack (the same actions as the
## Edit menu). Part: "Part of prefab X (copy Y)" with Select the copy and Reset this part. Needs the service (ctx.prefabs) and the actions node
## (found in the tree: a section builder is static); without them the block is not shown.

var doc: Document
var id := ""
var svc: PrefabService
var actions: PrefabActions
var line: Label
var buttons: Dictionary = {}


## The kinds whose entities can be a prefab's parts (tools/editor/prefab.py ALLOWED) and the copy itself.
const KINDS := ["prefab", "building", "prop", "light", "static", "plant", "decal", "ao_volume", "effect", "speaker", "occluder", "cover_point", "group",
	"parked_vehicle", "people_spot"]


static func build(panel: Control, p_doc: Document, p_id: String) -> Control:
	var e: Entity = p_doc.get_entity(p_id)
	if e == null or not (e.kind == "prefab" or e.extra.has("prefab_local")):
		return null
	var found := _actions_of(panel)
	if found == null:
		return null
	var s := PrefabSection.new()
	s.doc = p_doc
	s.id = p_id
	s.svc = found.svc
	s.actions = found
	s.setup()
	return s


static func _actions_of(panel: Control) -> PrefabActions:
	if panel == null or not panel.is_inside_tree():
		return null
	var found := panel.get_tree().root.find_children("prefab_actions", "PrefabActions", true, false)
	return found[0] if not found.is_empty() else null


func setup() -> void:
	name = "prefab_section"
	add_theme_constant_override("separation", 4)
	var title := Label.new()
	title.text = "Prefab"
	title.theme_type_variation = "HeaderLabel"
	add_child(title)
	line = Label.new()
	line.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	line.custom_minimum_size.x = 200
	line.theme_type_variation = "DimLabel"
	add_child(line)
	var row := HFlowContainer.new()
	add_child(row)
	var is_copy := PrefabOps.is_instance(doc, id) or doc.get_entity(id).kind == "prefab"
	if is_copy:
		buttons["edit"] = _button(row, "Edit prefab", "edit.edit_prefab")
		buttons["finish"] = _button(row, "Finish editing", "edit.finish_prefab")
		buttons["cancel"] = _button(row, "Cancel", "edit.cancel_prefab")
		buttons["update"] = _button(row, "Update", "edit.update_prefab")
		buttons["reset"] = _button(row, "Reset changes", "edit.reset_prefab")
		buttons["unpack"] = _button(row, "Unpack", "edit.unpack_prefab")
	else:
		buttons["select"] = Button.new()
		(buttons["select"] as Button).text = "Select the copy"
		(buttons["select"] as Button).tooltip_text = "Select the prefab copy this part belongs to"
		(buttons["select"] as Button).pressed.connect(func() -> void:
			var inst := PrefabOps.instance_of(doc, id)
			if inst != "":
				actions.ctx.selection.set_single(inst))
		row.add_child(buttons["select"])
		buttons["reset_part"] = Button.new()
		(buttons["reset_part"] as Button).text = "Reset this part"
		(buttons["reset_part"] as Button).tooltip_text = "Put this part back to what the prefab says"
		(buttons["reset_part"] as Button).pressed.connect(func() -> void:
			var inst := PrefabOps.instance_of(doc, id)
			if inst != "":
				svc.reset_overrides(inst, str(doc.get_entity(id).extra.get("prefab_local", ""))))
		row.add_child(buttons["reset_part"])
	refresh()


func _button(row: Control, text: String, action: String) -> Button:
	var b := Button.new()
	b.text = text
	b.name = action
	b.pressed.connect(func() -> void: actions.ctx.actions.run(action))
	row.add_child(b)
	return b


func refresh() -> void:
	if doc == null or not doc.has_entity(id):
		return
	var e: Entity = doc.get_entity(id)
	if buttons.has("edit"):
		var n := svc.override_count(id)
		var offer := svc.update_offer(id)
		var t := "Copy of prefab %s, version %d." % [str(e.props.get("prefab", "")), int(e.props.get("version", 1))]
		if svc.is_editing(id):
			t = "Editing prefab %s: change its parts, then Finish editing (every copy follows)." % str(e.props.get("prefab", ""))
		elif n > 0:
			t += " %d part%s changed on this copy only." % [n, "" if n == 1 else "s"]
		if not offer.is_empty():
			t += " Version %d is in your library: Update." % int(offer["version"])
		line.text = t
		for k: String in ["edit", "finish", "cancel", "update", "reset", "unpack"]:
			var act: String = {"edit": "edit.edit_prefab", "finish": "edit.finish_prefab", "cancel": "edit.cancel_prefab", "update": "edit.update_prefab",
				"reset": "edit.reset_prefab", "unpack": "edit.unpack_prefab"}[k]
			var av: Dictionary = actions.ctx.actions.available(act)
			DialogReason.set_greyed(buttons[k], "" if av["ok"] else str(av["reason"]))
			if k in ["finish", "cancel"]:
				(buttons[k] as Button).visible = svc.is_editing(id)
			elif k == "edit":
				(buttons[k] as Button).visible = not svc.is_editing(id)
	else:
		var inst := PrefabOps.instance_of(doc, id)
		var copy_name := str(doc.get_entity(inst).props.get("name", "")) if inst != "" else ""
		var local := str(e.extra.get("prefab_local", ""))
		var ov: Variant = doc.get_entity(inst).props.get("overrides", {}) if inst != "" else {}
		var changed_here: bool = ov is Dictionary and (ov as Dictionary).has(local)
		line.text = "Part “%s” of the prefab copy %s.%s" % [local, copy_name, " Changed on this copy only." if changed_here else " It follows the prefab."]
		(buttons["reset_part"] as Button).visible = changed_here
