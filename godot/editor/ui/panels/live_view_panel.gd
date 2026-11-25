class_name LiveViewPanel
extends VBoxContainer
## LV (docs/work-plans/editor-push-2026-10-22.md LV, §3): the game's picture inside the editor. While the panel is visible and the game connected it
## asks for a `frame` (D1: JPEG, base64) at most HZ times a second, one in flight (`link.stream("frame")`), and shows it with the
## camera's position and heading under it. A hidden panel (another tab, the dock closed) sends nothing. A click in the picture
## picks there (PK: `pick U V @SEQ`, cast from the camera that picture was drawn with). When frames stop coming (minimized game,
## background off) it says so instead of showing an old picture as live. The game window next to the editor stays the
## full-rate view; this is for one monitor. UI-8b: it is the Game view of the centre (Map | Game, Tab; plan §4.11): the picture fills
## it, with a slim bar under it (camera position and heading, the state, "click = pick · Tab = map").

const HZ := 4.0
const WIDTH := 640
const STALE_MS := 2500  ## no new picture for this long: "the game is not rendering"

var ctx: EditorContext
var link: GameLink
var pick: GamePick  ## optional: a click picks there
var image: TextureRect
var info: Label
var note: Label
var bar: HBoxContainer  ## UI-8b: the slim bar under the picture
var hint: Label
var requests := 0  ## frame lines sent (tests)
var frames_shown := 0
var seq := 0  ## seq of the picture shown (0 = none)

var _last_req := -1000000
var _last_new := -1000000  # now_ms() of the last NEW picture
var _tex: ImageTexture
var banner: Label  ## on the picture itself whenever it is not live ("Game not running" ...): an old picture never looks live


func setup(p_ctx: EditorContext, p_pick: GamePick = null) -> void:
	ctx = p_ctx
	link = ctx.link
	pick = p_pick
	name = "LiveView"
	size_flags_vertical = Control.SIZE_EXPAND_FILL
	image = TextureRect.new()
	image.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	image.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
	image.custom_minimum_size = Vector2(160, 90)
	image.size_flags_vertical = Control.SIZE_EXPAND_FILL  # UI-8b: fills the centre (aspect kept, letterboxed)
	image.mouse_filter = Control.MOUSE_FILTER_STOP
	image.tooltip_text = "The game's picture (up to 4 a second). Click: pick the object there (the same as Pick from game)"
	image.gui_input.connect(_on_image_input)
	add_child(image)
	banner = Label.new()
	banner.name = "Banner"
	banner.set_anchors_and_offsets_preset(Control.PRESET_CENTER)
	banner.grow_horizontal = Control.GROW_DIRECTION_BOTH
	banner.grow_vertical = Control.GROW_DIRECTION_BOTH
	banner.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	banner.add_theme_font_size_override("font_size", 15)
	banner.add_theme_color_override("font_color", EditorTheme.color("warn"))
	var bg := StyleBoxFlat.new()
	bg.bg_color = EditorTheme.color("bg", 0.85)
	bg.set_content_margin_all(8)
	bg.set_corner_radius_all(4)
	banner.add_theme_stylebox_override("normal", bg)
	banner.mouse_filter = Control.MOUSE_FILTER_IGNORE
	image.add_child(banner)
	var strip := PanelContainer.new()
	strip.theme_type_variation = "HeaderPanel"
	add_child(strip)
	bar = HBoxContainer.new()
	bar.name = "bar"
	bar.add_theme_constant_override("separation", 10)
	strip.add_child(bar)
	var cam := TextureRect.new()
	cam.texture = EditorIcons.icon("game_camera", EditorIcons.SIZE_SMALL)
	cam.stretch_mode = TextureRect.STRETCH_KEEP_CENTERED
	bar.add_child(cam)
	info = Label.new()
	info.theme_type_variation = "SmallLabel"
	info.text = "Game"
	bar.add_child(info)
	note = Label.new()
	note.theme_type_variation = "SmallLabel"
	note.add_theme_color_override("font_color", EditorTheme.color("warn"))
	note.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	note.clip_text = true
	note.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	note.mouse_filter = Control.MOUSE_FILTER_PASS
	bar.add_child(note)
	hint = Label.new()
	hint.theme_type_variation = "DimLabel"
	hint.text = "click = pick"
	hint.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	bar.add_child(hint)
	_refresh_note(0)


