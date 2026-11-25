class_name LiveRoadsVeg
extends RefCounted
## RL-10 (build/rl10/plan.md, build/reports/rl10-trees.md §6, rl47-lag.md §12, §14): the baked trees, ridge trees and plants a live road corridor clears, and the trees' collision
## with them. LiveRoads' lag chain runs `run` after the material round: the worker's `roads_veg` (the build's own rule: one VEG1 file with every block whose removal set changed,
## against the files the game loaded) -> the game's `veg set PATH` -> the worker's `veg_ack` (what the game did with each block) -> `world vegx 4` (LiveTerrain.want_vegx: once
## things are quiet; the flagged tree patches rebuild from the edited blocks).
##
## **One owner of the state: the worker** (rl47-lag.md §14). A block it sent stays pending until `veg_ack` says what the game did: `applied` (written or unchanged), `kept` (the
## game keeps it for the tile's stream-in, review2 #3: the DLL applies it when the tile loads, as `rl set` does for a piece) or `refused` (+ the reason: the block is "owed": the
## worker sends what the game lacks with the NEXT `roads_veg`, an empty set too). The worker's counts (`removed` = instances the game holds cleared, `pending`, `kept`) are what
## the chip says; the editor keeps no second tally. No timer, no polling:
## - a kept block is only shown ("trees: waiting for the area to load"); a `veg persist list` at natural moments (a new chain, a selected road) says which are applied by now
##   (they are acked `applied`; the game's list no longer holding one is acked `refused`: the worker sends it again);
## - `stale base` is asked again at once (`stale`: the worker reads that file again), at most MAX_STALE times;
## - every other refusal and a whole `veg set` that failed (timeout, link down) are owed: the next road edit's stage sends them (the chip tail says "rest of the trees at the next settle"
##   meanwhile).
##
## **Persistence.** The DLL keeps a copy of every block it edited (re-applied when the tile streams in again). After a sync that holds what was live LiveTerrain.after_sync sends
## `veg persist clear` (registered here when a payload goes out: the one place with `lt persist clear` and `rl forget all`).

const SET_TIMEOUT_MS := 8000
const MAX_STALE := 3  ## `stale base` asked again this often per block, then it is left to the settle

var roads: LiveRoads
var support := "unknown"  ## the game's `veg` commands: "unknown" | "ok" | "old" (no such command: a mod older than this editor) | "gate" (the game switched live trees off itself)
var why := ""  ## non-empty: some trees of the last edits wait for the settle (why)
var rest := false  ## the worker: a corridor the build had cleared moved, so what it cleared comes back only with the settle's files
var cleared := 0  ## instances the game holds cleared live now (the worker's `removed`: blocks the game applied)
var back := 0  ## blocks the last call gave their file's list back (an undo, a road moved away)
var owed := false  ## the worker holds corridor rects no `roads_veg` call has looked at yet (a final said `material_pending`)
var pending := 0  ## blocks the worker sent that the game has not applied (kept for the stream-in, owed after a refusal, no answer)
var kept := 0  ## ... of them the game keeps for the tile's stream-in
var waiting: Dictionary = {}  ## "L,tx,tz,tl,layer" -> the block's ack row: what the game keeps (the map for the list that says when it is applied)
var _stale: Dictionary = {}  # tile key "L,tx,tz,tl" -> how often `stale base` came back
var _rects: Array = []  # the worker's corridor rects (world metres) of this chain's `roads_veg` calls: the area `world vegx 4` covers after the blocks went in


func _init(p_roads: LiveRoads) -> void:
	roads = p_roads


## The game's answer to `veg persist list` decides whether the mod has live trees and its gate is on.
func probe() -> void:
	roads.link.request("veg persist list", _on_probe, 5000)


func _on_probe(r: Dictionary) -> void:
	var text := str(r.get("error", ""))
	if r.get("ok", false):
		support = "ok"
	elif "[live_veg]" in text:
		support = "gate"
		why = text
	elif GameLink.is_unknown_command(text):
		support = "old"
	roads.changed.emit()


