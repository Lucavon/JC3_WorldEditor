class_name ProjectList
extends PanelContainer
## PL: File > Projects... (Ctrl+O), and what the editor shows when there is no project to open: every project as a card with a rendered picture
## of its islands, the facts and commands of the selected one beside it. A page of the shell (Shell.add_page): it takes the map's place.
##
## What it lists: project_catalog.gd. The pictures: tools/editor/project_previews.py, started by `runner` (its own, so a build and the
## pictures never wait for each other) whenever the list is read; it draws only the projects that have no picture yet or changed since.
## The commands (`project.*`) act on the selected card; the work is ProjectMenu's, the same as for the open project.

const PAGE := "projects"
const CONTEXT := "projects"  ## the key context of its rows in Shortcuts
const MENU := "@project"  ## the cards' context menu in ShellMenus
const PIC := Vector2(240, 150)
const DETAILS_W := 320.0
const PIC_MIN_H := 680.0  ## a shorter page leaves out the details' big picture (the card has it): the commands fit without scrolling
const STATE_COLORS := {ProjectCatalog.IN_GAME: "ok", ProjectCatalog.OLDER: "warn", ProjectCatalog.OUT: "dim"}
const COMMANDS := [
	["project.open", "open", "Open", "folder", "Open this project in the editor (double-click its card)", ["load", "switch project"]],
	["project.export", "export", "Export map package...", "external",
		"Build this project and save it as one .zip that other players install. It need not be open", ["share", "mod", "zip", "publish", "release"]],
	["project.duplicate", "duplicate", "Duplicate...", "duplicate", "Make a copy of this project under a new name", ["copy", "clone"]],
	["project.show_folder", "folder", "Show in folder", "external", "Show the project's folder in the file manager", ["explorer", "path", "location"]],
	["project.remove_from_game", "remove", "Remove from the game", "game",
		"Take this map out of Just Cause 3. The project stays; Play puts it back in. The game must be closed", ["uninstall", "dropzone", "mod"]],
	["project.delete", "delete", "Delete...", "delete", "Move this project to the Recycle Bin", ["remove project", "trash"]],
]

var bp: BuildPlay
var shell: Shell
var runner: BuildRunner  ## draws the pictures
var projects_dir := ""  ## tests point these two elsewhere; "" = the workspace's projects folder / the game
var game_dir := ""
var trash := func(path: String) -> Error: return OS.move_to_trash(ProjectSettings.globalize_path(path))  ## tests swap it

var entries: Array = []  ## ProjectCatalog.entries as last read
var selected := ""  ## key_of the selected entry
var search: LineEdit
var cards: HFlowContainer
var empty_box: VBoxContainer
var empty_title: Label
var empty_text: Label
var folders_box: VBoxContainer
var details: VBoxContainer
var close_btn: Button
var menu: PopupMenu
var delete_dialog: ConfirmationDialog
var remove_dialog: ConfirmationDialog
var _pictures: Dictionary = {}  # lower-case project folder -> {png} | {error}
var _textures: Dictionary = {}  # png -> ImageTexture
var _again := false  # the list was read again while pictures were being drawn
var _count: Label
var _empty_new: Button
var _empty_clear: Button
var _buttons: Dictionary = {}  # command id -> Button
var _d: Dictionary = {}  # the details' controls by name
var _folder_dialog: FileDialog
var _scroll: ScrollContainer


func setup(p_bp: BuildPlay) -> void:
	bp = p_bp
	shell = bp.ctx.shell
	name = "project_list"
	runner = BuildRunner.new()
	add_child(runner)
	runner.line.connect(_on_picture_line)
	runner.chain_finished.connect(_on_pictures_done)
	bp.runner.chain_finished.connect(func(_jobs: Array, _ok: bool) -> void: refresh.call_deferred())
	_bind_actions()
	_build()
	var keys := bp.ctx.shortcuts
	shell.add_page(PAGE, self, {"title": "the project list", "hints": func() -> String:
		return "Enter open · right-click for more" + (" · %s back to the map" % keys.first_key("project.close_list") if bp.project_path() != "" else "")})
	keys.context_providers.append(func() -> Array: return [CONTEXT] if is_shown() else [])


func is_shown() -> bool:
	return shell.page() == PAGE


