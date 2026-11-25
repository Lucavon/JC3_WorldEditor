class_name DialogReason
extends RefCounted
## UF-2 (docs/ui-guidelines.md §6): a greyed control always says why. A dialog's OK button goes through set_ok(): the reason is the button's tooltip
## and a line left of the button row, with a warning icon (never colour alone), where it reads as the answer to "why is Create grey?". Other buttons
## go through set_greyed(): the reason starts the tooltip, as a greyed action's does. tests/run_uf2_tests.gd fails on a hand-disabled OK button.

const READ_ONLY := "Read-only here: the project is frozen or this field cannot be edited"
const REASON_WIDTH := 260.0  ## the line's width before it wraps; the button row grows with it


## "" enables OK. `next_step`: not a mistake, just what to do next ("Type a name"): plain dim text, no icon.
static func set_ok(dialog: AcceptDialog, reason: String, next_step: bool = false) -> void:
	var ok := dialog.get_ok_button()
	ok.disabled = reason != ""
	ok.tooltip_text = reason
	var row := _row(dialog)
	var icon := row.get_child(0) as TextureRect
	var label := row.get_child(1) as Label
	label.text = reason
	label.tooltip_text = reason
	icon.visible = reason != "" and not next_step
	label.remove_theme_color_override("font_color")
	label.add_theme_color_override("font_color", EditorTheme.color("dim" if next_step else "warn"))


## The reason's label (tests, and dialogs that read their own message back).
static func label_of(dialog: AcceptDialog) -> Label:
	return _row(dialog).get_child(1) as Label


static func _row(dialog: AcceptDialog) -> HBoxContainer:
	var buttons := dialog.get_ok_button().get_parent()
	var row := buttons.get_node_or_null("ReasonRow") as HBoxContainer
	if row != null:
		return row
	row = HBoxContainer.new()
	row.name = "ReasonRow"
	row.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	row.size_flags_stretch_ratio = 8.0  # the row's spacers stay small, so the buttons do not jump when a reason comes and goes
	var icon := TextureRect.new()
	icon.texture = EditorIcons.icon("warning", EditorIcons.SIZE_SMALL, EditorTheme.color("warn"))
	icon.stretch_mode = TextureRect.STRETCH_KEEP_CENTERED
	icon.visible = false
	row.add_child(icon)
	var label := Label.new()
	label.name = "Reason"
	label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	label.custom_minimum_size.x = REASON_WIDTH
	label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	label.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	row.add_child(label)
	buttons.add_child(row)
	buttons.move_child(row, 0)
	return row


## Greys `b` with the reason ("" = enabled). Its own tooltip stays behind the reason; `tip` replaces that tooltip.
static func set_greyed(b: BaseButton, reason: String, tip: Variant = null) -> void:
	if tip != null:
		b.set_meta("plain_tip", str(tip))
	elif not b.has_meta("plain_tip"):
		b.set_meta("plain_tip", b.tooltip_text)
	var plain := str(b.get_meta("plain_tip"))
	b.disabled = reason != ""
	b.tooltip_text = plain if reason == "" else (reason + ("\n" + plain if plain != "" else ""))
