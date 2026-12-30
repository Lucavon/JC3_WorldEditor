class_name View3D
extends VBoxContainer
## S3D-V: the 3D view, a centre view next to Map and Game (Shell.add_centre_view("3d")). It shows the project as the editor knows it:
## the ground (View3DTerrain: paged heights, LOD around the camera, colours approximated by GroundColours), the sea and water boxes
## (View3DWater), roads and rails (View3DRoads), placed objects as their preview models or boxes (View3DObjects) and the 3-D sculpt
## surface (View3DSculpt, when the layer has strokes). The selection is the editor's one (ctx.selection): a click here selects, and
## what the map or the Outliner selects is outlined here. One thing can be changed here: the level of the selected water box, by the arrow
## on it (Shift = whole metres, Esc = back). The whole lake follows, and takes the shape of its new level on release (WaterFit).
## Camera (View3DCamera): middle drag (or Alt + left drag) orbits, Shift + middle drag pans, the wheel moves towards the cursor,
## right button held = fly (W A S D, Q / E down / up, Shift faster, wheel = speed), F frames the selection, Home the island.
## Nothing is built or drawn while the view is hidden: a 65 km project opens as fast as without it.
## Docs: docs/editor-architecture.md "3D view (S3D-V)", handbook docs/handbook/19-3d-view.md.

const ID := "3d"
const SOURCES_EVERY_MS := 1000  ## how often the ground files are looked at (a build replaces them)
const FLY_SPEED := 40.0  ## m/s at speed 1
const DRAG_PX := 4.0  ## a press that moves less than this is a click
const GAME_FOLLOW_MS := 100  ## Follow game camera: at most 10 updates a second

var ctx: EditorContext
var shell: Shell
var overlay: GameOverlay  ## optional: Go to in game uses its Level design state
var cam := View3DCamera.new()
var viewport: SubViewport
var container: SubViewportContainer
var camera: Camera3D
var sun: DirectionalLight3D
var env: Environment
var terrain: View3DTerrain
var water: View3DWater
var roads: View3DRoads
var objects: View3DObjects
var sculpt: View3DSculpt
var probe: GroundProbe
var info: Label
var note: Label
var show_roads := true
var show_objects := true
var show_water := true
var show_sculpt := true
var follow_game := false
var fly_speed := 1.0

var _built := false  ## the content was made once (on first show)
var _dirty: Dictionary = {}  ## entity id -> true: rebuild its 3-D piece next frame
var _all_dirty := false
var _sources_ms := -SOURCES_EVERY_MS
var _press: Dictionary = {}  ## {button, at, moved}
var _flying := false
var _level: Dictionary = {}  ## the running level drag: {ids, id, grab}
var level_note := ""  ## why the last level change left the lake's shape as it was
var _last_game_ms := -GAME_FOLLOW_MS
var _framed_once := false
var picks := 0  ## clicks that selected something (tests)


func setup(p_ctx: EditorContext, p_overlay: GameOverlay = null) -> void:
	ctx = p_ctx
	overlay = p_overlay
	name = "View3D"
	size_flags_vertical = Control.SIZE_EXPAND_FILL
	add_theme_constant_override("separation", 0)
	probe = GroundProbe.new(ctx)
	container = SubViewportContainer.new()
	container.name = "viewport"
	container.stretch = true
	container.size_flags_vertical = Control.SIZE_EXPAND_FILL
	container.focus_mode = Control.FOCUS_CLICK
	container.mouse_filter = Control.MOUSE_FILTER_STOP
	container.gui_input.connect(_on_input)
	add_child(container)
	viewport = SubViewport.new()
	viewport.name = "sub"
	viewport.own_world_3d = true
	viewport.msaa_3d = Viewport.MSAA_DISABLED
	viewport.positional_shadow_atlas_size = 0
	viewport.handle_input_locally = false
	viewport.size = Vector2i(640, 360)
	container.add_child(viewport)
	_build_scene()
	_build_bar()
	ctx.doc.bus.entity_added.connect(func(id: String) -> void: _dirty[id] = true)
	ctx.doc.bus.entity_changed.connect(func(id: String, _p: Array) -> void: _mark_changed(id))
	ctx.doc.bus.entity_removed.connect(func(id: String) -> void: _dirty[id] = true)
	ctx.doc.bus.bulk_ended.connect(func() -> void: _all_dirty = true)
	ctx.selection.changed.connect(func(_p: String, _ids: Array) -> void: _on_selection())


