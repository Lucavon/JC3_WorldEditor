class_name Sculpt3dEdit
extends Command
## S3D-E: one 3D sculpt record in the undo history: a finished stroke ("3D sculpt: dig") or a "Clear 3D sculpt" record. The game made the
## stroke while the user dragged, so the FIRST do() only stores it (silent: the game has it); undo() takes it back out of the log and the
## store's `popped` makes the live service send `s3d undo N`; a redo's do() appends it again and the service sends it (`s3d apply`).
## Scope = the island layer's, like a brush stroke (Ctrl+Z in the layer undoes the newest of either).

var store: Sculpt3dStore
var rec: Dictionary
var layer := ""
var _first := true  ## the first do() is the stroke that already happened in the game
var _bytes := 0


func _init(p_store: Sculpt3dStore, p_rec: Dictionary, p_label: String, already_in_game: bool = true) -> void:
	store = p_store
	rec = p_rec
	layer = p_store.layer
	label = p_label
	_first = already_in_game
	_bytes = Sculpt3dStore.line_of(p_rec).length() * 2  # (the history's byte cap counts what the step holds)


func _compute_scope(doc: Document) -> String:
	return doc.scope_of(layer)


func touched_ids() -> Array:
	return [layer]


func cost_bytes() -> int:
	return _bytes


func do(_doc: Document) -> void:
	store.append(rec, _first)
	_first = false


func undo(_doc: Document) -> void:
	store.pop(rec)
