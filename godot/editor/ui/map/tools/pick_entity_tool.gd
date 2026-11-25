class_name PickEntityTool
extends MapTool
## R3-f: a one-shot map pick of an entity (a fix like "Pick the building" of a landmark): the status says what to click, a click on an
## entity of the wanted kinds calls `chosen.call(id)` and ends the tool; a click elsewhere says so in a callout; Esc cancels. It is a
## transient tool (not in a palette), like the Assets' place tools.

var kinds: Array = []
var prompt := ""
var chosen: Callable


static func make(p_kinds: Array, p_prompt: String, p_chosen: Callable) -> PickEntityTool:
	var t := PickEntityTool.new()
	t.id = "pick_entity"
	t.kinds = p_kinds
	t.prompt = p_prompt
	t.chosen = p_chosen
	return t


func title() -> String:
	return "Pick"


func icon() -> String:
	return "eyedropper"


func help() -> String:
	return prompt


func status() -> String:
	return prompt + " (Esc cancels)"


func key_hints(_mods: Dictionary) -> Array:
	return [["Click", "pick"], ["Esc", "cancel"]]


func input(map: MapView, event: InputEvent) -> bool:
	var mb := event as InputEventMouseButton
	if mb != null and mb.button_index == MOUSE_BUTTON_LEFT and mb.pressed:
		var id := map.pick(mb.position)
		var e: Entity = map.doc.get_entity(id) if id != "" else null
		if e != null and (kinds.is_empty() or kinds.has(e.kind)):
			var cb := chosen
			map.set_tool(null)
			cb.call(id)
		else:
			MapCallout.refuse(map, map.screen_to_world(mb.position), "Not a %s: %s" % [" or ".join(PackedStringArray(kinds.map(
				func(k: String) -> String: return Schemas.short_label(k).to_lower()))), prompt.to_lower()])
		return true
	var k := event as InputEventKey
	if k != null and k.pressed and k.keycode == KEY_ESCAPE:
		map.set_tool(null)
		return true
	return false
