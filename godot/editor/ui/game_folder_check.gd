class_name GameFolderCheck
extends Node
## UF-3: warns when the dropzone holds files the editor did not install (another mod may change what is seen in the game). The comparison is the merger's
## (`modmerge.py check --json`, tools/modmerge/folder_check.py: the install record, so no marker file anywhere; its false-alarm rules are there). It runs in
## the background after the editor opened and after each Build / Install chain, never blocks Play, and is a runtime state: set_problems (guidelines §4), plus
## one toast when the list is new. "Keep them, don't warn again" remembers a hash of the list per user: one new file warns again.

const SOURCE := "game_folder"
const CFG := "user://game_folder.cfg"
const SHOW_MAX := 400  ## rows of the list; the rest is counted

var ctx: EditorContext
var result: Dictionary = {}  ## the last answer ({} = none yet)
var cfg_path := CFG
var run_script := Callable()  ## (args: Array) -> String, the merger's output; tests replace it
var _thread: Thread
var _dialog: AcceptDialog
var _confirm: ConfirmationDialog


func setup(p_ctx: EditorContext, shell: Shell) -> void:
	ctx = p_ctx
	for a: Array in [["build.check_game_folder", "Check the game's mod folder"], ["build.show_foreign_files", "Show foreign files in the mod folder"]]:
		if not ctx.shortcuts.has_action(a[0]):
			ctx.shortcuts.register(a[0], a[1], [], Shortcuts.GLOBAL)
	shell.bind_action("build.check_game_folder", func() -> void: start(true), {"label": "Check the game's mod folder", "keywords": ["dropzone", "other mods", "clean", "conflict"],
		"tooltip": "Looks for files in the game's mod folder (dropzone) that the editor did not install; they can change what you see in the game",
		"available": func() -> String: return "Checking now" if _thread != null else ""})
	shell.bind_action("build.show_foreign_files", show_files, {"label": "Show foreign files in the mod folder", "keywords": ["dropzone", "other mods", "move aside"],
		"available": func() -> String: return "" if _has_files() else "The mod folder holds nothing foreign"})
	shell.add_action_item("Build", ctx.actions.label("build.check_game_folder"), "build.check_game_folder")
	shell.add_action_item("Build", ctx.actions.label("build.show_foreign_files"), "build.show_foreign_files")


## The checks only ever look at the real game in the real editor: a test or a shot driver (JC3_LINK_FILE) passes JC3_GAME_ROOT if it wants one.
static func allowed() -> bool:
	return OS.has_environment("JC3_GAME_ROOT") or (DisplayServer.get_name() != "headless" and not OS.has_environment("JC3_LINK_FILE"))


func start(by_hand: bool = false) -> void:
	if _thread != null or not (allowed() or run_script.is_valid()):
		return
	_thread = Thread.new()
	_thread.start(func() -> void:
		var d := parse(_merger(["check", "--json"]))
		_done.call_deferred(d, by_hand))


func _done(d: Dictionary, by_hand: bool) -> void:
	_thread.wait_to_finish()
	_thread = null
	apply(d, by_hand)


func _exit_tree() -> void:
	if _thread != null:
		_thread.wait_to_finish()
		_thread = null


func _merger(args: Array) -> String:
	if run_script.is_valid():
		return str(run_script.call(args))
	var a: Array = ["-X", "utf8", Paths.workspace().path_join("tools/modmerge.py")]
	if OS.has_environment("JC3_GAME_ROOT"):
		a.append_array(["--root", OS.get_environment("JC3_GAME_ROOT")])
	a.append_array(args)
	var out: Array = []
	OS.execute(Paths.python(), a, out, true)
	return "".join(PackedStringArray(out.map(func(x) -> String: return str(x))))


## The last JSON line of the merger's output; {} when there is none.
static func parse(text: String) -> Dictionary:
	var last := ""
	for line: String in text.split("\n", false):
		if line.strip_edges().begins_with("{"):
			last = line
	var d = JSON.parse_string(last) if last != "" else null
	return d if d is Dictionary else {}


## What the warning says, from an answer of `check`. "" = nothing to say.
static func warning_text(d: Dictionary) -> String:
	var parts: Array = []
	var nf := (d.get("foreign", []) as Array).size()
	var nc := (d.get("changed", []) as Array).size() + (d.get("missing", []) as Array).size()
	if nf > 0:
		parts.append("The game's mod folder (dropzone) holds %d file%s the editor did not install: another mod may change what you see in the game." % [nf, "" if nf == 1 else "s"])
	if nc > 0:
		parts.append("%d file%s the editor installed %s changed or gone." % [nc, "" if nc == 1 else "s", "is" if nc == 1 else "are"])
	return " ".join(parts)


