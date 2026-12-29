class_name LiveRoadsText
extends RefCounted
## RL-5 fixes (review #8, role-play P2a / N4): what the live road chips, tooltips and messages say, in the user's words (docs/ui-guidelines.md: one term per
## concept, no engine names, no raw reasons of the game or the worker). The original text stays available: the tooltips end with "Details: ..." when it differs.
## Pure functions of the reason strings the worker (tools/re/lt_live.py `Settle(...)`) and the game's mod (`rl set`: `refused`) produce.

## Names of the road properties the worker names in a settle reason ("road X: closed changed").
const PROPS := {"closed": "Closed", "preset": "Road class", "terrain": "Terrain mode", "half_width": "Half width", "segments": "Segments", "junctions": "Junctions",
	"shoulder": "Shoulder", "points": "Points", "pos": "Position"}

static var _techy := RegEx.create_from_string("fault:|0x|[A-Za-z]+_[A-Za-z_]+|\\b[0-9a-f]{12,}\\b|\\w\\.\\w")
static var _changed := RegEx.create_from_string("(\\w+) changed")


## Why the game did not take a piece (`rl set` refused it): a short phrase for "refused (...)".
static func refusal(reason: String) -> String:
	var r := reason.strip_edges()
	match r:
		"not_loaded":
			return "not loaded in the game yet"
		"not_road":
			return "the game has no road there"
		"bad_points":
			return "points the game cannot use"
	match r.get_slice(":", 0):  # R3 (RL-9, review2 #4): the junction reasons carry their class / numbers after a colon (`not_junction:CFoo`, `bone_count:25!=19`)
		"not_junction":
			return "the game has no junction there"
		"bone_count":
			return "the junction model has another number of arms"
		"off":
			return "junctions are switched off in the game"
		"not_ready":
			return "the junction is not ready in the game yet"
		"palette_layout":
			return "the game's junction has a layout this editor does not know"
	if r.begins_with("fault:"):
		var fault := r.trim_prefix("fault:")
		return "could not apply: %s" % fault.get_slice(".", fault.get_slice_count(".") - 1).replace("_", " ")
	if "RLP1" in r or r.begins_with("cannot read the payload file"):  # (the whole piece file was refused: `RLP1: piece 0 (oid ...): array banking has 8 values ...`, `not an RLP1 file (magic)`, ...)
		return "the game could not read the edit"
	if r.begins_with("worker:"):  # (the editor's own road worker failed before anything went to the game)
		return "the editor's road worker failed"
	return _prose(r, "the game did not take it")


## The DLL's reasons of kind `junction` (`rl set` rows): their words and their step talk about the junction, not the road.
const JUNCTION_REASONS := ["not_junction", "bone_count", "off", "not_ready", "palette_layout"]
const STALE_GROUND := "the game's ground kept changing"  # (short enough for the chip: `_short` cuts at 48)


## RL-5 (role-play 14.6, finding 2): what a modder can DO about a refusal. The DLL's reasons fall in three groups: "later" (`not_loaded`, `not_ready`: the game keeps the edit and
## applies it by itself), "half" (`fault:...`: the game stopped in the middle of the piece, it may show it half changed) and "play" (everything else: `bad_points`, `not_road`,
## `not_junction:<class>`, `bone_count:<n>!=<m>`, `palette_layout`, a piece file the game could not read, the worker failing: nothing changed in the game, the edit is only in the
## project until the build).
static func cure(reason: String) -> String:
	match reason.strip_edges().get_slice(":", 0):
		"not_loaded", "not_ready":
			return "later"
		"fault":
			return "half"
	return "play"


## What is in the game now and what to do, for the refusals of one edit (`reasons`: reason strings, any mix): one sentence for the tooltip. `settle_pending`: the next settle
## builds the project too (an earlier edit marked one), else only ▶ Play does.
static func step(reasons: Array, settle_pending := false) -> String:
	if reasons.is_empty():
		return ""
	var what := "the junction" if reasons.all(func(r: Variant) -> bool: return JUNCTION_REASONS.has(str(r).strip_edges().get_slice(":", 0))) else "the road"
	var when := "The next settle or ▶ Play" if settle_pending else "▶ Play"
	var cures: Array = reasons.map(func(r: Variant) -> String: return cure(str(r)))
	if cures.has("half"):
		return "The game may show %s half changed. %s rebuilds it from the project; if it keeps happening, report it with the Details below." % [what, when]
	if cures.has("play"):
		return "The game keeps %s as it was; your edit is saved in the project. %s puts it in the game." % [what, when]
	return "The game keeps the edit and applies it by itself once %s is ready." % what


## The same step as a short tail for the chip (" · ..."; "" when nothing was refused).
static func tail(reasons: Array) -> String:
	if reasons.is_empty():
		return ""
	if reasons.all(func(r: Variant) -> bool: return cure(str(r)) == "later"):
		return " · it follows when the game is ready"
	return " · ▶ Play rebuilds it"