## Shows the list, read afresh, with the open project selected.
func show_page() -> void:
	if not is_shown():
		search.text = ""
		selected = ""
		shell.show_centre(PAGE)
	refresh()
	if selected == "" and not entries.is_empty():
		var open := entries.filter(func(e: Dictionary) -> bool: return e["path"] != "" and bp.is_open(e["path"]))
		select(key_of(open[0] if not open.is_empty() else entries[0]))
	_focus_selected.call_deferred()


func close() -> void:
	shell.close_page()
	_textures.clear()
	if bp.map != null and bp.map.is_visible_in_tree():
		bp.map.grab_focus()


func _notification(what: int) -> void:
	if what == NOTIFICATION_APPLICATION_FOCUS_IN and shell != null and is_shown():
		refresh()  # projects may have been moved, copied or deleted outside
	elif what == NOTIFICATION_RESIZED and _d.has("pic"):
		(_d["pic"] as Control).visible = size.y >= PIC_MIN_H


# ---------------------------------------------------------------- the commands

func _bind_actions() -> void:
	var run := {"open": open_selected, "folder": show_folder, "remove": remove_selected, "delete": delete_selected,
		"export": func() -> void: bp.menu_ctl.export_project(entry()["path"]), "duplicate": func() -> void: bp.menu_ctl.duplicate(entry()["path"])}
	for c: Array in COMMANDS:
		shell.bind_action(c[0], run[c[1]], {"label": c[2], "icon": c[3], "tooltip": c[4], "keywords": c[5], "available": why_not.bind(c[1])})
	shell.bind_action("project.add_folder", ask_folder, {"label": "Add a folder to the list...", "icon": "add",
		"tooltip": "Also list the projects of another folder. Nothing is moved or copied", "keywords": ["projects folder", "library", "location"]})
	shell.bind_action("project.close_list", close, {"label": "Back to the map", "icon": "close", "tooltip": "Close the project list",
		"available": func() -> String:
			if not is_shown():
				return "The project list is not open"
			return "" if bp.project_path() != "" else "Open or make a project first"})


## "" or why the command does not work on the selected card.
func why_not(what: String) -> String:
	if not is_shown():
		return "Pick a project in File > Projects... first"
	var e := entry()
	if e.is_empty():
		return "Pick a project first"
	if e["path"] == "" and what != "remove":
		return "The list has no project of this map, only the map in the game"
	match what:
		"open":
			return e["refused"] if e["broken"] else ""
		"export", "duplicate":
			if e["refused"] != "":
				return e["refused"]
		"folder":
			return ""
		"remove":
			if e["state"] == ProjectCatalog.OUT:
				return "It is not in the game"
		"delete":
			if bp.is_open(e["path"]):
				return "This is the project you have open: open another one first"
	return "Wait for the running command to finish" if bp.chain_running() else ""


func open_selected() -> void:
	if bp.is_open(entry()["path"]):
		close()
	else:
		bp.request_open(entry()["path"])


func show_folder() -> void:
	OS.shell_show_in_file_manager(ProjectSettings.globalize_path(entry()["path"]))


func remove_selected() -> void:
	var e := entry()
	if e["path"] != "":
		bp.menu_ctl.remove_from_game([e["mod"]])
		return
	remove_dialog.dialog_text = ("There is no project of %s on the list, only the map in the game.\n\nRemove it from the game? "
		+ "Without its project the editor cannot put it back.") % e["name"]
	remove_dialog.popup_centered()


func delete_selected() -> void:
	var e := entry()
	delete_dialog.dialog_text = "Move %s to the Recycle Bin? You can get it back from there.\n\n%s%s" % [e["name"], e["path"],
		"" if e["state"] == ProjectCatalog.OUT else "\n\nThe map stays in the game. To take it out too, use Remove from the game first."]
	delete_dialog.popup_centered()


func _delete_confirmed() -> void:
	var e := entry()
	if e.is_empty() or why_not("delete") != "" or not ProjectCatalog.is_project(e["path"]):
		return
	var err: Error = trash.call(e["path"])
	if err != OK or ProjectCatalog.is_project(e["path"]):
		bp.ctx.messages.post(Messages.ERROR, "Could not move %s to the Recycle Bin (is a file of it open in another program?)" % e["name"])
	else:
		bp.ctx.messages.post(Messages.SUCCESS, "Moved %s to the Recycle Bin" % e["name"])
	refresh()


