class_name EarthImportDialog
extends ConfirmationDialog
## File > Import Earth data... (W5, docs/work-plans/europe-next.md blocker 2): fills the project's island layer with the generated Earth data
## (regions, countries, restart points, cities) without a command line. Left: what to import (regions, each city). Right: the plan's diff against
## the project AS IT IS NOW, unsaved edits included (EarthImport asks tools/editor/earth_import.py). Import applies the plan as ONE undo step; nothing is
## written to disk until Save. Re-import is safe by construction and the dialog says so: only entities marked as imported are replaced or removed, the
## project's own entities are counted and never touched. Planning runs off the main thread (a Europe plan reads 1.2 MB of sources).

signal imported(summary: Dictionary)

var ctx: EditorContext
var project_path := Callable()  ## () -> the project folder ("" = a stub project)
var layer := ""
var info: Dictionary = {}
var source: Dictionary = {}  ## the chosen profile's row of info.sources
var plan: Dictionary = {}  ## the last finished plan {ok, summary, entities, error}
var regions_check: CheckBox
var city_checks: Dictionary = {}  ## city key -> CheckBox
var roads_check: CheckBox  ## the road network (RD-6); null when the data has none
var prune_check: CheckBox
var profile_pick: OptionButton
var table: Tree
var headline: Label
var notes_box: VBoxContainer
var status: Label
var _left: VBoxContainer
var _right: VBoxContainer
var _choices: VBoxContainer
var _empty: VBoxContainer
var _thread: Thread
var _again := false
static var _remembered: Dictionary = {}  ## "<project>|<profile>" -> the last ticks {regions, cities: {key: bool}, roads, prune, roads_file}: Undo, then "do it again", finds them as they were
var _roads_dialog: FileDialog
var _roads_error: Label
var _async := true  ## false in headless suites: plan_now() answers at once


func setup(p_ctx: EditorContext, p_project_path: Callable) -> void:
	ctx = p_ctx
	project_path = p_project_path
	name = "earth_import"
	title = "Import Earth data"
	ok_button_text = "Import"
	min_size = EditorTheme.dialog_px(Vector2i(860, 480), get_tree().root if is_inside_tree() else null)  # (in the tree already: screen pixels)
	wrap_controls = true  # the window grows to its content when the interface scale makes the content larger than the planned size
	var cols := HBoxContainer.new()
	cols.name = "Columns"
	cols.add_theme_constant_override("separation", 20)
	add_child(cols)
	_left = VBoxContainer.new()
	_left.name = "Choices"
	_left.custom_minimum_size.x = 380
	cols.add_child(_left)
	_right = VBoxContainer.new()
	_right.name = "Plan"
	_right.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	cols.add_child(_right)
	_build_left()
	_build_right()
	confirmed.connect(_on_confirmed)
	canceled.connect(_stop_thread)
	visibility_changed.connect(func() -> void:
		if not visible:
			_stop_thread())


func _label(text: String, variation := "") -> Label:
	var l := Label.new()
	l.text = text
	if variation != "":
		l.theme_type_variation = variation
	l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	l.custom_minimum_size.x = 340
	return l


func _build_left() -> void:
	_left.add_child(_label("Fills this project's map with the generated Earth data. Only things marked as imported are ever replaced; "
		+ "everything you made yourself stays.", "DimLabel"))
	var row := HBoxContainer.new()
	var dl := Label.new()
	dl.text = "Data"
	row.add_child(dl)
	profile_pick = OptionButton.new()
	profile_pick.name = "profile"
	profile_pick.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	profile_pick.tooltip_text = "The generated data that was made for this project's world window (build/earth/<name>)"
	profile_pick.item_selected.connect(func(_i: int) -> void:
		_choose_profile()
		request_plan())
	row.add_child(profile_pick)
	_left.add_child(row)
	_choices = VBoxContainer.new()
	_choices.name = "ChoiceList"
	_left.add_child(_choices)
	_empty = VBoxContainer.new()
	_empty.name = "Empty"
	_left.add_child(_empty)


