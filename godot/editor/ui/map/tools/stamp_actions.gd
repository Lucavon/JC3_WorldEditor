class_name StampActions
extends RefCounted
## UI-4: the Stamp tool's actions (plan §5.3: stamp.commit Enter, stamp.cancel Esc, stamp.fit_selection, stamp.make_pad), bound by the
## BrushPanel and shown as the Stamp tool's panel buttons (MapTool.panel_actions) and in the Tools menu. The two bigger ones live here
## (they were StampOptions buttons): Fit to selection levels the ground under a selected object, Make this a Pad turns the ghost into a
## Pad entity.


## ST-7: the selected prop / static / pad (the models whose footprint the editor knows) gets a Level stamp that fits it.
static func fit_selection(panel) -> void:
	var id: String = str(panel.ctx.selection.primary) if panel.ctx.selection != null else ""
	var doc: Document = panel.ctx.doc
	if id == "" or not doc.has_entity(id):
		panel.post(Messages.WARNING, "Select an object first (Outliner), then Fit to selection")
		return
	var e: Entity = doc.get_entity(id)
	var xf: Array = doc.world_xf(id)
	var pts := PackedVector2Array()
	if e.kind == "pad":
		var sz := Document.xz(e.props.get("size", [30, 20]))
		var ang := deg_to_rad(float(xf[1]))
		var ux := Vector2(cos(ang), sin(ang))
		var uz := Vector2(-sin(ang), cos(ang))
		var h := sz * 0.5
		var c: Vector2 = xf[0]
		for sgn: Vector2 in [Vector2(-1, -1), Vector2(1, -1), Vector2(1, 1), Vector2(-1, 1)]:
			pts.append(c + ux * (sgn.x * h.x) + uz * (sgn.y * h.y))
	else:
		var key := Footprint.entity_key(e)
		var sc := GameXf.scale_prop(e)
		pts = Footprint.world_points(key, xf[0], xf[1], Vector2(sc.x, sc.z)) if key != "" else PackedVector2Array()
	if pts.size() < 4:
		panel.post(Messages.WARNING, "No footprint known for %s (props, statics and pads have one)" % doc.display_name(id))
		return
	var hc := panel.channel("height") as HeightChannel
	if panel.stamp.spec == null or panel.stamp.spec.asset.id != "flat_pad":
		panel.stamp.set_asset(panel.stamps.find("flat_pad"), hc)
	var sp: StampField.Spec = panel.stamp.spec
	var d1 := pts[1] - pts[0]
	var d3 := pts[3] - pts[0]
	sp.centre = (pts[0] + pts[1] + pts[2] + pts[3]) / 4.0
	sp.yaw = atan2(d1.y, d1.x)
	sp.size = Vector2(d1.length(), d3.length()) + Vector2(6, 6)
	sp.mode = "level"
	sp.target_kind = "median"
	panel.stamp.placed = true
	panel.stamp.touch(true)
	panel.post(Messages.INFO, "Ground under %s: Enter levels it (feather %d m)" % [doc.display_name(id), roundi(sp.feather)])


## ST-6: the ghost (a rectangle, rounded, round or hexagon shape) becomes a `pad` entity, which the builder levels, blends, clears and
## surfaces (tools/re/terrain_sites.py): it stays editable on the map and in the Inspector.
static func make_pad(panel) -> void:
	var sp: StampField.Spec = panel.stamp.spec
	var hc := panel.channel("height") as HeightChannel
	if sp == null or hc == null or hc.layer == "":
		panel.post(Messages.WARNING, "Pick a stamp first")
		return
	var shape := pad_shape(sp)
	if shape == "":
		panel.post(Messages.WARNING, "Only the rectangle, rounded, round and hexagon stamps can become a Pad")
		return
	var src := sp.asset.source
	var doc: Document = panel.ctx.doc
	var lp := Placement.local_pos(doc, "pad", hc.layer, sp.centre, NAN)
	var props := Placement.new_props(doc, "pad", hc.layer, lp)
	var deg := rad_to_deg(sp.yaw) if Document.rot(Vector2.RIGHT, 90.0).y > 0.0 else -rad_to_deg(sp.yaw)
	props["yaw"] = snappedf(deg, 0.1)
	props["size"] = [snappedf(sp.size.x, 0.1), snappedf(sp.size.y, 0.1)]
	props["blend"] = maxf(snappedf(sp.feather, 0.5), 0.5)
	if shape != "rect":
		props["shape"] = shape
	if shape == "rounded":
		props["corner"] = snappedf(float(src.get("radius", 0.2)), 0.01)
	if sp.target_kind == "absolute":
		props["pad_y"] = 1024.0 + sp.target_y
	var id := doc.new_id()
	var cmd := Commands.AddEntity.new("pad", hc.layer, props, id)
	cmd.label = "Pad from stamp %s" % sp.asset.name
	doc.execute(cmd)
	panel.stamp.cancel()
	if panel.ctx.selection != null:
		panel.ctx.selection.set_primary(id)
	panel.post(Messages.INFO, "Added %s: a Pad entity (edit it on the map or in the Inspector)" % str(props["name"]))


## The Pad shape of a stamp's spec ("rect" | "rounded" | "ellipse" | "hexagon"); "" = it cannot become a Pad.
static func pad_shape(sp: StampField.Spec) -> String:
	if sp == null or sp.asset.source_type() != "param":
		return ""
	var src := sp.asset.source
	match str(src.get("shape", "rect")):
		"rect":
			return "rect"
		"rrect":
			return "rounded"
		"ellipse":
			return "ellipse"
		"ngon":
			return "hexagon" if int(src.get("n", 6)) == 6 else ""
	return ""
