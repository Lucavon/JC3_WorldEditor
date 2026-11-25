class_name PropertySource
extends RefCounted
## What the property window shows. Anything implementing schema()/get_value()/set_value() works.
## Two kinds (docs/work-plans/ui-redesign.md §5.1):
##   document sources (is_document() true, the default): set_value returns a Command; it never applies it (the panel executes it in the
##     target's scope = an undo step).
##   other sources (tool settings, preferences: is_document() false): the panel calls apply(name, value) instead; no undo step. They emit
##     `changed` when a value changes outside the panel (a key, the map), so every panel showing them refreshes.
## (Named get_value/set_value because Object already owns get()/set().)

## Values changed outside the panel (non-document sources); `names` = the properties that changed ([] = maybe all).
signal changed(names: Array)


func title() -> String:
	return ""


func schema() -> Array:
	return []


func get_value(_name: String):
	return null


func set_value(_name: String, _value) -> Command:
	return null


## True: edits are Commands in the document (undo). False: the panel calls apply().
func is_document() -> bool:
	return true


## A non-document source's edit (clamp, store, emit `changed`).
func apply(_name: String, _value) -> void:
	pass


## Undo scope the window pushes to.
func scope() -> String:
	return "project"
