class_name Messages
extends RefCounted
## UI-2: the one messages service (docs/work-plans/ui-redesign.md §6, ctx.messages). Three kinds of things go through it, each with an
## explicit level, and the shell's MessageCenter shows them (status bar middle, toasts, progress cards, the Problems drawer):
##   post(level, text, opts)            a message: INFO (status bar, 6 s), SUCCESS (status bar + a short toast), WARNING (status bar + toast
##                                      8 s, with the fix as a button), ERROR (one signal: a sticky toast, or the Problems drawer opening)
##   set_problems(source, items)        persistent RUNTIME / JOB states of one source ("build": the last build's build-time failures,
##                                      "game", "terrain", "project": frozen), replaced as a whole: the Problems drawer, the status bar
##                                      counts, the Inspector banner of the entity they name. Never project state: that is ctx.validator
##                                      (R3-a), shown here as source "checks" (attach_validator); the same issue never comes from both
##   begin_job / update_job / end_job   a long job (Play chain, catalogue, height export): a progress card that turns into the result
## A message / problem may carry `action` = {label, action (an action id) | call (a Callable)}: the fix, shown as a button.
## Plain data + Callables (core rule 1.1: no UI classes).

enum Level { INFO, SUCCESS, WARNING, ERROR }
const INFO := Level.INFO
const SUCCESS := Level.SUCCESS
const WARNING := Level.WARNING
const ERROR := Level.ERROR

## {id, level, text, source, entity, pos, action, detail, time (msec), count, show ("problems" | "output" | ""), job}
signal posted(m: Dictionary)
signal problems_changed(source: String)
## {id, title, step, progress (0..1, < 0 = unknown), started (msec), cancel: Callable, done, ok, level, text, quiet}
signal job_changed(job: Dictionary)

const HISTORY_MAX := 500
const REPEAT_MS := 3000  ## the same text and level again within this time is one message counted up ("×3")
## The order of the sources in the Problems drawer (others follow in the order they first reported).
const SOURCE_ORDER := ["checks", "build", "game", "project", "terrain"]
const SOURCE_TITLES := {"checks": "Checks", "build": "Build", "game": "Game link", "project": "Project", "terrain": "Terrain"}

var _history: Array = []
var _next_id := 1
var _problems: Dictionary = {}  # source -> [problem]
var _jobs: Dictionary = {}  # id -> job (running ones)
var validator: Validator  ## R3-a: the project-state problems (source "checks")


## R3-a: shows the validator's problems as source "checks" (one list for every surface: Problems, counts, banners).
func attach_validator(v: Validator) -> void:
	validator = v
	v.changed.connect(func() -> void: problems_changed.emit(Validator.SOURCE))


## Posts a message; returns its id (a repeat within REPEAT_MS returns the first one's id and counts it up). opts: source, entity, pos,
## action {label, action | call}, detail, show ("problems" | "output": what a click on it opens), job (the job id it ends).
func post(level: int, text: String, opts: Dictionary = {}) -> int:
	var now := Time.get_ticks_msec()
	if not _history.is_empty():
		var last: Dictionary = _history[_history.size() - 1]
		if last["text"] == text and last["level"] == level and now - int(last["time"]) <= REPEAT_MS:
			last["count"] = int(last["count"]) + 1
			last["time"] = now
			posted.emit(last)
			return int(last["id"])
	var m := {"id": _next_id, "level": level, "text": text, "time": now, "count": 1, "source": str(opts.get("source", "")),
		"entity": str(opts.get("entity", "")), "pos": opts.get("pos"), "action": opts.get("action", {}), "detail": str(opts.get("detail", "")),
		"show": str(opts.get("show", "")), "job": int(opts.get("job", 0))}
	_next_id += 1
	_history.append(m)
	if _history.size() > HISTORY_MAX:
		_history = _history.slice(_history.size() - HISTORY_MAX)
	posted.emit(m)
	return int(m["id"])


## The last messages, oldest first.
func history() -> Array:
	return _history.duplicate()


func last() -> Dictionary:
	return _history[_history.size() - 1] if not _history.is_empty() else {}


static func level_name(level: int) -> String:
	return ["info", "success", "warning", "error"][clampi(level, 0, 3)]


# --- problems ------------------------------------------------------------------------------------

## Replaces the problems of one source. An item: {severity: "error" | "warning" | "info", text, entity (id, ""), pos (Vector2 | null),
## n (the map pin number, 0 = none), action {label, action | call}}. Unchanged lists do not notify.
func set_problems(source: String, items: Array) -> void:
	assert(source != Validator.SOURCE, "project state goes through ctx.validator")
	var clean: Array = []
	for it: Dictionary in items:
		clean.append({"source": source, "severity": str(it.get("severity", "error")), "text": str(it.get("text", "")),
			"entity": str(it.get("entity", "")), "pos": it.get("pos"), "n": int(it.get("n", 0)), "action": it.get("action", {}),
			"rule": "", "field": "", "point": -1, "fixes": [], "stale": false})
	var old: Array = _problems.get(source, [])
	if _same(old, clean):
		return
	if clean.is_empty():
		_problems.erase(source)
	else:
		_problems[source] = clean
	problems_changed.emit(source)


