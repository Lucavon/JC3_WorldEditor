class_name MessageCenter
extends Node
## UI-2: shows ctx.messages (core/messages.gd) in the frame (docs/work-plans/ui-redesign.md §6.2, guideline §4):
##   status bar middle   the newest message with its severity icon (INFO / SUCCESS 6 s, WARNING / ERROR until replaced, at least 8 s), else
##                       the active tool's status(); a compact mirror of the running job (click: Output); a click on a message opens
##                       Problems (warnings / errors while there are problems) or Output
##   status bar right    the problem counts, only when non-zero (click: Problems)
##   toasts              bottom-right of the map, at most MAX_TOASTS, newest at the bottom: WARNING 8 s with the fix as a button; ERROR =
##                       ONE signal: a toast that stays until closed, or (preference "Open Problems on failure") the drawer instead
##   progress cards      a running job (not quiet) as a card with Cancel / Show Output; it turns into the result toast
## The shell creates it; nothing else adds to these surfaces.

const MAX_TOASTS := 3
const STATUS_INFO_MS := 6000
const STATUS_MIN_MS := 8000  ## a warning / error stays at least this long, even when the tool's status changes
const MARGIN := 12.0

var shell
var messages: Messages
var prefs: EditorPrefs
var stack: VBoxContainer  ## the toasts (in the map's bottom-right corner)
var status_icon: TextureRect
var job_box: HBoxContainer  ## the status bar's job mirror
var job_label: Label
var job_bar: ProgressBar
var counts_box: HBoxContainer
var warn_count: Button
var error_count: Button
var _msg: Dictionary = {}  ## the message the status bar shows ({} = none)
var _tool_status := ""
var _tool_time := 0
var _cards: Dictionary = {}  ## job id -> Toast


func setup(p_shell, p_messages: Messages, p_prefs: EditorPrefs) -> void:
	shell = p_shell
	messages = p_messages
	prefs = p_prefs
	var mid: HBoxContainer = shell.status_section("message")
	status_icon = TextureRect.new()
	status_icon.name = "message_icon"
	status_icon.stretch_mode = TextureRect.STRETCH_KEEP_CENTERED
	status_icon.visible = false
	mid.add_child(status_icon)
	mid.move_child(status_icon, 0)
	var st: Label = shell.status
	st.mouse_filter = Control.MOUSE_FILTER_STOP
	st.gui_input.connect(func(e: InputEvent) -> void:
		if e is InputEventMouseButton and e.pressed and e.button_index == MOUSE_BUTTON_LEFT and not _msg.is_empty():
			open_for(_msg))
	job_box = HBoxContainer.new()
	job_box.name = "job"
	job_box.visible = false
	job_box.mouse_filter = Control.MOUSE_FILTER_STOP
	job_box.tooltip_text = "A job is running: click to show its Output"
	job_box.gui_input.connect(func(e: InputEvent) -> void:
		if e is InputEventMouseButton and e.pressed and e.button_index == MOUSE_BUTTON_LEFT:
			show_drawer("log"))
	mid.add_child(job_box)
	job_label = Label.new()
	job_label.theme_type_variation = "SmallLabel"
	job_label.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	job_label.clip_text = true
	job_label.custom_minimum_size.x = 120
	job_label.mouse_filter = Control.MOUSE_FILTER_PASS
	job_box.add_child(job_label)
	job_bar = ProgressBar.new()
	job_bar.custom_minimum_size = Vector2(60, 6)
	job_bar.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	job_bar.max_value = 1.0
	job_bar.step = 0.001
	job_bar.show_percentage = false
	job_bar.mouse_filter = Control.MOUSE_FILTER_PASS
	job_box.add_child(job_bar)
	counts_box = HBoxContainer.new()
	counts_box.name = "problem_counts"
	counts_box.visible = false
	shell.status_section("state").add_child(counts_box)
	warn_count = _count_button("warning", "warn")
	error_count = _count_button("error", "error")
	stack = VBoxContainer.new()
	stack.name = "toasts"
	stack.mouse_filter = Control.MOUSE_FILTER_IGNORE
	stack.alignment = BoxContainer.ALIGNMENT_END
	stack.add_theme_constant_override("separation", 8)
	stack.z_index = 20
	stack.set_anchors_preset(Control.PRESET_BOTTOM_RIGHT)
	stack.grow_horizontal = Control.GROW_DIRECTION_BEGIN
	stack.grow_vertical = Control.GROW_DIRECTION_BEGIN
	stack.offset_left = -Toast.WIDTH - MARGIN
	stack.offset_right = -MARGIN
	stack.offset_top = -MARGIN
	stack.offset_bottom = -MARGIN
	shell.toast_parent().add_child(stack)
	messages.posted.connect(_on_posted)
	messages.problems_changed.connect(func(_s: String) -> void: refresh_counts())
	messages.job_changed.connect(_on_job)
	refresh_counts()