func _build_scene() -> void:
	var we := WorldEnvironment.new()
	env = Environment.new()
	env.background_mode = Environment.BG_COLOR
	env.background_color = GroundColours.SKY
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env.ambient_light_color = GroundColours.AMBIENT
	env.ambient_light_energy = 0.7
	env.fog_enabled = true
	env.fog_light_color = GroundColours.FOG
	env.fog_density = 0.00003
	env.fog_sky_affect = 0.0
	we.environment = env
	viewport.add_child(we)
	sun = DirectionalLight3D.new()
	sun.rotation_degrees = Vector3(-50, -35, 0)
	sun.light_energy = 1.25
	sun.shadow_enabled = false  # hardware floor: no shadow maps by default
	viewport.add_child(sun)
	camera = Camera3D.new()
	camera.fov = cam.fov
	camera.far = 40000.0
	viewport.add_child(camera)
	terrain = View3DTerrain.new()
	viewport.add_child(terrain)
	water = View3DWater.new()
	water.setup(ctx.doc)
	viewport.add_child(water)
	roads = View3DRoads.new()
	roads.setup(ctx.doc, probe.heights)
	viewport.add_child(roads)
	objects = View3DObjects.new()
	objects.setup(ctx.doc, probe.height)
	viewport.add_child(objects)
	sculpt = View3DSculpt.new()
	sculpt.terrain = terrain
	sculpt.setup(ctx)
	viewport.add_child(sculpt)


func _build_bar() -> void:
	var strip := PanelContainer.new()
	strip.theme_type_variation = "HeaderPanel"
	add_child(strip)
	var bar := HBoxContainer.new()
	bar.name = "bar"
	bar.add_theme_constant_override("separation", 10)
	strip.add_child(bar)
	var ic := TextureRect.new()
	ic.texture = EditorIcons.icon("view_3d", EditorIcons.SIZE_SMALL)
	ic.stretch_mode = TextureRect.STRETCH_KEEP_CENTERED
	bar.add_child(ic)
	info = Label.new()
	info.name = "info"
	info.theme_type_variation = "SmallLabel"
	info.clip_text = true
	info.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS  # a narrow centre (1280x720 at 150 %): "…", the whole line in the tooltip
	info.mouse_filter = Control.MOUSE_FILTER_PASS
	info.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	bar.add_child(info)
	note = Label.new()
	note.name = "note"
	note.theme_type_variation = "SmallLabel"
	note.add_theme_color_override("font_color", EditorTheme.color("dim"))
	note.text = "Middle drag: orbit · Right drag: fly (W A S D) · F: frame · colours approximate"
	note.clip_text = true
	note.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	note.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	note.size_flags_stretch_ratio = 0.6  # the position line gets the room first
	bar.add_child(note)
	var sel := EditorTheme.color("accent")
	roads.select_colour = sel
	objects.select_colour = sel


func _mark_changed(id: String) -> void:
	_dirty[id] = true
	var e: Entity = ctx.doc.get_entity(id)
	if e != null and e.kind in ["layer", "group"]:  # a parent moved: its children move too
		for c: String in ctx.doc.descendants_of(id):
			_dirty[c] = true
		if e.kind == "layer":
			_sources_ms = -SOURCES_EVERY_MS


# --- per frame ----------------------------------------------------------------------------------------

func _process(delta: float) -> void:
	if not is_visible_in_tree():
		return
	if not _built:
		_built = true
		_all_dirty = true
	var now := Time.get_ticks_msec()
	if now - _sources_ms >= SOURCES_EVERY_MS:
		_sources_ms = now
		_refresh_sources()
	if not _framed_once and terrain.has_sources():
		_framed_once = true
		frame_home()
	_apply_dirty()
	_fly(delta)
	_follow_game(now)
	camera.transform = cam.transform()
	camera.fov = cam.fov
	var e := cam.eye()
	var under := probe.height(Vector2(e.x, e.z))  # the ground right under the eye (one paged read); the tile's middle was off by 50 m on steep tiles
	var above := e.y - (maxf(under, GroundColours.SEA) if not is_nan(under) else _ground_y(Vector2(e.x, e.z)))
	camera.near = clampf(above * 0.02, 0.1, 20.0)
	terrain.update(e)
	water.update(e)
	objects.update(e)
	sculpt.update(e)
	_update_info(e, above)