## A new game session, Live roads switched on, or a sync: what was assumed about the game's trees and the worker's blocks is void.
func reset(forget_support := false) -> void:
	why = ""
	rest = false
	cleared = 0
	back = 0
	owed = false
	pending = 0
	kept = 0
	waiting.clear()
	_stale.clear()
	if forget_support:
		support = "unknown"


## A final reply said what the worker holds for the trees: its `material_pending` rects are the trees' too (the same corridor boxes).
func owe(reply: Dictionary) -> void:
	owed = owed or bool(reply.get("material_pending", false))


## The lag chain should run the trees' stage: the game takes `veg`, and the worker holds rects nobody has looked at, or blocks the game refused (owed: it sends them with the next call).
func wanted() -> bool:
	return support == "ok" and (owed or left_over())


## The worker's counts of its last reply (`roads_veg`, `veg_ack`).
func _adopt(d: Dictionary) -> void:
	cleared = int(d.get("removed", 0))
	pending = int(d.get("pending", 0))
	kept = int(d.get("kept", 0))
	roads.changed.emit()


## Which of the kept blocks are applied by now (a natural moment, never a timer): the game's list says which still wait for their tile. Nothing is asked when nothing waits.
func refresh() -> void:
	if waiting.is_empty() or support != "ok" or not roads._link_up():
		return
	roads.link.request("veg persist list", _on_list, 5000)


func _on_list(r: Dictionary) -> void:
	if not r.get("ok", false):
		return
	var state := {}  # "L,tx,tz,tl,layer" -> the game's state of that kept block
	var waits := {}  # ... and whether its set is still pending (never applied: its tile has not streamed in)
	for b in r.get("blocks", []):
		if b is Dictionary and (b.get("tile") is Array) and (b["tile"] as Array).size() >= 3:
			var rk := _row_key(b)
			var st := str(b.get("state", ""))
			state[rk] = st
			waits[rk] = bool(b.get("pending", st == "unloaded" or st == "busy"))  # (the DLL's `pending: true` = not applied yet; a block applied once and streamed out again is not)
	var acks: Array = []
	for k: String in waiting.keys():
		var s: String = state.get(k, "")
		if bool(waits.get(k, false)):
			continue  # still waiting for its tile
		var row: Dictionary = (waiting[k] as Dictionary).duplicate()
		waiting.erase(k)
		if s == "":
			row["result"] = "refused"  # the game no longer holds it (dropped): the worker sends it again
			row["why"] = "dropped by the game"
		else:
			row["result"] = "applied"  # applied when the tile streamed in
		acks.append(row)
	if not acks.is_empty():
		_ack(acks, Callable())


static func _row_key(b: Dictionary) -> String:
	var t: Array = b["tile"]
	return "%d,%d,%d,%d,%s" % [int(b.get("stream_lod", 0)), int(t[0]), int(t[1]), int(t[2]), str(b.get("layer", ""))]


static func _tile_key(b: Dictionary) -> String:
	var t: Array = b["tile"]
	return key_of([int(b.get("stream_lod", 0)), int(t[0]), int(t[1]), int(t[2])])


## The key of a tile block: "L,tx,tz,tl" (the worker's `stale` form is the array [L, tx, tz, tl]).
static func key_of(key: Array) -> String:
	return "%d,%d,%d,%d" % [int(key[0]), int(key[1]), int(key[2]), int(key[3])]


## One `roads_veg` call (`stale`: blocks to read and send again), then `veg set`, then `veg_ack`; `then()` once everything is answered (or failed). Never stops the chain.
func run(stale: Array, then: Callable) -> void:
	var lt := roads.lt
	lt.ensure_worker()
	var req := {"op": "roads_veg", "out": lt.out_path(), "stroke": lt.next_stroke()}
	if stale.is_empty():
		why = ""  # (a stage of the chain decides afresh; blocks the game left over are still counted by `tail`)
		back = 0
		_rects = []
		refresh()
	else:
		req["stale"] = stale
	lt.worker.request(req, _on_reply.bind(then))


