class_name Sculpt3dClear
extends Command
## S3D-E: "Clear 3D sculpt in region" = ONE undo step that takes the strokes touching a rectangle out of a layer's log (Sculpt3dStore.take_out); undo puts them
## back at their places (put_back). The store's `reshaped` makes the live service send the game the whole log again (`s3d load`).

var store: Sculpt3dStore
var layer := ""
var indices: Array = []  ## log positions of the strokes to remove
var _taken: Array = []  ## [[index, record], ...] while removed
var _bytes := 0


func _init(p_store: Sculpt3dStore, p_indices: Array, p_label: String = "Clear 3D sculpt") -> void:
	store = p_store
	layer = p_store.layer
	indices = p_indices
	label = p_label
	for i: int in indices:
		_bytes += Sculpt3dStore.line_of(p_store.records[i]).length() * 2


func _compute_scope(doc: Document) -> String:
	return doc.scope_of(layer)


func touched_ids() -> Array:
	return [layer]


func cost_bytes() -> int:
	return _bytes


func do(_doc: Document) -> void:
	_taken = store.take_out(indices)


func undo(_doc: Document) -> void:
	store.put_back(_taken)
	_taken = []
