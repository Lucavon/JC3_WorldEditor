class_name BrushSets
extends RefCounted
## UI-3: the declared setting sets of the brush tools (docs/work-plans/ui-redesign.md §5.3). The Brush set exists once per mode (Terrain,
## Paint, Scatter: user decision Q7), so all sculpt tools share size and strength the way UE's Landscape brush settings are shared. Tools
## reference these through SetRefs; nothing copies rows.

const SCULPT_KEYS := ["raise", "smooth", "flatten", "noise", "stamp", "ramp"]  ## HeightChannel.Mode order
## UI-4: the brush tools of the Terrain / Paint / Scatter modes (plan §4.4), one BrushTool each, in palette order:
## id: [mode, channel, key, forced modifiers of a stroke (Smooth / Erase / Pick are tools, not modifiers to hold)].
const TOOLS := {
	"raise": ["terrain", "height", "R", {}], "smooth": ["terrain", "height", "S", {}], "flatten": ["terrain", "height", "L", {}],
	"noise": ["terrain", "height", "N", {}], "ramp": ["terrain", "height", "A", {}], "stamp": ["terrain", "height", "K", {}],
	"paint": ["paint", "ground", "B", {}], "paint_smooth": ["paint", "ground", "S", {"ctrl": true}],
	"paint_erase": ["paint", "ground", "E", {"shift": true}], "paint_pick": ["paint", "ground", "I", {"alt": true}],
	"scatter": ["scatter", "scatter", "B", {}], "scatter_erase": ["scatter", "scatter", "E", {"shift": true}],
}
## mode key -> [title, icon, help line (<= 90 chars), keywords]
const DECL := {
	"raise": ["Raise", "terrain_raise", "Raises the ground under the brush; Shift lowers.", ["hill", "mountain", "lower", "dig"]],
	"smooth": ["Smooth", "terrain_smooth", "Smooths bumps and ridges.", ["soften", "blur"]],
	"flatten": ["Flatten", "terrain_flatten", "Levels the ground towards a height.", ["level", "plateau", "flat"]],
	"noise": ["Noise", "terrain_noise", "Adds rough natural bumps; repeated dabs deepen the same pattern.", ["rough", "bumps"]],
	"stamp": ["Stamp", "terrain_stamp", "Places a shape (hill, pad, your own SVG / image); Enter stamps it.", ["shape", "pad", "svg"]],
	"ramp": ["Ramp", "terrain_ramp", "Drag from A to B: an even slope as wide as the brush.", ["beach", "slope", "road bed"]],
	"paint": ["Paint", "paint", "Paints the selected layer (its look, trees and plants); Shift erases, Ctrl smooths.",
		["ground", "material", "texture", "trees", "forest", "plants"]],
	"paint_smooth": ["Smooth", "paint_smooth", "Softens the selected layer's edges.", ["blend", "soften"]],
	"paint_erase": ["Erase", "erase", "Erases the selected layer under the brush.", ["remove", "clear"]],
	"paint_pick": ["Pick layer", "pick_color", "Click the map: the layer painted there becomes the selected one.", ["eyedropper", "which layer"]],
	"scatter": ["Scatter", "mode_scatter", "Scatters the selected set's models; Shift erases.", ["rocks", "bushes", "props"]],
	"scatter_erase": ["Erase", "erase", "Removes the selected set's models under the brush.", ["remove", "clear"]],
}
const ABOUT_SCULPT := "Hatched areas are set by the build: building pads (orange), road and rail beds (blue), the edge fade (white). " + \
	"Lowering under the sea floor is clamped unless the island allows it (terrain.lower). No overhangs or caves. " + \
	"A beach: Ramp from the water up to the land, then Smooth the edges."

const BRUSH := [
	{"name": "size", "type": "float", "label": "Size", "unit": "m", "min": 4.0, "max": 2048.0, "hard_min": 0.01, "exp": true, "default": 64.0, "bar": 3,
	 "limit": "big dabs are slow (about 1 s each at 8 km), and below 4 m the 2 m grid may miss them",
	 "key_step": {"up": "brush.larger", "down": "brush.smaller", "factor": 1.25}, "tooltip": "Diameter of the brush circle; its keys are in the status bar (also Ctrl+wheel)."},
	{"name": "strength", "type": "float", "label": "Strength", "percent": true, "min": 0.0, "max": 1.0, "default": 0.5, "bar": 4,
	 "key_step": {"up": "brush.stronger", "down": "brush.weaker", "delta": 0.1}, "tooltip": "How much one dab changes (raise: up to 0.5 m per dab); also Ctrl+Shift+wheel."},
	{"name": "falloff", "type": "float", "label": "Falloff", "percent": true, "min": 0.0, "max": 1.0, "default": 0.5, "bar": 5,
	 "key_step": {"up": "brush.softer", "down": "brush.harder", "delta": 0.1}, "tooltip": "Share of the radius that fades out (0 = hard edge)."},
	{"name": "curve", "type": "enum", "label": "Curve", "default": "smooth", "bar": 6, "tooltip": "Shape of the fade",
	 "options": [{"value": "smooth", "label": "Smooth"}, {"value": "linear", "label": "Linear"},
		{"value": "sphere", "label": "Sphere (round top)"}, {"value": "tip", "label": "Tip (pointed)"}]},
]

