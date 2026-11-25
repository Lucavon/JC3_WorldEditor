class_name Sculpt3dRegionTool
extends MapTool
## S3D-E: a one-shot map tool that takes a rectangle: drag it over the 3D sculpt, release, and `chosen.call(rect)` runs ("Clear 3D sculpt in region").
## Transient (not in a palette), like PickEntityTool: Esc cancels, a release below MIN_M calls nothing and keeps the tool, the tool ends itself
## after a rectangle. The rectangle is drawn from the corner pressed to the cursor in the 3D-sculpt colour, with its size in the status bar.

const MIN_M := 4.0

var prompt := ""
var chosen: Callable
var _from := Vector2.ZERO
var _to := Vector2.ZERO
var _drag := false


static func make(p_prompt: String, p_chosen: Callable) -> Sculpt3dRegionTool:
	var t := Sculpt3dRegionTool.new()
	t.id = "sculpt3d_region"
	t.prompt = p_prompt
	t.chosen = p_chosen
	return t


func title() -> String:
	return "3D sculpt region"


func icon() -> String:
	return "sculpt3d"


func help() -> String:
	return prompt


func keywords() -> Array:
	return ["clear", "3d sculpt", "tunnel", "cave"]


func status() -> String:
	if _drag:
		var r := rect()
		return "%s: %.0f × %.0f m (release to apply, Esc cancels)" % [title(), r.size.x, r.size.y]
	return prompt + " (Esc cancels)"


func key_hints(_mods: Dictionary) -> Array:
	return [["Drag", "choose the region"], ["Esc", "cancel"]]


func cursor_shape() -> int:
	return Control.CURSOR_CROSS


func pending() -> bool:
	return _drag


func rect() -> Rect2:
	return Rect2(Vector2(minf(_from.x, _to.x), minf(_from.y, _to.y)), (_from - _to).abs())


func input(map: MapView, event: InputEvent) -> bool:
	var mb := event as InputEventMouseButton
	if mb != null and mb.button_index == MOUSE_BUTTON_LEFT:
		if mb.pressed:
			_from = map.screen_to_world(mb.position)
			_to = _from
			_drag = true
			status_changed.emit()
		elif _drag:
			_to = map.screen_to_world(mb.position)
			_drag = false
			var r := rect()
			if r.size.x >= MIN_M and r.size.y >= MIN_M:
				var cb := chosen
				map.set_tool(null)
				cb.call(r)
			else:
				map.queue_redraw()
				status_changed.emit()
		return true
	var mm := event as InputEventMouseMotion
	if mm != null and _drag:
		_to = map.screen_to_world(mm.position)
		map.queue_redraw()
		status_changed.emit()
		return true
	var k := event as InputEventKey
	if k != null and k.pressed and k.keycode == KEY_ESCAPE:
		_drag = false
		map.set_tool(null)
		return true
	return false


func deactivate(_map: MapView) -> void:
	_drag = false


func draw(map: MapView) -> void:
	if not _drag:
		return
	var r := rect()
	var a := map.world_to_screen(r.position)
	var b := map.world_to_screen(r.end)
	var sr := Rect2(Vector2(minf(a.x, b.x), minf(a.y, b.y)), (a - b).abs())
	map.draw_rect(sr, Color(0.92, 0.55, 1.0, 0.18))
	map.draw_rect(sr, Color(0.92, 0.55, 1.0, 0.95), false, 2.0)
