class_name FixActions
extends RefCounted
## R3 (plan §R3.1 "Fix actions"): the actions a problem offers as its fix buttons. Each acts on the selected entity (a fix button
## selects the problem's entity first: ProblemMarks.run_fix), says why it cannot run in available(), and is one undo step.
##   province.create_region       a region round the province (its border grown by the region inset), the province its child
##   province.choose_region       the layer's regions as a menu; greyed "no region in this layer" when there is none
##   settlement.add_chaos         the props inside the border that can be destroyed become chaos objects (one undo step); none: Assets › Prop
##   layer.set_terrain_audio_auto the selected entity's layer gets terrain audio auto (layer scope)
##   landmark.pick_building       R3-f: a map pick of the building (PickEntityTool); of = it, the landmark its child
##   transform.bake_heading       R3-c: a border's stored heading goes into its points (the shape stays; children keep their pose)
##   transform.reset_ignored      R3-c: the stored heading / tilt / roll the kind does not show is reset
##   transform.bake_all_headings  R3-Q4: every border of the project at once (Edit menu; one undo step)
##   area.rotate_border / area.move_border   R3-c: turn / move a border's points by a typed angle / to a typed origin
##   edit.trim_border_overlap    UF-6: the selected border cut back at what it overlaps
##   edit.close_border_gaps      UF-7: the selected border's points within reach go onto its neighbours

const REGION_INSET := 64.0  ## regions.py: a region's border lies this far outside its provinces (the default inset)


