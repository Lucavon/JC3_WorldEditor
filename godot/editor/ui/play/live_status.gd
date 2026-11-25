class_name LiveStatus
extends Label
## RL-5 fixes (role-play P1, docs/ui-guidelines.md §4: the status bar mirrors runtime / job state): the live road and terrain state on the main screen while
## anything is going on (a drag's preview, ground and material pending, the road worker preparing, a build in the way, a settle running or due), instead of only
## inside the Live popover, which closes on the first click on the map. Hidden when nothing goes on. It lives in the status bar's "state" section; the tooltip is the
## popover's own detail text. No polling: it follows `LiveRoads.changed` and `LiveTerrain.changed`.

const ROAD_BUSY := ["preview", "working", "preparing", "held", "waiting"]
const TERRAIN_BUSY := ["settling", "working", "held", "waiting"]

var roads: LiveRoads
var terrain: LiveTerrain


func setup(p_roads: LiveRoads, p_terrain: LiveTerrain) -> void:
	roads = p_roads
	terrain = p_terrain
	theme_type_variation = "SmallLabel"
	mouse_filter = Control.MOUSE_FILTER_STOP
	if roads != null:
		roads.changed.connect(refresh)
	if terrain != null:
		terrain.changed.connect(refresh)
	refresh()


## What goes on now, in one line ("" = nothing): the road chip while a road edit is under way, else the terrain chip, else what waits for the settle.
func line() -> String:
	if terrain == null or terrain.state() in ["off", "no_game", "unavailable"]:
		return ""
	if roads != null and roads.state() in ROAD_BUSY:
		return roads.chip_text()
	if terrain.state() in TERRAIN_BUSY:
		return terrain.chip_text()
	var stopped := terrain.settle_status()  # the settle failed or waits for a road problem to be fixed: say so (and what to do) before "applies at the next settle"
	if stopped != "":
		return stopped
	if roads != null and roads.state() == "settle":
		return roads.chip_text()
	if terrain.settle_pending:
		return "Live edits are not in the game's files yet: they are saved when you pause"
	return ""


func refresh() -> void:
	var t := line()
	text = t
	visible = t != ""
	if t == "":
		tooltip_text = ""
		return
	var tip := ""
	if terrain != null and t == terrain.settle_status():
		tip = terrain.settle_hint()
	elif roads != null and roads.state() in ROAD_BUSY + ["settle"]:
		tip = roads.chip_tooltip()
	elif terrain != null:
		tip = terrain.chip_tooltip()
	tooltip_text = tip
