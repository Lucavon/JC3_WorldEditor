class_name BuildLog
extends VBoxContainer
## The Output tab of the drawer (UI-2: docs/work-plans/ui-redesign.md §4.9): the job header (its result line, Cancel, Clear, Copy), a
## progress bar with the current step and a live elapsed timer (U1), the check results and the full streamed output of the build / install /
## play commands. BuildPlay feeds it from a BuildRunner (lines, `@progress` events of build.py --progress, the chain's job index). It also
## reports the job to ctx.messages (`messages`): begin -> a progress card (Cancel = cancel_requested), steps -> the card, the end
## (set_banner with a final state) -> the result toast. The build's problems are not listed here: they are the Problems tab (source "build").

signal cancel_requested
## The extra button of the header ("Restart game" after a plan that needs one) was pressed.
signal action_pressed
## A clickable error line (one that names an entity) was pressed: the entity id.
signal entity_clicked(id: String)

const OK_COLOR: Color = EditorTheme.TOKENS["ok"]
const FAIL_COLOR: Color = EditorTheme.TOKENS["error"]
const RUN_COLOR: Color = EditorTheme.TOKENS["warn"]
const MAX_LINES := 4000
const CHECKS_MAX_H := 150.0
## set_banner states -> the level of the job's result.
const STATE_LEVEL := {"ok": Messages.SUCCESS, "fail": Messages.ERROR, "warn": Messages.WARNING, "": Messages.INFO}

var messages: Messages  ## ctx.messages (null in tests that build the pane alone: then no card)
var banner: Label
var checks: VBoxContainer
var text: RichTextLabel
var cancel_btn: Button
var bar: ProgressBar
var bar_label: Label
var time_label: Label
var action_btn: Button
var copy_btn: Button
var job_id := 0  ## the running job's id in ctx.messages (0 = none)
var _count := 0
var _running := false
var _quiet := false
var _t0 := 0  ## msec when the run began
var _job_text := ""
var _job_i := 0
var _job_n := 1
var _steps: Dictionary = {}  ## running build steps: name -> [i, start msec]
var checks_scroll: ScrollContainer
var _open_snapshot: Array = []  ## names of _steps at the last progress event (survives the end of the job)
var _steps_done := 0
var _steps_n := 0
var _build_active := false
var _reported := ""  ## the last step text sent to the card


func _init() -> void:
	add_theme_constant_override("separation", 4)
	var head := HBoxContainer.new()
	add_child(head)
	banner = Label.new()
	banner.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	banner.text = "Output: nothing run yet. Play, Build and Install write here."
	banner.clip_text = true
	banner.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	head.add_child(banner)
	action_btn = Button.new()
	action_btn.visible = false
	action_btn.pressed.connect(func() -> void: action_pressed.emit())
	head.add_child(action_btn)
	cancel_btn = Button.new()
	cancel_btn.text = "Cancel"
	cancel_btn.tooltip_text = "Stop the running command (kills its tool processes)"
	DialogReason.set_greyed(cancel_btn, "Nothing is running")
	cancel_btn.pressed.connect(func() -> void: cancel_requested.emit())
	head.add_child(cancel_btn)
	var clear := Button.new()
	clear.text = "Clear"
	clear.theme_type_variation = "FlatButton"
	clear.tooltip_text = "Empty the output"
	clear.pressed.connect(clear_log)
	head.add_child(clear)
	copy_btn = Button.new()
	copy_btn.icon = EditorIcons.icon("copy", EditorIcons.SIZE_SMALL)
	copy_btn.theme_type_variation = "FlatButton"
	copy_btn.tooltip_text = "Copy the whole output to the clipboard"
	copy_btn.pressed.connect(func() -> void: DisplayServer.clipboard_set(text.get_parsed_text()))
	head.add_child(copy_btn)
	var prow := HBoxContainer.new()
	add_child(prow)
	bar = ProgressBar.new()
	bar.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	bar.custom_minimum_size = Vector2(200, 20)
	bar.max_value = 1.0
	bar.step = 0.001
	bar.show_percentage = false
	prow.add_child(bar)
	bar_label = Label.new()
	bar_label.set_anchors_preset(Control.PRESET_FULL_RECT)
	bar_label.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	bar_label.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	bar_label.theme_type_variation = "SmallLabel"
	bar_label.mouse_filter = Control.MOUSE_FILTER_IGNORE
	bar.add_child(bar_label)
	time_label = Label.new()
	time_label.custom_minimum_size.x = 150
	time_label.theme_type_variation = "SmallLabel"
	prow.add_child(time_label)
	checks = VBoxContainer.new()
	checks.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	checks_scroll = ScrollContainer.new()  # a long list of results / errors scrolls (wheel) instead of pushing the output off the tab
	checks_scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	checks_scroll.custom_minimum_size.y = 0
	checks_scroll.visible = false
	checks_scroll.add_child(checks)
	add_child(checks_scroll)
	text = RichTextLabel.new()
	text.size_flags_vertical = Control.SIZE_EXPAND_FILL
	text.scroll_following = true
	text.selection_enabled = true
	text.context_menu_enabled = true
	text.fit_content = false
	add_child(text)
	set_process(false)