func _apply_dirty() -> void:
	if _all_dirty:
		_all_dirty = false
		_dirty.clear()
		roads.rebuild_all()
		objects.rebuild_all()
		water.rebuild_all()
		_on_selection()
		return
	if _dirty.is_empty() or ctx.doc.bulk > 0:
		return
	var sel := _sel_ids()
	for id: String in _dirty:
		roads.rebuild(id)
		objects.rebuild(id)
		water.rebuild(id)
	_dirty.clear()
	roads.set_selected(sel)
	objects.set_selected(sel)
	water.set_selected(ctx.selection.ids)


func _refresh_sources() -> void:
	var doc := ctx.doc
	var build := str(ctx.project.get("build", ""))
	var list: Array = []
	for l: String in doc.ids_of_kind("layer"):
		if not Placement.is_island(doc, l):
			continue
		var p := HeightField.path_of_layer(doc, l, build)
		if p == "":
			continue
		var e: Entity = doc.get_entity(l)
		var origin := Document.xz(e.props.get("origin", [0, 0]))
		var extent := Placement.layer_cells(doc, l) * Placement.CELL
		list.append({"rect": Rect2(origin, extent), "path": p, "origin": origin, "extent": extent,
			"stamp": "%d/%d" % [FileAccess.get_modified_time(p), _length(p)]})
	if terrain.set_sources(list, TerrainLod.root_of(WorldBounds.of_doc(doc).rect)):
		sculpt.ground_changed()


static func _length(p: String) -> int:
	var f := FileAccess.open(p, FileAccess.READ)
	return f.get_length() if f != null else -1


func _ground_y(w: Vector2) -> float:
	var r := terrain.y_range_at(w)
	if not is_nan(r.x):
		return maxf((r.x + r.y) * 0.5, GroundColours.SEA)
	return GroundColours.SEA


func _update_info(e: Vector3, above: float) -> void:
	var t := "X %.0f  Z %.0f  height %.0f m (%.0f m over the ground) · heading %.0f°" % [e.x, e.z, e.y - GroundColours.SEA, above, cam.yaw]
	if not terrain.has_sources():
		t += " · No ground yet: build the project once (▶ Play or Build)"
	elif terrain.pending() > 0:
		t += " · loading ground (%d)" % terrain.pending()
	if sculpt.busy():
		t += " · meshing the 3D sculpt"
	elif sculpt.last_error != "":
		t += " · " + sculpt.last_error
	if follow_game:
		t += " · following the game camera"
	if water.selected != "":
		t = "%s: water at %.1f m · drag the arrow to set the level%s" % [ctx.doc.display_name(water.selected),
			WaterCheck.surface(ctx.doc, water.selected) - GroundColours.SEA, " · " + level_note if level_note != "" else ""]
	info.text = t
	info.tooltip_text = t
	note.visible = (info.get_parent() as Control).size.x > 480.0  # narrow (side panels open at 1280x720): the position line only


# --- selection ----------------------------------------------------------------------------------------

func _sel_ids() -> Array:
	var out: Array = []
	for id: String in ctx.selection.ids:
		out.append(id)
		for c: String in ctx.doc.descendants_of(id):  # a selected group outlines its members
			out.append(c)
	return out


func _on_selection() -> void:
	var sel := _sel_ids()
	roads.set_selected(sel)
	objects.set_selected(sel)
	water.set_selected(ctx.selection.ids)
	level_note = ""


# --- camera -------------------------------------------------------------------------------------------

## Frames the selection (its drawn boxes, else GameFollow's frame of it); nothing selected: the island.
func frame_selection() -> void:
	water.set_selected(ctx.selection.ids)  # (the view may just have been opened)
	var box := AABB()
	var any := false
	for id: String in _sel_ids():
		var b := objects.world_box(id)
		if b.size == Vector3.ZERO:
			var d := GameFollow.describe(ctx.doc, id)
			if d.is_empty():
				continue
			var c: Vector2 = d["centre"]
			var y: float = d["y"] if bool(d["abs_y"]) else _ground_y(c) + float(d["y"])
			var r: float = d["r"]
			b = AABB(Vector3(c.x - r, y - r * 0.3, c.y - r), Vector3(r * 2, r * 0.6, r * 2))
		box = b if not any else box.merge(b)
		any = true
	if any:
		if water.selected != "":  # from high enough to look over the shore
			cam.pitch = minf(cam.pitch, -55.0)
		cam.frame(box)
		_framed_once = true
	else:
		frame_home()


