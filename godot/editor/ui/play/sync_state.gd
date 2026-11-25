class_name SyncState
extends RefCounted
## B2: what is in the game and what is not, as one state for the Play badge and the Game pill. Pure static functions (the suites feed fixtures);
## SyncTracker (ui/play/sync_tracker.gd) collects the inputs from the document, the link and LiveObjects.
##
## Inputs of `evaluate`:
##   running      the live link to the game is up
##   changed      display names of the entities edited since the last build that reached the game (saved or not)
##   saved_older  true when the project file is newer than the installed build but this session saw no edit (changes saved earlier)
##   moved_live   objects moved in the running game since the last build (LiveObjects.moved_live): live only, not in the game files
##   restart      the one-line reason when the last sync plan needs a game restart ("" = none)
## Result: {state, text, tip, level}; level "ok" | "warn" | "info".

const IN_GAME := "in_game"
const CHANGES := "changes"
const MOVED_LIVE := "moved_live"
const RESTART := "restart"
const NOT_RUNNING := "not_running"
const TIP_NAMES := 12  ## entities named in the tooltip before "and N more"


static func evaluate(i: Dictionary) -> Dictionary:
	var changed: Array = i.get("changed", [])
	var moved := int(i.get("moved_live", 0))
	var restart := str(i.get("restart", ""))
	var running := bool(i.get("running", false))
	if restart != "":
		return _r(RESTART, "Restart needed", restart + " Press ▾ > Restart game to put the build into the game.", "warn")
	if not changed.is_empty():
		return _r(CHANGES, "%d change%s not in the game" % [changed.size(), "" if changed.size() == 1 else "s"],
			"Edited since the last build that reached the game (saved or not): %s.\n▶ Play builds and puts them into the game." % names(changed), "warn")
	if bool(i.get("saved_older", false)):
		return _r(CHANGES, "Saved changes not in the game", "The project was saved after the installed build was made. ▶ Play builds and puts it into the game.", "warn")
	if moved > 0:
		return _r(MOVED_LIVE, "Moved live, not in the game files", ("%d object%s moved in the running game: that is a preview, the game files still have the old place. " \
			+ "▶ Play (Sync) keeps the move.") % [moved, "" if moved == 1 else "s"], "info")
	if running:
		return _r(IN_GAME, "In the game", "The running game has what the editor has (the last build).", "ok")
	return _r(NOT_RUNNING, "Game not running", "No live link to the game. ▶ Play starts it with the current build.", "info")


static func _r(state: String, text: String, tip: String, level: String) -> Dictionary:
	return {"state": state, "text": text, "tip": tip, "level": level}


## "A, B, C and 4 more" (TIP_NAMES names at most).
static func names(list: Array) -> String:
	var shown: Array = list.slice(0, TIP_NAMES)
	var s := ", ".join(shown)
	return s if list.size() <= TIP_NAMES else "%s and %d more" % [s, list.size() - TIP_NAMES]


## The project file is newer than the installed build: edits were saved in an earlier session (or without Play) and never installed.
## installed_time = modified time of the installed mod.json (0 = not installed: nothing to compare, the first Play installs everything).
static func saved_older(project_time: int, installed_time: int) -> bool:
	return installed_time > 0 and project_time > installed_time