func _build_right() -> void:
	var h := Label.new()
	h.text = "What will change"
	h.theme_type_variation = "SectionHeader"
	_right.add_child(h)
	headline = _label("")
	_right.add_child(headline)
	table = Tree.new()
	table.name = "Table"
	table.columns = 5
	table.column_titles_visible = true
	table.hide_root = true
	table.select_mode = Tree.SELECT_ROW
	table.custom_minimum_size = Vector2(440, 230)
	table.size_flags_vertical = Control.SIZE_EXPAND_FILL
	for i in 5:
		table.set_column_title(i, ["", "Added", "Replaced", "Same", "Removed"][i])
		table.set_column_expand(i, i == 0)
		table.set_column_custom_minimum_width(i, 0 if i == 0 else 72)
		table.set_column_title_alignment(i, HORIZONTAL_ALIGNMENT_LEFT if i == 0 else HORIZONTAL_ALIGNMENT_RIGHT)
	_right.add_child(table)
	notes_box = VBoxContainer.new()
	notes_box.name = "Notes"
	_right.add_child(notes_box)
	status = _label("", "SmallLabel")
	status.name = "Status"
	_right.add_child(status)


# --- opening ----------------------------------------------------------------------------------------

## Reads what fits the project's world and shows the dialog. Returns false (and says why) when there is nothing to import into.
func open() -> bool:
	var why := unavailable(ctx.doc)
	if why != "":
		ctx.messages.post(Messages.WARNING, why)
		return false
	layer = EarthImport.target_layer(ctx.doc)
	var path: String = project_path.call()
	info = EarthImport.info(path) if path != "" else {"error": "Save the project first."}
	_fill()
	if is_inside_tree():
		popup_centered(EditorTheme.dialog_px(fit_size(get_tree().root.size), get_tree().root))
	request_plan()
	return true


static func fit_size(win: Vector2i) -> Vector2i:
	return Vector2i(clampi(win.x - 80, 860, 1100), clampi(win.y - 80, 520, 640))


## "" when an import can start now, else why not (the action's tooltip).
static func unavailable(doc: Document) -> String:
	if doc.frozen:
		return "This project is read-only (frozen): save a copy to import into."
	if EarthImport.target_layer(doc) == "":
		return "The project has no island layer to import into."
	if WorldBounds.of_doc(doc).is_vanilla():
		return "This project is on the vanilla world, which has no Earth data: make an Earth project (File > New Earth project...)."
	return ""


func _clear(box: Control) -> void:
	for c in box.get_children():
		box.remove_child(c)
		c.queue_free()


func _fill() -> void:
	_clear(_choices)
	_clear(_empty)
	city_checks.clear()
	profile_pick.clear()
	source = {}
	plan = {}
	var rows: Array = info.get("sources", [])
	profile_pick.get_parent().visible = rows.size() > 1
	if info.has("error") or rows.is_empty():
		_choices.visible = false
		_empty.visible = true
		_empty.add_child(_label(str(info["error"]) if info.has("error") else
			"There is no generated Earth data for this project's world window. Earth data is made when the Earth project is created.", ""))
		var b := Button.new()
		b.text = "New Earth project..."
		b.tooltip_text = "File > New Earth project...: pick a window (World, Europe or your own) and generate it"
		DialogReason.set_greyed(b, "" if ctx.actions != null and ctx.actions.available("file.new_earth")["ok"] == true else (
			str(ctx.actions.available("file.new_earth")["reason"]) if ctx.actions != null else "Not available here"))
		b.pressed.connect(func() -> void:
			hide()
			ctx.actions.run("file.new_earth"))
		_empty.add_child(b)
		_show_plan({})
		DialogReason.set_ok(self, "No Earth data to import for this world.")
		return
	_choices.visible = true
	_empty.visible = false
	for r: Dictionary in rows:
		profile_pick.add_item(str(r["profile"]))
	profile_pick.selected = 0
	_choose_profile()


