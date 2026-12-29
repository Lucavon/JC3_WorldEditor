class_name ShapeSection
extends VBoxContainer
## The island's base shape (docs/brush-design.md §3a, SH1b): preset thumbnails, sliders, New seed and a live preview of
## `terrain.shape` (tools/re/terrain_shape.py). One control, two places: the island layer's **Shape** section in the Inspector
## (a section provider: edits are SetProperty commands on `terrain.shape`, one undo step per slider release; the sculpt rides
## on top and is kept) and the New project dialog's Shape tab (no document: `spec()` is read on Create). Python runs only in
## background threads (`heightsrc.py presets` once, `heightsrc.py preview` debounced while dragging).

## The spec changed (a slider released, a preset picked, New seed).
signal spec_changed(spec: Dictionary)
## error_text() changed: a value the shape cannot use was typed, or put right (the New island dialog greys Create meanwhile).
signal error_changed

const NAMES := {"hill": "Hill", "island": "Mountain island", "ridge": "Ridge", "volcano": "Volcano", "plateau": "Plateau",
	"atoll": "Atoll", "archipelago": "Archipelago", "flat_sea": "Flat at sea", "flat_land": "Flat land"}
const LABELS := {"size": "Size", "peak": "Height", "coast_noise": "Coast", "ruggedness": "Rugged", "elongation": "Length",
	"angle": "Direction", "shelf": "Shelf depth", "depth": "Sea depth", "crater": "Crater", "crater_depth": "Crater depth",
	"cliff": "Cliff", "ring": "Reef width", "lagoon": "Lagoon depth", "count": "Islands", "spread": "Spread"}
const UNITS := {"peak": " m", "shelf": " m", "depth": " m", "crater_depth": " m", "lagoon": " m", "angle": "°"}
const PREVIEW_N := 160
const DEBOUNCE := 0.3

static var _meta: Dictionary = {}  # preset -> {about, params: {k: [default, min, max, meaning]}, thumb}
static var _meta_loading := false
static var _meta_waiters: Array = []

var doc: Document  ## null in the New project dialog
var layer := ""
var cells := Vector2i(1, 1)
var _spec: Dictionary = {"preset": "hill"}
var _list: ItemList
var _sliders: GridContainer
var _preview: TextureRect
var _about: Label
var _status: Label
var _bad: Dictionary = {}  ## parameter -> why the value typed in its box cannot be used (the box keeps it, marked; the spec keeps the last good one)
var _note := ""  ## what was done with the last typed number when it was not taken as typed ("6.26 became 6")
var _refused := ""  ## why the generator refused the spec of the last preview ("" = it was drawn)
var _thread: Thread
var _meta_thread: Thread  ## the one that loads the preset list (only the section that started it)
var _pending := false
var _timer: Timer
var _quiet := false
var _slider_w := 150.0


## Forgets the loaded preset data (EditorTeardown).
static func clear() -> void:
	_meta.clear()
	_meta_loading = false
	_meta_waiters.clear()


## Registers the section provider once (BrushPanel.install, the terrain features' install point).
static func register_once() -> void:
	if not InspectorSections.for_kind("layer").has(ShapeSection.build):
		InspectorSections.register("layer", ShapeSection.build)


## Inspector section provider (InspectorSections.register("layer", ShapeSection.build)): islands only.
static func build(_panel: Control, p_doc: Document, p_id: String) -> Control:
	var e: Entity = p_doc.get_entity(p_id)
	if e == null or str(e.props.get("kind", "island")) != "island" or str(e.props.get("terrain", {}).get("base", "seabed")) == "vanilla":
		return Control.new()
	var s := ShapeSection.new()
	s.setup_layer(p_doc, p_id)
	return s


func _init() -> void:
	add_theme_constant_override("separation", 6)
	var head := Label.new()
	head.text = "Base shape"
	head.add_theme_font_size_override("font_size", 13)
	add_child(head)
	var row := HBoxContainer.new()
	row.name = "Row"
	add_child(row)
	_list = ItemList.new()
	_list.icon_mode = ItemList.ICON_MODE_TOP
	_list.max_columns = 3
	_list.fixed_icon_size = Vector2i(56, 56)
	_list.fixed_column_width = 84
	_list.same_column_width = true
	_list.custom_minimum_size = Vector2(270, 250)
	_list.item_selected.connect(_on_preset)
	row.add_child(_list)
	_preview = TextureRect.new()
	_preview.custom_minimum_size = Vector2(PREVIEW_N, PREVIEW_N)
	_preview.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
	_preview.stretch_mode = TextureRect.STRETCH_KEEP_ASPECT_CENTERED
	_preview.tooltip_text = "Preview of the base shape (sculpting comes on top of it)"
	row.add_child(_preview)
	_about = Label.new()
	_about.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_about.custom_minimum_size.x = 60  # the text wraps in the dock's width: a 300 px minimum made the docked Inspector scroll sideways at 1280 x 720
	_about.add_theme_color_override("font_color", EditorTheme.color("dim"))
	add_child(_about)
	_sliders = GridContainer.new()
	_sliders.columns = 3
	add_child(_sliders)
	var seed_b := Button.new()
	seed_b.text = "New seed"
	seed_b.tooltip_text = "Another random variant of the same preset"
	seed_b.pressed.connect(func() -> void:
		_spec["seed"] = randi() % 1000000
		_commit())
	add_child(seed_b)
	_status = Label.new()
	_status.add_theme_font_size_override("font_size", 12)
	_status.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART  # a long message wraps: it must not make the 340 px dock scroll sideways (I-FIT)
	_status.custom_minimum_size.x = 200
	add_child(_status)
	_timer = Timer.new()
	_timer.one_shot = true
	_timer.wait_time = DEBOUNCE
	_timer.timeout.connect(_render_preview)
	add_child(_timer)


