class_name BuildReport
extends RefCounted
## What a finished build says (split out of BuildPlay): its summary and checks in the Output, the pins on the map, the "build" source of the
## Problems tab, and which entity a log line is about.

var bp: BuildPlay


func _init(p_bp: BuildPlay) -> void:
	bp = p_bp


## The lint result in words for people without a command line.
static func lint_note(leaks: int) -> String:
	return "%d fields use template values (details in the Full log)" % leaks


## Summary + checks of a finished build in the log. final = the flow ends here (banner ok / fail), else it goes on.
## Returns true when the build and its checks passed.
## A job with `other_build_dir` built a project that is not open: its problems are told in the Output, nothing of it goes on this map.
func finish(job: Dictionary, final: bool) -> bool:
	var other := str(job.get("other_build_dir", ""))
	var s := BuildRunner.summarize(job["lines"], job["exit"], job["canceled"], bp.log_pane.open_steps())
	var checks := BuildRunner.check_results(other if other != "" else bp.build_dir()) if s["ok"] else []
	var extra: Array = []
	if s["ok"]:
		var leaks: int = s["leaks"]
		if leaks > 0:
			extra.append(lint_note(leaks))
		elif leaks == 0:
			extra.append("lint: no leaked fields")
		for c: Dictionary in checks:
			if not c["ok"]:
				s["ok"] = false
		if not s["ok"]:
			s["headline"] = "Build finished, but a check FAILED"
	else:
		extra = s["details"]
	extra = extra.map(func(x) -> String: return BuildRunner.strip_advice(str(x))).filter(func(x: String) -> bool: return x.strip_edges() != "")  # no command-line advice
	if other != "":
		return _finish_other(s, checks, extra + bp._issues.map(func(d: Dictionary) -> String: return "%s: %s" % [d["severity"], d["msg"]]))
	bp.error_layer.set_issues(bp._issues)  # B2: the `@issue` lines become pins; UI-2: and the Problems tab (source "build", same numbers)
	var warns: Array = s["warnings"] if s["ok"] else []
	warns = warns.filter(func(w: String) -> bool: return not bp._issues.any(func(d: Dictionary) -> bool: return w.contains(str(d["msg"]))))  # an issue row says it already
	bp.log_pane.show_checks(checks, extra, entity_of, warns)
	bp.ctx.messages.set_problems("build", problems(s, checks, extra))
	bp.map.queue_redraw()
	if not s["ok"]:
		var hit := ""
		for l in extra:
			hit = entity_of(str(l))
			if hit != "":
				break
		if hit != "":
			bp.select_and_frame(hit)
	var n_warn: int = warns.size() + int(bp.error_layer.counts()["warnings"])
	var n_err: int = int(bp.error_layer.counts()["errors"])
	if s["ok"] and n_err > 0:  # the banner never disagrees with the problem list: errors are counted too
		s["headline"] = RegEx.create_from_string(", \\d+ warnings?").sub(str(s["headline"]), "").replace("Build OK", "Build OK, %d error%s%s" % [n_err, "" if n_err == 1 else "s",
			", %d warning%s" % [n_warn, "" if n_warn == 1 else "s"] if n_warn > 0 else ""])
	if final or not s["ok"]:
		bp.log_pane.set_banner(s["headline"], ("fail" if n_err > 0 else "warn" if n_warn > 0 else "ok") if s["ok"] else "fail",
			BuildRunner.failure_status(s["headline"], extra) if not s["ok"] and not s["crashed"] else "")
	else:
		bp.log_pane.banner.text = s["headline"]
	if s["ok"]:
		bp.main.reload_detail_map()
	return s["ok"]


func _finish_other(s: Dictionary, checks: Array, lines: Array) -> bool:
	bp.log_pane.show_checks(checks, lines)
	if s["ok"]:
		bp.log_pane.banner.text = s["headline"]
	else:
		bp.log_pane.set_banner(s["headline"], "fail", "" if s["crashed"] else BuildRunner.failure_status(s["headline"], lines))
	return s["ok"]


## UI-2: the "build" source of the Problems tab: for a failed build its headline and the failure lines that name an entity, failed checks,
## and the `@issue` pins (same numbers as on the map).
func problems(s: Dictionary, checks: Array, extra: Array) -> Array:
	var out: Array = []
	if not s["ok"]:
		out.append({"severity": "error", "text": BuildRunner.failure_status(s["headline"], extra) if not s["crashed"] else str(s["headline"]),
			"action": {"label": "Show Output", "action": "build.show_output"}})
		for l in extra:
			var hit := entity_of(str(l))
			if hit != "":
				out.append({"severity": "error", "text": str(l).strip_edges(), "entity": hit})
	for c: Dictionary in checks:
		if not c["ok"]:
			out.append({"severity": "error", "text": "Check failed: " + str(c["text"])})
	for d: Dictionary in bp.error_layer.issues:
		var st := str(d.get("step", ""))
		out.append({"severity": d["severity"], "text": (st + ": " if st != "" else "") + str(d["msg"]),  # an @issue names its entity by id or name: the row selects it either way
			"entity": (func(e: String) -> String: return e if bp.doc.has_entity(e) else entity_of(e)).call(str(d.get("entity", ""))), "pos": d.get("pos"), "n": int(d["n"])})
	return out


## The id of the entity a log line is about: its id (ent_...) or its display name as a whole word (longest names first), "" = none.
func entity_of(line: String) -> String:
	var best := ""
	var best_len := 0
	for id: String in bp.doc.entities:
		if bp.doc.get_entity(id).kind == "layer":
			continue
		var nm := bp.doc.display_name(id)
		for key: String in [id, nm]:
			if key.length() >= 4 and key.length() > best_len and line.contains(key) and _whole_word(line, key):
				best = id
				best_len = key.length()
	return best


static func _whole_word(line: String, key: String) -> bool:
	var i := line.find(key)
	while i >= 0:
		var before := line[i - 1] if i > 0 else " "
		var after := line[i + key.length()] if i + key.length() < line.length() else " "
		if not _is_word(before) and not _is_word(after):
			return true
		i = line.find(key, i + 1)
	return false


static func _is_word(c: String) -> bool:
	return c == "_" or (c >= "a" and c <= "z") or (c >= "A" and c <= "Z") or (c >= "0" and c <= "9")