func _choose_profile() -> void:
	_clear(_choices)
	city_checks.clear()
	var rows: Array = info.get("sources", [])
	if profile_pick.selected < 0 or profile_pick.selected >= rows.size():
		return
	source = rows[profile_pick.selected]
	var have := EarthImport.imported(ctx.doc, layer)
	var reg = source.get("regions")
	if reg is Dictionary:
		_choices.add_child(_header("Regions and countries"))
		regions_check = CheckBox.new()
		regions_check.name = "regions"
		regions_check.text = "%d regions, %d countries, %d restart points" % [int(reg["regions"]), int(reg["provinces"]), int(reg["restart_points"])]
		regions_check.button_pressed = true
		regions_check.tooltip_text = "The generated regions, their countries (provinces) with borders and names in 11 languages, and a restart point in each country"
		regions_check.toggled.connect(func(_on: bool) -> void: request_plan())
		_choices.add_child(regions_check)
		_choices.add_child(_label(("Already in the project: %d imported entities, they are refreshed." % int(have["regions"])) if int(have["regions"]) > 0
			else "Not in the project yet. The placeholder region of the Europe look is replaced.", "DimLabel"))
	else:
		regions_check = null
	var cap = source.get("capitals")
	if cap is Dictionary:
		_choices.add_child(_header("Cities"))
		for c: Dictionary in cap["cities"]:
			var cb := CheckBox.new()
			cb.name = "city_" + str(c["key"])
			var has := (have["cities"] as Array).has(str(c["key"]))
			cb.text = "%s  (%d buildings, %d chaos objects)" % [c["name"], int(c["buildings"]), int(c["chaos"])]
			cb.button_pressed = has
			cb.tooltip_text = ("In the project: ticked cities are refreshed, an unticked one is removed again." if has
				else "Tick to import this city: a settlement you can liberate, its buildings and chaos objects, a restart point.")
			cb.toggled.connect(func(_on: bool) -> void: request_plan())
			if not layer_rect().has_point(Vector2(float(c["x"]), float(c["z"]))):  # a custom area (File > New Earth project): the city lies outside the layer
				cb.disabled = true
				cb.button_pressed = false
				cb.text += "  outside this project's area"
				cb.tooltip_text = "This city is not inside the project's cells (%s). Make a project that covers it." % ", ".join(PackedStringArray(ProjectMenu.cells_of(ctx.doc)))
			_choices.add_child(cb)
			city_checks[str(c["key"])] = cb
	var rd = source.get("roads")
	roads_check = null
	if not (rd is Dictionary):
		_roads_missing_row()
		rd = source.get("roads")  # a file picked earlier in this session makes the box
	if rd is Dictionary:
		_choices.add_child(_header("Roads"))
		roads_check = CheckBox.new()
		roads_check.name = "roads"
		roads_check.text = "%d roads, %s km" % [int(rd["roads"]), str(rd["km"])]
		roads_check.button_pressed = int(have["roads"]) > 0
		roads_check.tooltip_text = "The generated road network (highways joined at junctions, a ring road at each city). A re-import replaces the generated roads only; roads you drew stay."
		roads_check.toggled.connect(func(_on: bool) -> void: request_plan())
		_choices.add_child(roads_check)
		_choices.add_child(_label(("Already in the project: %d imported roads, they are refreshed." % int(have["roads"])) if int(have["roads"]) > 0
			else "Not in the project yet. Roads you draw yourself are never touched.", "DimLabel"))
	prune_check = CheckBox.new()
	prune_check.name = "prune"
	prune_check.text = "Remove imported things the data no longer has"
	prune_check.button_pressed = true
	prune_check.tooltip_text = "On: a re-import after the data changed also removes imported entities that are gone from it. Your own entities are never removed."
	prune_check.toggled.connect(func(_on: bool) -> void: request_plan())
	_choices.add_child(prune_check)
	_choices.add_child(_label("Ctrl+Z undoes the whole import. Nothing is saved until you Save.", "DimLabel"))
	_restore()


