extends SceneTree
## PL tests: the project list (File > Projects...). What it lists (ui/shell/project_catalog.gd: folders, the game's profile, states, words), the page
## in the shell (the map's panels, keys and commands are away meanwhile), the cards with their rendered pictures, and every command on a project
## that is not open. Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_pl_tests.gd
## Writes only build/godot_tests/pl/. The real Recycle Bin, projects folder and game are never touched.

var fails := 0
var checks := 0
var tmp := ""
var projects := ""
var game := ""
var fake: FakeRunner


## Records the chains instead of running them.
class FakeRunner:
	extends BuildRunner
	var chains: Array = []

	func start(jobs: Array) -> bool:
		chains.append(jobs)
		return true


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	tmp = ProjectSettings.globalize_path("res://").path_join("../../build/godot_tests/pl").simplify_path()
	_wipe(tmp)
	projects = tmp.path_join("projects")
	game = tmp.path_join("game")
	DirAccess.make_dir_recursive_absolute(projects)
	ProjectCatalog.folders_file = tmp.path_join("folders.json")
	ProjectCatalog.previews_dir = tmp.path_join("pictures")
	RecentProjects.session_override = "pl_test"
	DirAccess.remove_absolute(ProjectSettings.globalize_path(RecentProjects.file()))
	_make_projects()
	test_catalog()
	test_folders()
	test_words()
	await test_page()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


## Only this suite's own folder.
func _wipe(dir: String) -> void:
	if not dir.ends_with("godot_tests/pl") and not dir.contains("godot_tests/pl/"):
		return
	for d: String in (DirAccess.get_directories_at(dir) if DirAccess.dir_exists_absolute(dir) else PackedStringArray()):
		_wipe(dir.path_join(d))
		DirAccess.remove_absolute(dir.path_join(d))
	for f: String in (DirAccess.get_files_at(dir) if DirAccess.dir_exists_absolute(dir) else PackedStringArray()):
		DirAccess.remove_absolute(dir.path_join(f))


func _put(path: String, body: String) -> void:
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(body)
	f.close()


func _edit(path: String, change: Callable) -> void:
	var d = JSON.parse_string(FileAccess.get_file_as_string(path))
	change.call(d)
	_put(path, JSON.stringify(d, "  "))


## alpha (in the game, untouched since), beta (saved after it was installed), gamma (elsewhere, not in the game), old (another format); and
## "lost_isle", in the game without a project.
func _make_projects() -> void:
	for p: Array in [["alpha", projects, 0], ["beta", projects, 6], ["gamma", tmp.path_join("elsewhere"), 3]]:
		var err := BuildPlay.create_project((p[1] as String).path_join(p[0] + ".jc3proj"), p[0], p[2], p[2], Vector2i(2, 1))
		check(err == "", "made %s (%s)" % [p[0], err if err != "" else "ok"])
	_put(projects.path_join("notes/readme.txt"), "not a project")
	_put(projects.path_join("_examples/tour.jc3proj/project.json"), JSON.stringify({"format": "jc3proj", "schema": 1, "name": "tour", "layers": []}))
	_put(projects.path_join("old.jc3proj/project.json"), JSON.stringify({"format": "jc3proj", "schema": 0, "name": "old", "layers": []}))
	_put(game.path_join("special-mods/profiles/editor.json"), JSON.stringify({"mods": ["jc3mod_live", "alpha", "beta", "lost_isle"]}))
	for m: String in ["alpha", "beta", "lost_isle"]:
		_put(game.path_join("special-mods/%s/mod.json" % m), JSON.stringify({"name": m}))
	_touch(projects.path_join("beta.jc3proj/project.json"), 3600)


## Moves a file's time by `by` seconds from now.
func _touch(path: String, by: int) -> void:
	var out := []
	OS.execute(Paths.python(), ["-c", "import os,sys,time; t=time.time()+int(sys.argv[2]); os.utime(sys.argv[1],(t,t))", path, str(by)], out, true)


