class_name PropertyWindow
extends Window
## The pop-up Inspector (R3-g; user decision R3-Q2: pop-up windows stay, several at once): a real OS window holding the `Inspector`
## pinned to one entity: the same header, problem marks, field help, pickers and theme as the docked one (no bare property panel).
## Opened by WindowManager.open_properties(): double-click an entity (map or Outliner), the docked Inspector's Pop out, "Properties…"
## in the context menus or Edit › Properties…; one window per entity (opening it again focuses it). The title is "Kind · name" with
## the worst problem in front ("ⓧ 1 · Province · east"); Esc closes it. Without an editor context (the window registry's own tests)
## it makes a small one of the document alone.
## The panel's state is forwarded (`editors`, `advanced_box`, … ) so callers and tests keep their handle on it.

var doc: Document
var source: PropertySource
var target := ""
var inspector: Inspector
var panel: PropertyPanel:
	get:
		return inspector.panel if inspector != null else null
var _sev := ""
var _count := 0


func setup(p_doc: Document, p_source: PropertySource, p_ctx: EditorContext = null) -> void:
	doc = p_doc
	source = p_source
	if p_source is EntitySource:
		target = (p_source as EntitySource).id
	size = Vector2i(440, mini(760, 160 + 34 * mini(source.schema().size(), 18)))
	min_size = Vector2i(320, 200)
	var ctx := p_ctx if p_ctx != null else _own_context(p_doc)
	var margin := MarginContainer.new()
	margin.set_anchors_preset(Control.PRESET_FULL_RECT)
	for side in ["left", "right", "top", "bottom"]:
		margin.add_theme_constant_override("margin_" + side, 8)
	add_child(margin)
	inspector = Inspector.new()
	margin.add_child(inspector)
	inspector.problems_shown.connect(func(sev: String, n: int) -> void:
		_sev = sev
		_count = n
		_retitle())
	inspector.setup(ctx, Callable(), target)
	doc.bus.entity_changed.connect(func(_i: String, _p: Array) -> void: _retitle())
	window_input.connect(func(e: InputEvent) -> void:
		var k := e as InputEventKey
		if k != null and k.pressed and k.keycode == KEY_ESCAPE:
			close_requested.emit())
	_retitle()


## A context of the document alone (no shell): its own selection, messages, validator and actions.
static func _own_context(p_doc: Document) -> EditorContext:
	var c := EditorContext.new()
	c.doc = p_doc
	c.selection = Selection.new()
	c.selection.bind(p_doc)
	c.messages = Messages.new()
	c.validator = Validator.new()
	c.validator.bind(p_doc)
	c.messages.attach_validator(c.validator)
	c.actions = Actions.new()
	return c


func _retitle() -> void:
	if source == null or (target != "" and not doc.has_entity(target)):
		return
	var mark: String = {"error": "ⓧ", "warning": "⚠", "info": "ⓘ"}.get(_sev, "")
	var name := source.title()
	if target != "":  # "Kind · name" (guidelines §4c)
		name = "%s · %s" % [Schemas.short_label(Schemas.kind_of(doc.get_entity(target))), doc.display_name(target)]
	title = ("%s %d · " % [mark, _count] if mark != "" else "") + name


# --- the panel's state, as the window used to hold it ----------------------------------------

var editors: Dictionary:
	get:
		return panel.editors

var reset_buttons: Dictionary:
	get:
		return panel.reset_buttons

var advanced_box: VBoxContainer:
	get:
		return panel.advanced_box

var advanced_toggle: Button:
	get:
		return panel.advanced_toggle

var badge: Button:
	get:
		return panel.badge


func refresh() -> void:
	panel.refresh()
	_retitle()


## The edit entity's object table (EditObjectSection), if this window shows an edit.
var object_section: EditObjectSection:
	get:
		return panel.object_section()


func show_object(info: Dictionary) -> void:
	panel.show_object(info)