## The world rectangle the target layer covers (its origin and terrain.cells x 4096 m).
func layer_rect() -> Rect2:
	var p: Dictionary = ctx.doc.get_entity(layer).props
	var cs: Array = p["terrain"].get("cells", [1, 1]) if p.get("terrain") is Dictionary else [1, 1]
	return Rect2(ctx.doc.world_pos(layer), Vector2(float(cs[0]), float(cs[1])) * WorldBounds.CELL)


func _header(text: String) -> Label:
	var h := Label.new()
	h.text = text
	h.theme_type_variation = "SectionHeader"
	return h


# --- choices and planning ---------------------------------------------------------------------------------

## The planner's options for the current ticks.
func options() -> Dictionary:
	var cities: Array = []
	for k: String in city_checks:
		if (city_checks[k] as CheckBox).button_pressed:
			cities.append(k)
	var o := {"cities": cities, "prune": prune_check == null or prune_check.button_pressed, "placeholders": true, "regions": "", "capitals": "", "roads": ""}
	if source.get("roads") is Dictionary and roads_check != null and roads_check.button_pressed:
		o["roads"] = source["roads"]["path"]
	if source.get("regions") is Dictionary and regions_check != null and regions_check.button_pressed:
		o["regions"] = source["regions"]["path"]
	if source.get("capitals") is Dictionary and (not cities.is_empty() or not (EarthImport.imported(ctx.doc, layer)["cities"] as Array).is_empty()):
		o["capitals"] = source["capitals"]["path"]  # unticking every city of an imported set removes them: the capitals source stays in the plan
	return o


func request_plan() -> void:
	if source.is_empty():
		return
	_remember()
	DialogReason.set_ok(self, "Working out what the import would change...", true)
	var o := options()
	if str(o["regions"]) == "" and str(o["capitals"]) == "" and str(o["roads"]) == "":
		_show_plan({"ok": false, "summary": {}, "entities": [], "none": true})
		return
	status.text = "Planning..."
	if not _async or not is_inside_tree():
		plan_now()
		return
	if _thread != null:
		_again = true  # a plan is running; plan once more when it ends
		return
	var path: String = project_path.call()
	var mem := EarthImport.prepare(ctx.doc, layer)
	if mem == "":
		_show_plan({"ok": false, "error": "cannot write the plan's input below build/earth_dialog"})
		return
	var opts := o
	_thread = Thread.new()
	_thread.start(func() -> void:
		var res := EarthImport.run_plan(path, layer, mem, opts)
		_plan_ready.call_deferred(res))


func _plan_ready(res: Dictionary) -> void:
	if _thread != null:
		_thread.wait_to_finish()
		_thread = null
	if _again:
		_again = false
		request_plan()
		return
	_show_plan(res)


func _stop_thread() -> void:
	_again = false
	if _thread != null:
		_thread.wait_to_finish()
		_thread = null


## Plans on this thread and shows the result (suites, and a dialog that is not in a window).
func plan_now() -> Dictionary:
	var o := options()
	if str(o["regions"]) == "" and str(o["capitals"]) == "" and str(o["roads"]) == "":
		var none := {"ok": false, "summary": {}, "entities": [], "none": true}
		_show_plan(none)
		return none
	var res := EarthImport.plan(project_path.call(), ctx.doc, layer, o)
	_show_plan(res)
	return res


