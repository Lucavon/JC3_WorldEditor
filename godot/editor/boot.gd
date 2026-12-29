extends Control
## The editor's real entry point (project main scene = boot.tscn). It has NO class_name dependencies on purpose: when Godot's script class
## cache is out of date (a script was moved, renamed or added since the last import) the real main scene cannot compile and would open as
## a blank grey window. Here the main script is checked first; if it cannot be used, the window says what to do instead
## ("run start_editor.cmd") and offers to fix it with one button (refresh the cache, restart).

const MAIN_SCENE := "res://main.tscn"
const MAIN_SCRIPT := "res://ui/main.gd"
const LAYER_VAR := "__COMPAT_LAYER"
const DPI_LAYER := "HighDpiAware"

var main_script_path := MAIN_SCRIPT  ## tests point this at a script that cannot compile
var _msg: Label
var _fix: Button


func _ready() -> void:
	limit_blas_threads()
	set_dpi_layer(false)
	var problem := script_problem(load(main_script_path))
	if problem == "":
		var packed: PackedScene = load(MAIN_SCENE)
		if packed != null:
			get_tree().change_scene_to_packed.call_deferred(packed)
			return
		problem = "the main scene could not be loaded"
	show_problem(problem)


## Every Python tool the editor starts inherits this. numpy's OpenBLAS commits 32 MB per CPU thread in each process at import, so a tool's pool of one
## worker per CPU thread can run a PC with many threads out of commit (build/reports/friend-oom.md; a build's own tools get the same from steps/context.py).
func limit_blas_threads() -> void:
	if not OS.has_environment("OPENBLAS_NUM_THREADS"):
		OS.set_environment("OPENBLAS_NUM_THREADS", "1")


## start_editor.cmd starts the editor with Windows' HighDpiAware compatibility layer: Godot 4.8 only knows the primary monitor's scale (it asks
## for system DPI awareness), so on a monitor with another scale Windows would stretch the finished picture (small or blurred). The layer is
## inherited through the environment: off = the programs the editor starts (the game, Python) do not get it, on = for starting the editor again.
func set_dpi_layer(on: bool) -> void:
	var layers := dpi_layers(OS.get_environment(LAYER_VAR), on)
	if layers != "":
		OS.set_environment(LAYER_VAR, layers)
	elif OS.has_environment(LAYER_VAR):
		OS.unset_environment(LAYER_VAR)


## The space-separated layer list `value` with or without ours; the user's own layers stay. Pure.
static func dpi_layers(value: String, on: bool) -> String:
	var out := Array(value.split(" ", false)).filter(func(l: String) -> bool: return l.to_lower() != DPI_LAYER.to_lower())
	if on:
		out.append(DPI_LAYER)
	return " ".join(PackedStringArray(out))


## "" when the script compiles and can be instantiated; else why not.
func script_problem(script: Script) -> String:
	if script == null:
		return "the main script could not be loaded"
	if script is GDScript and not (script as GDScript).can_instantiate():
		return "the main script does not compile (a class it uses is not in Godot's script cache)"
	return ""


## The window that replaces the editor: a plain label and a button, nothing from the editor's own code.
func show_problem(problem: String) -> void:
	set_anchors_preset(Control.PRESET_FULL_RECT)
	var bg := ColorRect.new()
	bg.color = Color(0.13, 0.14, 0.16)
	bg.set_anchors_preset(Control.PRESET_FULL_RECT)
	add_child(bg)
	var box := VBoxContainer.new()
	box.set_anchors_preset(Control.PRESET_CENTER)
	box.custom_minimum_size = Vector2(620, 0)
	box.position = Vector2(-310, -110)
	add_child(box)
	_msg = Label.new()
	_msg.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_msg.text = "The editor's script cache is out of date: run start_editor.cmd\n\n(%s.)\n\nstart_editor.cmd refreshes the cache and opens the editor. You can also press the button: it does the same here." % problem
	box.add_child(_msg)
	_fix = Button.new()
	_fix.text = "Refresh the cache and restart the editor"
	_fix.pressed.connect(_fix_now)
	box.add_child(_fix)


## What start_editor.cmd does: `godot --headless --import`, then start the editor again with the same arguments.
func _fix_now() -> void:
	_fix.disabled = true
	_msg.text = "Refreshing the script cache (a few seconds)..."
	await get_tree().process_frame
	await get_tree().process_frame
	var exe := OS.get_executable_path()
	var console := exe.replace(".exe", "_console.exe")
	var project := ProjectSettings.globalize_path("res://")
	var log_dir := project.path_join("../../build/logs").simplify_path()  # (the import is a Godot run of its own: its engine log must not rotate the user-data logs folder, see SessionLog)
	DirAccess.make_dir_recursive_absolute(log_dir)
	OS.execute(console if FileAccess.file_exists(console) else exe, ["--headless", "--path", project, "--log-file", log_dir.path_join("import__godot.log"), "--import"])
	var args: PackedStringArray = ["--path", project]
	var user := OS.get_cmdline_user_args()
	if not user.is_empty():
		args.append("--")
		args.append_array(user)
	set_dpi_layer(true)
	OS.create_process(exe, args)
	get_tree().quit()
