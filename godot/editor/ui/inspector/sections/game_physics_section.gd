class_name GamePhysicsSection
extends HBoxContainer
## B-3 (docs/work-plans/ingame-gizmos.md §8.2): the Inspector button "Wake physics" for an entity that is in the running game: `obj physics OID on`
## for all its parts (a gizmo or live move zeroes the velocity and may leave the body frozen). Runtime only: no document change, no undo step.
## The game's `P` key does the same through GameSelection. Looks the GameOverlay up in the tree (a section builder is a static function).

var doc: Document
var id := ""
var _btn: Button


static func build(panel: Control, p_doc: Document, p_id: String) -> Control:
	if _overlay(panel) == null:
		return null  # no game bar (a bare panel, a pop-out without the map): no button
	var s := GamePhysicsSection.new()
	s.doc = p_doc
	s.id = p_id
	s.setup(panel)
	return s


func setup(panel: Control) -> void:
	_btn = Button.new()
	_btn.text = "Wake physics"
	_btn.tooltip_text = ("Switches the physics of this object (and its parts) back on in the running game, e.g. after moving it with the gizmo " +
		"left it frozen. Only the running game is changed (no undo step). Same as P in the game.")
	_btn.pressed.connect(func() -> void:
		var o := _overlay(panel)
		if o != null and o.gs != null:
			o.gs.keys.wake_physics([id]))
	add_child(_btn)
	refresh()


static func _overlay(panel: Control) -> GameOverlay:
	if panel == null or not panel.is_inside_tree():
		return null
	var found := panel.get_tree().root.find_children("*", "GameOverlay", true, false)
	return found[0] if not found.is_empty() else null


func refresh() -> void:
	var o := _overlay(get_parent() as Control) if get_parent() != null else null
	DialogReason.set_greyed(_btn, "Needs the game: start it with ▶ Play" if o == null or o.gs == null or not o.gs.connected() else (
		"This object is not in the running game yet" if o.gs.targets(id).is_empty() else ""))