func _show_plan(res: Dictionary) -> void:
	plan = res
	table.clear()
	_clear(notes_box)
	var s: Dictionary = res.get("summary", {})
	if res.has("error") and str(res["error"]) != "":
		headline.text = "The plan could not be made."
		_note(str(res["error"]), "error")
		status.text = ""
		DialogReason.set_ok(self, "The plan could not be made: see the note above.")
		return
	if bool(res.get("none", false)):
		headline.text = "Nothing is ticked. Tick the regions or a city to see what an import would do."
		status.text = ""
		DialogReason.set_ok(self, "Tick something to import.", true)
		return
	headline.text = EarthImport.headline(s)
	var root := table.create_item()
	for r: Array in EarthImport.table(s):
		var it := table.create_item(root)
		for i in 5:
			it.set_text(i, str(r[i]) if i == 0 or int(r[i]) > 0 else "-")
			if i > 0:
				it.set_text_alignment(i, HORIZONTAL_ALIGNMENT_RIGHT)
		if r[0] == "Total":
			for i in 5:
				it.set_custom_color(i, EditorTheme.color("text"))
	for n: Dictionary in EarthImport.notes(s):
		_note(str(n["text"]), str(n["level"]))
	status.text = ""
	var t: Dictionary = s.get("total", {})
	var changes: bool = bool(s.get("changed_anything", false))
	if bool(res.get("ok", false)) and changes:
		DialogReason.set_ok(self, "")
	else:
		DialogReason.set_ok(self, "Nothing to change: the project already has this." if bool(res.get("ok", false)) else "Fix the problem above first.")
	if int(t.get("changed", 0)) > 0:
		status.text = "%d imported entities differ from the data and are replaced (this includes edits you made to imported entities)." % int(t["changed"])


func _note(text: String, level: String) -> void:
	var l := _label(("ⓧ " if level == "error" else "⚠ " if level == "warn" else "") + text, "DimLabel" if level == "dim" else "")
	if level == "error":
		l.add_theme_color_override("font_color", EditorTheme.color("error"))
	elif level == "warn":
		l.add_theme_color_override("font_color", EditorTheme.color("warn"))
	notes_box.add_child(l)


# --- import -----------------------------------------------------------------------------------------------

func _on_confirmed() -> void:
	if not is_inside_tree() or plan.get("entities") == null:
		do_import()
		return
	var n := (plan.get("entities", []) as Array).size()  # a big import (710 things with the roads) stops the editor for seconds: a card first
	var job := ctx.messages.begin_job("Importing Earth data", {"output": false, "step": "%d things in the layer: the editor stops for a moment" % n})
	await get_tree().process_frame
	await get_tree().process_frame
	do_import(false)
	ctx.messages.end_job(job, Messages.SUCCESS, _done_text, {"action": {"label": "Undo", "action": "edit.undo"}})


## Applies the shown plan to the document (one undo step). Returns the command, or null when there was nothing to do.
var _done_text := ""


func do_import(post := true) -> EarthImportCommand:
	if not bool(plan.get("ok", false)):
		return null
	_remember()
	var s: Dictionary = plan["summary"]
	var cmd := EarthImport.apply(ctx.doc, layer, plan["entities"])
	if cmd == null:
		return null
	var t: Dictionary = s["total"]
	_done_text = "Imported %d, replaced %d, removed %d. Save to keep (Ctrl+Z undoes)." % [
		int(t["added"]), int(t["changed"]), int(t["removed"]) + (s.get("placeholders_removed", []) as Array).size()]  # short: the status bar cuts at about 80 characters
	if post:
		ctx.messages.post(Messages.SUCCESS, _done_text, {"action": {"label": "Undo", "action": "edit.undo"}})
	imported.emit(s)
	return cmd


# --- the ticks are remembered; the roads file can be picked ----------------------------------------------------

func _key() -> String:
	return "%s|%s" % [str(project_path.call()), str(source.get("profile", ""))]


## The ticks as they are now, kept for the next time the dialog opens in this session (Undo of an import must not make "do it again" start from nothing).
func _remember() -> void:
	if source.is_empty():
		return
	var m: Dictionary = _remembered.get(_key(), {})
	if regions_check != null:
		m["regions"] = regions_check.button_pressed
	var cities := {}
	for k: String in city_checks:
		cities[k] = (city_checks[k] as CheckBox).button_pressed
	m["cities"] = cities
	if roads_check != null:
		m["roads"] = roads_check.button_pressed
		m["roads_file"] = str((source.get("roads") as Dictionary).get("path", ""))
	if prune_check != null:
		m["prune"] = prune_check.button_pressed
	_remembered[_key()] = m