## UI-12: the New island dialog's layout (no scrolling at 1280 x 720): smaller preset tiles, a shorter list, the preview beside it.
func compact() -> void:
	_list.fixed_icon_size = Vector2i(44, 44)
	_list.fixed_column_width = 76
	_list.custom_minimum_size = Vector2(250, 180)
	_preview.custom_minimum_size = Vector2(150, 150)
	_about.custom_minimum_size.x = 260
	_sliders.columns = 6  # two sliders per row
	_slider_w = 70.0


## Inspector use: edits go to the layer's `terrain.shape` as commands. The dock column is narrow: the preview goes under the
## preset list, the list and the sliders shrink.
func setup_layer(p_doc: Document, p_layer: String) -> void:
	doc = p_doc
	layer = p_layer
	_preview.get_parent().remove_child(_preview)
	add_child(_preview)
	move_child(_preview, get_node("Row").get_index() + 1)
	_list.fixed_icon_size = Vector2i(44, 44)
	_list.fixed_column_width = 72
	_list.custom_minimum_size = Vector2(230, 210)
	_slider_w = 110.0
	var e: Entity = doc.get_entity(layer)
	var c = e.props.get("terrain", {}).get("cells", [1, 1])
	cells = Vector2i(int(c[0]), int(c[1])) if c is Array and c.size() == 2 else Vector2i(1, 1)
	var sp = e.props.get("terrain", {}).get("shape")
	if sp is Dictionary:
		_spec = sp.duplicate(true)
	elif str(e.props.get("terrain", {}).get("heightmap", "")) != "":
		_status.text = "This island uses a heightmap image (terrain.heightmap). Pick a preset to switch it to a base shape."
		_spec = {}
	doc.bus.entity_changed.connect(_on_entity_changed)
	_load_meta()


## Dialog use: the spec to create the project with.
func spec() -> Dictionary:
	return _spec.duplicate(true)


## "" when the shape can be built as it stands, else what is wrong and where.
func error_text() -> String:
	for k: String in _bad:
		return "%s: %s" % [LABELS.get(k, k), _bad[k]]
	return _refused


func _set_bad(k: String, why: String) -> void:
	if why == str(_bad.get(k, "")):
		return
	if why == "":
		_bad.erase(k)
	else:
		_bad[k] = why
	_show_status()
	error_changed.emit()


## The line under the sliders: what is wrong, else the note on the last typed number.
func _show_status() -> void:
	var err := error_text()
	_status.text = err if err != "" else _note
	_status.add_theme_color_override("font_color", EditorTheme.color("error" if err != "" else "warn"))


func set_cells(c: Vector2i) -> void:
	if c != cells:
		cells = c
		_kick()


## Inspector panel: the entity changed (undo, another window).
func refresh() -> void:
	if doc == null:
		return
	var sp = doc.get_entity(layer).props.get("terrain", {}).get("shape") if doc.has_entity(layer) else null
	if sp is Dictionary and sp != _spec:
		_spec = sp.duplicate(true)
		_rebuild_sliders()
		_kick()


func _on_entity_changed(id: String, _props: Array) -> void:
	if id == layer:
		refresh()


# --- presets (background) --------------------------------------------------------------------

func _load_meta() -> void:
	if not _meta.is_empty():
		_fill_list()
		return
	_meta_waiters.append(self)
	if _meta_loading:
		return
	_meta_loading = true
	_status.text = "Loading the shapes…"
	var t := Thread.new()
	_meta_thread = t  # joined by _meta_done, or by _exit_tree when the editor closes first (an unjoined thread crashed the engine at exit)
	t.start(func() -> void:
		var out: Array = []
		var dir := BuildRunner.workspace().path_join("build/cache/shapes/thumbs")
		OS.execute(BuildRunner.python(), [BuildRunner.workspace().path_join("tools/editor/heightsrc.py"), "presets", "--out", dir], out, true)
		ShapeSection._meta_done.call_deferred(_answer(out), t))


