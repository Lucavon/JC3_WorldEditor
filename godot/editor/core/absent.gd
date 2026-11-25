class_name Absent
extends RefCounted
## Marker value: "this optional property is not present in the file". Never stored in an entity.

static var instance := Absent.new()


static func is_absent(v) -> bool:
	return v is Absent
