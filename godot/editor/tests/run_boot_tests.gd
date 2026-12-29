extends SceneTree
## BOOT tests: the editor starts through boot.tscn, which has no class_name dependencies; a script that cannot compile (a stale script class cache,
## a renamed class) shows "run start_editor.cmd" instead of a blank grey window. Run (from workspace/godot/editor):
##   ..\Godot_v4.8-stable_win64_console.exe --headless --path . -s res://tests/run_boot_tests.gd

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
	print("EXPECTED-ENGINE-ERRORS: 6")  # the broken scripts below print their parse errors
	test_project_entry()
	test_blas_threads()
	test_dpi_layer()
	test_python_path()
	await test_stale_cache()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


func test_project_entry() -> void:
	print("BOOT: the project starts boot.tscn")
	check(str(ProjectSettings.get_setting("application/run/main_scene")) == "res://boot.tscn", "run/main_scene = boot.tscn")
	var src := FileAccess.get_file_as_string("res://boot.gd")
	var rx := RegEx.create_from_string("(?m)^\\s*(?:var|const|func)[^#\n]*\\b(EditorContext|Shell|Shortcuts|MapView|Document|BuildPlay|AssetsPanel)\\b")
	check(rx.search(src) == null and not src.contains("
class_name "), "boot.gd names no editor class (it must compile when the class cache is stale)")
	var boot = load("res://boot.gd").new()
	check(boot.script_problem(load("res://ui/main.gd")) == "", "the real main script is fine")
	boot.free()


func test_blas_threads() -> void:
	print("BOOT: the Python tools the editor starts get one BLAS thread")
	var before := OS.get_environment("OPENBLAS_NUM_THREADS")
	OS.unset_environment("OPENBLAS_NUM_THREADS")
	var boot = load("res://boot.gd").new()
	boot.limit_blas_threads()
	var out: Array = []
	OS.execute(Paths.python(), ["-c", "import os; print(os.environ.get('OPENBLAS_NUM_THREADS'))"], out, true)
	check(out.size() > 0 and str(out[0]).strip_edges() == "1", "a tool started by the editor sees it")
	OS.set_environment("OPENBLAS_NUM_THREADS", "2")
	boot.limit_blas_threads()
	check(OS.get_environment("OPENBLAS_NUM_THREADS") == "2", "a setting of the user's stays")
	boot.free()
	if before == "":
		OS.unset_environment("OPENBLAS_NUM_THREADS")
	else:
		OS.set_environment("OPENBLAS_NUM_THREADS", before)


## start_editor.cmd gives Godot each monitor's real pixels through a compatibility layer; the game and the tools must not inherit it.
func test_dpi_layer() -> void:
	print("BOOT: the DPI layer of the start script stays with the editor")
	var cmd := FileAccess.get_file_as_string("res://start_editor.cmd")
	var at := cmd.find('set "__COMPAT_LAYER=HighDpiAware"')
	check(at > cmd.find("--import >nul") and at < cmd.find('start "" "%GODOT%"') and at > 0, "start_editor.cmd sets it for the editor")
	var boot = load("res://boot.gd").new()
	check(boot.dpi_layers("HighDpiAware", false) == "" and boot.dpi_layers("RunAsInvoker HIGHDPIAWARE", false) == "RunAsInvoker", "taken out, the user's own layers stay")
	check(boot.dpi_layers("", true) == "HighDpiAware" and boot.dpi_layers("RunAsInvoker HighDpiAware", true) == "RunAsInvoker HighDpiAware", "put back once for a restart")
	var before := OS.get_environment("__COMPAT_LAYER")
	OS.set_environment("__COMPAT_LAYER", "HighDpiAware")
	boot.set_dpi_layer(false)
	var out: Array = []
	OS.execute(Paths.python(), ["-c", "import os; print(os.environ.get('__COMPAT_LAYER'))"], out, true)
	check(out.size() > 0 and str(out[0]).strip_edges() == "None", "a tool started by the editor does not have it")
	boot.free()
	if before != "":
		OS.set_environment("__COMPAT_LAYER", before)


## IN-2 (docs/work-plans/installer.md): the installer writes the Python it chose into workspace/install.json; every tool start reads it.
func test_python_path() -> void:
	print("BOOT: the Python the installer chose (install.json)")
	var dir := ProjectSettings.globalize_path("res://").path_join("../../build/godot_tests/boot_python").simplify_path()
	DirAccess.make_dir_recursive_absolute(dir)
	var file := dir.path_join("install.json")
	var exe := OS.get_executable_path()  # any file that exists stands in for an interpreter
	var f := FileAccess.open(file, FileAccess.WRITE)
	f.store_string(JSON.stringify({"version": "0.0.0", "python": exe}))
	f.close()
	check(Paths.python_from(file) == exe, "an interpreter that exists is taken")
	f = FileAccess.open(file, FileAccess.WRITE)
	f.store_string(JSON.stringify({"python": dir.path_join("gone/python.exe")}))
	f.close()
	check(Paths.python_from(file) == "", "one that is gone is not (PATH is the fallback)")
	f = FileAccess.open(file, FileAccess.WRITE)
	f.store_string("not json")
	f.close()
	check(Paths.python_from(file) == "", "a broken install.json is ignored")
	check(Paths.python_from(dir.path_join("none.json")) == "", "no install.json: nothing chosen")
	var before := OS.get_environment("JC3_PYTHON")
	OS.set_environment("JC3_PYTHON", "my_python")
	check(Paths.python() == "my_python", "JC3_PYTHON wins over everything")
	if before == "":
		OS.unset_environment("JC3_PYTHON")
	else:
		OS.set_environment("JC3_PYTHON", before)
	var src := ""
	for path in ["res://core/builder_check.gd", "res://core/road_check.gd", "res://core/model_catalog.gd", "res://core/object_info.gd",
			"res://core/stamps/stamp_library.gd", "res://core/vanilla_tables.gd", "res://ui/inspector/audio_preview.gd", "res://ui/map_backdrop.gd"]:
		src += FileAccess.get_file_as_string(path)
	check(not src.contains("\"python\"") and not src.contains("JC3_PYTHON"), "no tool start names its own interpreter: all go through Paths.python()")


func test_stale_cache() -> void:
	print("BOOT: a script that cannot compile shows the message")
	var boot = load("res://boot.gd").new()
	var broken := GDScript.new()
	broken.source_code = "extends Control\nvar x: ClassThatWasRenamedAway\nfunc _ready() -> void:\n\tx = ClassThatWasRenamedAway.new()\n"
	broken.reload()
	check(not broken.can_instantiate() and boot.script_problem(broken) != "", "a script with an unknown class does not compile: " + boot.script_problem(broken))
	check(boot.script_problem(null) != "", "no script at all is a problem too")
	boot.free()
	# the real _ready path with a main script that cannot be used
	var path := "user://boot_broken.gd"
	var f := FileAccess.open(path, FileAccess.WRITE)
	f.store_string("extends Control\nvar y: AnotherRenamedClass\n")
	f.close()
	var b = load("res://boot.gd").new()
	b.main_script_path = path
	root.add_child(b)
	await process_frame
	await process_frame
	var labels: Array = b.find_children("*", "Label", true, false)
	var buttons: Array = b.find_children("*", "Button", true, false)
	check(labels.size() == 1 and (labels[0] as Label).text.contains("script cache is out of date") and (labels[0] as Label).text.contains("start_editor.cmd"), "the window says: script cache out of date, run start_editor.cmd")
	check(buttons.size() == 1 and (buttons[0] as Button).text.contains("Refresh the cache"), "and offers a button that fixes it")
	check(current_scene != null and current_scene.name != "Main" or current_scene == null, "the editor scene was not started")
	b.queue_free()
	DirAccess.remove_absolute(ProjectSettings.globalize_path(path))
	await process_frame