func clear_log() -> void:
	text.clear()
	_count = 0
	for c in checks.get_children():
		c.queue_free()
	_fit_checks.call_deferred()


## An extra button next to Cancel (text "" hides it). Call it before the set_banner that ends the job: the result toast offers it too.
func show_action(label: String, tip: String = "") -> void:
	action_btn.text = label
	action_btn.tooltip_text = tip
	action_btn.visible = label != ""


## state: "run" | "ok" | "fail" | "warn" (needs a decision) | "" (neutral). A final state ends the running job: its card turns into the
## result (ok = success toast, fail = the error signal, warn = a warning toast with the header's extra button as its fix, "" = it just
## ends); without a running job a final state is posted as a message of that level. `result` = the message text when it should say more
## than the header line ("" = msg); `action` = the result's button {label, call} when it is not the header's extra one.
func set_banner(msg: String, state: String = "", result: String = "", action: Dictionary = {}) -> void:
	banner.text = msg
	banner.tooltip_text = msg
	if state == "run":
		action_btn.visible = false
	var col := {"run": RUN_COLOR, "ok": OK_COLOR, "fail": FAIL_COLOR, "warn": RUN_COLOR}.get(state, EditorTheme.color("text")) as Color
	banner.add_theme_color_override("font_color", col)
	DialogReason.set_greyed(cancel_btn, "" if state == "run" else "Nothing is running")
	if state == "run" and messages != null and job_id != 0:
		messages.update_job(job_id, {"note": msg})
	if state != "run" and _running:
		_finish(state)
	if state == "run":
		return
	var said := result if result != "" else msg
	if job_id != 0:
		_end_job(said, state, action)
	elif messages != null and state != "":
		messages.post(STATE_LEVEL[state], said, {"action": action} if not action.is_empty() else {})


## Steps that started and have not ended (a crashed build leaves its failing step here).
func open_steps() -> Array:
	return _open_snapshot.duplicate()


## A new run: its header, a progress card in ctx.messages (`quiet` = only the status bar mirror, a card only if it fails).
func begin(title: String, quiet: bool = false) -> void:
	for c in checks.get_children():
		c.queue_free()
	_fit_checks.call_deferred()
	_open_snapshot = []
	append_line("== %s ==" % title, false)
	if job_id != 0:
		_end_job("", "")  # a job that never reported its end (an older flow) ends quietly
	_quiet = quiet
	if messages != null:
		job_id = messages.begin_job(title, {"cancel": func() -> void: cancel_requested.emit(), "quiet": quiet})
	set_banner("Running: " + title, "run")
	_running = true
	_t0 = Time.get_ticks_msec()
	_job_text = title
	_job_i = 0
	_job_n = 1
	_steps.clear()
	_steps_done = 0
	_steps_n = 0
	_build_active = false
	_reported = ""
	bar.value = 0.0
	_update_text()
	set_process(true)


func _end_job(msg: String, state: String, action: Dictionary = {}) -> void:
	var id := job_id
	job_id = 0
	if messages == null or id == 0:
		return
	var opts := {}
	if not action.is_empty():
		opts["action"] = action
	elif action_btn.visible and action_btn.text != "":
		opts["action"] = {"label": action_btn.text, "call": func() -> void: action_pressed.emit()}
	messages.end_job(id, STATE_LEVEL.get(state, Messages.INFO), msg, opts)


func is_running() -> bool:
	return _running


## The chain moved to its idx-th job (1-based) of total.
func set_job(title: String, idx: int, total: int) -> void:
	_job_text = title
	_job_i = idx
	_job_n = maxi(total, 1)
	_build_active = false
	_steps.clear()
	_update_text()


## An `@progress` event of build.py --progress.
func on_progress(ev: Dictionary) -> void:
	match str(ev.get("ev", "")):
		"begin":
			_build_active = true
			_steps.clear()
			_steps_done = 0
			_steps_n = int(ev.get("n", 0)) + 2  # steps + assemble + lint
		"start":
			_build_active = true
			_steps[str(ev.get("step", "?"))] = [int(ev.get("i", 0)), Time.get_ticks_msec()]
			if _steps_n == 0:
				_steps_n = int(ev.get("n", 0)) + 2
		"end", "skip":
			if _steps.erase(str(ev.get("step", "?"))) or str(ev.get("ev")) == "skip":
				_steps_done += 1
		"done":
			_steps_done = _steps_n
			_steps.clear()
	_open_snapshot = _steps.keys()
	_update_text()


func _process(_dt: float) -> void:
	if _running:
		_update_text()


func _finish(state: String) -> void:
	_running = false
	set_process(false)
	var secs := (Time.get_ticks_msec() - _t0) / 1000.0
	time_label.text = format_clock(secs) + (" total" if state == "ok" else "")
	if state == "ok":
		bar.value = 1.0
		bar_label.text = "done"
	else:
		bar_label.text = "needs a decision" if state == "warn" else "stopped"