## The JSON line of a heightsrc.py run ({} = none): OS.execute mixes in what Python wrote to stderr (warnings).
static func _answer(out: Array) -> Dictionary:
	for line: String in "".join(PackedStringArray(out)).split("\n"):
		if line.begins_with("{"):
			var r = JSON.parse_string(line)
			if r is Dictionary:
				return r
	return {}


static func _meta_done(r: Dictionary, t: Thread) -> void:
	if t.is_started():
		t.wait_to_finish()
	_meta_loading = false
	if r.get("ok", false):
		_meta = r["presets"]
	for s in _meta_waiters:
		if is_instance_valid(s):
			s._fill_list()
	_meta_waiters.clear()


func _ready() -> void:
	if doc == null:
		_load_meta()
	else:
		_kick()  # the Inspector builds the section before it enters the tree: the first preview starts here


func _fill_list() -> void:
	if _meta.is_empty():
		_status.text = "Could not load the shapes (python tools/editor/heightsrc.py presets)."
		return
	_status.text = ""
	_quiet = true
	_list.clear()
	for p: String in NAMES:
		if not _meta.has(p):
			continue
		var i := _list.add_item(NAMES[p], _thumb(str(_meta[p]["thumb"])))
		_list.set_item_metadata(i, p)
		_list.set_item_tooltip(i, str(_meta[p]["about"]))
		if p == str(_spec.get("preset", "")):
			_list.select(i)
	_quiet = false
	_rebuild_sliders()
	_kick()


static func _thumb(path: String) -> Texture2D:
	var hf := HeightField.load_npy(path)
	return ImageTexture.create_from_image(heights_image(hf.data, hf.cols, hf.rows)) if hf != null else null


## Heights (m above sea, row 0 = Z min) as the backdrop's relief colours.
static func heights_image(a: PackedFloat32Array, cols: int, rows: int) -> Image:
	var img := Image.create(cols, rows, false, Image.FORMAT_RGBA8)
	var peak := -1e9
	for v in a:
		peak = maxf(peak, v)
	var rp := HeightRelief.relief_params(peak)
	var mpp := 4096.0 / maxf(cols - 1, 1)
	for r in rows:
		for c in cols:
			var k := r * cols + c
			var gx := (a[k + 1] - a[k - 1]) / (2.0 * mpp) if c > 0 and c < cols - 1 else 0.0
			var gz := (a[k + cols] - a[k - cols]) / (2.0 * mpp) if r > 0 and r < rows - 1 else 0.0
			var col := HeightRelief.shade(a[k], gx, gz, 0.0, rp[1])
			img.set_pixel(c, r, Color(col.r, col.g, col.b, 1.0) if col.a > 0.05 else Color(0.06, 0.17, 0.23))  # map colour
	return img


# --- editing ---------------------------------------------------------------------------------

func _on_preset(i: int) -> void:
	if _quiet:
		return
	var p := str(_list.get_item_metadata(i))
	_spec = {"preset": p, "seed": int(_spec.get("seed", 7))}
	_rebuild_sliders()
	_commit()