## The first island layer seen from its south-west corner, or the world's middle.
func frame_home() -> void:
	var doc := ctx.doc
	cam.fov = View3DCamera.FOV
	for l: String in doc.ids_of_kind("layer"):
		if Placement.is_island(doc, l):
			var r := Placement.layer_rect(doc, l)
			cam.yaw = 30.0
			cam.pitch = -32.0
			cam.frame(AABB(Vector3(r.position.x, GroundColours.SEA, r.position.y), Vector3(r.size.x, 200.0, r.size.y)))
			cam.dist *= 0.8
			return
	var w := WorldBounds.of_doc(doc).rect
	cam.frame(AABB(Vector3(w.position.x, GroundColours.SEA, w.position.y), Vector3(w.size.x, 400.0, w.size.y)))


func game_connected() -> bool:
	return ctx.link != null and ctx.link.state == GameLink.CONNECTED


## The game camera's {pos: Vector3, yaw, pitch} or {} while unknown.
func game_camera() -> Dictionary:
	if ctx.link == null:
		return {}
	var c: Dictionary = ctx.link.camera
	var p = c.get("pos")
	if not (p is Array and (p as Array).size() == 3):
		return {}
	return {"pos": Vector3(float(p[0]), float(p[1]), float(p[2])), "yaw": float(c.get("yaw", 0.0)), "pitch": float(c.get("pitch", -15.0)),
		"fov": float(c.get("fov", 0.0))}


func camera_from_game() -> bool:
	var g := game_camera()
	if g.is_empty():
		return false
	cam.set_eye(g["pos"], g["yaw"], g["pitch"])
	if float(g["fov"]) > 0.0:
		cam.fov = clampf(float(g["fov"]), 10.0, 120.0)  # the game's vertical FOV (35 on foot): the 3D view shows the same picture
	_framed_once = true  # the one-time home framing (when the ground arrives) must not override it (seen in the game: right after opening)
	return true


func _follow_game(now: int) -> void:
	if not follow_game or now - _last_game_ms < GAME_FOLLOW_MS:
		return
	_last_game_ms = now
	if not game_connected():
		follow_game = false
		return
	camera_from_game()


## The line that puts the game's camera where this view's eye is (the Level design camera's `cam goto`).
func go_to_line() -> String:
	var e := cam.eye()
	return "cam goto %.2f %.2f %.2f %.1f %.1f" % [e.x, e.y, e.z, fposmod(cam.yaw, 360.0), cam.pitch]


func go_to_in_game() -> bool:
	if not game_connected():
		return false
	if overlay != null and overlay.ld != null:
		overlay.ld.taking_camera.emit()  # Follow the selection lets go, as for any camera jump
	ctx.link.fire(go_to_line())
	return true


func _fly(delta: float) -> void:
	if not _flying:
		return
	var v := Vector3.ZERO
	if Input.is_physical_key_pressed(KEY_W):
		v.z += 1
	if Input.is_physical_key_pressed(KEY_S):
		v.z -= 1
	if Input.is_physical_key_pressed(KEY_D):
		v.x += 1
	if Input.is_physical_key_pressed(KEY_A):
		v.x -= 1
	if Input.is_physical_key_pressed(KEY_E):
		v.y += 1
	if Input.is_physical_key_pressed(KEY_Q):
		v.y -= 1
	if v == Vector3.ZERO:
		return
	var sp := FLY_SPEED * fly_speed * (4.0 if Input.is_physical_key_pressed(KEY_SHIFT) else 1.0)
	sp *= clampf((cam.eye().y - _ground_y(Vector2(cam.eye().x, cam.eye().z))) / 50.0, 1.0, 40.0)  # faster high up
	cam.fly(v.normalized() * sp * delta)


# --- input --------------------------------------------------------------------------------------------