static func install(ctx: EditorContext, shell: Shell) -> void:
	var sel := func() -> Entity: return ctx.doc.get_entity(ctx.selection.primary) if ctx.selection.size() == 1 else null
	shell.bind_action("edit.trim_border_overlap", func() -> void:
		if BorderSnap.trim(ctx.doc, ctx.selection.primary):
			ctx.messages.post(Messages.INFO, "Border cut back at its neighbour"), {
		"label": "Trim border at its neighbour", "tooltip": "Cuts the selected border back where it overlaps a neighbour, so they share that line (one undo step)",
		"keywords": ["overlap", "province", "region", "fix"],
		"available": func() -> String:
			var e: Entity = sel.call()
			if e == null or not Curves.is_polygon(ctx.doc, e.id):
				return "Select a region, province or settlement"
			var t = BorderSnap.trimmed(ctx.doc, e.id)
			return str(t) if t is String else ""})
	shell.bind_action("edit.close_border_gaps", func() -> void:
		var n := BorderSnap.close_gaps(ctx.doc, ctx.selection.primary)
		if n > 0:
			ctx.messages.post(Messages.INFO, "Moved %d point%s onto the neighbour's border" % [n, "" if n == 1 else "s"])
		else:
			ctx.messages.post(Messages.WARNING, "No neighbour's border within %d m of this one" % int(BorderSnap.CLOSE_DEFAULT)), {
		"label": "Close gaps to neighbours", "tooltip": "Moves this border's points within %d m onto its neighbours, so they share that line with no gap (one undo step)" % int(BorderSnap.CLOSE_DEFAULT),
		"keywords": ["gap", "province", "region", "adjacent", "shared border", "weld"],
		"available": func() -> String:
			var e: Entity = sel.call()
			return "" if e != null and Curves.POLYGON_KINDS.has(e.kind) and Curves.is_polygon(ctx.doc, e.id) else "Select a region, province or settlement"})
	shell.bind_action("province.create_region", func() -> void: create_region(ctx.doc, ctx.selection.primary), {
		"label": "Create region around it", "tooltip": "A new region whose border surrounds this province (one undo step); the province joins it",
		"keywords": ["region", "province", "fix"],
		"available": func() -> String:
			var e: Entity = sel.call()
			return "" if e != null and e.kind == "province" and (e.props.get("points", []) as Array).size() >= 3 else "Select a province with a border"})
	shell.bind_action("province.choose_region", func() -> void: choose_region_menu(ctx, shell), {
		"label": "Choose a region…", "tooltip": "Make this province part of one of the layer's regions",
		"keywords": ["region", "province", "parent", "fix"],
		"available": func() -> String:
			var e: Entity = sel.call()
			if e == null or e.kind != "province":
				return "Select a province"
			return "" if not regions_of_layer(ctx.doc, ctx.doc.layer_of(e.id)).is_empty() else "No region in this layer: create one around it"})
	shell.bind_action("settlement.add_chaos", func() -> void: add_chaos(ctx, shell), {
		"label": "Add chaos objects…", "tooltip": "Make the props inside the border chaos objects (one undo step); with none inside, pick props to place",
		"keywords": ["chaos", "outpost", "liberate", "fix"],
		"available": func() -> String:
			var e: Entity = sel.call()
			return "" if e != null and e.kind == "settlement" else "Select a settlement"})
	shell.bind_action("road.set_graded", func() -> void:
		var e: Entity = sel.call()
		if e != null and (e.kind == "road" or e.kind == "sea_lane"):
			ctx.doc.execute(Commands.SetProperty.new(e.id, "terrain", "graded", false)), {
		"label": "Set Terrain to graded", "tooltip": "The ground is levelled under the road (a raised bed) instead of the road following the ground",
		"keywords": ["road", "terrain", "graded", "flat", "fix"],
		"available": func() -> String:
			var e: Entity = sel.call()
			if e == null or e.kind != "road":
				return "Select a road"
			return "" if str(e.props.get("terrain", "graded")) != "graded" else "This road is graded already: put its points on the ground"})
	shell.bind_action("road.snap_to_ground", func() -> void: snap_road_to_ground(ctx, ctx.selection.primary), {
		"label": "Put the points on the ground", "tooltip": "Set every control point's height to the ground under it (one undo step), keeping the road within the steepness the build allows",
		"keywords": ["road", "height", "ground", "points", "flat", "fix"],
		"available": func() -> String:
			var e: Entity = sel.call()
			return "" if e != null and e.kind == "road" and (e.props.get("points", []) as Array).size() >= 2 else "Select a road"})
	shell.bind_action("landmark.pick_building", func() -> void: pick_building(ctx), {
		"label": "Pick the building", "tooltip": "Click the building this landmark stands in for (on the map); Esc cancels",
		"keywords": ["landmark", "building", "pick", "fix"],
		"available": func() -> String:
			var e: Entity = sel.call()
			if e == null or e.kind != "landmark":
				return "Select a landmark"
			return "" if ctx.tools != null and ctx.tools.map != null else "Needs the map"})
	shell.bind_action("layer.set_terrain_audio_auto", func() -> void:
		var e: Entity = sel.call()
		if e != null:
			ctx.doc.execute(Commands.SetProperty.new(ctx.doc.layer_of(e.id), "terrain.audio", "auto", false)), {
		"label": "Set terrain audio to auto", "tooltip": "The layer samples its ambient sound zones (audio zones then work)",
		"keywords": ["audio", "sound", "fix"],
		"available": func() -> String: return "" if sel.call() != null else "Select an entity of the layer"})


