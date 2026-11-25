class_name NumberLimits
extends RefCounted
## UF-1 (user, 2026-11-03: "bypass limits with a warning, unless it's literally impossible"). A number def's keys:
##   slider [lo, hi]        what a bar spans (else min..max): just a drawing, a typed value may lie outside it
##   min / max              the known-good range: past it the value is APPLIED, with a warning at the field (the rule <kind>.<prop>.past_limit)
##   hard_min / hard_max    the value cannot exist (the file format cannot hold it, a divisor of 0): refused, with `limit` as the reason.
##                          A range that starts at 0 or above cannot go negative, without having to say so.
##   limit                  why: added to the warning or the refusal

const DEFAULT_WARNING := "it is applied, but nobody has tried that in the game"


static func hard_min(d: Dictionary) -> float:
	if d.has("hard_min"):
		return float(d["hard_min"])
	return 0.0 if d.has("min") and float(d["min"]) >= 0.0 else -INF


static func hard_max(d: Dictionary) -> float:
	return float(d.get("hard_max", INF))


static func impossible(d: Dictionary, v: float) -> bool:
	return v < hard_min(d) or v > hard_max(d)


static func past_limit(d: Dictionary, v: float) -> bool:
	return (d.has("min") and v < float(d["min"])) or (d.has("max") and v > float(d["max"]))


## Into what can exist; a value past min / max stays. (Files and scripts come through here, a typed value is refused by the widget first.)
static func clamp_hard(d: Dictionary, v: float) -> float:
	return clampf(v, hard_min(d), hard_max(d))


## {level: "" | "warn" | "error", text}: what the field says about v.
static func note(d: Dictionary, v: float) -> Dictionary:
	if impossible(d, v):
		var why := str(d.get("limit", "it cannot be negative" if v < 0.0 and hard_min(d) == 0.0 else "the game files cannot hold it"))
		return {"level": "error", "text": "%s can't be used: %s." % [shown(d, v), why]}
	if past_limit(d, v):
		var low: bool = d.has("min") and v < float(d["min"])
		return {"level": "warn", "text": "%s is %s the usual %s: %s." % [shown(d, v), "below" if low else "above", shown(d, float(d["min" if low else "max"])),
			str(d.get("limit", DEFAULT_WARNING))]}
	return {"level": "", "text": ""}


## "999 m", "150 %".
static func shown(d: Dictionary, v: float) -> String:
	if d.get("percent", false):
		return "%s %%" % String.num(snappedf(v * 100.0, 0.1)).trim_suffix(".0")
	var unit := str(d.get("unit", ""))
	return String.num(snappedf(v, 0.001)).trim_suffix(".0") + (" " + unit if unit != "" else "")
