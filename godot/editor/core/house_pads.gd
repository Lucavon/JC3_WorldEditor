class_name HousePads
extends RefCounted
## HL-6 (docs/research/HL_houses_live.md §9): when a house is dropped (the end of a drag of a building that moves live), the ground under
## it is levelled through the stamp path the Sculpt tab uses (a Flat pad stamp, mode level, median ground: what the builder's pad does),
## as one undo step "Level ground under <house>". The tiles change, so Live terrain streams the new ground into the game; the house is
## then re-placed on it. A second drop of the same house replaces its previous auto pad in the same step when nothing else touched
## those tiles since (no trail of pads); otherwise the old pad stays (it is an ordinary sculpt edit, Ctrl+Z removes it). The build keeps
## both: the sculpt tiles and the building's own pad (terrain_sites) agree.
## Footprint: the library unit's (units/<id>.json), else the building's site of the last build (work/buildings/sites.json).

var ctx: EditorContext
var live: LiveObjects
var enabled := true
var lib := ""  ## "" = build/house_lib
var panel_finder := Callable()  ## () -> the sculpt service (default: ctx.sculpt, which the brush feature registers)
var levelled := 0  ## pads committed (tests)
var last_info := ""
var _last: Dictionary = {}  # entity id -> the TileStroke-like command of its last auto pad


func _init(p_ctx: EditorContext, p_live: LiveObjects) -> void:
	ctx = p_ctx
	live = p_live


func _panel():
	if panel_finder.is_valid():
		return panel_finder.call()
	return ctx.sculpt


## Live terrain finds new sculpt stores on its next frame (LiveTerrain._scan); run that now.
func _watch_now() -> void:
	if ctx.live_terrain != null:
		ctx.live_terrain._scan()


## Footprint {size: Vector2 (along the house's X, Z), margin, blend} or {} when unknown.
func footprint(id: String) -> Dictionary:
	var e: Entity = ctx.doc.get_entity(id)
	var margin := float(e.props.get("margin", 3.0))
	var blend := float(e.props.get("blend", 14.0))
	var unit := str(e.props.get("unit", ""))
	if unit != "":
		var dir := lib if lib != "" else ProjectSettings.globalize_path("res://").path_join("../../build/house_lib").simplify_path()
		var f := FileAccess.open(dir.path_join("units/%s.json" % unit), FileAccess.READ)
		if f != null:
			var u = JSON.parse_string(f.get_as_text())
			if u is Dictionary and u.get("footprint") is Array:
				var fp: Array = u["footprint"]
				return {"size": Vector2(float(fp[2]) - float(fp[0]), float(fp[3]) - float(fp[1])), "margin": margin, "blend": blend}
	var build := str(ctx.project.get("build", ""))
	var sf := FileAccess.open(build.path_join("work/buildings/sites.json"), FileAccess.READ) if build != "" else null
	if sf != null:
		var s = JSON.parse_string(sf.get_as_text())
		for site: Dictionary in (s.get("sites", []) if s is Dictionary else []):
			if str(site.get("name", "")) == str(e.props.get("name", "")) and site.get("building") is Array:
				return {"size": Vector2(float(site["building"][0]), float(site["building"][1])), "margin": margin, "blend": blend}
	return {}


## Levels the ground under a dropped house. True when a pad was committed.
func level(id: String) -> bool:
	if not enabled or not ctx.doc.has_entity(id) or ctx.doc.frozen:
		return false
	var fp := footprint(id)
	var panel = _panel()
	if fp.is_empty() or panel == null or not panel.prepare():
		last_info = "no footprint" if fp.is_empty() else "no Sculpt panel"
		return false
	var hc := panel.channel("height") as HeightChannel
	var asset: StampAsset = panel.stamps.find("flat_pad")
	_watch_now()  # a store prepare() just made must be Live terrain's baseline BEFORE the pad, or the pad never reaches the game
	if hc != null and hc.src == null:
		last_info = "the island's heights are still loading"
		return false
	if hc == null or hc.store == null or asset == null:
		last_info = "no height tiles / Flat pad stamp"
		return false
	var xf: Array = ctx.doc.world_xf(id)
	var sp := StampField.Spec.new()
	sp.asset = asset
	sp.centre = xf[0]
	var u := Document.rot(Vector2.RIGHT, float(xf[1]))  # the house's X axis on the map (editor yaw convention)
	sp.yaw = atan2(u.y, u.x)
	sp.size = (fp["size"] as Vector2) + Vector2.ONE * 2.0 * float(fp["margin"])
	sp.feather = maxf(float(fp["blend"]), 1.0)
	sp.mode = "level"
	sp.target_kind = "median"
	asset.prepare(sp.size)
	var prev = _last.get(id)
	var reverted := false
	if prev is TileStroke and _untouched(prev):
		(prev as TileStroke).undo(ctx.doc)  # back to the ground before the previous auto pad; folded into this step below
		reverted = true
	var cmd = hc.place_stamp(sp)
	if cmd == null:
		if reverted:
			(prev as TileStroke).do(ctx.doc)
		last_info = "the pad touches no island tile"
		return false
	var step := _merge(prev if reverted else null, cmd as TileStroke, hc, "Level ground under %s" % ctx.doc.display_name(id))
	ctx.doc.execute(step)
	_last[id] = step
	levelled += 1
	last_info = "levelled %.0f x %.0f m%s" % [sp.size.x, sp.size.y, " (previous pad replaced)" if reverted else ""]
	panel.note_stroke(Rect2(sp.centre - sp.size, sp.size * 2.0))
	live.mark_dirty(id)  # the house goes onto the new ground (pose_now reads the sculpted ground)
	return true


## True when every tile the stroke wrote still holds what it wrote (nothing else edited them since).
func _untouched(s: TileStroke) -> bool:
	for p: Array in s.parts:
		var st: TileStore = p[3]
		var cur = st.get_tile(p[0])
		var now = null if cur == null else st._bytes(cur)
		if now != TileStroke._unpack(p[2]):
			return false
	return true


## One step: from the ground with `prev` applied to the ground with `cmd` applied instead (prev may be null = just cmd).
static func _merge(prev, cmd: TileStroke, hc: HeightChannel, label: String) -> TileStroke:
	var by: Dictionary = {}  # tile -> [before, after, store]
	if prev != null:
		for p: Array in (prev as TileStroke).parts:
			by[p[0]] = [TileStroke._unpack(p[2]), TileStroke._unpack(p[1]), p[3]]  # prev's after -> the ground under it
	for p: Array in cmd.parts:
		var b = TileStroke._unpack(p[1])
		if by.has(p[0]):
			b = by[p[0]][0]  # still prev's after: the step starts from the pad being replaced
		by[p[0]] = [b, TileStroke._unpack(p[2]), p[3]]
	var raw: Array = []
	for t: Vector2i in by:
		raw.append([t, by[t][0], by[t][1], by[t][2]])
	return TileStroke.new(hc.store, cmd.layer, raw, label)