func _count_button(icon: String, token: String) -> Button:
	var b := Button.new()
	b.theme_type_variation = "FlatButton"
	b.focus_mode = Control.FOCUS_NONE
	b.icon = ProblemMarks.icon(icon)  # R3-b: the one set of severity icons
	b.add_theme_color_override("font_color", EditorTheme.color(token))
	b.pressed.connect(func() -> void: show_drawer("problems"))
	counts_box.add_child(b)
	return b


## The active tool's status() (the middle shows it when no newer message is up).
func set_tool_status(text: String) -> void:
	if text == _tool_status:
		return
	_tool_status = text
	_tool_time = Time.get_ticks_msec()
	_refresh_status()


func toasts() -> Array:
	return stack.get_children().filter(func(c: Node) -> bool: return c is Toast and not c.is_queued_for_deletion())


# --- messages ----------------------------------------------------------------------------------

func _on_posted(m: Dictionary) -> void:
	_msg = m
	_refresh_status()
	if int(m.get("job", 0)) != 0:
		return  # the job's card shows the result
	var lv := int(m["level"])
	if lv == Messages.WARNING or lv == Messages.ERROR:
		_toast_for(m)


func _toast_for(m: Dictionary) -> void:
	for t: Toast in toasts():
		if t.msg_id == int(m["id"]):
			t.repeat(int(m["count"]))
			return
	if int(m["level"]) == Messages.ERROR and _drawer_instead():
		show_drawer(_failure_tab(m))
		return
	var t := _new_toast()
	t.show_message(m, _extra_buttons(m))


## ERROR: the preference opens the drawer instead of a toast (one signal per failure).
func _drawer_instead() -> bool:
	return prefs != null and bool(prefs.get_value("problems_on_failure"))


func _failure_tab(m: Dictionary) -> String:
	if str(m.get("show", "")) != "":
		return "problems" if str(m["show"]) == "problems" else "log"
	return "problems" if messages.counts()["errors"] + messages.counts()["warnings"] > 0 else "log"


func _extra_buttons(m: Dictionary) -> Array:
	var out: Array = []
	var lv := int(m.get("level", Messages.INFO))
	var show := str(m.get("show", ""))
	if show == "problems" or (lv == Messages.ERROR and messages.problems().size() > 0 and show == ""):
		out.append("problems")
	if show == "output" or (lv == Messages.ERROR and show == "") or (show == "problems" and lv == Messages.ERROR):
		out.append("output")
	return out.filter(func(w: String) -> bool: return shell.has_tab("problems" if w == "problems" else "log"))


func _refresh_status() -> void:
	var now := Time.get_ticks_msec()
	var show_msg := false
	if not _msg.is_empty():
		var t := int(_msg["time"])
		var lv := int(_msg["level"])
		if lv >= Messages.WARNING:
			show_msg = now - t < STATUS_MIN_MS or t >= _tool_time
		else:
			show_msg = now - t < STATUS_INFO_MS and t >= _tool_time
	var st: Label = shell.status
	if show_msg:
		var lv := int(_msg["level"])
		st.text = str(_msg["text"]) + ("  ×%d" % int(_msg["count"]) if int(_msg["count"]) > 1 else "")
		st.tooltip_text = str(_msg["text"]) + "\n(click: " + ("Problems" if _failure_tab(_msg) == "problems" and lv >= Messages.WARNING else "Output") + ")"
		status_icon.texture = EditorIcons.icon(["info", "success", "warning", "error"][lv], EditorIcons.SIZE_SMALL,
			EditorTheme.color(["dim", "ok", "warn", "error"][lv]))
		status_icon.visible = lv != Messages.INFO
		st.add_theme_color_override("font_color", EditorTheme.color(["text", "text", "warn", "error"][lv]))
	else:
		st.text = _tool_status
		st.tooltip_text = _tool_status
		status_icon.visible = false
		st.remove_theme_color_override("font_color")


