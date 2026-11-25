extends SceneTree
## P1 tests: "last project" per editor session (several editors on one PC no longer share one list). Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_p1_tests.gd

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
	print("P1: the recent-projects file follows the session")
	RecentProjects.session_override = ""
	var shared := RecentProjects.file()
	check(shared == RecentProjects.FILE or RecentProjects.session() != "", "no session: the shared list " + shared)
	RecentProjects.session_override = "tester-b"
	check(RecentProjects.session() == "tester-b" and RecentProjects.file() == "user://recent_projects_tester-b.json", "a named session has its own file: " + RecentProjects.file())
	RecentProjects.session_override = "a b/../c:d"
	check(RecentProjects.session() == "abcd" and RecentProjects.file() == "user://recent_projects_abcd.json", "the name is cleaned: " + RecentProjects.file())
	RecentProjects.session_override = "ux_2"
	check(RecentProjects.file().ends_with("recent_projects_ux_2.json"), "digits and underscores stay")
	RecentProjects.session_override = ""
	# two lists in two files do not touch each other (explicit paths under build/)
	var dir := BuildRunner.workspace().path_join("build/p1_test")
	DirAccess.make_dir_recursive_absolute(dir)
	var proj_a := dir.path_join("pa")
	var proj_b := dir.path_join("pb")
	for p in [proj_a, proj_b]:
		DirAccess.make_dir_recursive_absolute(p)
		var f := FileAccess.open(String(p).path_join("project.json"), FileAccess.WRITE)
		f.store_string("{}")
		f.close()
	var fa := dir.path_join("list_a.json")
	var fb := dir.path_join("list_b.json")
	RecentProjects.save(RecentProjects.push([], proj_a), fa)
	RecentProjects.save(RecentProjects.push([], proj_b), fb)
	check(RecentProjects.load_list(fa) == [proj_a] and RecentProjects.load_list(fb) == [proj_b], "each list keeps its own last project")
	check(RecentProjects.load_list(dir.path_join("none.json")).is_empty(), "no file: empty")
	var pushed := RecentProjects.push([proj_a, proj_b], proj_b.to_upper())
	check(pushed.size() == 2 and str(pushed[0]).to_lower() == proj_b.to_lower(), "pushing a known project moves it to the front")
	# BuildPlay's helpers use the same file by default
	check(BuildPlay.RECENT_FILE == "", "BuildPlay asks RecentProjects for the file")
	DirAccess.remove_absolute(fa)
	DirAccess.remove_absolute(fb)
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)
