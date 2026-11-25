class_name Sculpt3dSection
extends VBoxContainer
## S3D-E: the 3D sculpt of an island layer in the Inspector (the layer's own block, a section provider, docs/editor-architecture.md §12.5): how much
## is sculpted, where (Show on the map), and the two commands that act on it (Clear in a region, Bake now: the same actions as the game bar's ▾ and
## the Game menu). Empty state: what to do next. Looks the GameOverlay up in the tree (a section builder is a static function); without a map
## (a bare panel, a pop-out) there is no block.

var doc: Document
var id := ""
var svc: LiveSculpt3d
var overlay: GameOverlay
var line: Label
var show_btn: Button
var clear_btn: Button
var bake_btn: Button
var _panel: Control


static func build(panel: Control, p_doc: Document, p_id: String) -> Control:
	var e: Entity = p_doc.get_entity(p_id)
	if e == null or not Placement.is_island(p_doc, p_id):
		return null
	var ov := _overlay(panel)
	if ov == null or ov.sculpt3d == null:
		return null
	var s := Sculpt3dSection.new()
	s.doc = p_doc
	s.id = p_id
	s.svc = ov.sculpt3d
	s.overlay = ov
	s._panel = panel
	s.setup()
	return s


static func _overlay(panel: Control) -> GameOverlay:
	if panel == null or not panel.is_inside_tree():
		return null
	var found := panel.get_tree().root.find_children("*", "GameOverlay", true, false)
	return found[0] if not found.is_empty() else null


func setup() -> void:
	name = "sculpt3d_section"
	add_theme_constant_override("separation", 4)
	var title := Label.new()
	title.text = "3D sculpt"
	title.theme_type_variation = "HeaderLabel"
	add_child(title)
	line = Label.new()
	line.theme_type_variation = "DimLabel"
	line.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	line.custom_minimum_size.x = 120
	add_child(line)
	var row := HFlowContainer.new()  # (the three buttons wrap in a narrow dock: no horizontal scroll)
	add_child(row)
	show_btn = _button(row, "Show on the map", "frame_selection", "Centre the map on the sculpted area of this layer", func() -> void: _show())
	clear_btn = _button(row, "Clear in region...", "delete", "Drag a rectangle on the map: every 3D sculpt stroke that touches it is taken out, whole (one undo step)",
		func() -> void: _act("sculpt3d.clear_region"))
	bake_btn = _button(row, "Bake now", "build", "Build the 3D sculpt into the terrain files now", func() -> void: _act("sculpt3d.bake_now"))
	svc.changed.connect(refresh)
	tree_exiting.connect(func() -> void:
		if svc.changed.is_connected(refresh):
			svc.changed.disconnect(refresh))
	refresh()


func _button(row: Container, text: String, icon: String, tip: String, cb: Callable) -> Button:
	var b := Button.new()
	b.text = text
	b.icon = EditorIcons.icon(icon, EditorIcons.SIZE_SMALL)
	b.theme_type_variation = "FlatButton"
	b.tooltip_text = tip
	b.pressed.connect(cb)
	row.add_child(b)
	return b


func _act(action: String) -> void:
	if _ctx() != null:
		_ctx().actions.run(action)


func _ctx() -> EditorContext:
	return svc.ctx if svc != null else null


func _show() -> void:
	var st: Sculpt3dStore = doc.sculpt3d.get(id)
	if st != null and overlay != null and overlay.view != null and overlay.view.has_method("focus_rect"):
		overlay.view.focus_rect(st.bounds().grow(40.0))


## The layer's line and the buttons' state (re-read when the log changes).
func refresh() -> void:
	var st: Sculpt3dStore = doc.sculpt3d.get(id)
	if st == null or st.is_empty():
		line.text = "No 3D sculpt in this layer yet. Start the game with ▶ Play, turn on 3D sculpt in the toolbar and drag on the terrain: tunnels, caves and overhangs appear here as an outlined area."
	else:
		var bi := st.bricks_info()
		line.text = "%d stroke%s · %s · %s%s" % [st.count(), "" if st.count() == 1 else "s", Sculpt3dLayer._area(st.area_m2()),
			"not saved yet" if st.unsaved() else "saved", " · baked cache %s" % _size(int(bi["bytes"])) if bi["exists"] and not st.unsaved() else ""]
		if st.bad_lines > 0:
			line.text += "\nstrokes.jsonl has %d unreadable line%s: Save drops them; until then a Build refuses the 3D sculpt." % [st.bad_lines, "" if st.bad_lines == 1 else "s"]
		if st.recovered > 0:
			line.text += "\nRecovered from the last session (it did not end cleanly): Save to keep it."
	var has := st != null and not st.is_empty()
	DialogReason.set_greyed(show_btn, "" if has else "Nothing sculpted in this layer yet")
	var ctx := _ctx()
	DialogReason.set_greyed(clear_btn, "" if has else "Nothing sculpted in this layer yet")
	var b := ctx.actions.available("sculpt3d.bake_now") if ctx != null else {"ok": false, "reason": ""}
	DialogReason.set_greyed(bake_btn, "" if b.get("ok", false) else str(b.get("reason", "")))


static func _size(b: int) -> String:
	return "%.1f MB" % (b / 1048576.0) if b >= 1048576 else "%.0f KB" % maxf(b / 1024.0, 1.0)