func _on_input(ev: InputEvent) -> void:
	if ev is InputEventMouseButton:
		var mb := ev as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_WHEEL_UP or mb.button_index == MOUSE_BUTTON_WHEEL_DOWN:
			if mb.pressed:
				var s := 1.0 if mb.button_index == MOUSE_BUTTON_WHEEL_UP else -1.0
				if _flying:
					fly_speed = clampf(fly_speed * pow(1.25, s), 0.05, 50.0)
				else:
					cam.dolly(s, ground_hit_at(mb.position))
			container.accept_event()
			return
		if mb.pressed:
			container.grab_focus()
			if mb.button_index == MOUSE_BUTTON_LEFT and not mb.alt_pressed and level_press(mb.position):
				container.accept_event()
				return
			_press = {"button": mb.button_index, "at": mb.position, "moved": false, "alt": mb.alt_pressed, "shift": mb.shift_pressed}
			if mb.button_index == MOUSE_BUTTON_RIGHT:
				_flying = true
			if mb.double_click and mb.button_index == MOUSE_BUTTON_LEFT:
				var h = ground_hit_at(mb.position)
				if h is Vector3:
					var e := cam.eye()
					cam.pivot = h
					cam.dist = clampf(e.distance_to(h), View3DCamera.MIN_DIST, View3DCamera.MAX_DIST)
					var d: Vector3 = (h - e).normalized()
					cam.yaw = fposmod(rad_to_deg(atan2(d.x, -d.z)), 360.0)
					cam.pitch = rad_to_deg(asin(clampf(d.y, -1.0, 1.0)))
				_press = {}
		else:
			if mb.button_index == MOUSE_BUTTON_LEFT and not _level.is_empty():
				level_release(false)
				container.accept_event()
				return
			if mb.button_index == MOUSE_BUTTON_RIGHT:
				_flying = false
			if not _press.is_empty() and int(_press["button"]) == mb.button_index and not bool(_press["moved"]) \
					and mb.button_index == MOUSE_BUTTON_LEFT and not bool(_press["alt"]):
				click(mb.position, mb.ctrl_pressed or mb.shift_pressed)
			_press = {}
		container.accept_event()
	elif ev is InputEventMouseMotion:
		var mm := ev as InputEventMouseMotion
		if not _level.is_empty():
			level_motion(mm.position, mm.shift_pressed)
			container.accept_event()
			return
		if _press.is_empty():
			return
		if (mm.position - (_press["at"] as Vector2)).length() > DRAG_PX:
			_press["moved"] = true
		var b := int(_press["button"])
		var rel := mm.relative
		var h := maxf(container.size.y, 1.0)
		if b == MOUSE_BUTTON_RIGHT:
			cam.look(-rel.x * 0.25, -rel.y * 0.25)
		elif b == MOUSE_BUTTON_MIDDLE and bool(_press["shift"]):
			cam.pan(rel.x / h, rel.y / h)
		elif b == MOUSE_BUTTON_MIDDLE or (b == MOUSE_BUTTON_LEFT and bool(_press["alt"])):
			cam.orbit(rel.x * 0.3, -rel.y * 0.3)
		container.accept_event()
	elif ev is InputEventKey and ev.pressed:
		if not _level.is_empty() and (ev as InputEventKey).keycode == KEY_ESCAPE:
			level_release(true)
			container.accept_event()
		elif _flying and (ev as InputEventKey).physical_keycode in [KEY_W, KEY_A, KEY_S, KEY_D, KEY_Q, KEY_E]:
			container.accept_event()
		elif ctx.shortcuts.matches("view.frame_selection", ev):
			frame_selection()
			container.accept_event()
		elif ctx.shortcuts.matches("view.fit_world", ev):
			frame_home()
			container.accept_event()


## A press on the selected water box's arrow starts a level drag (one undo step). True = it did.
func level_press(at: Vector2) -> bool:
	if water.selected == "" or not show_water or container.size.x <= 0.0:
		return false
	camera.transform = cam.transform()
	var p := water.handle_at()
	if camera.is_position_behind(p):
		return false
	var h := water.arrow(cam.eye())
	var sc := container.size / Vector2(viewport.size)
	var a := camera.unproject_position(p + Vector3(0, h, 0)) * sc
	var b := camera.unproject_position(p - Vector3(0, h, 0)) * sc
	if Geometry2D.get_closest_point_to_segment(at, a, b).distance_to(at) > 12.0:
		return false
	var id := water.selected
	ctx.doc.begin_interaction("Set the water level of %s" % ctx.doc.display_name(id))
	_level = {"id": id, "ids": WaterFit.lake_of(ctx.doc, id), "grab": p.y - _height_on_line(at, p)}
	level_note = ""
	return true


