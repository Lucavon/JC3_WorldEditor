class_name Preflight
extends PopupPanel
## R3-b (plan §R3.1 "Play / Build pre-flight", mockup r03): Play (F5) and Build only (F7) have saved; then `passes()` runs a FRESH check
## (the validator evaluates now, so a press right after an edit never sees a stale list) and
##   - with errors: this popover, anchored to ▶ Play, lists them ("Can't build yet: 1 error": entity, text, Show, the first fix) with the
##     warnings as notes; nothing else starts (false);
##   - with warnings only: true, and `notes()` are the lines the flow puts on its progress card / Output;
##   - clean: true.
## Errors block only Build and Play (R3-Q1): Save, Install, Play without building and the live tools are never gated.
## Add it as a child of the Play button (a theme reaches a popup only through Controls).

## "Show" in a row: the problem (main selects / frames it, like a Problems row).
signal locate_requested(problem: Dictionary)

var ctx: EditorContext
var anchor: Control
var builder: BuilderCheckRunner  ## R3-e: the builder's pre-check, run fresh by passes() (null: the editor's rules only)
var box: VBoxContainer
var shown: Array = []  ## the problems of the last refusal (tests)
var _notes: Array = []


func setup(p_ctx: EditorContext, p_anchor: Control) -> void:
	ctx = p_ctx
	anchor = p_anchor
	name = "preflight"
	var m := MarginContainer.new()
	for side: String in ["left", "right", "top", "bottom"]:
		m.add_theme_constant_override("margin_" + side, 10)
	add_child(m)
	box = VBoxContainer.new()
	box.custom_minimum_size.x = 420
	box.add_theme_constant_override("separation", 8)
	m.add_child(box)


## Runs the fresh check for `what` ("Play", "Build"); false (and the popover) when an error blocks it.
func passes(what: String) -> bool:
	var v := ctx.validator
	if v == null:
		return true
	if builder != null:
		builder.run_now()  # a fresh builder pre-check of the unsaved state (about a second): its errors block like the editor's
	var unchecked := v.refresh_stale()  # every other background check whose rows an edit made stale (the road check) reruns now
	v.mark_dirty()
	v.flush()
	var all := v.problems()
	var errors := all.filter(func(p: Dictionary) -> bool: return p["severity"] == "error" and not p["stale"])
	var warns := all.filter(func(p: Dictionary) -> bool: return p["severity"] == "warning" and not p["stale"])
	_notes = warns.map(func(p: Dictionary) -> String: return "note: %s: %s" % [_name(p), p["text"]])
	for src: String in unchecked:  # could not rerun (no Python ...): its stale rows do not block, the flow says so
		_notes.append("note: the %s check could not rerun; its old results do not block" % src)
	if errors.is_empty():
		shown = []
		return true
	shown = errors + warns
	_fill(what, errors, warns)
	ctx.messages.post(Messages.INFO, "%s: can't build yet (%s)" % [what, _count(errors.size(), "error")], {"show": "problems"})
	popup_at_anchor()
	return false


## The warnings of the last passing check, one line each ("note: outpost_test: no chaos objects ...").
func notes() -> Array:
	return _notes.duplicate()


func _name(p: Dictionary) -> String:
	var e := str(p["entity"])
	return ctx.doc.display_name(e) if e != "" and ctx.doc.has_entity(e) else "Project"


static func _count(n: int, word: String) -> String:
	return "%d %s%s" % [n, word, "" if n == 1 else "s"]


func _fill(what: String, errors: Array, warns: Array) -> void:
	for c in box.get_children():
		box.remove_child(c)
		c.queue_free()
	var head := HBoxContainer.new()
	head.add_child(ProblemMarks.icon_rect("error"))
	var t := Label.new()
	t.name = "title"
	t.text = "Can't build yet: %s" % _count(errors.size(), "error")
	t.theme_type_variation = "TitleLabel"
	t.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	head.add_child(t)
	var when := Label.new()
	when.theme_type_variation = "SmallLabel"
	when.text = "saved · checked just now"
	head.add_child(when)
	box.add_child(head)
	for p: Dictionary in errors + warns:
		box.add_child(_row(p))
	var foot := HBoxContainer.new()
	var f := Label.new()
	f.theme_type_variation = "DimLabel"
	f.text = "Nothing was built. Fix the %s, then press %s again." % ["error" if errors.size() == 1 else "errors", what]
	f.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	f.custom_minimum_size.x = 280
	f.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	foot.add_child(f)
	var all := LinkButton.new()
	all.name = "all_problems"
	all.text = "All in Problems"
	all.pressed.connect(func() -> void:
		hide()
		ctx.actions.run("build.show_problems"))
	foot.add_child(all)
	box.add_child(foot)


func _row(p: Dictionary) -> Control:
	var r := HBoxContainer.new()
	r.add_theme_constant_override("separation", 8)
	var ic := ProblemMarks.icon_rect(p["severity"])
	ic.size_flags_vertical = Control.SIZE_SHRINK_BEGIN
	r.add_child(ic)
	var v := VBoxContainer.new()
	v.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	v.add_theme_constant_override("separation", 0)
	var n := Label.new()
	var e := str(p["entity"])
	var kind := Schemas.short_label(Schemas.kind_of(ctx.doc.get_entity(e))) if e != "" and ctx.doc.has_entity(e) else ""
	n.text = "%s%s%s" % [_name(p), " · " + kind if kind != "" else "", "  (note, does not block)" if p["severity"] != "error" else ""]
	n.clip_text = true
	n.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	v.add_child(n)
	var tx := Label.new()
	tx.theme_type_variation = "DimLabel"
	tx.text = str(p["text"])
	tx.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	tx.custom_minimum_size.x = 220
	v.add_child(tx)
	r.add_child(v)
	var show := Button.new()
	show.text = "Show"
	show.tooltip_text = "Select it and show it on the map"
	show.pressed.connect(func() -> void:
		hide()
		locate_requested.emit(p))
	show.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	r.add_child(show)
	for a: String in p.get("fixes", []):
		if ctx.actions.has_handler(a):
			var b := ProblemMarks.fix_button(a, p, ctx.actions, ctx.selection, p["severity"] == "error")
			b.pressed.connect(hide)
			b.size_flags_vertical = Control.SIZE_SHRINK_CENTER
			r.add_child(b)
			break
	return r


## Below the anchor, right-aligned to it, inside the editor window (screen coordinates, like ActionPopover.open_at).
func popup_at_anchor() -> void:
	var sz := Vector2i(get_contents_minimum_size() * content_scale_factor)  # screen pixels, like the positions
	var at := Vector2.ZERO
	var left := 0.0
	var right := 1280.0
	if anchor != null and anchor.is_inside_tree():
		at = anchor.get_screen_transform() * Vector2(anchor.size.x, anchor.size.y + 4) - Vector2(sz.x, 0)
		var win := anchor.get_window()
		left = float(win.position.x) if not win.gui_embed_subwindows else 0.0
		right = left + win.size.x
	at.x = clampf(at.x, left + 4.0, maxf(left + 4.0, right - sz.x - 4.0))
	popup(Rect2i(Vector2i(at), sz))
	_shrink.call_deferred()


## Wrapped text knows its height only once laid out: the popover then fits it.
func _shrink() -> void:
	if visible:
		size = Vector2i(size.x, ceili(get_contents_minimum_size().y * content_scale_factor))