func _on_reply(r: Dictionary, then: Callable) -> void:
	if not r.get("ok", false):
		why = "worker: %s" % str(r.get("error", "?"))
		then.call()
		return
	if r.get("settle") != null:
		then.call()  # a build is replacing the files: the corridor changes stay in the worker for the next call
		return
	owed = false
	rest = bool(r.get("rest_at_settle", false))
	back = maxi(back, int(r.get("restored", 0)))  # (a later call must not forget what the chain's gave back)
	_adopt(r)
	if r.get("rects") is Array:
		_rects.append_array(r["rects"])
	var payload := str(r.get("payload", "")) if r.get("payload") != null else ""
	if payload == "":
		var skipped: Array = r.get("skipped", [])
		if cleared == 0 and pending == 0 and not skipped.is_empty() and skipped[0] is Dictionary:
			why = str((skipped[0] as Dictionary).get("why", "?"))
		then.call()
		return
	var rows := _rows_of(payload)
	roads.lt.forget_on_sync("veg persist clear")  # (a block went to the game: its kept copy is what the sync's `veg persist clear` drops)
	roads.link.request("veg set " + payload, _on_set.bind(payload, rows, then), SET_TIMEOUT_MS)


## The VEG1 file's blocks as ack rows (one per layer): {stream_lod, tile, layer}.
static func _rows_of(path: String) -> Array:
	var out: Array = []
	var d = JSON.parse_string(FileAccess.get_file_as_string(path)) if FileAccess.file_exists(path) else null
	if not (d is Dictionary):
		return out
	for b in (d as Dictionary).get("blocks", []):
		if b is Dictionary and (b.get("tile") is Array) and (b["tile"] as Array).size() >= 3:
			out.append({"stream_lod": int(b.get("stream_lod", 0)), "tile": [int(b["tile"][0]), int(b["tile"][1]), int(b["tile"][2])], "layer": str(b.get("layer", ""))})
	return out


## A `veg set` row of a block the game keeps for its tile's stream-in. The DLL's one format (live_veg.cpp `KeepPending`, rl10-trees.md 7.2):
## `{stream_lod, tile, layer, file, removed, y, kept: true, state: "unloaded", why}`. An empty set on an unloaded block keeps nothing (`unchanged: true`, the file
## streams in: not kept), and a game without the keeping refuses `stream patch not loaded` (a `refused` row: owed, the next road edit sends it).
static func _kept(b: Dictionary) -> bool:
	return bool(b.get("kept", false)) or str(b.get("state", "")) == "unloaded"