func test_catalog() -> void:
	print("PL: what is listed")
	var list := ProjectCatalog.entries(projects, [tmp.path_join("elsewhere/gamma.jc3proj"), projects.path_join("ALPHA.jc3proj"), tmp.path_join("gone.jc3proj")], game)
	var by := {}
	for e: Dictionary in list:
		by[e["name"]] = e
	check(list.size() == 6, "the folder's projects, one from the recent list, one only in the game; no duplicate, no folder without a project: %s" % str(by.keys()))
	check(by["alpha"]["state"] == ProjectCatalog.IN_GAME and by["beta"]["state"] == ProjectCatalog.OLDER and by["gamma"]["state"] == ProjectCatalog.OUT,
		"in the game / changed since / not in the game: %s" % str([by["alpha"]["state"], by["beta"]["state"], by["gamma"]["state"]]))
	check(list[0]["name"] == "beta" and list[4]["name"] == "tour" and list[4]["example"], "newest first, examples after the user's own")
	check(list[5]["name"] == "lost_isle" and list[5]["path"] == "" and list[5]["state"] == ProjectCatalog.IN_GAME, "the map without a project comes last")
	check(not list.any(func(e: Dictionary) -> bool: return e["mod"] == "jc3mod_live"), "the editor's live files are no map")
	check(by["alpha"]["km"] == Vector2i(8, 4) and by["alpha"]["place"] == "north-west" and by["beta"]["place"] == "south-east" and by["gamma"]["place"] == "centre",
		"size and place: %s" % str([by["alpha"]["km"], by["alpha"]["place"], by["beta"]["place"], by["gamma"]["place"]]))
	check(by["old"]["refused"].begins_with("Made with an older version") and not by["old"]["broken"] and by["alpha"]["refused"] == "", "another format is said, without asking Python")
	check(ProjectCatalog.filter(list, "ALP").size() == 1 and ProjectCatalog.filter(list, "south alph").is_empty() and ProjectCatalog.filter(list, "south-east")[0]["name"] == "beta"
		and ProjectCatalog.filter(list, "elsewhere")[0]["name"] == "gamma" and ProjectCatalog.filter(list, "  ").size() == 6, "the filter: every word, in name, place or folder")
	check(ProjectCatalog.entries(tmp.path_join("nowhere"), [], tmp.path_join("nowhere")).is_empty(), "no folder, no game: an empty list")


func test_folders() -> void:
	print("PL: more folders")
	var other := tmp.path_join("elsewhere")
	check(ProjectCatalog.add_folder(tmp.path_join("game"), projects).begins_with("There is no project in"), "a folder without projects is refused")
	check(ProjectCatalog.add_folder(projects, projects).ends_with("is in the list already"), "the projects folder is there anyway")
	check(ProjectCatalog.add_folder(other.path_join("gamma.jc3proj"), projects) == "" and ProjectCatalog.added_folders() == [other], "a project stands for its folder")
	check(ProjectCatalog.add_folder(other.to_upper(), projects).ends_with("is in the list already"), "the same folder twice")
	check(ProjectCatalog.entries(projects, [], game).any(func(e: Dictionary) -> bool: return e["name"] == "gamma"), "its projects are listed")
	ProjectCatalog.remove_folder(other)
	check(ProjectCatalog.added_folders().is_empty() and FileAccess.file_exists(other.path_join("gamma.jc3proj/project.json")), "taken off the list, still on disk")


func test_words() -> void:
	print("PL: words")
	var now := int(Time.get_unix_time_from_datetime_string("2026-11-20T12:00:00"))
	check(ProjectCatalog.time_text(now - 60, now).begins_with("today, ") and ProjectCatalog.time_text(now - 86400, now).begins_with("yesterday, ")
		and ProjectCatalog.time_text(now - 10 * 86400, now) == "2026-11-10" and ProjectCatalog.time_text(0) == "", "times: today, yesterday, a date")
	check(ProjectCatalog.size_text({"islands": [1], "km": Vector2i(8, 4)}) == "8 × 4 km" and ProjectCatalog.size_text({"islands": [1, 2], "km": Vector2i(8, 4)}) == "8 × 4 km, 2 islands"
		and ProjectCatalog.size_text({"islands": [], "km": Vector2i.ZERO}) == "", "sizes")
	check(ProjectCatalog.parse_picture("ready\tC:/a b.jc3proj\tC:/x.png") == {"path": "C:/a b.jc3proj", "png": "C:/x.png"}
		and ProjectCatalog.parse_picture("failed\tC:/a\tno island") == {"path": "C:/a", "error": "no island"} and ProjectCatalog.parse_picture("5.7 s") == {}, "the drawing job's lines")
	check(CopyProjectDialog.free_name("alpha", projects) == "alpha_2" and CopyProjectDialog.free_name("new_isle", projects) == "new_isle", "a free name for a copy")


