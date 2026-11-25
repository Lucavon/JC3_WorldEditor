class_name History
extends RefCounted
## The undo / redo stacks of ONE undo scope ("layer:<id>" or "project", docs/editor-architecture.md §12.4 / §1.4a; the Document owns one per
## scope). A custom stack, not Godot's UndoRedo, because a brush stroke is big and the cap has to drop the OLDEST steps (UndoRedo can only
## clear everything): at most `max_steps` steps and `max_bytes` of `Command.cost_bytes()`. A step undoes with its first command and redoes
## with its last (a drag that merged many commands keeps the first old value and the last new one).

const MAX_STEPS := 500
const MAX_BYTES := 256 * 1024 * 1024


## One undo step.
class Step extends RefCounted:
	var seq := 0  ## order of creation across all scopes (History rows sort by it)
	var scope := ""
	var label := ""
	var undo_cmd: Command
	var redo_cmd: Command
	var merge_key := ""  ## outside an interaction a later command with this key may still merge into the step
	var epoch := 0
	var time_ms := 0
	var group := 0  ## > 0: this step is one section's part of an action that spans sections
	var group_size := 1

	func cost_bytes() -> int:
		return undo_cmd.cost_bytes() + (redo_cmd.cost_bytes() if redo_cmd != undo_cmd else 0)


var scope := ""
var max_steps := MAX_STEPS
var max_bytes := MAX_BYTES
var undo_steps: Array = []  ## oldest first; the last is what Ctrl+Z undoes
var redo_steps: Array = []  ## the last is what Ctrl+Y redoes (the oldest undone step)


func _init(p_scope: String = "") -> void:
	scope = p_scope


func can_undo() -> bool:
	return not undo_steps.is_empty()


func can_redo() -> bool:
	return not redo_steps.is_empty()


func top() -> Step:
	return undo_steps.back() if not undo_steps.is_empty() else null


func total_cost() -> int:
	var n := 0
	for s: Step in undo_steps:
		n += s.cost_bytes()
	for s: Step in redo_steps:
		n += s.cost_bytes()
	return n


## Adds a done step (the redo steps are gone: a new action ends the old future). Returns how many old steps the cap dropped.
func push(step: Step) -> int:
	redo_steps.clear()
	undo_steps.append(step)
	return trim()


## Drops the oldest steps until the caps hold (the newest step always stays). Returns how many went.
func trim() -> int:
	var dropped := 0
	var bytes := total_cost()
	while undo_steps.size() > 1 and (undo_steps.size() > max_steps or bytes > max_bytes):
		bytes -= (undo_steps[0] as Step).cost_bytes()
		undo_steps.pop_front()
		dropped += 1
	return dropped


## Moves the newest step to the redo stack and returns it (null = nothing to undo). The caller runs its command.
func pop_undo() -> Step:
	if undo_steps.is_empty():
		return null
	var s: Step = undo_steps.pop_back()
	redo_steps.append(s)
	return s


func pop_redo() -> Step:
	if redo_steps.is_empty():
		return null
	var s: Step = redo_steps.pop_back()
	undo_steps.append(s)
	return s


func clear() -> void:
	undo_steps.clear()
	redo_steps.clear()