## `veg set` answered: per block written / unchanged / kept for its stream-in / refused (a refusal names its reason): the worker is told (`veg_ack`).
func _on_set(r: Dictionary, path: String, rows: Array, then: Callable) -> void:
	if FileAccess.file_exists(path):
		DirAccess.remove_absolute(path)  # consumed (the DLL read it when it answered)
	var acks: Array = []
	var written := false
	var again: Array = []  # tiles refused `stale base`: asked again at once
	if not r.get("ok", false):
		var text := str(r.get("error", "failed"))
		if "[live_veg]" in text:
			support = "gate"
			why = text
		elif GameLink.is_unknown_command(text):
			support = "old"
			why = GameLink.OLD_MOD
		elif "offline" in text or "timeout" in text:
			why = "the game did not answer"
		else:
			why = "the game refused the trees: %s" % text
		for row: Dictionary in rows:  # (the game took none of them: owed, the next stage sends them)
			acks.append(_with(row, "refused", text))
	else:
		var by_key := {}
		for b in r.get("blocks", []):
			if b is Dictionary and (b.get("tile") is Array) and (b["tile"] as Array).size() >= 3:
				by_key[_row_key(b)] = b
		for row: Dictionary in rows:
			var k := _row_key(row)
			var b: Dictionary = by_key.get(k, {})
			var reason := str(b.get("refused", ""))
			if b.is_empty():
				acks.append(_with(row, "refused", "the game's answer does not name this block"))
			elif _kept(b):
				waiting[k] = _with(row, "", "")
				acks.append(_with(row, "kept", ""))
			elif reason != "":
				waiting.erase(k)
				acks.append(_with(row, "refused", reason))
				if reason.begins_with("stale base"):
					var tk := _tile_key(row)
					var n := int(_stale.get(tk, 0)) + 1
					_stale[tk] = n
					if n < MAX_STALE:
						again.append([int(row["stream_lod"]), int(row["tile"][0]), int(row["tile"][1]), int(row["tile"][2])])
					else:
						why = "the game holds other trees than the build's file there (stale base)"
				elif "not loaded" not in reason:
					why = "the game refused some trees: %s" % reason
			else:
				waiting.erase(k)
				_stale.erase(_tile_key(row))
				acks.append(_with(row, "applied", ""))
				written = written or bool(b.get("written", false))
	if written:
		roads.lt.want_vegx(_rects)  # (the flagged tree patches rebuild from the edited blocks; near vegetation re-samples with them: over the corridors only)
	_ack(acks, func() -> void:
		if not again.is_empty():
			run(again, then)
			return
		if not left_over() and support == "ok":
			why = ""  # (everything the game refused before is in, or kept for its tile)
		roads.changed.emit()
		then.call())


static func _with(row: Dictionary, result: String, text: String) -> Dictionary:
	var d := row.duplicate()
	if result != "":
		d["result"] = result
	if text != "":
		d["why"] = text
	return d


## The worker is told what the game did with its blocks (its counts come back); `done()` once it answered (or failed).
func _ack(rows: Array, done: Callable) -> void:
	if rows.is_empty():
		if done.is_valid():
			done.call()
		return
	var lt := roads.lt
	lt.ensure_worker()
	lt.worker.request({"op": "veg_ack", "blocks": rows}, func(r: Dictionary) -> void:
		if r.get("ok", false):
			_adopt(r)
		if done.is_valid():
			done.call())


# --- words ---------------------------------------------------------------------------------------

## The chip's part for the trees ("" = none).
func part() -> String:
	if kept > 0:
		return "trees: %d cleared live, the rest waiting for the area to load" % cleared if cleared > 0 else "trees: waiting for the area to load"
	if cleared > 0:
		return "trees: %d cleared live" % cleared
	if back > 0:
		return "trees back"
	return ""


## What waits for the settle ("" = nothing): the last stage's reason, the worker's "comes back with the files", or blocks the game neither applied nor keeps (owed: the next road edit
## sends them again).
func tail() -> String:
	return " · rest of the trees at the next settle" if rest or why != "" or left_over() else ""


## Blocks sent that the game has neither applied nor keeps for its tile (refused: owed).
func left_over() -> bool:
	return pending > kept


func tooltip_lines() -> PackedStringArray:
	var lines := PackedStringArray()
	if cleared > 0:
		lines.append("Trees: %d baked trees and plants are cleared along the new line in the game, with their collision." % cleared)
	if kept > 0:
		var tiles := {}
		for k: String in waiting:
			tiles[k.get_slice(",", 0) + "," + k.get_slice(",", 1) + "," + k.get_slice(",", 2) + "," + k.get_slice(",", 3)] = true
		lines.append("The game has not loaded the trees of %d tile%s yet: it keeps the edit and applies it when the area streams in (this line is brought up to date with your next road edit or selection)." % [
			maxi(tiles.size(), 1), "" if tiles.size() <= 1 else "s"])
	if rest:
		lines.append("Trees the build had cleared along the old line of a road come back with the settle or ▶ Play.")
	if why != "":
		lines.append("The rest of the trees at the next settle: %s." % LiveRoadsText.settle(why))
	elif left_over():
		lines.append("Some trees the game would not take wait for the next settle (a road edit sends them again).")
	return lines