## The last build's problems that name an entity edited since then are stale: shown dimmed, not counted (user 2026-10-29: fixed
## problems must not keep counting). main.gd calls this for every edit.
const TOUCH_SOURCES := ["build"]


func touch(entity_id: String) -> void:
	var changed := false
	for src: String in TOUCH_SOURCES:
		for p: Dictionary in _problems.get(src, []):
			if p["entity"] == entity_id and not p["stale"]:
				p["stale"] = true
				changed = true
	if changed:
		for src: String in TOUCH_SOURCES:
			problems_changed.emit(src)


func clear(source: String) -> void:
	set_problems(source, [])


static func _same(a: Array, b: Array) -> bool:
	if a.size() != b.size():
		return false
	for i in a.size():
		for k: String in ["severity", "text", "entity", "n"]:
			if a[i][k] != b[i][k]:
				return false
		if str(a[i]["pos"]) != str(b[i]["pos"]) or str((a[i]["action"] as Dictionary).get("label", "")) != str((b[i]["action"] as Dictionary).get("label", "")):
			return false
	return true


## Sources that have problems now, in drawer order.
func sources() -> Array:
	var out: Array = []
	for s: String in SOURCE_ORDER:
		if _problems.has(s) or (s == Validator.SOURCE and validator != null and not validator.problems().is_empty()):
			out.append(s)
	for s: String in _problems:
		if not out.has(s):
			out.append(s)
	return out


static func source_title(source: String) -> String:
	return str(SOURCE_TITLES.get(source, source.capitalize()))


## All problems (one source: only its own), in drawer order.
func problems(source: String = "") -> Array:
	if source == Validator.SOURCE:
		return validator.problems() if validator != null else []
	if source != "":
		return (_problems.get(source, []) as Array).duplicate()
	var out: Array = []
	for s: String in sources():
		out.append_array(problems(s))
	return out


## The problems that name this entity (the Inspector banner).
func problems_of(entity_id: String) -> Array:
	if entity_id == "":
		return []
	var out: Array = validator.problems_of(entity_id) if validator != null else []
	for s: String in _problems:
		out.append_array((_problems[s] as Array).filter(func(p: Dictionary) -> bool: return p["entity"] == entity_id))
	return out


## R3-a: the same issue from both APIs (a set_problems row with the text and entity of a validator row): must stay empty (tested).
func duplicates() -> Array:
	if validator == null:
		return []
	var keys := {}
	for p: Dictionary in validator.problems():
		keys["%s|%s" % [p["entity"], p["text"]]] = true
	var out: Array = []
	for s: String in _problems:
		for p: Dictionary in _problems[s]:
			if keys.has("%s|%s" % [p["entity"], p["text"]]):
				out.append(p)
	return out


## {errors, warnings, infos} over every source.
func counts() -> Dictionary:
	var c := {"errors": 0, "warnings": 0, "infos": 0}
	for p: Dictionary in problems():
		if p.get("stale", false):
			continue  # rechecking / edited since: not counted
		var k: String = {"error": "errors", "warning": "warnings"}.get(p["severity"], "infos")
		c[k] = int(c[k]) + 1
	return c


# --- long jobs -----------------------------------------------------------------------------------

## Starts a job's progress card. opts: cancel (Callable: the card's Cancel button), quiet (bool: only the status bar mirror, a card only
## if it fails), output (bool: the card offers Show Output), step (first step text). Returns its id.
func begin_job(title: String, opts: Dictionary = {}) -> int:
	var id := _next_id
	_next_id += 1
	var j := {"id": id, "title": title, "step": str(opts.get("step", "")), "note": "", "progress": -1.0, "started": Time.get_ticks_msec(),
		"cancel": opts.get("cancel", Callable()), "quiet": bool(opts.get("quiet", false)), "output": bool(opts.get("output", true)),
		"done": false, "ok": false, "level": INFO, "text": ""}
	_jobs[id] = j
	job_changed.emit(j)
	return id


## fields: step (text: "terrain 4/13"), progress (0..1; < 0 = unknown), title, note (what the flow does now: "installing and starting").
func update_job(id: int, fields: Dictionary) -> void:
	if not _jobs.has(id):
		return
	var j: Dictionary = _jobs[id]
	for k: String in ["step", "progress", "title", "note"]:
		if fields.has(k):
			j[k] = fields[k]
	job_changed.emit(j)


## Ends a job: its card turns into the result. level SUCCESS / WARNING / ERROR (INFO = it just ends: cancelled, nothing to report).
## opts as in post() (action, show); the result is also posted as a message (status bar, history).
func end_job(id: int, level: int, text: String, opts: Dictionary = {}) -> void:
	if not _jobs.has(id):
		return
	var j: Dictionary = _jobs[id]
	_jobs.erase(id)
	j["done"] = true
	j["ok"] = level == SUCCESS
	j["level"] = level
	j["text"] = text
	j["action"] = opts.get("action", {})
	j["show"] = str(opts.get("show", ""))
	job_changed.emit(j)
	if text != "":
		var o := opts.duplicate()
		o["job"] = id
		post(level, text, o)


func job(id: int) -> Dictionary:
	return _jobs.get(id, {})


## The running jobs, oldest first.
func jobs() -> Array:
	var out: Array = _jobs.values()
	out.sort_custom(func(a: Dictionary, b: Dictionary) -> bool: return int(a["id"]) < int(b["id"]))
	return out