const FLATTEN := [
	{"name": "height", "type": "float", "label": "Height", "unit": "m", "min": -1152.0, "max": 3200.0, "step": 0.5, "optional": true, "default": 0.0,
	 "pick": "height", "bar": 1, "style": "spin",
	 "tooltip": "Height above sea the stroke works towards. Alt+click on the map (or the eyedropper) picks it; unset (greyed) = the height where the stroke starts."},
	{"name": "direction", "type": "enum", "label": "Direction", "style": "segmented", "default": "both", "bar": 2,
	 "tooltip": "Both ways, only raise towards the height, or only lower towards it",
	 "options": [{"value": "both", "label": "Both"}, {"value": "raise", "label": "Raise", "tooltip": "Raise only"},
		{"value": "lower", "label": "Lower", "tooltip": "Lower only"}]},
]

const NOISE := [
	{"name": "height", "type": "float", "label": "Height", "unit": "m", "min": 1.0, "max": 100.0, "step": 1.0, "default": 10.0, "bar": 1,
	 "tooltip": "How high the bumps get at full strength; dabs on the same spot deepen the same pattern"},
	{"name": "size", "type": "float", "label": "Size", "unit": "m", "min": 5.0, "max": 500.0, "step": 1.0, "default": 60.0, "bar": 2,
	 "tooltip": "Feature size of the noise pattern"},
]


static func mode_of(tool_id: String) -> String:
	return str(TOOLS.get(tool_id, ["terrain"])[0])


static func channel_of(tool_id: String) -> String:
	return str(TOOLS.get(tool_id, ["", "height"])[1])


## The Brush set of a mode ("terrain", "paint", "scatter").
static func brush(settings: ToolSettings, mode: String) -> ToolProps:
	return settings.set_of("brush." + mode, "Brush", BRUSH)


static func flatten(settings: ToolSettings) -> ToolProps:
	return settings.set_of("flatten", "Flatten", FLATTEN)


static func noise(settings: ToolSettings) -> ToolProps:
	return settings.set_of("noise", "Noise", NOISE)


## Copies a Brush set into the Brush object the channels read (size is a diameter, radius = size / 2).
static func apply_to(props: ToolProps, b: Brush) -> void:
	b.radius = float(props.value_or_default("size")) / 2.0  # UF-1: any typed size; a dab only ever touches its layer's nodes
	b.strength = float(props.value_or_default("strength"))
	b.falloff = float(props.value_or_default("falloff"))
	b.curve = maxi(0, Brush.CURVE_NAMES.find(str(props.value_or_default("curve")))) as Brush.Shape


## The brush tools' modifier maps (MapTool.key_hints) per mode key. `table` = the shortcut table: the size keys are named as the
## user's layout and bindings have them (", ." by default; never a hard-coded glyph).
static func key_hints(mode: String, mods: Dictionary, table: Shortcuts = null) -> Array:
	var keys := "%s %s" % [table.first_key("brush.smaller"), table.first_key("brush.larger")] if table != null else ", ."
	var size := [keys + " / Ctrl+wheel", "size"]
	match mode:
		"raise":
			return [["Drag", "lower" if mods.get("shift", false) else "raise"], ["Shift", "lower"], ["Ctrl", "smooth"], ["Alt+click", "pick height"], size, ["Esc", "cancel stroke"]]
		"smooth":
			return [["Drag", "smooth"], size, ["Esc", "cancel stroke"]]
		"flatten":
			return [["Drag", "flatten"], ["Alt+click", "pick height"], ["Ctrl", "smooth"], size, ["Esc", "cancel stroke"]]
		"noise":
			return [["Drag", "add noise"], ["Ctrl", "smooth"], size, ["Esc", "cancel stroke"]]
		"ramp":
			return [["Drag A to B", "ramp"], size, ["Esc", "cancel"]]
		"stamp":
			return [["Click", "place the ghost"], ["Drag handles", "size / turn"], ["Enter", "stamp"], ["Shift+Enter", "stamp and keep"], [keys, "scale"], ["Esc", "cancel"]]
		"paint":
			return [["Drag", "erase" if mods.get("shift", false) else "paint"], ["Shift", "erase"], ["Ctrl", "smooth"], ["Alt+click", "pick layer"], ["1-9", "layer"], size]
		"paint_smooth":
			return [["Drag", "smooth the layer"], ["1-9", "layer"], size]
		"paint_erase":
			return [["Drag", "erase the layer"], ["1-9", "layer"], size]
		"paint_pick":
			return [["Click", "pick the layer painted there"], ["1-9", "layer"]]
		"scatter":
			return [["Drag", "erase" if mods.get("shift", false) else "scatter"], ["Shift", "erase"], size]
		"scatter_erase":
			return [["Drag", "erase"], size]
	return []
