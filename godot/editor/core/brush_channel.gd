class_name BrushChannel
extends RefCounted
## What a brush paints (docs/brush-design.md §2.1): the height channel (sculpt), later ground material, vegetation, scatter.
## The brush tool (F1b) routes a stroke here: begin_stroke on press, dab per dab centre along the mouse path, end_stroke on
## release (one Command, executed by the tool) or cancel_stroke on Esc. Channels know only their samples ("a height delta",
## "a weight"); what they mean in the game is the builder's business. No UI classes here: `map` arguments are untyped.

var id := ""  ## "height", "ground", "vegetation", ...
var title := ""  ## tab title in the brush panel
var mode := 0  ## index into modes()


## Mode names in panel order.
func modes() -> Array:
	return []


## Press: `mods` = {"shift": bool, "ctrl": bool, "alt": bool} at the press (the channel picks its effective mode from them),
## `at` = world X/Z of the press.
func begin_stroke(_mods: Dictionary, _at: Vector2) -> void:
	pass


## One dab at world X/Z `w`.
func dab(_w: Vector2, _brush: Brush) -> void:
	pass


## How the brush tool feeds the stroke begun last (BR2): "drag" = dabs along the mouse path; "click" = one dab at the press,
## then the stroke ends (a stamp); "line" = no dabs, `line(press, release)` on release (a ramp).
func stroke_style() -> String:
	return "drag"


## A "line" stroke's release: the whole edit from a to b.
func line(_a: Vector2, _b: Vector2, _brush: Brush) -> void:
	pass


## Release: the stroke as one undo step, or null when nothing changed.
func end_stroke() -> Command:
	return null


## Esc during a stroke: restore what the stroke changed; no command.
func cancel_stroke() -> void:
	pass


## Status text under the cursor ("height 120.4 m · slope 12° · delta +3.0 m · pad").
func readout(_w: Vector2) -> String:
	return ""


## Flags of the areas the build overrides at world X/Z (channel-specific bits; 0 = free).
func locked_at(_w: Vector2) -> int:
	return 0


## Overlay under the brush circle (F1b's brush layer calls it with the map view).
func draw_preview(_map, _at: Vector2, _brush: Brush) -> void:
	pass