## What the game answered to an `lt apply` as words (the terrain chip's refusal, the road material's reason). `stale base` = the game's patch changed since the editor read it: the
## editor reads it again and sends it again (LiveTerrain, up to MAX_STALE tries); only when that ran out is it a refusal. Any other text stays as the game said it.
static func ground(reason: String, full := false) -> String:
	if "stale base" in reason.to_lower():
		return STALE_GROUND + (" while it was sent (the settle brings the edit)" if full else "")
	return reason


## Why an edit waits for the settle (the worker's `settle` text): what the user did, or what is going on, in plain words.
static func settle(reason: String) -> String:
	var r := reason.strip_edges()
	var low := r.to_lower()
	if "replacing the ground files" in low:
		return "a build is running, the edit waits for it"
	if "holds another build" in low:
		return "the game runs another build than the project's folder"
	if "is under a group or turned" in low:
		return "this road is moved as a whole (inside a group, or turned)"
	if "lies on a bridge deck" in low:
		return "this road lies on a bridge"
	if "rails follow at the next start" in low:
		return "rails follow when the game restarts"
	if "is not in the installed build" in low:
		return "this road is new, the game does not have it yet"
	if "another number of objects" in low:
		return "the road has more or fewer pieces than before"
	if "another lod 12 cell" in low:
		return "a piece of the road moved into another part of the world"
	if "no baked ground" in low:
		return "the project has no built ground yet (the next Play builds it)"
	if "saved terrain pass" in low:
		return "the road's asphalt follows with the settle"
	if "2 m grid" in low:
		return "this layer's ground does not fit the live grid"
	if "held by the 3d sculpt" in low:
		return "the sculpted ground gets it with its finished patches"
	if "junction was added or removed" in low:
		return "a junction was added or removed"
	if "[live_veg]" in low:  # R3 (RL-10): the game's own kill switch for live trees
		return "live trees are switched off in the game"
	if "added, removed or reordered" in low:
		return "roads or rails were added, removed or reordered"
	if "stale base" in low:  # (the road material's `lt apply` kept coming back stale: the editor sent it MAX_STALE times)
		return STALE_GROUND + " while it was sent"
	var m := _changed.search(r)
	if m != null:
		var key := m.get_string(1)
		return "Closed was switched on or off" if key == "closed" else "%s was changed" % str(PROPS.get(key, key.replace("_", " ").capitalize()))
	return _prose(r, "this kind of edit")


## R3 (RL-9): the junction models the worker could not make live (`junctions_settle`: each a reason text, or a dictionary with `why` / `reason`, or only a position): the distinct
## reasons in words ("it needs the build" when none says).
static func junctions(list: Array) -> String:
	var out := PackedStringArray()
	for e in list:
		var r := ""
		if e is Dictionary:
			r = str((e as Dictionary).get("why", (e as Dictionary).get("reason", "")))
		elif e is String:
			r = e
		var w := junction(r)
		if w != "" and not out.has(w):
			out.append(w)
	return ", ".join(out) if not out.is_empty() else "it needs the build"


## One junction reason in the user's words ("" = none given).
static func junction(reason: String) -> String:
	var low := reason.strip_edges().to_lower()
	if low == "":
		return ""
	if "appear" in low:
		return "a junction appears where the build has none"
	if "model" in low:
		return "the junction needs another model"
	if "cell" in low:
		return "the junction moves into another part of the world"
	return _prose(reason.strip_edges(), "it needs the build")


## Why live roads cannot work at all now, short for the chip (the game switched them off itself, a mod older than this editor, Live terrain off, the project not installed).
## There is no per-feature step to offer: a switched-off feature is the game's own kill switch (its jc3mod.ini), a missing one is the one old-mod message of the whole live link.
static func unavailable(reason: String) -> String:
	if reason == GameLink.OLD_MOD:
		return GameLink.OLD_MOD_SHORT
	if "[live_roads]" in reason:
		return "switched off in the game"
	return reason


## The tooltip's sentence for the same reason: the one quiet line of the kill switch, the one old-mod message, else the reason as it is.
static func unavailable_line(reason: String) -> String:
	if reason == GameLink.OLD_MOD:
		return GameLink.OLD_MOD + "."
	if "[live_roads]" in reason:
		return "Live roads are switched off in the game itself (its jc3mod.ini); your road edits reach the game with the next ▶ Play."
	return "Not live: %s." % reason


## The original text, or `generic` when it reads like an identifier dump (`fault:arrays.banking`, a hex id, a snake_case name) rather than a sentence.
static func _prose(text: String, generic: String) -> String:
	return generic if text == "" or _techy.search(text) != null or not " " in text else text
