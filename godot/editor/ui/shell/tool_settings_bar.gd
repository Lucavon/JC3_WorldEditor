class_name ToolSettingsBar
extends PanelContainer
## UI-3 bar: the collapsed form of the Tool panel (docs/work-plans/ui-redesign.md §4.6 / §5.1). It exists only while the mode panel is
## collapsed (the rail): then it shows the active tool's descriptors marked `bar` (or given a priority by the SetRef's `bar` override), the
## tool's own values first (sorted by that priority), each as a compact PropEditor (label inside the slider: "Size 83 m"), in an
## OverflowBar; a last "⋯ n more" opens the panel again. Same descriptors, same sources as the Tool panel: nothing is configured twice,
## and the panel and the bar follow each other through the sources' `changed`. Knows no tool: it renders `property_sets()`.

const ITEM_W := 140.0  ## a compact item's width (each one also fits at 120 px: the §5.8 rule, tested)
const PICK_W := 26.0  ## the eyedropper next to a `pick` item

var shell: Shell
var tools  ## the map's ToolManager (ctx.tools)
var bar: OverflowBar
var tool: MapTool
var editors: Dictionary = {}  ## "set_id/name" -> PropEditor (tests)
var more_btn: Button
var _links: Array = []  ## [[source, Callable]] connected to `changed` (dropped on rebuild)


func setup(p_shell: Shell, p_tools) -> void:
	shell = p_shell
	tools = p_tools
	name = "tool_settings_bar"
	theme_type_variation = "HeaderPanel"
	bar = OverflowBar.new()
	bar.name = "settings"
	bar.actions = shell.ctx.actions
	bar.custom_minimum_size.y = 28
	add_child(bar)
	tools.tool_changed.connect(func(_id: String) -> void: _bind(tools.active))
	shell.mode_panel_toggled.connect(func(_c: bool) -> void: _sync())
	_bind(tools.active)


## Shown only while the mode panel is collapsed and the tool has something for the bar.
func _sync() -> void:
	visible = shell.is_mode_panel_collapsed() and not editors.is_empty()


func _bind(t: MapTool) -> void:
	if tool != null and is_instance_valid(tool) and tool.sets_changed.is_connected(rebuild):
		tool.sets_changed.disconnect(rebuild)
	tool = t
	if tool != null and not tool.sets_changed.is_connected(rebuild):
		tool.sets_changed.connect(rebuild)
	rebuild()


## The descriptors the bar shows for `refs` (SetRefs): [{ref, src, def (label override applied), prio}] sorted by priority (stable).
static func bar_items(refs: Array) -> Array:
	var out: Array = []
	for ref: Dictionary in refs:
		var src: PropertySource = ref.get("set")
		if src == null:
			continue
		var hide: Array = ref.get("hide", [])
		var labels: Dictionary = ref.get("labels", {})
		var prios: Dictionary = ref.get("bar", {})
		for d: Dictionary in src.schema():
			var n: String = d["name"]
			var prio := int(prios.get(n, d.get("bar", 0)))
			if prio <= 0 or hide.has(n) or d.get("hidden", false):
				continue
			var dd := d.duplicate()
			if labels.has(n):
				dd["label"] = labels[n]
			out.append({"ref": ref, "src": src, "def": dd, "prio": prio, "order": out.size()})
	out.sort_custom(func(a: Dictionary, b: Dictionary) -> bool: return a["prio"] < b["prio"] or (a["prio"] == b["prio"] and a["order"] < b["order"]))
	return out


## The number of rows of `refs` the bar leaves to the panel.
static func panel_only_count(refs: Array) -> int:
	var n := 0
	for ref: Dictionary in refs:
		var src: PropertySource = ref.get("set")
		if src == null:
			continue
		for d: Dictionary in src.schema():
			if not (ref.get("hide", []) as Array).has(d["name"]) and not d.get("hidden", false):
				n += 1
	return n - bar_items(refs).size()


func rebuild() -> void:
	for l: Array in _links:
		if is_instance_valid(l[0]) and (l[0] as PropertySource).changed.is_connected(l[1]):
			(l[0] as PropertySource).changed.disconnect(l[1])
	_links = []
	for c in bar.get_children():
		bar.remove_child(c)
		c.queue_free()
	editors = {}
	if tool == null:
		_sync()
		return
	var refs: Array = tool.property_sets()
	var prio := 0
	for it: Dictionary in bar_items(refs):
		var src: PropertySource = it["src"]
		var d: Dictionary = it["def"]
		var ed := PropEditor.new(d, not src.is_document(), true)
		ed.custom_minimum_size.x = ITEM_W + (PICK_W if d.has("pick") else 0.0)
		ed.tooltip_text = "%s: %s" % [Schemas.label_of(d), d.get("tooltip", "")] if str(d.get("tooltip", "")) != "" else Schemas.label_of(d)
		ed.set_meta("menu_text", Schemas.label_of(d))
		var nm: String = d["name"]
		ed.edited.connect(func(v) -> void:
			if not src.is_document():
				src.apply(nm, v))
		ed.pick_requested.connect(func() -> void: tool.begin_pick(src, nm))
		prio += 1
		bar.add_item(ed, prio)
		editors[_key(src, nm)] = ed
		_show_value(src, d, ed)
		ed.visible = show_if_ok(src, d)
		var cb := func(names: Array) -> void:
			ed.visible = show_if_ok(src, d)  # another value may decide whether this one applies (show_if)
			if names.is_empty() or names.has(nm):
				_show_value(src, d, ed)
		src.changed.connect(cb)
		_links.append([src, cb])
	if not editors.is_empty():
		var rest := panel_only_count(refs)
		more_btn = Button.new()
		more_btn.theme_type_variation = "FlatButton"
		more_btn.text = "⋯ %d more" % rest if rest > 0 else "⋯"
		more_btn.tooltip_text = "Open the Tool panel with all the settings of %s (T)" % tool.title()
		more_btn.pressed.connect(func() -> void: shell.set_mode_panel_collapsed(false))
		bar.add_spacer()
		bar.add_item(more_btn, 1, "view.mode_panel")
	_sync()


## Does the descriptor's `show_if` hold for the source's values now? (no show_if = always; the same rule as the PropertyPanel)
static func show_if_ok(src: PropertySource, d: Dictionary) -> bool:
	var cond = d.get("show_if")
	if not (cond is Dictionary):
		return true
	for k: String in cond:
		var v = src.get_value(k)
		var want = cond[k]
		var ok := false
		for w in (want if want is Array else [want]):
			ok = ok or str(v) == str(w)
		if not ok:
			return false
	return true


func _key(src: PropertySource, n: String) -> String:
	return "%s/%s" % [(src as ToolProps).id if src is ToolProps else src.title(), n]


func _show_value(src: PropertySource, d: Dictionary, ed: PropEditor) -> void:
	var v = src.get_value(d["name"])
	if v is Absent:
		ed.set_value(Schemas.default_value(d))
		ed.set_dimmed(true)
	else:
		ed.set_dimmed(false)
		ed.set_value(v)


## The editor of `name` in the set with this id ("brush.terrain", "flatten"); null = not in the bar.
func editor_of(set_id: String, n: String) -> PropEditor:
	return editors.get("%s/%s" % [set_id, n])