func ask_folder() -> void:
	if not is_shown():
		show_page()
	if _folder_dialog == null:
		_folder_dialog = FileDialog.new()
		_folder_dialog.file_mode = FileDialog.FILE_MODE_OPEN_DIR
		_folder_dialog.access = FileDialog.ACCESS_FILESYSTEM
		_folder_dialog.title = "Add a folder with projects in it"
		_folder_dialog.size = Vector2i(760, 480)
		_folder_dialog.dir_selected.connect(add_folder)
		add_child(_folder_dialog)
		_folder_dialog.current_dir = _projects_dir().get_base_dir()
	_folder_dialog.popup_centered()


func add_folder(dir: String) -> void:
	var why := ProjectCatalog.add_folder(dir, _projects_dir())
	if why != "":
		bp.ctx.messages.post(Messages.WARNING, why)
	refresh()


# ---------------------------------------------------------------- the list

static func key_of(e: Dictionary) -> String:
	return str(e["path"]).to_lower() if e["path"] != "" else "mod:" + str(e["mod"])


func _projects_dir() -> String:
	return projects_dir if projects_dir != "" else BuildPlay.projects_dir()


## The selected entry ({} = none).
func entry() -> Dictionary:
	for e: Dictionary in entries:
		if key_of(e) == selected:
			return e
	return {}


## Reads the projects again (nothing is rebuilt when nothing changed) and has their pictures brought up to date.
func refresh() -> void:
	if not is_shown():
		return
	var now := ProjectCatalog.entries(_projects_dir(), RecentProjects.load_list(), game_dir)
	var same := now == entries and cards.get_child_count() > 0
	entries = now
	_pictures.merge(ProjectCatalog.pictures())  # (what this run was told is newer than the index as it was read)
	if not same:
		if entry().is_empty():
			selected = ""
		fill()
	_fill_folders()
	_fill_details()
	draw_pictures()


func fill() -> void:
	var at := _scroll.scroll_vertical
	var focused := false
	for c in cards.get_children():
		focused = focused or (c as Control).has_focus()
		cards.remove_child(c)
		c.queue_free()
	var shown := ProjectCatalog.filter(entries, search.text)
	var group := ButtonGroup.new()
	for e: Dictionary in shown:
		var c := ProjectCard.new()
		c.setup(e, e["path"] != "" and bp.is_open(e["path"]))
		c.button_group = group
		c.set_pressed_no_signal(key_of(e) == selected)
		_put_picture(c, e)
		c.focus_entered.connect(select.bind(key_of(e)))
		c.pressed.connect(select.bind(key_of(e)))
		c.gui_input.connect(_on_card_input.bind(c, key_of(e)))
		cards.add_child(c)
	var projects := entries.filter(func(e: Dictionary) -> bool: return e["path"] != "").size()
	_count.text = "" if projects == 0 else "%d of %d" % [shown.size(), entries.size()] if search.text.strip_edges() != "" else str(projects)
	empty_box.visible = shown.is_empty()
	var filtered := not entries.is_empty()
	empty_title.text = "No match" if filtered else "Make your own island"
	empty_text.text = "No project has \"%s\" in its name, place or folder." % search.text.strip_edges() if filtered \
		else "Shape it, paint it, place houses and roads, then play it in Just Cause 3."
	_empty_new.visible = not filtered
	_empty_clear.visible = filtered
	_scroll.set_deferred("scroll_vertical", at)
	if focused:
		_focus_selected.call_deferred()


func select(key: String) -> void:
	if selected == key:
		return
	selected = key
	for c: ProjectCard in cards.get_children():
		c.set_pressed_no_signal(key_of(c.entry) == key)
	_fill_details()
	bp.ctx.actions.notify()


## Reads the list again and selects a project of it (a copy that was just made).
func select_path(path: String) -> void:
	search.text = ""
	refresh()
	select(path.simplify_path().to_lower())
	fill()
	_focus_selected.call_deferred()


func _focus_selected() -> void:
	if not is_shown():
		return
	for c: ProjectCard in cards.get_children():
		if key_of(c.entry) == selected:
			c.grab_focus()
			return
	if entries.is_empty():
		_empty_new.grab_focus()


func _on_card_input(event: InputEvent, c: ProjectCard, key: String) -> void:
	if event is InputEventMouseButton and event.pressed:
		if event.button_index == MOUSE_BUTTON_LEFT and event.double_click:
			select(key)
			shell.run_action("project.open")
		elif event.button_index == MOUSE_BUTTON_RIGHT:
			select(key)
			c.grab_focus()
			shell.menus.refresh(menu)
			menu.position = Vector2i(c.get_screen_transform() * (event as InputEventMouseButton).position)
			menu.reset_size()
			menu.popup()
	elif event is InputEventKey and event.pressed and not event.echo and bp.ctx.shortcuts.matches("project.open", event):
		c.accept_event()  # (a button would only press itself on Enter)
		select(key)
		shell.run_action("project.open")