func level_motion(at: Vector2, whole: bool) -> void:
	var y := _height_on_line(at, water.handle_at()) + float(_level["grab"])
	WaterFit.set_level(ctx.doc, _level["ids"], HeightField.SEA + snappedf(y - HeightField.SEA, 1.0 if whole else 0.1))


func level_release(cancel: bool) -> void:
	var id: String = _level["id"]
	_level = {}
	if cancel:
		ctx.doc.cancel_interaction()
		return
	var res := WaterFit.refit(ctx.doc, id, probe.heights)
	level_note = WaterFit.describe(res)
	ctx.doc.end_interaction()


## The height at which the ray through a view position passes closest to the vertical line at `p`.
func _height_on_line(at: Vector2, p: Vector3) -> float:
	var r := ray_at(at)
	var o: Vector3 = r[0]
	var d: Vector3 = r[1]
	var flat := Vector2(d.x, d.z)
	if flat.length_squared() < 1e-6:  # looking straight down: the line is a point
		return p.y
	return o.y + d.y * (Vector2(p.x - o.x, p.z - o.z).dot(flat) / flat.length_squared())


## A click at a view position: the object or road under it becomes the selection (`add`: toggled into it); empty ground clears it.
func click(at: Vector2, add: bool = false) -> String:
	var ray := ray_at(at)
	var o: Vector3 = ray[0]
	var d: Vector3 = ray[1]
	var max_t := INF
	var g = ground_hit(o, d)
	if g is Vector3:
		max_t = o.distance_to(g) + 1.0
	var best := {}
	if show_objects:
		best = objects.pick(o, d, max_t)
	if show_roads:
		var r := roads.pick(o, d, max_t)
		if not r.is_empty() and (best.is_empty() or float(r["t"]) < float(best["t"]) - 2.0):
			best = r
	if show_water and best.is_empty():  # (what stands in the water comes first)
		best = water.pick(o, d, max_t)
	var id := str(best.get("id", ""))
	if id == "":
		if not add:
			ctx.selection.clear()
		return ""
	picks += 1
	if add:
		ctx.selection.toggle(id)
	else:
		ctx.selection.set_single(id)
	return id


## [origin, unit direction] of the ray through a view position (container pixels).
func ray_at(at: Vector2) -> Array:
	camera.transform = cam.transform()
	var sc := Vector2(viewport.size) / container.size if container.size.x > 0 and container.size.y > 0 else Vector2.ONE
	var p := at * sc
	return [camera.project_ray_origin(p), camera.project_ray_normal(p).normalized()]


func ground_hit_at(at: Vector2) -> Variant:
	var r := ray_at(at)
	return ground_hit(r[0], r[1])


## Where a ray meets the ground (or the sea surface), world; null when it does not within the view distance. March out with growing
## steps (one batch of ground heights), then halve the last step.
func ground_hit(o: Vector3, d: Vector3) -> Variant:
	var ts := PackedFloat64Array()
	var pts := PackedVector2Array()
	var t := 1.0
	while t < terrain.view_dist * 1.5:
		ts.append(t)
		var p := o + d * t
		pts.append(Vector2(p.x, p.z))
		t *= 1.03
	var gs := probe.heights(pts)
	var prev := 0.0
	for i in ts.size():
		var p := o + d * ts[i]
		if p.y <= _surface(gs[i]):
			var lo := prev
			var hi := ts[i]
			for _k in 14:
				var m := (lo + hi) * 0.5
				var q := o + d * m
				if q.y <= _surface(probe.height(Vector2(q.x, q.z))):
					hi = m
				else:
					lo = m
			return o + d * hi
		prev = ts[i]
	return null


static func _surface(g: float) -> float:
	return maxf(g if not is_nan(g) else -INF, GroundColours.SEA)


# --- options ------------------------------------------------------------------------------------------

func set_show(what: String, v: bool) -> void:
	match what:
		"roads":
			show_roads = v
			roads.visible = v
		"objects":
			show_objects = v
			objects.visible = v
		"water":
			show_water = v
			water.visible = v
		"sculpt":
			show_sculpt = v
			sculpt.set_shown(v)


# --- wiring (main.gd calls install once) ---------------------------------------------------------------

## Adds the view to the centre and its actions to the View menu. Returns the view.
static func install(p_ctx: EditorContext, p_shell: Shell, p_overlay: GameOverlay = null) -> View3D:
	var v := View3D.new()
	v.shell = p_shell
	v.setup(p_ctx, p_overlay)
	p_shell.add_centre_view(ID, v)
	v._register()
	return v


