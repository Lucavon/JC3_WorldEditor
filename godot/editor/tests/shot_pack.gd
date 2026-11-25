extends SceneTree
## Windowed screenshot of the "Export prefab library" dialog (docs/ui-guidelines.md §9). From workspace/godot/editor:
##   ..\Godot_v4.7.2-stable_win64.exe --path . -s res://tests/shot_pack.gd -- [--scale=1.0] [--out=build/s3d/f]


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	var scale := 1.0
	var out := Paths.workspace().path_join("build/s3d/f")
	for a in OS.get_cmdline_user_args():
		if a.begins_with("--scale="):
			scale = float(a.trim_prefix("--scale="))
	get_root().size = Vector2i(900, 600)
	EditorTheme.apply(get_root(), scale)
	var bg := ColorRect.new()
	bg.color = EditorTheme.color("bg")
	bg.size = Vector2(900, 600)
	get_root().add_child(bg)
	var d := PrefabPackDialog.new()
	get_root().add_child(d)
	d.name_edit.text = "Yard set"
	d.version_spin.value = 2
	d.author_edit.text = "Pack Tester"
	d.open_for([{"name": "Sandbag fort", "version": 2, "own_models": [], "own_files": []},
		{"name": "Rock yard", "version": 1, "own_models": ["pack_rock"], "own_files": ["files/arch.npz", "files/checker.dds"]}])
	d.visible = false  # a Window is not in the root texture: draw its content as a plain panel
	var box: Control = d.get_children().filter(func(c: Node) -> bool: return c is VBoxContainer)[0]
	d.remove_child(box)
	box.position = Vector2(20, 20)
	get_root().add_child(box)
	for i in 8:
		await process_frame
	var img := get_root().get_texture().get_image()
	img.save_png(out.path_join("shot_pack_dialog_%d.png" % roundi(scale * 100)))
	print("saved ", img.get_size(), " ok=", not d.get_ok_button().disabled)
	EditorTeardown.run()
	quit(0)