## A click on a message: Problems for warnings / errors while there are problems, else Output.
func open_for(m: Dictionary) -> void:
	if int(m["level"]) >= Messages.WARNING and _failure_tab(m) == "problems":
		show_drawer("problems")
	else:
		show_drawer("log")


func show_drawer(tab: String) -> void:
	if shell.has_tab(tab):
		shell.show_tab(tab)


func refresh_counts() -> void:
	var c := messages.counts()
	warn_count.text = str(c["warnings"])
	warn_count.visible = int(c["warnings"]) > 0
	warn_count.tooltip_text = "%d warning%s: show Problems" % [c["warnings"], "" if int(c["warnings"]) == 1 else "s"]
	error_count.text = str(c["errors"])
	error_count.visible = int(c["errors"]) > 0
	error_count.tooltip_text = "%d error%s: show Problems" % [c["errors"], "" if int(c["errors"]) == 1 else "s"]
	counts_box.visible = warn_count.visible or error_count.visible
	if shell.has_tab("problems"):
		shell.set_tab_title("problems", (shell.tab_control("problems") as ProblemsPanel).title())


# --- jobs ----------------------------------------------------------------------------------------

func _on_job(j: Dictionary) -> void:
	var id := int(j["id"])
	_refresh_job_mirror()
	if not bool(j["done"]):
		if bool(j.get("quiet", false)):
			return
		var card: Toast = _cards.get(id)
		if card == null or not is_instance_valid(card):
			card = _new_toast()
			_cards[id] = card
		card.show_job(j)
		return
	var card: Toast = _cards.get(id)
	_cards.erase(id)
	var lv := int(j["level"])
	if card != null and not is_instance_valid(card):
		card = null
	if lv == Messages.ERROR and _drawer_instead():
		if card != null:
			_close(card)
		show_drawer(_failure_tab(j))
		return
	if card == null:
		if lv < Messages.WARNING:
			return  # a quiet job that went fine: the status bar said it
		card = _new_toast()
	var extra: Array = []
	if lv >= Messages.WARNING:
		extra = _extra_buttons({"level": lv, "show": str(j.get("show", ""))})
		if not extra.has("output") and bool(j.get("output", true)) and shell.has_tab("log"):
			extra.append("output")
	card.finish(j, extra)


func _refresh_job_mirror() -> void:
	var running := messages.jobs()
	job_box.visible = not running.is_empty()
	if running.is_empty():
		return
	var j: Dictionary = running[running.size() - 1]
	var p := float(j.get("progress", -1.0))
	job_label.text = "%s · %s" % [j["title"], j["step"]] if str(j["step"]) != "" else str(j["title"])
	job_box.tooltip_text = job_label.text + "\nClick: show the Output"
	job_bar.indeterminate = p < 0.0
	if p >= 0.0:
		job_bar.value = p


# --- the stack ----------------------------------------------------------------------------------

func _new_toast() -> Toast:
	var list := toasts()
	if list.size() >= MAX_TOASTS:  # the oldest finished one goes first; running cards stay while possible
		var victim: Toast = list[0]
		for t: Toast in list:
			if not t.is_running():
				victim = t
				break
		_close(victim)
	var t := Toast.new()
	t.closed.connect(_close)
	t.pressed_button.connect(_on_button)
	stack.add_child(t)
	return t


func _close(t: Toast) -> void:
	if not is_instance_valid(t) or t.is_queued_for_deletion():
		return
	for id: int in _cards.keys():
		if _cards[id] == t:
			_cards.erase(id)
	t.get_parent().remove_child(t)
	t.queue_free()


func _on_button(t: Toast, what: String, arg: Variant) -> void:
	match what:
		"problems":
			show_drawer("problems")
		"output":
			show_drawer("log")
		"cancel":
			var j := messages.job(t.job_id)
			var cb: Callable = j.get("cancel", Callable())
			if cb.is_valid():
				cb.call()
			return
		"action":
			run_fix(arg as Dictionary)
	if what == "action" or int(t.level) != Messages.ERROR:
		_close(t)


## A message's or problem's fix: {label, action (an action id) | call (a Callable)}; `stays` = a job's result card waits until it is used or
## closed (only for a button that stays right whatever is done meanwhile: never Undo).
func run_fix(a: Dictionary) -> void:
	if a.get("call") is Callable and (a["call"] as Callable).is_valid():
		(a["call"] as Callable).call()
	elif str(a.get("action", "")) != "":
		shell.run_action(str(a["action"]))


func _process(_dt: float) -> void:
	if not _msg.is_empty():
		_refresh_status()