# ---------------------------------------------------------------- the pictures

func draw_pictures() -> void:
	if runner.running:
		_again = true
		return
	_again = false
	var paths := entries.filter(func(e: Dictionary) -> bool: return e["path"] != "").map(func(e: Dictionary) -> String: return e["path"])
	var job := ProjectCatalog.picture_job(paths) if not paths.is_empty() else {}
	if not job.is_empty():
		runner.start([job])


func _on_picture_line(text: String, is_err: bool) -> void:
	var p := ProjectCatalog.parse_picture(text) if not is_err else {}
	if p.is_empty():
		return
	var key := str(p["path"]).to_lower()
	var had: Dictionary = _pictures.get(key, {})
	p.erase("path")
	if had == p:
		return
	_pictures[key] = p
	for c: ProjectCard in cards.get_children():
		if key_of(c.entry) == key:
			_put_picture(c, c.entry)
	if key == selected:
		_fill_details()


func _on_pictures_done(_jobs: Array, _ok: bool) -> void:
	if _again and is_shown():
		draw_pictures()
		return
	for c: ProjectCard in cards.get_children():  # none came for these: say so instead of waiting for ever
		_put_picture(c, c.entry)
	_fill_details()


## {tex: the picture or null, note: why there is none}
func _picture(e: Dictionary) -> Dictionary:
	if e["path"] == "":
		return {"tex": null, "note": "No project, no picture"}
	var p: Dictionary = _pictures.get(key_of(e), {})
	if p.has("png"):
		if not _textures.has(p["png"]):
			var img := Image.load_from_file(p["png"])
			if img == null or img.is_empty():
				return {"tex": null, "note": "The picture could not be read"}
			img.generate_mipmaps()
			_textures[p["png"]] = ImageTexture.create_from_image(img)
		return {"tex": _textures[p["png"]], "note": ""}
	return {"tex": null, "note": p["error"] if p.has("error") else "Drawing the picture..." if runner.running or _again else "No picture yet"}


func _put_picture(c: ProjectCard, e: Dictionary) -> void:
	var p := _picture(e)
	c.set_picture(p["tex"], p["note"])


# ---------------------------------------------------------------- the details of the selected project

func _fill_details() -> void:
	var e := entry()
	details.get_parent().get_parent().visible = not e.is_empty()
	if e.is_empty():
		return
	var pic := _picture(e)
	ProjectCard.show_picture(_d["pic"], pic["tex"], 64)
	(_d["name"] as Label).text = e["name"]
	(_d["name"] as Label).tooltip_text = e["name"]
	(_d["state"] as Label).text = "● " + ProjectCatalog.state_text(e["state"])
	(_d["state"] as Label).add_theme_color_override("font_color", EditorTheme.color(STATE_COLORS[e["state"]]))
	(_d["state"] as Label).tooltip_text = "Saved after it was put into the game. Open it and press Play to bring the game up to date" \
		if e["state"] == ProjectCatalog.OLDER else ""
	var notes: Array = [e["refused"], pic["note"] if e["path"] != "" else "There is no project of it in the folders of this list."].filter(
		func(s: String) -> bool: return s != "")
	(_d["note"] as Label).text = "\n".join(notes)
	(_d["note"] as Label).visible = not notes.is_empty()
	var names := ", ".join((e["islands"] as Array).map(func(i: Dictionary) -> String: return i["name"]))
	for row: Array in [["islands", names], ["size", ProjectCatalog.size_text(e)], ["place", str(e["place"]).capitalize() if e["place"] != "" else ""],
			["saved", ProjectCatalog.time_text(e["saved"])], ["folder", e["path"]]]:
		(_d[row[0]] as Label).text = row[1]
		(_d[row[0]] as Label).tooltip_text = row[1]
		(_d[row[0]] as Label).visible = row[1] != ""
		(_d[row[0] + "_label"] as Label).visible = row[1] != ""
	(_d["saved_label"] as Label).text = "Saved" if e["path"] != "" else "Installed"
	(_d["open_now"] as Label).visible = e["path"] != "" and bp.is_open(e["path"])
	_refresh_buttons()