static func install_transform(ctx: EditorContext, shell: Shell) -> void:
	var doc := ctx.doc
	var sel := func() -> Entity: return doc.get_entity(ctx.selection.primary) if ctx.selection.size() == 1 else null
	shell.bind_action("transform.bake_heading", func() -> void:
		var e: Entity = sel.call()
		if e != null:
			doc.execute_batch(BorderOps.bake_cmds(doc, e.id), "Bake heading of %s" % doc.display_name(e.id)), {
		"label": "Bake heading into the points", "tooltip": "The stored heading turns the points instead (the shape stays; one undo step)",
		"keywords": ["heading", "yaw", "rotate", "bake", "fix"],
		"available": func() -> String:
			var e: Entity = sel.call()
			return "" if e != null and not BorderOps.bake_cmds(doc, e.id).is_empty() else "Select a border with a stored heading"})
	shell.bind_action("transform.reset_ignored", func() -> void:
		var e: Entity = sel.call()
		if e != null:
			doc.execute_batch(BorderOps.reset_hidden_cmds(doc, e.id), "Reset hidden transform of %s" % doc.display_name(e.id)), {
		"label": "Reset", "tooltip": "Reset the stored heading / tilt / roll this kind does not use (one undo step)",
		"keywords": ["reset", "tilt", "roll", "heading", "fix"],
		"available": func() -> String:
			var e: Entity = sel.call()
			return "" if e != null and not BorderOps.reset_hidden_cmds(doc, e.id).is_empty() else "Nothing stored to reset"})
	shell.bind_action("transform.bake_all_headings", func() -> void: bake_all(ctx), {
		"label": "Bake border headings into their points", "tooltip": "Every border / line with a stored heading: the heading goes into its points (the shapes stay; one undo step)",
		"keywords": ["heading", "yaw", "bake", "migrate", "border"],
		"available": func() -> String: return "" if not BorderOps.with_stored_heading(doc).is_empty() else "No border has a stored heading"})
	var rotate := func() -> void:
		var e: Entity = sel.call()
		if e == null:
			return
		var apply := func(v: Array) -> void:
			doc.execute_batch(BorderOps.rotate_cmds(doc, e.id, float(v[0])), "Rotate border of %s" % doc.display_name(e.id))
		number_popup(shell, "Turn %s by" % doc.display_name(e.id), [["Angle", 0.0, "°", -360.0, 360.0]], apply)
	shell.bind_action("area.rotate_border", rotate, {
		"label": "Rotate border…", "tooltip": "Turn the border's points about its origin by an angle (+ = counter-clockwise from above). The map's ring does it by drag",
		"keywords": ["rotate", "turn", "border", "heading"],
		"available": func() -> String:
			var e: Entity = sel.call()
			return "" if e != null and BorderOps.is_border_kind(e.kind) and e.props.has("points") else "Select a border or line"})
	var move := func() -> void:
		var e: Entity = sel.call()
		if e == null:
			return
		var w := doc.world_pos(e.id)
		var apply := func(v: Array) -> void:
			var cmds := MoveRules.commands_for(doc, e.id, doc.local_from_world(e.id, Vector2(float(v[0]), float(v[1]))), false)
			doc.execute_batch(cmds, "Move border of %s" % doc.display_name(e.id))
		var wb := WorldBounds.of_doc(doc).rect
		number_popup(shell, "Move %s to (world)" % doc.display_name(e.id), [["X", w.x, "m", wb.position.x, wb.end.x], ["Z", w.y, "m", wb.position.y, wb.end.y]], apply)
	shell.bind_action("area.move_border", move, {
		"label": "Move border to…", "tooltip": "Move the border (its origin and every point with it) to a world X / Z. Dragging it on the map does the same",
		"keywords": ["move", "border", "origin", "position"],
		"available": func() -> String:
			var e: Entity = sel.call()
			return "" if e != null and BorderOps.is_border_kind(e.kind) else "Select a border or line"})


## R3-Q4: every stored border heading baked at once, one undo step.
## RD-7: every control point of a road at the ground under it (the draw tool's own heights: ground + the road's lift, grade limited by Placement.curve_heights), one undo step. Returns the points set.
static func snap_road_to_ground(ctx: EditorContext, id: String) -> int:
	if not ctx.doc.has_entity(id) or ctx.doc.get_entity(id).kind != "road" or ctx.doc.frozen:
		return 0
	var t := PlacementTool.make(ctx.doc, "road") as DrawCurveTool
	t.project_dir = str(ctx.project.get("dir", "")) if ctx.project != null else ""
	t.build_dir = str(ctx.project.get("build", "")) if ctx.project != null else ""
	var world := Curves.world_points(ctx.doc, id)
	var hs: Array = []
	for w: Vector2 in world:
		hs.append(t.ground(w))
	var ys := Placement.curve_heights("road", Array(world), hs, Curves.is_closed(ctx.doc, id))
	var pts: Array = (ctx.doc.get_entity(id).props["points"] as Array).duplicate(true)
	if ys.size() != pts.size():
		return 0
	for i in pts.size():
		pts[i][1] = snappedf(float(ys[i]), 0.001)
	ctx.doc.execute(Commands.SetProperty.new(id, "points", pts, false))
	return pts.size()