func _rebuild_sliders() -> void:
	for c in _sliders.get_children():
		c.queue_free()
	if not _bad.is_empty():  # the boxes are made anew from the spec
		_bad.clear()
		_show_status()
		error_changed.emit()
	var p := str(_spec.get("preset", ""))
	if not _meta.has(p):
		return
	_about.text = str(_meta[p]["about"])
	var params: Dictionary = _meta[p]["params"]
	for k: String in params:
		if k == "seed":
			continue
		var d: Array = params[k]
		var l := Label.new()
		l.text = LABELS.get(k, k)
		l.tooltip_text = str(d[3])
		_sliders.add_child(l)
		var s := HSlider.new()
		s.min_value = float(d[1])
		s.max_value = float(d[2])
		var rules: Dictionary = d[4] if d.size() > 4 and d[4] is Dictionary else {}
		var is_int := bool(rules.get("whole", false))  # (not `d[0] is int`: JSON.parse_string makes every number a float)
		s.step = 1.0 if is_int or k in ["peak", "angle", "depth", "shelf", "crater_depth", "lagoon"] else 0.01
		s.custom_minimum_size.x = _slider_w
		s.tooltip_text = str(d[3])
		s.set_value_no_signal(float(_spec.get(k, d[0])))
		var v := LineEdit.new()  # UF-1: type any value; past the slider's range it is built as typed, and the box says so
		v.custom_minimum_size.x = 64
		v.select_all_on_focus = true
		v.flat = true
		var key := k
		var range_def := {"min": float(d[1]), "max": float(d[2]), "unit": str(UNITS.get(k, "")).strip_edges()}
		for h: String in ["hard_min", "hard_max"]:
			if rules.has(h):
				range_def[h] = float(rules[h])
		var mark := func(x: float) -> void:
			v.text = _fmt(key, x)
			range_def["limit"] = str(rules.get("limit", "")) if NumberLimits.impossible(range_def, x) else "it is built, but the shape was not made for it"
			var n := NumberLimits.note(range_def, x)
			v.modulate = Color.WHITE if n["level"] == "" else EditorTheme.color("error" if n["level"] == "error" else "warn").lightened(0.3)
			v.tooltip_text = str(n["text"]) if n["level"] != "" else "Click to type any value"
			_set_bad(key, str(n["text"]) if n["level"] == "error" else "")
		mark.call(float(_spec.get(k, d[0])))
		s.value_changed.connect(func(x: float) -> void:
			_note = ""
			mark.call(x)
			_show_status()
			_spec[key] = int(x) if is_int else x
			_kick())
		var typed := func(_t: Variant = null) -> void:
			var t := v.text.strip_edges().rstrip(" m°%").replace(",", ".")
			if not t.is_valid_float():
				mark.call(float(_spec.get(key, d[0])))
				return
			var x := float(t)
			_note = ""
			if is_int and x != roundf(x):
				x = roundf(x)
				_note = "%s takes whole numbers only: %s became %d." % [l.text, t, int(x)]
			mark.call(x)
			_show_status()
			if _bad.has(key) or is_equal_approx(x, float(_spec.get(key, d[0]))):
				return  # an impossible value stays in its box, marked: it never reaches the spec
			s.set_value_no_signal(x)
			_spec[key] = int(x) if is_int else x
			_kick()
			_commit()
		v.text_submitted.connect(typed)
		v.focus_exited.connect(typed)
		s.drag_ended.connect(func(_changed: bool) -> void: _commit())
		_sliders.add_child(s)
		_sliders.add_child(v)


## The spec as a command-line argument without quotes ("preset=volcano,peak=900,seed=3": terrain_shape.parse_spec); Windows
## command lines from OS.execute drop the quotes of JSON. ints stay ints ("3"), floats keep their dot ("900.0").
static func spec_arg(sp: Dictionary) -> String:
	var parts: Array = ["preset=" + str(sp.get("preset", "hill"))]
	for k in sp:
		if k != "preset":
			parts.append("%s=%s" % [k, str(sp[k])])
	return ",".join(parts)


static func _fmt(k: String, x: float) -> String:
	return ("%d" % roundi(x) if UNITS.has(k) or k == "count" else "%.2f" % x) + UNITS.get(k, "")


## One edit: the preview, the signal and (Inspector) one SetProperty on terrain.shape.
func _commit() -> void:
	_kick()
	spec_changed.emit(spec())
	if doc != null and layer != "" and doc.get_prop(layer, "terrain.shape") != _spec:
		doc.set_property(layer, "terrain.shape", _spec.duplicate(true), false)


func _kick() -> void:
	if is_inside_tree():
		_timer.start()


func _render_preview() -> void:
	if _spec.is_empty() or not _spec.has("preset"):
		return
	if _thread != null:
		if _thread.is_alive():
			_pending = true
			return
		_thread.wait_to_finish()
	_preview.modulate.a = 0.6 if _refused == "" else 0.35  # the picture still is the shape before this one
	var sp := spec_arg(_spec)
	var c := cells
	var out_path := BuildRunner.workspace().path_join("build/cache/shapes/preview_%d.npy" % get_instance_id())
	_thread = Thread.new()
	_thread.start(func() -> void:
		var out: Array = []
		OS.execute(BuildRunner.python(), [BuildRunner.workspace().path_join("tools/editor/heightsrc.py"), "preview", sp, "--out",
			out_path, "--cells", "%d,%d" % [c.x, c.y], "--n", str(PREVIEW_N)], out, true)
		var r := _answer(out)
		var why := "" if r.get("ok", false) else str(r.get("error", "The preview could not be drawn"))
		var hf := HeightField.load_npy(out_path) if why == "" else null  # (after a refusal the file still holds the picture before it)
		_preview_done.call_deferred(heights_image(hf.data, hf.cols, hf.rows) if hf != null else null, why))


func _preview_done(img: Image, why: String = "") -> void:
	if img != null:
		_preview.texture = ImageTexture.create_from_image(img)
	_preview.modulate.a = 1.0 if why == "" else 0.35  # the old picture is not this shape
	if why != _refused:
		_refused = why
		_show_status()
		error_changed.emit()
	if _pending:
		_pending = false
		_render_preview()


func _exit_tree() -> void:
	_meta_waiters.erase(self)
	if _meta_thread != null and _meta_thread.is_started():
		_meta_thread.wait_to_finish()
	_meta_thread = null
	if _thread != null:
		_thread.wait_to_finish()
