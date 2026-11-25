class_name Command
extends RefCounted
## All edits are Commands. do()/undo() must be exact inverses and only talk to the Document.
## merge_key != "" merges consecutive commands with the same key into one undo step: inside a Document interaction (a drag) always,
## outside one while nothing else happened in between (spinner scrubbing). The step undoes with the FIRST command and redoes with the LAST.

var label: String = "edit"
var merge_key: String = ""
var allowed_frozen := false  ## a change of the frozen flag itself: a frozen document still takes it (File > Project settings)
var _scope: String = ""


## Undo scope this command belongs to (fixed at first call, so do/undo/redo agree).
func scope(doc: Document) -> String:
	if _scope == "":
		_scope = _compute_scope(doc)
	return _scope


func _compute_scope(_doc: Document) -> String:
	return "project"


## What the History shows for this command ("Set tilt of rock_boulder_03"); called before do(), so a name that the command removes is still there.
func describe(_doc: Document) -> String:
	return label


## Entities this command changes (the interaction signals tell live consumers which ones moved).
func touched_ids() -> Array:
	return []


## Memory the command holds beyond a few fields (compressed tile bytes of a brush stroke): the History's byte cap counts it.
func cost_bytes() -> int:
	return 0


func do(_doc: Document) -> void:
	pass


func undo(_doc: Document) -> void:
	pass