const NEED_GAME := "Needs the game: start it with ▶ Play"


func _register() -> void:
	var sc := ctx.shortcuts
	for k: Array in [["view.3d_view", "Map | 3D view: the project in 3D in the centre (again: the map)", ["Ctrl+3"], Shortcuts.GLOBAL],
			["mouse.view3d_orbit", "3D view: orbit", ["Middle drag (Alt + left drag)"], Shortcuts.MOUSE],
			["mouse.view3d_pan", "3D view: pan", ["Shift + middle drag"], Shortcuts.MOUSE],
			["mouse.view3d_fly", "3D view: fly (W A S D, Q / E down / up, Shift faster, wheel = speed)", ["Hold right button"], Shortcuts.MOUSE],
			["mouse.view3d_pivot", "3D view: turn around this spot", ["Double click the ground"], Shortcuts.MOUSE]]:
		if not sc.has_action(k[0]):
			sc.register(k[0], k[1], k[2], k[3])
	var sh := shell
	sh.bind_action("view.3d_view", func() -> void: sh.show_centre("map" if sh.centre_view() == ID else ID), {"label": "3D view", "icon": "view_3d",
		"checked": func() -> bool: return sh.centre_view() == ID, "keywords": ["3d", "three d", "perspective", "fly", "orbit", "terrain", "preview"],
		"tooltip": "The project in 3D in the centre: ground, water, roads, objects, 3D sculpt (again: the map). A selected water box has an arrow that sets its level; colours approximate the game's"})
	var need_game := func() -> String: return "" if game_connected() else NEED_GAME
	sh.bind_action("view3d.frame_selection", func() -> void: frame_selection(), {"label": "Frame the selection in 3D",
		"available": func() -> String: return "" if sh.centre_view() == ID or sh.is_side_by_side() else "Works in the 3D view (View > 3D view)",
		"keywords": ["3d", "zoom", "focus"], "tooltip": "The 3D camera looks at the selection (F while the 3D view has the focus)"})
	sh.bind_action("view3d.camera_from_game", func() -> void: camera_from_game(), {"label": "3D camera from the game",
		"available": func() -> String:
			if not game_connected():
				return NEED_GAME
			return "" if not game_camera().is_empty() else "The game has not sent its camera yet",
		"keywords": ["3d", "camera", "sync"], "tooltip": "The 3D view looks from where the game camera is"})
	sh.bind_action("view3d.follow_game", func() -> void: follow_game = not follow_game, {"label": "3D camera follows the game",
		"checked": func() -> bool: return follow_game, "available": need_game, "keywords": ["3d", "camera", "sync", "follow"],
		"tooltip": "While on, the 3D view keeps looking from the game camera (up to 10 times a second)"})
	sh.bind_action("view3d.go_to_in_game", func() -> void: go_to_in_game(), {"label": "Game camera to the 3D view",
		"available": need_game, "keywords": ["3d", "camera", "go to", "teleport"],
		"tooltip": "The game camera jumps to where the 3D view looks from (Camera back to Rico ends it)"})
	for w: Array in [["roads", "Roads and rails"], ["objects", "Objects"], ["water", "Water"], ["sculpt", "3D sculpt"]]:
		var what: String = w[0]
		sh.bind_action("view3d.show_" + what, func() -> void: set_show(what, not bool(get("show_" + what))), {"label": "Show " + str(w[1]).to_lower() + " in 3D",
			"checked": func() -> bool: return bool(get("show_" + what)), "keywords": ["3d", "show", "hide"],
			"tooltip": "Show or hide %s in the 3D view" % str(w[1]).to_lower()})
	sh.add_action_item("View", "3D view", "view.3d_view")
	for id: String in ["view3d.frame_selection", "view3d.camera_from_game", "view3d.follow_game", "view3d.go_to_in_game",
			"view3d.show_roads", "view3d.show_objects", "view3d.show_water", "view3d.show_sculpt"]:
		sh.add_action_item("View/3D view options", ctx.actions.label(id), id)
	# the toggle left of ▶ Play (plan §4.3, asked for by the user 2026-12-29); pressed while the 3D view is in the centre
	var play := sh.bar.get_node_or_null("play")
	sh.add_action_button("3D", "view.3d_view", "", play.get_index() if play != null else -1, "view_3d", 2).name = "view_3d"