func _refresh_buttons() -> void:
	for id: String in _buttons:
		var a := bp.ctx.actions
		DialogReason.set_greyed(_buttons[id], a.available(id)["reason"], str(COMMANDS.filter(func(c: Array) -> bool: return c[0] == id)[0][4]))
	close_btn.visible = bp.project_path() != ""


func _fill_folders() -> void:
	for c in folders_box.get_children():
		folders_box.remove_child(c)
		c.queue_free()
	for dir: String in ProjectCatalog.added_folders():
		var h := HBoxContainer.new()
		var l := Label.new()
		l.text = "Also lists %s" % dir
		l.tooltip_text = dir
		l.theme_type_variation = "DimLabel"
		l.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		l.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		l.mouse_filter = Control.MOUSE_FILTER_STOP
		h.add_child(l)
		var b := Button.new()
		b.theme_type_variation = "FlatButton"
		b.text = "Take off the list"
		b.tooltip_text = "Stop listing this folder's projects. The folder and its projects stay as they are"
		b.pressed.connect(func() -> void:
			ProjectCatalog.remove_folder(dir)
			refresh.call_deferred())
		h.add_child(b)
		folders_box.add_child(h)


# ---------------------------------------------------------------- building the page

func _action_button(id: String, accent: bool = false) -> Button:
	var b := Button.new()
	b.name = id.replace(".", "_")
	b.text = bp.ctx.actions.label(id)
	b.icon = EditorIcons.icon(bp.ctx.actions.icon(id)) if bp.ctx.actions.icon(id) != "" else null
	b.tooltip_text = bp.ctx.actions.tooltip(id)
	if accent:
		b.theme_type_variation = "AccentButton"
	b.pressed.connect(func() -> void: shell.run_action(id))
	return b


func _label(variation: String, text: String = "") -> Label:
	var l := Label.new()
	l.text = text
	l.theme_type_variation = variation
	return l


func _build() -> void:
	var m := MarginContainer.new()
	for side: String in ["left", "right", "top", "bottom"]:
		m.add_theme_constant_override("margin_" + side, 14)
	add_child(m)
	var v := VBoxContainer.new()
	v.add_theme_constant_override("separation", 12)
	m.add_child(v)

	var head := HBoxContainer.new()
	head.add_theme_constant_override("separation", 8)
	v.add_child(head)
	head.add_child(_label("TitleLabel", "Projects"))
	_count = _label("DimLabel")
	_count.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	head.add_child(_count)
	search = LineEdit.new()
	search.name = "search"
	search.placeholder_text = "Filter by name, place or folder"
	search.clear_button_enabled = true
	search.custom_minimum_size.x = 230
	search.right_icon = EditorIcons.icon("search", EditorIcons.SIZE_SMALL)
	search.text_changed.connect(func(_t: String) -> void: fill())
	head.add_child(search)
	for id: String in ["file.new", "file.open", "help.handbook"]:
		head.add_child(_header_button(id))
	close_btn = _action_button("project.close_list")
	close_btn.text = ""
	close_btn.theme_type_variation = "FlatButton"
	head.add_child(close_btn)

	var body := HBoxContainer.new()
	body.size_flags_vertical = Control.SIZE_EXPAND_FILL
	body.add_theme_constant_override("separation", 14)
	v.add_child(body)
	_scroll = ScrollContainer.new()
	_scroll.name = "scroll"
	_scroll.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	_scroll.follow_focus = true
	body.add_child(_scroll)
	var left := VBoxContainer.new()
	left.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	left.size_flags_vertical = Control.SIZE_EXPAND_FILL
	left.add_theme_constant_override("separation", 12)
	_scroll.add_child(left)
	cards = HFlowContainer.new()
	cards.name = "cards"
	cards.add_theme_constant_override("h_separation", 10)
	cards.add_theme_constant_override("v_separation", 10)
	left.add_child(cards)
	empty_box = VBoxContainer.new()
	empty_box.name = "empty"
	empty_box.alignment = BoxContainer.ALIGNMENT_CENTER
	empty_box.size_flags_vertical = Control.SIZE_EXPAND_FILL
	empty_box.add_theme_constant_override("separation", 8)
	left.add_child(empty_box)
	empty_title = _label("TitleLabel")
	empty_text = _label("DimLabel")
	for l: Label in [empty_title, empty_text]:
		l.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
		empty_box.add_child(l)
	_empty_new = _header_button("file.new")
	_empty_new.theme_type_variation = "AccentButton"
	_empty_clear = Button.new()
	_empty_clear.text = "Show all projects"
	_empty_clear.pressed.connect(func() -> void:
		search.text = ""
		fill())
	for b: Button in [_empty_new, _empty_clear]:
		b.size_flags_horizontal = Control.SIZE_SHRINK_CENTER
		empty_box.add_child(b)
	folders_box = VBoxContainer.new()
	folders_box.name = "folders"
	left.add_child(folders_box)
	var add := _action_button("project.add_folder")
	add.theme_type_variation = "FlatButton"
	add.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
	left.add_child(add)

	_build_details(body)
	menu = PopupMenu.new()
	menu.name = "project_menu"
	add_child(menu)
	shell.menus.register_popup(MENU, menu)
	for c: Array in COMMANDS:
		if c[1] in ["folder", "delete"]:
			shell.menus.add_separator(MENU)
		shell.add_action_item(MENU, c[2], c[0])
	delete_dialog = ConfirmationDialog.new()
	delete_dialog.title = "Delete project"
	delete_dialog.ok_button_text = "Move to the Recycle Bin"
	delete_dialog.confirmed.connect(_delete_confirmed)
	remove_dialog = ConfirmationDialog.new()
	remove_dialog.title = "Remove from the game"
	remove_dialog.ok_button_text = "Remove"
	remove_dialog.confirmed.connect(func() -> void: bp.menu_ctl.remove_from_game([entry()["mod"]]))
	for d: ConfirmationDialog in [delete_dialog, remove_dialog]:
		d.dialog_autowrap = true
		d.min_size = Vector2i(460, 0)
		add_child(d)
	bp.ctx.actions.changed.connect(func() -> void:
		if is_shown():
			_refresh_buttons.call_deferred())