func apply(d: Dictionary, by_hand: bool = false) -> void:
	result = d
	var state := str(d.get("state", ""))
	if state == "interrupted":
		ctx.messages.set_problems(SOURCE, [{"severity": "warning", "text": "An install into the game's mod folder was interrupted. ▶ Play stops until it is rolled back (the Mods window: Rollback)."}])
		return
	var text := warning_text(d)
	if text == "":
		ctx.messages.set_problems(SOURCE, [])
		if by_hand:
			ctx.messages.post(Messages.INFO, "The game's mod folder holds only what the editor installed")
		return
	var fix := {"label": "Show files", "action": "build.show_foreign_files"}
	ctx.messages.set_problems(SOURCE, [{"severity": "warning", "text": text, "action": fix}])
	if by_hand or list_hash(d) != _kept_hash():
		ctx.messages.post(Messages.WARNING, text, {"action": fix})


static func list_hash(d: Dictionary) -> String:
	return ",".join(PackedStringArray((d.get("foreign", []) as Array) + (d.get("changed", []) as Array) + (d.get("missing", []) as Array))).sha1_text()


func _kept_hash() -> String:
	var cf := ConfigFile.new()
	return str(cf.get_value("kept", "list", "")) if cf.load(cfg_path) == OK else ""


## "Keep them, don't warn again": the problem stays listed, the toast stays quiet until the list changes.
func keep() -> void:
	var cf := ConfigFile.new()
	cf.set_value("kept", "list", list_hash(result))
	cf.save(cfg_path)


func _has_files() -> bool:
	return warning_text(result) != ""


# --- the list -------------------------------------------------------------------------------------

## [[folder, count, first rows ...]]: files by their top folder.
static func grouped(files: Array) -> Dictionary:
	var out := {}
	for f: String in files:
		var top := f.get_slice("/", 0) if f.contains("/") else "(top level)"
		if not out.has(top):
			out[top] = []
		(out[top] as Array).append(f)
	return out


func show_files() -> void:
	if _dialog == null:
		_dialog = AcceptDialog.new()
		_dialog.title = "The game's mod folder"
		_dialog.ok_button_text = "Close"
		_dialog.add_button("Keep them, don't warn again", true, "keep")
		_dialog.add_button("Move aside...", false, "move")
		_dialog.custom_action.connect(func(a: StringName) -> void:
			if a == &"keep":
				keep()
				_dialog.hide()
				ctx.messages.post(Messages.INFO, "No more warnings about these files; a new one warns again")
			elif a == &"move":
				_ask_move())
		var tree := Tree.new()
		tree.name = "Files"
		tree.hide_root = true
		tree.custom_minimum_size = Vector2(640, 380)
		_dialog.add_child(tree)
		add_child(_dialog)
	var tree: Tree = _dialog.get_node("Files")
	tree.clear()
	var root := tree.create_item()
	var shown := 0
	for section: Array in [["Not installed by the editor", "foreign"], ["Changed since the install", "changed"], ["Gone since the install", "missing"]]:
		var files: Array = result.get(section[1], [])
		if files.is_empty():
			continue
		var head := tree.create_item(root)
		head.set_text(0, "%s (%d)" % [section[0], files.size()])
		var groups := grouped(files)
		for top: String in groups:
			var g := tree.create_item(head)
			g.set_text(0, "%s (%d)" % [top, (groups[top] as Array).size()])
			g.collapsed = (groups[top] as Array).size() > 12
			for f: String in groups[top]:
				if shown >= SHOW_MAX:
					break
				tree.create_item(g).set_text(0, f)
				shown += 1
	_dialog.popup_centered()


func _ask_move() -> void:
	var n := (result.get("foreign", []) as Array).size()
	if _confirm == null:
		_confirm = ConfirmationDialog.new()
		_confirm.title = "Move files aside"
		_confirm.ok_button_text = "Move aside"
		_confirm.confirmed.connect(move_aside)
		add_child(_confirm)
	_confirm.dialog_text = "Move %d file%s out of the game's mod folder into special-mods\\_unmanaged? The game stops loading them; this can be undone." % [n, "" if n == 1 else "s"]
	_confirm.popup_centered()


func move_aside() -> void:
	var d := parse(_merger(["move-unmanaged", "--json"]))
	if _dialog != null:
		_dialog.hide()
	if str(d.get("error", "")) != "":
		ctx.messages.post(Messages.WARNING, "Could not move the files: %s" % str(d["error"]))
		return
	var stamp := str(d.get("stamp", ""))
	var undo := func() -> void:
		_merger(["restore-unmanaged", stamp])
		start()
	ctx.messages.post(Messages.INFO, "Moved to special-mods\\_unmanaged\\%s" % stamp, {"action": {"label": "Undo", "call": undo}})
	start()
