class_name StampProps
extends PropertySource
## UI-4: the Stamp tool's settings as declared property sets (docs/work-plans/ui-redesign.md §5.3), one instance per part:
##   "pick"     the stamp itself (widget `stamp_library`: categories, search, previews, Import..., New from map, Delete)
##   "place"    what it does: Add or cut / Level, amount, opposite, level to, height (pick), cut / fill, strength
##   "shape"    width, length, rotation, feather, feather side, flat core, grow, edge shape, treat as (shape / greyscale)
##   "write"    write to: height, ground, scatter
##   "options"  keep placing after Commit
## A non-document source over the StampSession (the ghost being placed: session state, no undo; a commit is the undo step). Values are
## the session's Spec; `apply` writes it and touches the ghost; `changed` follows the session (a handle drag, a new stamp). Two helper
## values for `show_if` are readable but not in the schema: `silhouette` (the stamp is a shape, not greyscale) and `analytic` (a built-in
## shape that has no picture to read).

const PARTS := {"pick": "Stamp", "place": "Placement", "shape": "Shape", "write": "Write to", "options": "Options"}
const TARGETS := [{"value": "median", "label": "Median ground"}, {"value": "centre", "label": "Height at the centre"},
	{"value": "picked", "label": "Picked height"}, {"value": "absolute", "label": "Absolute height"}]

var part := ""
var id := ""  ## "stamp.<part>" (the bar's and the panel's key)
var label := ""
var session: StampSession
var library: StampLibrary
var height_channel := Callable()  ## () -> HeightChannel (set_asset needs it)
var widget_opts: Dictionary = {}  ## extra keys for the pick widget's def (callbacks of the UI: draw a shape, post a message)


func _init(p_part: String, p_session: StampSession, p_library: StampLibrary, p_hc: Callable = Callable()) -> void:
	part = p_part
	id = "stamp." + p_part
	label = str(PARTS.get(p_part, p_part))
	session = p_session
	library = p_library
	height_channel = p_hc
	session.changed.connect(func() -> void: changed.emit([]))


func title() -> String:
	return label


func is_document() -> bool:
	return false


func schema() -> Array:
	match part:
		"pick":
			var d := {"name": "stamp", "type": "string", "label": "Stamp", "widget": "stamp_library", "full_width": true, "library": library,
				"tooltip": "Pick a stamp: the ghost follows the mouse on the map. Import an SVG / image or draw a shape on the map."}
			d.merge(widget_opts)
			return [d]
		"place":
			return [
				{"name": "mode", "type": "enum", "label": "Does", "style": "segmented", "default": "add", "bar": 1,
				 "tooltip": "Add raises (a negative amount digs) by the stamp's weight; Level pulls the ground to one height, the feather is the bank",
				 "options": [{"value": "add", "label": "Add / cut"}, {"value": "level", "label": "Level"}]},
				{"name": "amount", "type": "float", "label": "Amount", "unit": "m", "min": -1000.0, "max": 1000.0, "step": 0.5, "default": 10.0,
				 "style": "spin", "bar": 2, "show_if": {"mode": "add"}, "tooltip": "Metres at full weight (negative digs). Greyscale stamps: metres for full white"},
				{"name": "invert", "type": "bool", "label": "Opposite", "default": false, "tooltip": "Raise becomes lower and the other way round"},
				{"name": "target", "type": "enum", "label": "Level to", "default": "median", "bar": 2, "show_if": {"mode": "level"},
				 "tooltip": "Median ground = what a building pad does", "options": TARGETS},
				{"name": "target_y", "type": "float", "label": "Height", "unit": "m", "min": -1152.0, "max": 3200.0, "step": 0.5, "default": 0.0,
				 "style": "spin", "pick": "height", "show_if": {"mode": "level", "target": ["picked", "absolute"]},
				 "tooltip": "The level, metres above sea. Alt+click on the map (or the eyedropper) picks it"},
				{"name": "only", "type": "enum", "label": "Cut / fill", "default": "both", "show_if": {"mode": "level"},
				 "tooltip": "Level: move the ground one way only",
				 "options": [{"value": "both", "label": "Cut and fill"}, {"value": "cut", "label": "Cut only (lower)"}, {"value": "fill", "label": "Fill only (raise)"}]},
				{"name": "strength", "type": "float", "label": "Strength", "percent": true, "min": 0.0, "max": 1.0, "default": 1.0,
				 "tooltip": "How much of the stamp is applied"},
			]
		"shape":
			return [
				{"name": "w", "type": "float", "label": "Width", "unit": "m", "min": StampSession.MIN_SIZE, "max": StampSession.MAX_SIZE, "exp": true,
				 "step": 1.0, "default": 40.0, "bar": 3, "tooltip": "Width of the stamp (also: drag its handles on the map; the brush size keys scale it)"},
				{"name": "l", "type": "float", "label": "Length", "unit": "m", "min": StampSession.MIN_SIZE, "max": StampSession.MAX_SIZE, "exp": true,
				 "step": 1.0, "default": 40.0, "bar": 4, "tooltip": "Length of the stamp"},
				{"name": "yaw", "type": "float", "label": "Rotation", "unit": "°", "min": -180.0, "max": 180.0, "step": 1.0, "default": 0.0, "bar": 5,
				 "tooltip": "Turn the stamp (also Q / E, or the ring handle)"},
				{"name": "feather", "type": "float", "label": "Feather", "unit": "m", "min": 0.0, "max": 500.0, "step": 1.0, "default": 8.0, "bar": 6,
				 "tooltip": "Width of the soft edge (at least 2 m: the node grid). Stays the same when you scale the stamp"},
				{"name": "edge", "type": "float", "label": "Feather side", "min": 0.0, "max": 1.0, "step": 0.01, "default": 0.0, "show_if": {"silhouette": true},
				 "tooltip": "0 = the soft edge lies outside the shape, 1 = inside, 0.5 = centred"},
				{"name": "core", "type": "float", "label": "Flat core", "percent": true, "min": 0.0, "max": 1.0, "default": 0.0, "show_if": {"silhouette": true},
				 "tooltip": "Share of the feather that stays at full weight"},
				{"name": "grow", "type": "float", "label": "Grow", "unit": "m", "min": -200.0, "max": 200.0, "step": 0.5, "default": 0.0, "show_if": {"silhouette": true},
				 "tooltip": "Move the edge outwards (+) or inwards (-) without scaling"},
				{"name": "profile", "type": "enum", "label": "Edge shape", "default": "smooth", "show_if": {"silhouette": true},
				 "tooltip": "How the weight fades across the feather", "options": StampField.PROFILES.map(func(p: String) -> Dictionary: return {"value": p, "label": p.capitalize()})},
				{"name": "reading", "type": "enum", "label": "Treat as", "default": "silhouette", "show_if": {"analytic": false},
				 "tooltip": "A shape uses only where the picture is filled; greyscale uses every grey as the height",
				 "options": [{"value": "silhouette", "label": "Shape (soft edge made for you)"}, {"value": "relief", "label": "Greyscale (the picture is the profile)"}]},
			]
		"write":
			return [
				{"name": "height", "type": "bool", "label": "Height", "default": true, "tooltip": "The sculpt: raises, digs or levels the ground"},
				{"name": "ground", "type": "bool", "label": "Ground", "default": false, "tooltip": "Paints the selected paint layer in the shape (Opposite erases)"},
				{"name": "scatter", "type": "bool", "label": "Scatter", "default": false, "tooltip": "Scatters the selected scatter set over the shape (its own undo step)"},
			]
		"options":
			return [{"name": "keep", "type": "bool", "label": "Keep placing after Commit", "default": false,
				"tooltip": "After Enter the ghost stays for the next one (Shift+Enter does it once)"}]
	return []


