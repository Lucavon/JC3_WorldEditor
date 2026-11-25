extends SceneTree
## LIC tests: Help > Licences. The list is a release's licenses/index.json (tools/release/licenses.py; the setup wizard's last page reads
## the same file), a developer checkout's two texts, and the running engine's own licence answers. Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_lic_tests.gd

var fails := 0
var checks := 0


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
	test_release_index()
	test_checkout()
	test_dialog()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func _put(path: String, body: String) -> void:
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string(body)
	f.close()


## A stand-in installed workspace: an index with three rows, one of them pointing at a file that is not there.
func _release_ws() -> String:
	var ws := ProjectSettings.globalize_path("res://").path_join("../../build/godot_tests/lic_ws").simplify_path()
	_put(ws.path_join("LICENSE"), "MIT License\n\nCopyright (c) The JC3 Map Editor contributors\n")
	_put(ws.path_join("licenses/rust/rayon-1.12.0/LICENSE-MIT"), "rayon's MIT text\n")
	_put(ws.path_join("licenses/index.json"), JSON.stringify([
		{"title": "JC3 Map Editor", "group": "This program", "file": "LICENSE"},
		{"title": "gone", "group": "This program", "file": "licenses/gone.txt"},
		{"title": "rayon 1.12.0: LICENSE-MIT", "group": "Rust crates in the kernel", "file": "licenses/rust/rayon-1.12.0/LICENSE-MIT"},
		"not a row",
	]))
	return ws


func test_release_index() -> void:
	print("LIC: an installed release lists its index")
	var ws := _release_ws()
	var e := Licenses.entries(ws)
	var titles: Array = []
	for row: Dictionary in e:
		titles.append(row["title"])
	check(titles == ["JC3 Map Editor", "rayon 1.12.0: LICENSE-MIT", "Godot Engine", "Components inside Godot"], "the index's rows in order, a missing file left out, then the engine's two")
	check(Licenses.text_of(e[1]) == "rayon's MIT text\n", "a row's text is its file")
	check(e[0]["group"] == "This program" and e[2]["group"] == Licenses.ENGINE_GROUP, "groups come from the index; the engine has its own")
	check(Licenses.text_of(e[2]).contains("Godot Engine contributors") and Licenses.text_of(e[2]).begins_with("Godot Engine 4."), "the engine's licence, with its version")
	var parts := Licenses.text_of(e[3])
	check(parts.contains("FreeType") and parts.contains("Licence: ") and parts.length() > 5000, "the components inside the engine, each with its licence")
	_put(ws.path_join("licenses/index.json"), "not json")
	check(Licenses.entries(ws).size() == 3, "a broken index falls back to the two texts of a checkout (here only LICENSE is there) plus the engine")


func test_checkout() -> void:
	print("LIC: a developer checkout")
	var e := Licenses.entries()
	if FileAccess.file_exists(Paths.workspace().path_join(Licenses.INDEX)):
		check(e.size() > 4, "this workspace is an installed release: its index is listed")
		return
	check(e.size() == 4 and e[0]["title"] == "JC3 Map Editor" and e[1]["title"] == "Third-party parts: overview", "our licence and the overview, then the engine")
	check(Licenses.text_of(e[0]).contains("MIT License"), "LICENSE at the repository's root")
	check(Licenses.text_of(e[1]).contains("python-fsb5") and Licenses.text_of(e[1]).contains("not affiliated"), "the overview names the parts and says whose game it is")


func test_dialog() -> void:
	print("LIC: the window")
	var d := LicensesDialog.new()
	root.add_child(d)
	d.fill(_release_ws())
	check(d.entry_count() == 4 and d.list.item_count == 4 + 3, "four entries under three group headings")
	check(d.list.is_item_disabled(0) and not d.list.is_item_selectable(0), "a heading cannot be chosen")
	check(d.text.text.begins_with("MIT License") and not d.text.editable, "it opens on the first entry, read-only")
	check(d.show_title("rayon 1.12.0: LICENSE-MIT") and d.text.text == "rayon's MIT text\n", "choosing an entry shows its text")
	d._on_selected(0)
	check(d.text.text == "rayon's MIT text\n", "clicking a heading changes nothing")
	d.queue_free()

