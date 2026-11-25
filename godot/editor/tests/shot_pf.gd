extends SceneTree
## Windowed screenshots of the prefab widgets (docs/ui-guidelines.md §9 checklist; NOT headless: needs a renderer). From workspace/godot/editor:
##   ..\Godot_v4.7.2-stable_win64.exe --path . -s res://tests/shot_pf.gd -- [--scale=1.0] [--out=build/s3d/f]
## Builds a project folder under build/pf_test/shot, saves a prefab, places copies, then draws the Assets > Prefab page and the Inspector block of a
## copy and of a changed part into one 1280x720 window at the given Interface scale and writes PNGs (shot_pf_page.png, shot_pf_inspector.png). It
## opens a window for a few seconds and quits by itself.

var fails := 0


func _initialize() -> void:
	_run.call_deferred()


func _wait_frames(n: int) -> void:
	for i in n:
		await process_frame


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	var scale := 1.0
	var out := Paths.workspace().path_join("build/s3d/f")
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--scale="):
			scale = float(a.trim_prefix("--scale="))
		elif a.begins_with("--out="):
			var o := a.trim_prefix("--out=")
			out = o if not o.is_relative_path() else Paths.workspace().path_join(o)
	DirAccess.make_dir_recursive_absolute(out)
	var dir := Paths.workspace().path_join("build/pf_test/shot")
	OS.execute("cmd", ["/c", "rmdir", "/s", "/q", dir.replace("/", "\\")], [], true)
	DirAccess.make_dir_recursive_absolute(dir)
	get_root().size = Vector2i(1280, 720)
	EditorTheme.apply(get_root(), scale)
	var ctx := EditorContext.new()
	ctx.doc = Document.new()
	ctx.doc.load_entity("layer", "L", "", {"name": "Island", "kind": "island", "origin": [0.0, 0.0]})
	ctx.doc.load_entity("group", "g1", "L", {"name": "farm_yard", "pos": [100.0, 0.0, 50.0], "yaw": 90})
	ctx.doc.load_entity("prop", "p1", "g1", {"name": "lamp", "pos": [2.0, 0.0, 0.0], "asset": "models/jc_environments/structures/infrastructure/streetlight/streetlight_rural_a.lod"})
	ctx.doc.load_entity("prop", "p2", "g1", {"name": "sign", "pos": [0.0, 0.0, 3.0], "asset": "models/jc_environments/props/sign_a.lod"})
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.shortcuts = Shortcuts.new()
	ctx.actions = Actions.new()
	ctx.messages = Messages.new()
	ctx.project = {"dir": dir, "build": "", "workspace": Paths.workspace(), "game": Paths.game_dir()}
	var svc := PrefabService.new(ctx)
	ctx.prefabs = svc
	var res := svc.save_selection(["g1"], "Farm yard", false, "Houses")
	var item: Dictionary = {}
	for it: Dictionary in svc.lib.shown():
		if it["id"] == "farm_yard":
			item = it
	var c1 := svc.place(item["path"], Vector2(2000, 1000), 0.0, "L")
	svc.place(item["path"], Vector2(2100, 1000), 90.0, "L")
	var sign := ""
	for id: String in ctx.doc.descendants_of(c1):
		if str(ctx.doc.get_entity(id).extra.get("prefab_local", "")) == "sign":
			sign = id
	ctx.doc.set_property(sign, "pos", [6.0, 0.0, 6.0])
	svc._flush()
	# the widgets in a dock-like column
	var bg := ColorRect.new()
	bg.color = EditorTheme.color("bg")
	bg.size = Vector2(1280, 720)
	get_root().add_child(bg)
	var shell := _FakeShell.new()
	shell.ctx = ctx
	var left := VBoxContainer.new()
	left.position = Vector2(8, 8)
	left.custom_minimum_size = Vector2(300, 700)
	get_root().add_child(left)
	var title := Label.new()
	title.text = "Assets › Prefab"
	title.theme_type_variation = "TitleLabel"
	left.add_child(title)
	var browser := PrefabBrowser.new()
	browser.custom_minimum_size = Vector2(300, 420)
	left.add_child(browser)
	browser.setup(ctx, svc)
	var act := PrefabActions.new()
	get_root().add_child(act)
	act.setup(ctx, svc, shell, browser)
	ctx.selection.set_single(c1)
	browser.list.select(0)
	var right := VBoxContainer.new()
	right.position = Vector2(330, 8)
	right.custom_minimum_size = Vector2(320, 700)
	get_root().add_child(right)
	var t2 := Label.new()
	t2.text = "Inspector: the copy"
	t2.theme_type_variation = "TitleLabel"
	right.add_child(t2)
	var sec := PrefabSection.build(bg, ctx.doc, c1)
	if sec != null:
		right.add_child(sec)
	var t3 := Label.new()
	t3.text = "Inspector: a changed part"
	t3.theme_type_variation = "TitleLabel"
	right.add_child(t3)
	var psec := PrefabSection.build(bg, ctx.doc, sign)
	if psec != null:
		right.add_child(psec)
	await _wait_frames(8)
	var img := get_root().get_texture().get_image()
	img.save_png(out.path_join("shot_pf_widgets_%d.png" % roundi(scale * 100)))
	print("saved ", out.path_join("shot_pf_widgets_%d.png" % roundi(scale * 100)), " ", img.get_size(), " sec=", sec != null, " psec=", psec != null)
	EditorTeardown.run()
	quit(0)


class _FakeShell:
	extends RefCounted
	var ctx: EditorContext

	func bind_action(id: String, cb: Callable, opts: Dictionary = {}) -> void:
		ctx.actions.define(id, str(opts.get("label", "")), cb, opts)

	func add_action_item(_path: String, _text: String, _action: String) -> void:
		pass
