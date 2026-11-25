class_name ModelPrefs
extends RefCounted
## The user's model choices per kind (FO / PF): the recent picks (newest first, RECENT_MAX kept) and the starred favourites,
## in user://editor_ui.cfg [recent] / [favourites] <kind> = [{label, preset}]. Plain data: the Models tab's Recent row, the
## Find tab and the palette read and write them here. A headless run (the test suites) keeps them in memory and never writes
## the user's config.

const RECENT_MAX := 8

static var cfg_path := "user://editor_ui.cfg"  ## tests may point this elsewhere
static var _mem: Dictionary = {}  # "recent/<kind>" | "favourites/<kind>" -> list (headless runs only; plain data)


static func recent(kind: String) -> Array:
	return _read("recent", kind)


## A pick goes to the front of its kind's recent list (no duplicates, RECENT_MAX kept).
static func remember(kind: String, preset: Dictionary, label: String) -> void:
	var list: Array = recent(kind).filter(func(r) -> bool: return r is Dictionary and str(r.get("label", "")) != label)
	list.push_front({"label": label, "preset": preset})
	_write("recent", kind, list.slice(0, RECENT_MAX))


static func favourites(kind: String) -> Array:
	return _read("favourites", kind)


static func is_favourite(kind: String, label: String) -> bool:
	return favourites(kind).any(func(r) -> bool: return r is Dictionary and str(r.get("label", "")) == label)


## Stars (on) or unstars a model.
static func set_favourite(kind: String, label: String, preset: Dictionary, on: bool) -> void:
	var list: Array = favourites(kind).filter(func(r) -> bool: return r is Dictionary and str(r.get("label", "")) != label)
	if on:
		list.push_front({"label": label, "preset": preset})
	_write("favourites", kind, list)


static func _headless() -> bool:
	return DisplayServer.get_name() == "headless"


static func _read(section: String, kind: String) -> Array:
	if _headless():
		return (_mem.get(section + "/" + kind, []) as Array).duplicate()
	var cfg := ConfigFile.new()
	if cfg.load(cfg_path) != OK:
		return []
	var v = cfg.get_value(section, kind, [])
	return v if v is Array else []


static func _write(section: String, kind: String, list: Array) -> void:
	if _headless():
		_mem[section + "/" + kind] = list
		return
	var cfg := ConfigFile.new()
	cfg.load(cfg_path)
	cfg.set_value(section, kind, list)
	cfg.save(cfg_path)