func _update_text() -> void:
	var now := Time.get_ticks_msec()
	var total_s := (now - _t0) / 1000.0
	var step_s := 0.0
	var running: Array = []
	for k: String in _steps:
		running.append([k, _steps[k][0]])
		step_s = maxf(step_s, (now - int(_steps[k][1])) / 1000.0)
	if _build_active and _steps_n > 0:
		bar.value = clampf(float(_steps_done) / float(_steps_n), 0.0, 1.0)
		bar_label.text = format_progress(running, _steps_n - 2, step_s)
	else:
		bar.value = clampf(float(maxi(_job_i - 1, 0)) / float(_job_n), 0.0, 1.0)
		bar_label.text = "%s (%d/%d)" % [_job_text, maxi(_job_i, 1), _job_n]
	time_label.text = format_clock(total_s) + (" (step %d s)" % int(step_s) if step_s >= 1.0 and _build_active else "")
	var step := bar_label.text.get_slice(",", 0) if _build_active else bar_label.text  # the card shows the step, its own clock the time
	if messages != null and job_id != 0 and step != _reported:
		_reported = step
		messages.update_job(job_id, {"step": step, "progress": bar.value})


## "terrain 4/13, 23 s" for the running build steps [[name, registry index]...] (several run side by side: "terrain + maps 4/13"),
## n = the number of steps. Nothing running yet: "starting".
static func format_progress(running: Array, n: int, step_s: float) -> String:
	if running.is_empty():
		return "working..."
	running = running.duplicate()
	running.sort_custom(func(a: Array, b: Array) -> bool: return a[1] < b[1])
	var names := PackedStringArray()
	for r: Array in running:
		names.append(str(r[0]))
	var idx := int(running[0][1])
	var where := "%d/%d" % [idx, n] if idx <= n else ""
	return ("%s %s, %d s" % [" + ".join(names), where, int(step_s)]).replace("  ", " ")


## 83 -> "1:23", 5 -> "0:05".
static func format_clock(secs: float) -> String:
	var s := int(secs)
	return "%d:%02d" % [s / 60, s % 60]


func append_line(l: String, is_err: bool) -> void:
	if _count >= MAX_LINES:
		text.clear()
		_count = 0
		text.append_text("[color=#%s](older output cleared)[/color]\n" % EditorTheme.color("dim").to_html(false))
	_count += 1
	var esc := l.replace("[", "[lb]")
	if is_err:
		text.append_text("[color=#%s]%s[/color]\n" % [EditorTheme.color("error").to_html(false), esc])
	elif l.begins_with("==") or l.contains("FAILED") or l.begins_with("BUILD"):
		text.append_text("[color=#%s]%s[/color]\n" % [EditorTheme.color("warn").to_html(false), esc])
	else:
		text.append_text(esc + "\n")


## Check results [{name, ok, text}] and optional extra lines under the header. entity_of(line) -> entity id or "": such lines become
## buttons that select and frame the entity. Lines wrap instead of being cut off; repeated lines are shown once.
func show_checks(results: Array, extra: Array = [], entity_of: Callable = Callable(), warnings: Array = []) -> void:
	for c in checks.get_children():
		c.queue_free()
	for r: Dictionary in results:
		var l := Label.new()
		l.text = ("PASS  " if r["ok"] else "FAIL  ") + r["text"]
		l.add_theme_color_override("font_color", OK_COLOR if r["ok"] else FAIL_COLOR)
		checks.add_child(l)
	var seen := {}
	for w in warnings:
		extra = extra + [{"warn": str(w)}]
	for s in extra:
		var warn: bool = s is Dictionary
		var t := str(s["warn"] if warn else s).strip_edges()
		if t == "" or seen.has(t):
			continue
		seen[t] = true
		var id := str(entity_of.call(t)) if entity_of.is_valid() else ""
		if id != "":
			var b := Button.new()
			b.text = ("⚠ " if warn else "→ ") + t
			b.flat = true
			b.alignment = HORIZONTAL_ALIGNMENT_LEFT
			b.tooltip_text = "Select this entity on the map"
			b.add_theme_color_override("font_color", RUN_COLOR if warn else FAIL_COLOR)
			b.pressed.connect(func() -> void:  # the entity is found by its name NOW (the map and the names may have changed since the build): the parse-time id is the fallback
				var now_id := str(entity_of.call(t)) if entity_of.is_valid() else ""
				entity_clicked.emit(now_id if now_id != "" else id))
			checks.add_child(b)
		else:
			var l := Label.new()
			l.text = ("    ⚠ " if warn else "      ") + t
			if warn:
				l.add_theme_color_override("font_color", RUN_COLOR)
			l.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
			l.custom_minimum_size.x = 500
			checks.add_child(l)
	_fit_checks.call_deferred()


## Shows the results list when there is one, at most CHECKS_MAX_H tall (it scrolls with the wheel beyond that).
func _fit_checks() -> void:
	if checks_scroll == null:
		return
	var n := 0
	for c in checks.get_children():
		if not c.is_queued_for_deletion():
			n += 1
	checks_scroll.visible = n > 0
	checks_scroll.custom_minimum_size.y = minf(checks.get_combined_minimum_size().y, CHECKS_MAX_H) if n > 0 else 0.0
