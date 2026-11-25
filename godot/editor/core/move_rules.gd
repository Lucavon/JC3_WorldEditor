class_name MoveRules
extends RefCounted
## "Move this entity to a new local position": the ONE place that turns a move into commands (docs: work-plans/editor-push-2026-10-22.md §2.5e MR). The default is a
## SetProperty on `pos`. A kind (or its owner feature) registers a rule when a move means more than that: an `edit` entity (VanillaEdits) moves
## a vanilla object, so its recorded offset / expectations change with it. Every mover (the select tool's entity / group / height-handle
## drags, paste and duplicate, the Inspector's pos row) asks `commands_for`, so a rule applies no matter how the move was made.
##
##   MoveRules.register("edit", func(doc, id, new_pos, merge) -> Variant: return [...commands] or null for "not mine, use the default")

static var _rules: Dictionary = {}  # kind -> Callable(doc: Document, id: String, new_local_pos, merge: bool) -> Array | null


static func register(kind: String, rule: Callable) -> void:
	_rules[kind] = rule


static func has_rule(kind: String) -> bool:
	return _rules.has(kind)


## Forgets every rule (tests).
static func reset() -> void:
	_rules.clear()


## The commands that put `id` at `new_local_pos` (a position value in the entity's own representation, as `local_from_world` returns). `merge`:
## consecutive moves of the same entity merge into one step (a drag outside an interaction); a group drag passes false (the Batch merges).
static func commands_for(doc: Document, id: String, new_local_pos, merge: bool = true) -> Array:
	var e: Entity = doc.get_entity(id)
	if e == null:
		return []
	var rule: Callable = _rules.get(e.kind, Callable())
	if rule.is_valid():
		var r = rule.call(doc, id, new_local_pos, merge)
		if r is Array and not (r as Array).is_empty():
			return r
	return [Commands.SetProperty.new(id, "pos", new_local_pos, merge)]


## Runs the commands for one move (each its own execute: inside an interaction they merge by target).
static func move(doc: Document, id: String, new_local_pos, merge: bool = true) -> void:
	for c: Command in commands_for(doc, id, new_local_pos, merge):
		doc.execute(c)
