class_name ProblemsPanel
extends VBoxContainer
## UI-2: the Problems drawer tab (docs/work-plans/ui-redesign.md §4.9 / §6.3): every persistent problem of ctx.messages, grouped by source
## (Build, Roads, Water, Project ...), each row with its severity icon, the map pin number, the text, and its fix as a button. A click on a
## row selects and frames the entity it names, else centres the map on its spot (`located`; the shell's owner does the map part). A filter
## row shows Errors / Warnings / Info. Empty state: "No problems."

## A row was clicked: the problem dictionary (source, severity, text, entity, pos, n, action).
signal located(problem: Dictionary)
## A fix button was pressed: the problem's action {label, action | call}.
signal fix_pressed(action: Dictionary)

var messages: Messages
var rows: Array = []  ## [{btn: Button, severity, problem}] (tests)
var filters: Dictionary = {}  ## severity -> toggle Button
var _list: VBoxContainer
var _empty: Label


func setup(p_messages: Messages) -> void:
	messages = p_messages
	add_theme_constant_override("separation", 4)
	var head := HBoxContainer.new()
	head.name = "filters"
	add_child(head)
	for sev: String in ["error", "warning", "info"]:
		var t := Button.new()
		t.name = "filter_" + sev
		t.toggle_mode = true
		t.button_pressed = true
		t.theme_type_variation = "FlatButton"
		t.focus_mode = Control.FOCUS_NONE
		t.icon = ProblemMarks.icon(sev)
		t.toggled.connect(func(_on: bool) -> void: _apply_filter())
		head.add_child(t)
		filters[sev] = t
	var sc := ScrollContainer.new()
	sc.size_flags_vertical = Control.SIZE_EXPAND_FILL
	sc.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	add_child(sc)
	_list = VBoxContainer.new()
	_list.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_list.add_theme_constant_override("separation", 0)
	sc.add_child(_list)
	_empty = Label.new()
	_empty.theme_type_variation = "DimLabel"
	_empty.text = "No problems. Builds, the road check and the water check report here."
	_empty.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_list.add_child(_empty)
	messages.problems_changed.connect(func(_s: String) -> void: refresh())
	refresh()


static func _token(sev: String) -> String:
	return {"error": "error", "warning": "warn"}.get(sev, "accent")


## The tab title with the count ("Problems (3)").
func title() -> String:
	var n := messages.problems().size()
	return "Problems (%d)" % n if n > 0 else "Problems"


func refresh() -> void:
	for c in _list.get_children():
		if c != _empty:
			_list.remove_child(c)
			c.queue_free()
	rows = []
	var c := messages.counts()
	for sev: String in filters:
		var n := int(c[{"error": "errors", "warning": "warnings"}.get(sev, "infos")])
		var t: Button = filters[sev]
		t.text = "%d %s%s" % [n, {"error": "error", "warning": "warning", "info": "note"}[sev], "" if n == 1 else "s"]
		t.tooltip_text = "Show or hide the %ss" % {"error": "error", "warning": "warning", "info": "note"}[sev]
	_empty.visible = messages.problems().is_empty()
	for src: String in messages.sources():
		var list: Array = messages.problems(src)
		var h := Label.new()
		h.theme_type_variation = "TitleLabel"
		h.text = "%s (%d)" % [Messages.source_title(src), list.size()]
		_list.add_child(h)
		for p: Dictionary in list:
			_list.add_child(_row(p))
	_apply_filter()


func _row(p: Dictionary) -> Control:
	var r := HBoxContainer.new()
	var b := Button.new()
	b.theme_type_variation = "FlatButton"
	b.alignment = HORIZONTAL_ALIGNMENT_LEFT
	b.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	b.clip_text = true
	b.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	b.icon = ProblemMarks.icon(p["severity"])
	if p.get("stale", false):
		b.modulate.a = 0.55  # R3-b: a background check is running again
	b.text = ("%d  " % int(p["n"]) if int(p["n"]) > 0 else "") + str(p["text"])
	var where := "Select it and show it on the map" if str(p["entity"]) != "" else ("Show the spot on the map" if p["pos"] is Vector2 else "")
	b.tooltip_text = str(p["text"]) + ("\n" + where if where != "" else "")
	b.pressed.connect(func() -> void: located.emit(p))
	r.add_child(b)
	var a: Dictionary = p.get("action", {})
	if str(a.get("label", "")) != "":
		var f := Button.new()
		f.text = str(a["label"])
		f.focus_mode = Control.FOCUS_NONE
		f.pressed.connect(func() -> void: fix_pressed.emit(a))
		r.add_child(f)
	rows.append({"btn": b, "severity": p["severity"], "problem": p, "row": r})
	return r


func _apply_filter() -> void:
	for row: Dictionary in rows:
		var t: Button = filters.get(row["severity"], filters["info"])
		(row["row"] as Control).visible = t.button_pressed