static func bake_all(ctx: EditorContext) -> int:
	var cmds: Array = []
	var ids := BorderOps.with_stored_heading(ctx.doc)
	for id: String in ids:
		cmds.append_array(BorderOps.bake_cmds(ctx.doc, id))
	if cmds.is_empty():
		return 0
	ctx.doc.execute_batch(cmds, "Bake %d border heading%s" % [ids.size(), "" if ids.size() == 1 else "s"])
	ctx.messages.post(Messages.SUCCESS, "Baked the headings of %d border%s into their points (Ctrl+Z undoes it)" % [ids.size(), "" if ids.size() == 1 else "s"])
	return ids.size()


## A small popover of number fields ([label, value, unit, min, max]) with Apply / Cancel; `apply.call(values)`.
static func number_popup(shell: Shell, title: String, fields: Array, apply: Callable) -> PopupPanel:
	var pp := PopupPanel.new()
	pp.name = "number_popup"
	var v := VBoxContainer.new()
	v.add_theme_constant_override("separation", 6)
	pp.add_child(v)
	var t := Label.new()
	t.text = title
	t.theme_type_variation = "TitleLabel"
	v.add_child(t)
	var boxes: Array = []
	for f: Array in fields:
		var r := HBoxContainer.new()
		var l := Label.new()
		l.text = f[0]
		l.custom_minimum_size.x = 60
		r.add_child(l)
		var sb := SpinBox.new()
		sb.min_value = f[3]
		sb.max_value = f[4]
		sb.step = 0.1
		sb.value = f[1]
		sb.suffix = f[2]
		NumberGuard.spin(sb, f[3], f[4])
		sb.custom_minimum_size.x = 140
		r.add_child(sb)
		v.add_child(r)
		boxes.append(sb)
	var row := HBoxContainer.new()
	row.alignment = BoxContainer.ALIGNMENT_END
	var cancel := Button.new()
	cancel.text = "Cancel"
	cancel.pressed.connect(pp.hide)
	var ok := Button.new()
	ok.name = "apply"
	ok.text = "Apply"
	ok.theme_type_variation = "AccentButton"
	ok.pressed.connect(func() -> void:
		apply.call(boxes.map(func(b: SpinBox) -> float: return b.value))
		pp.hide())
	row.add_child(cancel)
	row.add_child(ok)
	v.add_child(row)
	pp.popup_hide.connect(pp.queue_free)
	shell.add_child(pp)
	var at := shell.get_viewport().get_mouse_position()
	pp.position = Vector2i(at) + (shell.get_window().position if not shell.get_window().gui_embed_subwindows else Vector2i.ZERO)
	pp.popup()
	return pp


## The landmark's building, picked on the map: `of` = it and the landmark becomes its child (where the build expects it), one undo
## step; the landmark's world position is kept by the re-parent and then set onto the building (a landmark sits on its building).
static func pick_building(ctx: EditorContext) -> void:
	var lm := ctx.selection.primary
	var map: MapView = ctx.tools.map
	map.set_tool(PickEntityTool.make(["building"], "Click the building this landmark stands in for", func(b: String) -> void:
		var cmds: Array = [Commands.SetProperty.new(lm, "of", b, false), Commands.SetParent.new(lm, b),
			Commands.SetProperty.new(lm, "pos", [0, 0, 0], false)]
		ctx.doc.execute_batch(cmds, "Pick the building of %s" % ctx.doc.display_name(lm))
		ctx.selection.set_single(lm)
		ctx.messages.post(Messages.INFO, "%s stands in for %s" % [ctx.doc.display_name(lm), ctx.doc.display_name(b)])))
	ctx.messages.post(Messages.INFO, "Click the building this landmark stands in for (Esc cancels)")


static func regions_of_layer(doc: Document, layer: String) -> Array:
	return doc.ids_of_kind("region").filter(func(r: String) -> bool: return doc.layer_of(r) == layer)


