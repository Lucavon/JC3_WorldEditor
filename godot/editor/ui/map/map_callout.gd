class_name MapCallout
extends PanelContainer
## R3-b (plan §R3.1 "Feedback at the moment of action", guidelines §4): the callout of a map action. A tool that placed something that
## is marked (a province without a region), or that could not do what was asked (a point outside every island layer), says so HERE, at
## the map point of the action: a title, one or two lines, the fix buttons. It follows its point while the map pans or zooms, hides while
## the point is off-screen, and closes on the next press on the map, on Esc (the first Esc only closes it: tools see the next one) or
## after HOLD_S seconds. At most one (a new one replaces it). The status bar middle mirrors it (INFO), never the only signal.
## main.gd adds one to the map (`install`); tools call the static helpers with their map.

const HOLD_S := 10.0
const OFFSET := Vector2(18, -12)

var ctx: EditorContext
var map: MapView
var world := Vector2.ZERO  ## the point it belongs to
var title: Label
var body: VBoxContainer
var _timer: Timer
var _open := false


static func install(p_ctx: EditorContext, p_map: MapView) -> MapCallout:
	var c := MapCallout.new()
	c.ctx = p_ctx
	c.map = p_map
	c.name = "callout"
	c.visible = false
	c.mouse_filter = Control.MOUSE_FILTER_STOP
	c.z_index = 20
	c.custom_minimum_size.x = 300
	c.add_theme_stylebox_override("panel", EditorTheme.box(EditorTheme.color("header"), EditorTheme.color("border"), EditorTheme.RADIUS, 12.0, 10.0))
	var v := VBoxContainer.new()
	v.add_theme_constant_override("separation", 6)
	c.add_child(v)
	c.title = Label.new()
	c.title.name = "title"
	c.title.theme_type_variation = "TitleLabel"
	c.title.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	v.add_child(c.title)
	c.body = VBoxContainer.new()
	v.add_child(c.body)
	var esc := Label.new()
	esc.theme_type_variation = "SmallLabel"
	esc.text = "Esc closes this"
	v.add_child(esc)
	c.minimum_size_changed.connect(func() -> void: c._follow.call_deferred())
	c._timer = Timer.new()
	c._timer.one_shot = true
	c._timer.timeout.connect(c.close)
	c.add_child(c._timer)
	p_map.add_child(c)
	p_map.set_meta("callout", c)
	p_map.draw.connect(c._follow)
	p_map.gui_input.connect(func(e: InputEvent) -> void:
		if c._open and e is InputEventMouseButton and (e as InputEventMouseButton).pressed and (e as InputEventMouseButton).button_index == MOUSE_BUTTON_LEFT:
			c.close())  # the next action closes it
	return c


static func of(p_map: MapView) -> MapCallout:
	return p_map.get_meta("callout") if p_map != null and p_map.has_meta("callout") else null


## After a tool placed entity `id` at world point `at`: a callout with its problems (none: nothing to say).
static func after_place(p_map: MapView, at: Vector2, id: String) -> void:
	var c := of(p_map)
	if c == null or c.ctx.validator == null:
		return
	var list := c.ctx.validator.problems_of(id)
	if list.is_empty():
		return
	var kind := Schemas.short_label(Schemas.kind_of(c.ctx.doc.get_entity(id)))
	c.show_at(at, "%s placed · %s" % [kind, ProblemMarks.count_text(list.size())], list)


## A refusal at the point (not representable: no entity was made): the text only.
static func refuse(p_map: MapView, at: Vector2, text: String) -> void:
	var c := of(p_map)
	if c != null:
		c.show_at(at, text, [])


func show_at(at: Vector2, heading: String, problems: Array) -> void:
	world = at
	title.text = heading
	for k in body.get_children():
		body.remove_child(k)
		k.queue_free()
	if not problems.is_empty():
		body.add_child(ProblemMarks.block(problems, ctx.actions, ctx.selection))
		for b: Button in body.find_children("fix_*", "Button", true, false):
			b.pressed.connect(close)
		for l: Label in body.find_children("problem_text", "Label", true, false):
			l.custom_minimum_size.x = custom_minimum_size.x - 24.0  # wrapped text is as wide as the callout: its height is then right
	body.visible = not problems.is_empty()
	_open = true
	reset_size()
	_follow()
	_timer.start(HOLD_S)
	ctx.messages.post(Messages.INFO, heading + (": " + str(problems[0]["text"]) if not problems.is_empty() else ""))


func close() -> void:
	_open = false
	visible = false
	if _timer != null:
		_timer.stop()


func is_open() -> bool:
	return _open


## Follows its point (every map redraw: pan, zoom); hidden while the point is off the map.
func _follow() -> void:
	if not _open or map == null:
		return
	var p := map.world_to_screen(world)
	var inside := Rect2(Vector2.ZERO, map.size).has_point(p)
	visible = inside
	if inside:
		var sz := get_combined_minimum_size()
		var x := p.x + OFFSET.x if p.x + OFFSET.x + sz.x <= map.size.x else p.x - OFFSET.x - sz.x
		var y := clampf(p.y + OFFSET.y, 4.0, maxf(4.0, map.size.y - sz.y - 4.0))
		position = Vector2(maxf(4.0, x), y)
		reset_size()  # never taller than its content (wrapped text shrinks once laid out)


## The first Esc closes the callout (and is used up); the next one reaches the tools.
func _input(event: InputEvent) -> void:
	if _open and event is InputEventKey and (event as InputEventKey).pressed and (event as InputEventKey).keycode == KEY_ESCAPE:
		close()
		get_viewport().set_input_as_handled()
