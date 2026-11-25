class_name HistoryPanel
extends VBoxContainer
## Edit > History (a dock tab): the recent actions of ALL sections in time order, newest first, each with its section (a layer's name or
## Project). Undo works per section (docs/editor-architecture.md §12.4a), so this is where you see which Ctrl+Z brings back what:
## - the rows of the section Ctrl+Z acts on now are tinted, and the next one to be undone is marked with an arrow;
## - undone steps (still redo-able) are grey;
## - clicking a row undoes THAT section back to it (or redoes up to it); other sections are never touched;
## - an action that spanned sections shows one row per section, tagged with how many sections it touched;
## - HS: a run of identical neighbouring rows (25 "Sculpt stroke" in a row) is one row "Sculpt stroke x25" ("Group repeated rows" box, on):
##   Ctrl+Z still undoes one stroke at a time; a click on the grouped row goes back before the first one of the run.

const ROWS_MAX := 200
const TINT := Color(EditorTheme.TOKENS["accent"], 0.28)

var doc: Document
var list: ItemList
var header: Label
var group_box: CheckBox  ## HS: collapse runs of identical rows
var _scope_fn := Callable()  ## () -> the section Ctrl+Z acts on
var _rows: Array = []  ## the rows the list shows (history_rows())
var _pending := false


func setup(p_doc: Document, scope_fn: Callable) -> void:
	doc = p_doc
	_scope_fn = scope_fn
	header = Label.new()
	header.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	header.add_theme_font_size_override("font_size", 12)
	add_child(header)
	group_box = CheckBox.new()
	group_box.text = "Group repeated rows"
	group_box.button_pressed = true
	group_box.tooltip_text = "A run of identical rows (a sculpt stroke 25 times) shows as one row 'x25'. Ctrl+Z still undoes one at a time; a click on the row goes back before the whole run."
	group_box.toggled.connect(func(_on: bool) -> void: refresh())
	add_child(group_box)
	list = ItemList.new()
	list.size_flags_vertical = Control.SIZE_EXPAND_FILL
	list.allow_reselect = true
	list.item_selected.connect(_on_row)
	add_child(list)
	doc.bus.undo_changed.connect(func(_s: String) -> void: refresh_soon())
	doc.bus.interaction_ended.connect(func(_l: String, _i: Array) -> void: refresh_soon())
	refresh()


## Rebuilds the list once per frame at most.
func refresh_soon() -> void:
	if _pending:
		return
	_pending = true
	(func() -> void:
		_pending = false
		if is_inside_tree():
			refresh()).call_deferred()


func refresh() -> void:
	var scope: String = _scope_fn.call() if _scope_fn.is_valid() else ""
	_rows = doc.history_rows(ROWS_MAX)
	list.clear()
	var next_seq := -1
	var h := doc.history(scope) if scope != "" else null
	if h != null and h.can_undo():
		next_seq = h.top().seq
	for r: Dictionary in collapse(_rows, group_box == null or group_box.button_pressed):
		var n := int(r["count"])
		var text := "%s%s   [%s]" % [r["label"], " x%d" % n if n > 1 else "", r["scope_label"]]
		if int(r["group"]) > 0:
			text += "  (%d sections)" % int(r["group_size"])
		if int(r["seq"]) == next_seq:
			text = "▶ " + text
		var i := list.add_item(text)
		list.set_item_metadata(i, {"scope": r["scope"], "seq": r["go_seq"]})
		list.set_item_tooltip(i, "%s%s\nsection: %s%s" % [r["label"], " (%d in a row; a click goes back before the first)" % n if n > 1 else "",
			r["scope_label"], "\nundone (Ctrl+Y redoes it)" if r["undone"] else ""])
		if r["undone"]:
			list.set_item_custom_fg_color(i, EditorTheme.color("faint"))
		if r["scope"] == scope:
			list.set_item_custom_bg_color(i, TINT)
	header.text = "Ctrl+Z acts on: %s. Click a row to go back to it in its own section." % doc.scope_label(scope) if scope != "" else "Nothing to undo yet."


## HS: the rows as shown, newest first: neighbouring rows with the same section, label and done / undone state (and not part of a
## multi-section action) become one row {..., seq (newest of the run), count, go_seq (what a click goes back to: the run's oldest step
## when done, its newest when undone, i.e. everything the row stands for)}. `enabled` false keeps every row.
static func collapse(rows: Array, enabled: bool = true) -> Array:
	var out: Array = []
	for r: Dictionary in rows:
		var last: Dictionary = out.back() if not out.is_empty() else {}
		var same: bool = enabled and not last.is_empty() and int(r["group"]) == 0 and int(last["group"]) == 0 and r["scope"] == last["scope"] and r["label"] == last["label"] and r["undone"] == last["undone"]
		if same:
			last["count"] = int(last["count"]) + 1
			if not last["undone"]:
				last["go_seq"] = r["seq"]
			continue
		var row := r.duplicate()
		row["count"] = 1
		row["go_seq"] = r["seq"]
		out.append(row)
	return out


func _on_row(i: int) -> void:
	var m: Dictionary = list.get_item_metadata(i)
	doc.undo_to(m["scope"], int(m["seq"]))
	list.deselect_all()