## A button of a File / Help action; its label is the menu's.
func _header_button(id: String) -> Button:
	var b := _action_button(id)
	b.icon = EditorIcons.icon({"file.new": "add", "file.open": "folder", "help.handbook": "help"}[id])
	if id == "help.handbook":
		b.text = "Handbook"
	return b


func _build_details(body: Control) -> void:
	var scroll := ScrollContainer.new()
	scroll.name = "details"
	scroll.custom_minimum_size.x = DETAILS_W + 10
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	body.add_child(scroll)
	var pad := MarginContainer.new()
	pad.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	pad.add_theme_constant_override("margin_right", 10)
	scroll.add_child(pad)
	details = VBoxContainer.new()
	details.add_theme_constant_override("separation", 6)
	pad.add_child(details)
	_d["pic"] = ProjectCard.picture_rect(Vector2(DETAILS_W, DETAILS_W * PIC.y / PIC.x))
	details.add_child(_d["pic"])
	var h := HBoxContainer.new()
	details.add_child(h)
	_d["name"] = _label("TitleLabel")
	_d["name"].text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	_d["name"].size_flags_horizontal = Control.SIZE_EXPAND_FILL
	h.add_child(_d["name"])
	_d["open_now"] = _label("DimLabel", "Open now")
	_d["open_now"].add_theme_color_override("font_color", EditorTheme.color("accent"))
	h.add_child(_d["open_now"])
	_d["state"] = _label("DimLabel")
	_d["state"].mouse_filter = Control.MOUSE_FILTER_STOP
	details.add_child(_d["state"])
	_d["note"] = _label("DimLabel")
	_d["note"].autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_d["note"].custom_minimum_size.x = DETAILS_W
	_d["note"].add_theme_color_override("font_color", EditorTheme.color("warn"))
	details.add_child(_d["note"])
	var g := GridContainer.new()
	g.columns = 2
	g.add_theme_constant_override("h_separation", 12)
	details.add_child(g)
	for row: Array in [["islands", "Islands"], ["size", "Size"], ["place", "Where"], ["saved", "Saved"], ["folder", "Folder"]]:
		_d[row[0] + "_label"] = _label("DimLabel", row[1])
		g.add_child(_d[row[0] + "_label"])
		var l := _label("Label")
		l.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		l.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		l.structured_text_bidi_override = TextServer.STRUCTURED_TEXT_FILE if row[0] == "folder" else TextServer.STRUCTURED_TEXT_DEFAULT
		l.mouse_filter = Control.MOUSE_FILTER_STOP
		g.add_child(l)
		_d[row[0]] = l
	details.add_child(HSeparator.new())
	for c: Array in COMMANDS:
		var b := _action_button(c[0], c[1] == "open")
		b.alignment = HORIZONTAL_ALIGNMENT_LEFT
		_buttons[c[0]] = b
		details.add_child(b)
