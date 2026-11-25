class_name ScatterFeature
extends RefCounted
## S1: the Scatter mode's channel (core/channels/scatter_channel.gd). install(ctx) registers it with the Brush panel (the Tool panel of
## the brush modes). UI-5: its settings are declared sections (BrushDataSets: the set picker, the selected set's models, density,
## spacing, sink, max slope, random turn, align to slope); every change of a set is an undo step of the set's layer.


## Registers the Scatter channel with the Brush panel of the shell (once). False when there is no Brush panel.
static func install(p_ctx: EditorContext) -> bool:
	if p_ctx.shell == null or not p_ctx.shell.has_tab("brush"):
		return false
	var bp = p_ctx.shell.tab_control("brush")
	if not (bp is BrushPanel) or bp.channel("scatter") != null:
		return false
	var c := ScatterChannel.new()
	c.doc = p_ctx.doc
	c.ground = func(w: Vector2) -> float: return ground_at(p_ctx, w)
	c.locked = func(w: Vector2) -> int:
		var hc = bp.channel("height")
		return hc.locked_at(w) if hc != null and hc.has_method("locked_at") else 0
	bp.register_channel("scatter", "Scatter", c)
	var sets := ScatterChannel.sets_of(p_ctx.doc)
	if not sets.is_empty():
		c.set_id = sets[0]
	return true


## Ground height above sea at world X/Z: the sculpted ground (ctx.ground), else the last build's heightmap; NAN unknown.
static func ground_at(p_ctx: EditorContext, w: Vector2) -> float:
	p_ctx.ground.use_project(p_ctx.project)
	var s: float = p_ctx.ground.height(p_ctx.doc, w)
	if not is_nan(s):
		return s
	var layer := Placement.layer_at(p_ctx.doc, w)
	var hf := HeightField.for_layer(p_ctx.doc, layer, str(p_ctx.project.get("build", ""))) if layer != "" else null
	return hf.height(w) if hf != null else NAN
