class_name TooltipWrap
extends Node
## U1: tooltips wrap at MAX_WIDTH px everywhere. Godot's tooltip is one unwrapped label, so a long schema text becomes one super-wide line
## cut off at the screen edge. This node rewrites the text of the control under the cursor (and the ancestors that could supply the
## tooltip) into lines of at most MAX_WIDTH px right before the tooltip appears, for the main window and every sub-window (property
## windows, dialogs). The original text is remembered, so a tooltip that code changes later is wrapped again. Add one to the shell.

const MAX_WIDTH := 420.0
const META := "u1_tip"  ## [source text, wrapped text] of a control whose tooltip we rewrote

var max_width := MAX_WIDTH


func _process(_dt: float) -> void:
	var root := get_tree().root
	_check(root)
	for w in root.get_children():
		if w is Window and (w as Window).visible:
			_check(w)


func _check(vp: Viewport) -> void:
	var c: Control = vp.gui_get_hovered_control()
	var guard := 0
	while c != null and guard < 8:
		if c.tooltip_text != "":
			fix(c)
			return
		c = c.get_parent_control()
		guard += 1


## Wraps one control's tooltip text in place (idempotent).
func fix(c: Control) -> void:
	var cur := c.tooltip_text
	if c.has_meta(META):
		var rec = c.get_meta(META)
		if rec is Array and rec[1] == cur:
			return
	var font := c.get_theme_font("font", "TooltipLabel")
	var size := c.get_theme_font_size("font_size", "TooltipLabel")
	var wrapped := wrap_text(cur, font, size, max_width)
	c.set_meta(META, [cur, wrapped])
	if wrapped != cur:
		c.tooltip_text = wrapped


## `text` with newlines inserted at word boundaries so that no line is wider than max_px (a single longer word keeps its own line).
## Existing newlines stay (paragraphs).
static func wrap_text(text: String, font: Font, font_size: int, max_px: float) -> String:
	if font == null or text.length() < 24:
		return text
	var out := PackedStringArray()
	for para in text.split("\n"):
		if font.get_string_size(para, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size).x <= max_px:
			out.append(para)
			continue
		var line := ""
		for word in para.split(" "):
			var trial := word if line == "" else line + " " + word
			if line != "" and font.get_string_size(trial, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size).x > max_px:
				out.append(line)
				line = word
			else:
				line = trial
		out.append(line)
	return "\n".join(out)


## Longest line of a text in px (for the tests).
static func widest(text: String, font: Font, font_size: int) -> float:
	var w := 0.0
	for l in text.split("\n"):
		w = maxf(w, font.get_string_size(l, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size).x)
	return w