## A region whose border is the province's grown by REGION_INSET, made the province's parent: one undo step. Returns the region id.
static func create_region(doc: Document, prov: String) -> String:
	var e: Entity = doc.get_entity(prov)
	if e == null or e.kind != "province":
		return ""
	var layer := doc.layer_of(prov)
	var loop := PackedVector2Array(Curves.world_points(doc, prov))
	if loop.size() < 3:
		return ""
	if Geometry2D.is_polygon_clockwise(loop):
		loop.reverse()
	var grown := Geometry2D.offset_polygon(loop, REGION_INSET, Geometry2D.JOIN_MITER)
	if grown.is_empty():
		return ""
	var pts: Array = Array(grown[0])
	var props := Placement.curve_props(doc, "region", layer, pts, [], true)
	for r: String in doc.ids_of_kind("region"):  # every region of a project shares one global location (regions.py)
		if doc.get_entity(r).props.has("location"):
			props["location"] = doc.get_entity(r).props["location"]
			break
	var id := doc.new_id()
	doc.execute_batch([Commands.AddEntity.new("region", layer, props, id), Commands.SetParent.new(prov, id)], "Create region around %s" % doc.display_name(prov))
	return id


static func choose_region_menu(ctx: EditorContext, shell: Shell) -> void:
	var prov := ctx.selection.primary
	var m := PopupMenu.new()
	m.name = "choose_region"
	var regs := regions_of_layer(ctx.doc, ctx.doc.layer_of(prov))
	for i in regs.size():
		m.add_item(ctx.doc.display_name(regs[i]), i)
	m.id_pressed.connect(func(i: int) -> void:
		ctx.doc.execute(Commands.SetParent.new(prov, regs[i]))
		m.queue_free())
	m.popup_hide.connect(m.queue_free)
	shell.add_child(m)
	m.position = Vector2i(shell.get_viewport().get_mouse_position()) + shell.get_window().position
	m.popup()


## The props inside the settlement's border become chaos objects (their vanilla template's type, required): one undo step. None
## inside: the Assets open on props (place some inside, then give them a Chaos object section).
static func add_chaos(ctx: EditorContext, shell: Shell) -> int:
	var sid := ctx.selection.primary
	var loop := PackedVector2Array(SettlementSection.world_loop(ctx.doc, sid))
	var cmds: Array = []
	var skipped: Array = []  # props inside whose model can never be destroyed (rocks, walls: ModelCatalog.chaos_capable)
	if loop.size() >= 3:
		for pid: String in ctx.doc.ids_of_kind("prop"):
			var c = ctx.doc.get_entity(pid).props.get("chaos")
			if (c is Dictionary and not (c as Dictionary).is_empty()) or not Geometry2D.is_point_in_polygon(ctx.doc.world_pos(pid), loop):
				continue
			if ModelCatalog.chaos_capable(str(ctx.doc.get_entity(pid).props.get("asset", ""))) == 0:
				skipped.append(ctx.doc.display_name(pid))
				continue
			cmds.append(Commands.SetProperty.new(pid, "chaos", {"type": "FUEL_TANK", "required": true}, false))
	var why := "" if skipped.is_empty() else " (%d cannot be destroyed, left as they are: %s)" % [skipped.size(), ", ".join(PackedStringArray(skipped.slice(0, 4))) + (", …" if skipped.size() > 4 else "")]
	if cmds.is_empty():
		ctx.messages.post(Messages.WARNING, ("No props inside the border yet" if skipped.is_empty() else "No prop inside the border can be destroyed") + why +
			": place destructible props there (Assets › Prop, or a Chaos object preset), then make them chaos objects",
			{"action": {"label": "Assets › Prop", "action": "add.prop"}})
		return 0
	ctx.doc.execute_batch(cmds, "Make %d props chaos objects" % cmds.size())
	ctx.messages.post(Messages.INFO, "Made %d props inside the border chaos objects%s" % [cmds.size(), why])
	return cmds.size()