func _key(code: Key, ctrl: bool = false) -> void:
	var e := InputEventKey.new()
	e.keycode = code
	e.physical_keycode = code
	e.ctrl_pressed = ctrl
	e.pressed = true
	root.push_input(e)


func _names(l: ProjectList) -> Array:
	return l.cards.get_children().map(func(c: ProjectCard) -> String: return c.entry["name"])


func _pick(l: ProjectList, nm: String) -> void:
	for c: ProjectCard in l.cards.get_children():
		if c.entry["name"] == nm:
			c.pressed.emit()


## A rendered picture is shown, not the sign that stands in for one.
func _drawn(r: TextureRect) -> bool:
	return r.texture != null and r.texture.get_size() == Vector2(640, 400) and r.stretch_mode == TextureRect.STRETCH_KEEP_ASPECT_CENTERED


func _until(cond: Callable, seconds: float) -> bool:
	var end := Time.get_ticks_msec() + int(seconds * 1000)
	while not cond.call() and Time.get_ticks_msec() < end:
		await process_frame
	return cond.call()


func test_page() -> void:
	print("PL: the page")
	var alpha := projects.path_join("alpha.jc3proj")
	var gamma := tmp.path_join("elsewhere/gamma.jc3proj")
	RecentProjects.save([gamma])
	Engine.set_meta(BuildPlay.OPEN_META, alpha)
	Engine.set_meta("jc3_layout_path", tmp.path_join("layout.cfg"))
	var h := Control.new()
	h.custom_minimum_size = Vector2(1280, 720)
	h.size = Vector2(1280, 720)
	root.size = Vector2i(1280, 720)
	root.add_child(h)
	var main: Control = load("res://main.tscn").instantiate()
	h.add_child(main)
	for i in 12:
		await process_frame
	var shell: Shell = main.shell
	var acts: Actions = main.ctx.actions
	var bp: BuildPlay = main.build_play
	var l: ProjectList = bp.menu_ctl.list
	l.projects_dir = projects
	l.game_dir = game
	if shell.is_mode_panel_collapsed():
		shell.set_mode_panel_collapsed(false)
	for i in 6:
		await process_frame
	check(bp.project_path() == alpha, "alpha is open")
	check(main.ctx.shortcuts.conflicts().is_empty(), "no key conflicts")
	check(acts.available("project.export")["reason"].begins_with("Pick a project in File > Projects"), "without the list its commands say where to pick a project")
	check(not l.is_visible_in_tree(), "nobody sees the list yet")
	var left := shell.dock_width("left")
	var right := shell.dock_width("right")

	_key(KEY_O, true)
	for i in 4:
		await process_frame
	check(l.is_shown() and l.is_visible_in_tree() and not main.map.is_visible_in_tree(), "Ctrl+O: the list takes the map's place")
	check(not shell._mode_col.visible and not shell._right_col.visible and not shell.view_header.visible and not shell.palette_strip.visible
		and not shell.settings_bar.is_visible_in_tree(), "the panels, the viewport header and the palette are away")
	check(l.size.x > 1200 and shell.toast_parent().is_visible_in_tree(), "it has the whole width (%d px), toasts still show" % int(l.size.x))
	check(shell.hint_label.text.begins_with("Enter open"), "the status bar has its keys: " + shell.hint_label.text)
	var last: Button = l._buttons["project.delete"]
	check(not (l._d["pic"] as Control).visible and l.get_global_rect().encloses(last.get_global_rect()), "a short window: no big picture, every command is in view (page %d px)" % int(l.size.y))
	var frame: Control = main.get_parent()
	frame.size = Vector2(1600, 900)
	await process_frame
	await process_frame
	check((l._d["pic"] as Control).visible, "a tall one has it (page %d px)" % int(l.size.y))
	frame.size = Vector2(1280, 720)
	await process_frame
	await process_frame
	check(acts.available("edit.select_all")["reason"] == "Works on the map: close the project list first (Esc)" and acts.available("file.new")["ok"]
		and acts.available("edit.preferences")["ok"], "commands of the map say why they rest, the others work")
	var before: int = main.doc.entities.size()
	main.ctx.selection.set_single(main.doc.ids_of_kind("layer")[0])
	_key(KEY_DELETE)
	main.doc.bus.undo_changed.emit("")
	check(main.doc.entities.size() == before and not shell.run_action("edit.delete"), "Delete does nothing to the map behind it")
	shell.show_tab("tree")
	check(not shell._right_col.visible, "a panel that updates does not come back over the list")

	print("PL: the cards")
	check(_names(l).size() == 6 and l.selected == alpha.to_lower(), "every project has a card, the open one is selected: %s" % str(_names(l)))
	check((l._d["open_now"] as Label).visible and (l._d["name"] as Label).text == "alpha" and (l._d["size"] as Label).text == "8 × 4 km"
		and (l._d["state"] as Label).text == "● In the game", "its facts beside the cards")
	var drawn := func(nm: String) -> bool: return l.cards.get_children().any(func(c: ProjectCard) -> bool: return c.entry["name"] == nm and _drawn(c.picture) and c.note.text == "")
	check(await _until(func() -> bool: return drawn.call("alpha") and drawn.call("beta") and drawn.call("gamma"), 40.0), "the islands are drawn, one picture each")
	check(_drawn(l._d["pic"]), "the selected one is shown large")
	await _until(func() -> bool: return not l.runner.running, 20.0)
	var tour: ProjectCard = l.cards.get_children().filter(func(c: ProjectCard) -> bool: return c.entry["name"] == "tour")[0]
	check(not _drawn(tour.picture) and tour.note.text.begins_with("There is no island"), "nothing to draw: the card says why: " + tour.note.text)
	var index := FileAccess.get_file_as_string(tmp.path_join("pictures/index.json"))
	l.refresh()
	check(l.runner.running and _names(l).size() == 6, "read again: the pictures are checked again")
	await _until(func() -> bool: return not l.runner.running, 20.0)
	check(FileAccess.get_file_as_string(tmp.path_join("pictures/index.json")) == index, "and none is drawn twice")
	l.search.text = "gam"
	l.search.text_changed.emit("gam")
	check(_names(l) == ["gamma"] and l._count.text == "1 of 6", "the filter: " + l._count.text)
	l.search.text = "zzz"
	l.search.text_changed.emit("zzz")
	check(l.empty_box.visible and l._empty_clear.visible and not l._empty_new.visible, "no match says so and offers all projects")
	l._empty_clear.pressed.emit()
	check(_names(l).size() == 6 and not l.empty_box.visible, "all again")

	print("PL: the commands")
	fake = FakeRunner.new()
	root.add_child(fake)
	var real := bp.runner
	bp.runner = fake
	check(acts.available("project.delete")["reason"].contains("the project you have open"), "the open project cannot be deleted")
	_pick(l, "old")
	check(acts.available("project.open")["ok"] and acts.available("project.export")["reason"].contains("Open it to convert it"), "an old format: open converts it first")
	check((l._buttons["project.export"] as Button).tooltip_text.contains("Open it to convert it"), "its buttons say the same")
	_pick(l, "gamma")
	check(acts.available("project.remove_from_game")["reason"] == "It is not in the game", "what is not in the game cannot be removed")
	check(shell.run_action("project.export") and bp.menu_ctl.package_dialog.visible and bp.menu_ctl.package_dialog.name_edit.text == "gamma", "export: the dialog, for gamma")
	bp.menu_ctl.package_dialog.hide()
	main.doc.dirty = true
	bp.menu_ctl.package_dialog.export_requested.emit({"name": "gamma", "author": "", "description": "", "path": tmp.path_join("gamma.zip"), "with": []})
	var chain: Array = fake.chains[-1] if not fake.chains.is_empty() else []
	var out := ProjectCatalog.build_dir_of(gamma)
	check(chain.size() == 2 and (chain[0]["args"] as Array).slice(-5) == ["build", gamma, "--out", out, "--progress"] and (chain[1]["args"] as Array).has(out)
		and (chain[1]["args"] as Array).has(tmp.path_join("gamma.zip")), "gamma is built into its own folder and packed: " + str(chain))
	check(main.doc.dirty, "the open project is neither saved nor built for that")
	main.doc.dirty = false
	bp.error_layer.set_issues([{"severity": "error", "msg": "mine", "entity": ""}])
	var failed: Dictionary = chain[0].duplicate()
	failed.merge({"lines": PackedStringArray(["BUILD FAILED: roads"]), "exit": 1, "canceled": false})
	check(not bp._finish_build(failed, true) and bp.error_layer.issues.size() == 1 and bp.error_layer.issues[0]["msg"] == "mine", "a failed build of gamma leaves the open map's problems alone")
	bp.error_layer.clear()
	_pick(l, "beta")
	check(shell.run_action("project.remove_from_game"), "remove beta from the game")
	chain = fake.chains[-1]
	var next = (chain[0]["after"] as Callable).call({"lines": PackedStringArray(["the game is not running"]), "exit": 1})
	check(next is Dictionary and next.has("insert") and next["insert"].size() == 1 and (next["insert"][0]["args"] as Array).slice(-2) == ["uninstall", "beta"],
		"the game is asked first, then only beta goes: " + str(next))
	_pick(l, "lost_isle")
	check(acts.available("project.open")["reason"].begins_with("The list has no project of this map") and acts.available("project.remove_from_game")["ok"], "a map without a project can only be removed")
	var n := fake.chains.size()
	shell.run_action("project.remove_from_game")
	check(l.remove_dialog.visible and fake.chains.size() == n and l.remove_dialog.dialog_text.contains("cannot put it back"), "and that asks first")
	l.remove_dialog.hide()

	var bin := tmp.path_join("bin")
	DirAccess.make_dir_recursive_absolute(bin)
	var binned: Array = []
	l.trash = func(p: String) -> Error:
		binned.append(p)
		return DirAccess.rename_absolute(p, bin.path_join(p.get_file()))
	_pick(l, "gamma")
	shell.run_action("project.delete")
	check(l.delete_dialog.visible and binned.is_empty() and l.delete_dialog.dialog_text.contains(gamma), "delete asks first and names the folder")
	l.delete_dialog.confirmed.emit()
	l.delete_dialog.hide()
	check(binned == [gamma] and not _names(l).has("gamma") and _names(l).size() == 5, "gamma goes to the bin, its card goes")

	bp.runner = real
	print("PL: a real copy")
	_pick(l, "beta")
	bp.menu_ctl.duplicate(l.entry()["path"])
	check(bp.menu_ctl.copy_dialog.edit.text == "beta_copy" and bp.menu_ctl.copy_dialog.title == "Duplicate beta", "duplicate asks for a name")
	bp.menu_ctl.copy_dialog.hide()
	var made := BuildPlay.projects_dir().path_join("pl_test_copy.jc3proj")
	bp.menu_ctl.copy_dialog.edit.text = "pl_test_copy"
	ProjectCatalog.add_folder(tmp.path_join("elsewhere"), projects)
	bp.menu_ctl.copy_dialog.confirmed.emit()
	check(await _until(func() -> bool: return ProjectCatalog.is_project(made) and not bp.runner.running, 30.0), "the copy is made")
	check(bp.project_path() == alpha and l.is_shown(), "alpha stays open, the list stays")
	if ProjectCatalog.is_project(made):
		check(ProjectCatalog.name_of(made) == "pl_test_copy", "under its own name")
		DirAccess.rename_absolute(made, bin.path_join("pl_test_copy.jc3proj"))

	print("PL: back to the map")
	shell.run_action("build.show_output")
	check(shell.is_slot_visible("drawer") and l.is_visible_in_tree(), "the Output opens under the list")
	shell.close_bottom_drawer()
	_key(KEY_ESCAPE)
	for i in 10:
		await process_frame
	check(not l.is_shown() and main.map.is_visible_in_tree() and shell._mode_col.visible and shell._right_col.visible and shell.view_header.visible
		and shell.palette_strip.visible, "Esc: the map and its panels are back")
	check(absi(shell.dock_width("left") - left) <= 1 and absi(shell.dock_width("right") - right) <= 1, "as wide as before (%d, %d)" % [shell.dock_width("left"), shell.dock_width("right")])
	check(acts.available("edit.select_all")["ok"], "the map's commands work again")
	shell.run_action("file.start_screen")
	l.select(alpha.to_lower())
	shell.run_action("project.open")
	check(not l.is_shown(), "opening the open project goes back to it")
	main.save_path = ""
	shell.run_action("file.start_screen")
	_key(KEY_ESCAPE)
	check(l.is_shown() and not l.close_btn.visible, "without a project there is no map to go back to")
	main.save_path = alpha
	main.queue_free()
	h.queue_free()
	for i in 3:
		await process_frame
	Engine.remove_meta(BuildPlay.OPEN_META)
	Engine.remove_meta("jc3_layout_path")