func _draw() -> void:
	draw_rect(Rect2(Vector2.ZERO, size), EditorTheme.color("bg"))  # the letterbox around the picture


## UI-8b: the right end of the bar ("click = pick · Tab = map", the key by the user's layout).
func set_hint(text: String) -> void:
	hint.text = text


func _process(_delta: float) -> void:
	tick(link.now_ms() if link != null else Time.get_ticks_msec())


## One frame request when due: visible, connected, none in flight, 1 / HZ since the last. True = a request went out.
func tick(now: int) -> bool:
	_refresh_note(now)
	if link == null or not is_visible_in_tree() or not link.is_connected_to_game():
		return false
	if link.stream_busy("frame") or now - _last_req < int(1000.0 / HZ):
		return false
	_last_req = now
	requests += 1
	link.stream("frame", "frame %d" % WIDTH, _on_frame)
	return true


func _on_frame(r: Dictionary) -> void:
	if not r.get("ok", false) or str(r.get("jpg_b64", "")) == "":
		return
	var s := int(r.get("seq", 0))
	if s == seq:
		return  # the same picture again: the game did not present a new one
	var img := Image.new()
	if img.load_jpg_from_buffer(Marshalls.base64_to_raw(str(r["jpg_b64"]))) != OK:
		return
	if _tex == null or _tex.get_size() != Vector2(img.get_size()):
		_tex = ImageTexture.create_from_image(img)
		image.texture = _tex
	else:
		_tex.update(img)
	seq = s
	frames_shown += 1
	_last_new = link.now_ms()
	info.text = camera_text(link.camera, img.get_size())
	_refresh_note(_last_new)


## "x 123 · y 45 · z 678 · heading 90° · 640×360" from the link's camera ({pos, yaw, ...}); "" when unknown.
static func camera_text(cam: Dictionary, px: Vector2i) -> String:
	var p = cam.get("pos")
	if not (p is Array and p.size() == 3):
		return "%d×%d" % [px.x, px.y]
	return "x %.0f · y %.0f · z %.0f · heading %.0f° · %d×%d" % [float(p[0]), float(p[1]), float(p[2]),
		fposmod(float(cam.get("yaw", 0.0)), 360.0), px.x, px.y]


## The state line under the picture: not connected / waiting / not rendering / "" (live).
func _refresh_note(now: int) -> void:
	if note == null:
		return
	var t := ""
	var b := ""
	if link == null or not link.is_connected_to_game():
		t = "Not connected to the game. Start it with ▶ Play (the editor link on); the picture appears here."
		b = "Game not running"
	elif seq == 0:
		t = "Waiting for the game's picture..."
		b = "Waiting for the game..."
	elif now - _last_new > STALE_MS:
		t = "The game is not rendering (minimized, or its window lost focus without `background on`). The last picture is old."
		b = "Not rendering: old picture"
	note.text = t
	note.tooltip_text = t
	note.visible = t != ""
	if banner != null:
		banner.text = b
		banner.visible = b != ""
	image.modulate = Color(Color.WHITE, 0.45) if t != "" and seq != 0 else Color.WHITE


## A click in the picture: its U, V (0..1 from the top-left of the drawn picture, not the letterbox); null outside it.
func uv_at(local: Vector2):
	if _tex == null:
		return null
	var ts := Vector2(_tex.get_size())
	var k := minf(image.size.x / ts.x, image.size.y / ts.y)
	var drawn := ts * k
	var o := (image.size - drawn) * 0.5
	var uv := (local - o) / drawn
	if uv.x < 0.0 or uv.y < 0.0 or uv.x > 1.0 or uv.y > 1.0:
		return null
	return uv


func _on_image_input(e: InputEvent) -> void:
	if not (e is InputEventMouseButton and e.pressed and e.button_index == MOUSE_BUTTON_LEFT) or pick == null:
		return
	var uv = uv_at(e.position)
	if uv is Vector2:
		pick.pick(uv.x, uv.y, seq)
