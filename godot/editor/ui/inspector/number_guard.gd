class_name NumberGuard
extends RefCounted
## UF-1: a hand-made spin box under the rule of NumberLimits: `lo`..`hi` is the known-good range, typing past it works and turns the field amber, with `why` in the
## tooltip. A range from 0 up cannot go negative. Call after the box has its value.


static func spin(s: SpinBox, lo: float, hi: float, why: String = "") -> void:
	var d := {"min": lo, "max": hi}
	if why != "":
		d["limit"] = why
	if s.suffix != "":
		d["unit"] = s.suffix
	s.min_value = minf(lo, 0.0) if lo <= 0.0 else 0.0
	s.max_value = hi
	s.allow_greater = true
	s.allow_lesser = lo < 0.0
	var plain := s.tooltip_text
	var mark := func(v: float) -> void:
		var n := NumberLimits.note(d, v)
		s.modulate = EditorTheme.color("warn").lightened(0.3) if n["level"] != "" else Color.WHITE
		s.tooltip_text = plain if n["level"] == "" else (str(n["text"]) + ("\n" + plain if plain != "" else ""))
	s.value_changed.connect(mark)
	mark.call(s.value)
