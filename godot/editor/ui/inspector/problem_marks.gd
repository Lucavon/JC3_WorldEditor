class_name ProblemMarks
extends RefCounted
## R3-b (plan §R3.1 "Where a problem shows", guidelines §4a): the pieces every problem surface builds from, so a problem looks the same
## at a field, a section header, the Inspector's top, a pop-up window and the pre-flight popover: the severity icon (ⓧ ⚠ ⓘ with the
## tokens error / warn / dim, never colour alone), the block of text + fix buttons, and running a fix.
## A fix is an action id (ctx.actions); it acts on the selection, so running one selects the problem's entity first.


static func icon(severity: String, px: int = EditorIcons.SIZE_SMALL) -> Texture2D:
	return EditorIcons.icon(sev_icon(severity), px, EditorTheme.color(EditorTheme.severity_token(severity)))


## The monochrome severity icon (tinted by its token): ⓧ sev_error, ⚠ sev_warning, ⓘ sev_info.
static func sev_icon(severity: String) -> String:
	return {"error": "sev_error", "warning": "sev_warning"}.get(severity, "sev_info")


static func icon_rect(severity: String) -> TextureRect:
	var t := TextureRect.new()
	t.name = "problem_mark"
	t.stretch_mode = TextureRect.STRETCH_KEEP_CENTERED
	t.texture = icon(severity)
	t.mouse_filter = Control.MOUSE_FILTER_PASS
	return t


## "1 problem" / "3 problems"
static func count_text(n: int) -> String:
	return "%d problem%s" % [n, "" if n == 1 else "s"]


## The block under a field (or in the Inspector's top banner): one line per problem in its severity colour, then the fix buttons of the
## problems (each action once; greyed with its reason when it cannot run). `actions` / `selection` may be null (no buttons).
static func block(problems: Array, actions: Actions, selection: Selection, extra: Array = []) -> PanelContainer:
	var worst := Validator.worst(problems)
	var tok := EditorTheme.severity_token(worst)
	var pc := PanelContainer.new()
	pc.name = "problem_block"
	pc.add_theme_stylebox_override("panel", EditorTheme.box(EditorTheme.color(tok, 0.12 if worst != "info" else 0.0), EditorTheme.color(tok), EditorTheme.RADIUS, 8.0, 6.0))
	var v := VBoxContainer.new()
	v.add_theme_constant_override("separation", 4)
	pc.add_child(v)
	for p: Dictionary in problems:
		if str(p["text"]) == "":
			continue  # another way out of the problem above: its button only
		var l := Label.new()
		l.name = "problem_text"
		l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
		l.custom_minimum_size.x = 120
		l.text = str(p["text"])
		l.tooltip_text = "%s\nRule %s · %s%s" % [p["text"], p.get("rule", ""), Messages.source_title(str(p.get("source", ""))),
			" · rechecking" if p.get("stale", false) else ""]
		l.mouse_filter = Control.MOUSE_FILTER_PASS
		l.add_theme_color_override("font_color", EditorTheme.color("text"))
		if p.get("stale", false):
			l.modulate.a = 0.55  # a background check is running again: the mark is dimmed (plan N18)
		v.add_child(l)
	var row := HFlowContainer.new()
	row.name = "fixes"
	var seen := {}
	for p: Dictionary in problems:
		for a: String in p.get("fixes", []):
			if seen.has(a) or actions == null or not actions.has_handler(a):
				continue
			seen[a] = true
			row.add_child(fix_button(a, p, actions, selection, seen.size() == 1))
		var old: Dictionary = p.get("action", {})  # a set_problems row's single fix {label, action | call}
		if str(old.get("label", "")) != "" and not seen.has(str(old.get("label"))):
			seen[str(old["label"])] = true
			var b := Button.new()
			b.text = str(old["label"])
			b.pressed.connect(func() -> void:
				if old.get("call") is Callable:
					(old["call"] as Callable).call()
				elif actions != null:
					actions.run(str(old.get("action", ""))))
			row.add_child(b)
	for c: Control in extra:
		row.add_child(c)
	if row.get_child_count() > 0:
		v.add_child(row)
	else:
		row.free()
	return pc


## A fix button: the action's label; the first one is the primary button; greyed with the reason when the action cannot run now.
static func fix_button(action: String, problem: Dictionary, actions: Actions, selection: Selection, primary: bool) -> Button:
	var b := Button.new()
	b.name = "fix_" + action.replace(".", "_")
	b.text = actions.label(action)
	b.set_meta("action", action)
	if primary:
		b.theme_type_variation = "AccentButton"
	var a := actions.available(action)
	if selection != null and str(problem.get("entity", "")) != "" and not selection.has(str(problem["entity"])):
		a = {"ok": true, "reason": ""}  # it is judged for the problem's entity when pressed (it selects that one first)
	b.disabled = not a["ok"]
	b.tooltip_text = str(a["reason"]) if not a["ok"] else actions.tooltip(action)
	b.pressed.connect(func() -> void: run_fix(action, problem, actions, selection))
	return b


static func run_fix(action: String, problem: Dictionary, actions: Actions, selection: Selection) -> bool:
	var id := str(problem.get("entity", ""))
	if selection != null and id != "" and (selection.primary != id or selection.size() != 1):
		selection.set_single(id)
	return actions.run(action)