func get_value(n: String):
	match n:
		"height", "ground", "scatter":
			return bool(session.targets.get(n, n == "height"))
		"keep":
			return session.keep_after_commit
	var sp := session.spec
	if sp == null:
		return _default(n)
	match n:
		"stamp":
			return sp.asset.id
		"mode":
			return "level" if sp.mode == "level" else "add"
		"amount":
			return sp.amount
		"invert":
			return sp.polarity < 0.0
		"target":
			return sp.target_kind
		"target_y":
			return sp.target_y
		"only":
			return sp.only if sp.only != "" else "both"
		"strength":
			return sp.strength
		"w":
			return sp.size.x
		"l":
			return sp.size.y
		"yaw":
			return rad_to_deg(sp.yaw)
		"feather":
			return sp.feather
		"edge":
			return sp.edge
		"core":
			return sp.core
		"grow":
			return sp.grow
		"profile":
			return sp.profile
		"reading":
			return "silhouette" if sp.asset.kind() == StampAsset.Kind.SILHOUETTE else "relief"
		"silhouette":
			return sp.asset.kind() == StampAsset.Kind.SILHOUETTE
		"analytic":
			return sp.asset.analytic()
	return _default(n)


func _default(n: String):
	if n == "stamp":
		return ""
	for d: Dictionary in schema():
		if d["name"] == n:
			return d.get("default")
	return null


func apply(n: String, v) -> void:
	match n:
		"height", "ground", "scatter":
			session.targets[n] = bool(v)
			session.touch()
			return
		"keep":
			session.keep_after_commit = bool(v)
			changed.emit([n])
			return
		"stamp":
			var a: StampAsset = library.find(str(v)) if library != null and str(v) != "" else null
			if a != null:
				session.set_asset(a, height_channel.call() if height_channel.is_valid() else null)
			elif str(v) == "":  # the picked stamp was deleted
				session.spec = null
				session.cancel()
			return
	var sp := session.spec
	if sp == null:
		return
	match n:
		"mode":
			sp.mode = "level" if str(v) == "level" else "add"
		"amount":
			sp.amount = float(v)
		"invert":
			sp.polarity = -1.0 if bool(v) else 1.0
		"target":
			sp.target_kind = str(v)
		"target_y":
			sp.target_y = float(v)
		"only":
			sp.only = "" if str(v) == "both" else str(v)
		"strength":
			sp.strength = clampf(float(v), 0.0, 1.0)
		"w":
			sp.size.x = clampf(float(v), StampSession.MIN_SIZE, StampSession.MAX_SIZE)
		"l":
			sp.size.y = clampf(float(v), StampSession.MIN_SIZE, StampSession.MAX_SIZE)
		"yaw":
			sp.yaw = deg_to_rad(float(v))
		"feather":
			sp.feather = maxf(float(v), 0.0)
		"edge":
			sp.edge = clampf(float(v), 0.0, 1.0)
		"core":
			sp.core = clampf(float(v), 0.0, 1.0)
		"grow":
			sp.grow = float(v)
		"profile":
			sp.profile = str(v)
		"reading":
			sp.asset.set_reading(str(v), sp.asset.invert)
			sp.asset.save()
			sp.asset.prepare(sp.size)
		_:
			return
	session.touch(n in ["w", "l"])


## `[` `]` and the key steps: Stamp has no Brush set; its own scale owns the size keys (plan §5.7).
func step(n: String, steps: int) -> void:
	if n == "scale" and session.has_stamp():
		session.scale_by(pow(1.25, steps))