func _restore() -> void:
	var m: Dictionary = _remembered.get(_key(), {})
	if not m.is_empty():
		if regions_check != null and m.has("regions"):
			regions_check.set_pressed_no_signal(bool(m["regions"]))
		for k: String in city_checks:
			var cb := city_checks[k] as CheckBox
			if (m.get("cities", {}) as Dictionary).has(k) and not cb.disabled:
				cb.set_pressed_no_signal(bool(m["cities"][k]))
		if roads_check != null and m.has("roads"):
			roads_check.set_pressed_no_signal(bool(m["roads"]))
		if prune_check != null and m.has("prune"):
			prune_check.set_pressed_no_signal(bool(m["prune"]))
	for c in _choices.get_children():
		if c is CheckBox:
			_style(c)


## An unticked box is a dark square on a dark panel: give every choice a visible frame.
func _style(cb: CheckBox) -> void:
	for st: String in ["normal", "hover", "pressed", "hover_pressed", "disabled"]:
		cb.add_theme_stylebox_override(st, EditorTheme.box(EditorTheme.color("panel"), EditorTheme.color("border"), 4, 6.0, 3.0))


## No road file for this world: say so, with the reason and the way to pick one (the developer variable JC3_EARTH_ROOT is not a user's way).
func _roads_missing_row() -> void:
	var m: Dictionary = _remembered.get(_key(), {})
	var f := str(m.get("roads_file", ""))
	if f != "" and FileAccess.file_exists(f):  # picked earlier in this session
		var r := EarthImport.roads_info(str(project_path.call()), f)
		if bool(r.get("ok", false)):
			source["roads"] = r
			return
	_choices.add_child(_header("Roads"))
	var cb := CheckBox.new()
	cb.name = "roads_missing"
	cb.text = "No road data for this world yet"
	cb.disabled = true
	cb.tooltip_text = "The road network is made by tools/re/earth_roads.py as build/earth/%s/roads.json. It is not there yet." % str(source.get("profile", "<name>"))
	_choices.add_child(cb)
	_choices.add_child(_label("The road network is not made yet. If you have a roads file for this world, choose it here.", "DimLabel"))
	var b := Button.new()
	b.name = "choose_roads"
	b.text = "Choose a roads file..."
	b.tooltip_text = "A roads.json made by tools/re/earth_roads.py for this project's world window"
	b.pressed.connect(_pick_roads)
	_choices.add_child(b)
	_roads_error = _label("", "SmallLabel")
	_roads_error.name = "roads_error"
	_roads_error.add_theme_color_override("font_color", EditorTheme.color("error"))
	_choices.add_child(_roads_error)


func _pick_roads() -> void:
	if _roads_dialog == null:
		_roads_dialog = FileDialog.new()
		_roads_dialog.file_mode = FileDialog.FILE_MODE_OPEN_FILE
		_roads_dialog.access = FileDialog.ACCESS_FILESYSTEM
		_roads_dialog.filters = PackedStringArray(["*.json ; Road network"])
		_roads_dialog.file_selected.connect(use_roads_file)
		add_child(_roads_dialog)
	_roads_dialog.popup_centered(EditorTheme.dialog_px(Vector2i(760, 480), get_tree().root))


## Takes the roads of a file the user picked: it must be roads made for this project's world. True when the Roads box now exists.
func use_roads_file(path: String) -> bool:
	var r := EarthImport.roads_info(str(project_path.call()), path)
	if not bool(r.get("ok", false)):
		if _roads_error != null and is_instance_valid(_roads_error):
			_roads_error.text = str(r.get("error", "The file cannot be used."))
		return false
	source["roads"] = r
	var m: Dictionary = _remembered.get(_key(), {})
	m["roads"] = true
	m["roads_file"] = path
	_remembered[_key()] = m
	_choose_profile()
	request_plan()
	return true
