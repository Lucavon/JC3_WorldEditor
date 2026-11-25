class_name JsonOut
extends RefCounted
## Port of tools/editor/jc3proj.py `dumps`: JSON with short lists/dicts on one line, 2-space indent,
## so saving an unchanged project reproduces the files byte for byte.
## Numbers: int -> "5", float -> shortest decimal that round-trips ("5.0", "0.62"), like Python repr.

static func num(f: float) -> String:
	if f == floorf(f) and absf(f) < 1.0e15:
		return str(int(f)) + ".0"  # Python repr: 5.0 (ints are written by the int branch)
	for dec in range(1, 18):
		var s := String.num(f, dec)
		if s.to_float() == f:
			return s
	return String.num(f, 17)


static func flat(v) -> String:
	if v == null:
		return "null"
	if v is bool:
		return "true" if v else "false"
	if v is int:
		return str(v)
	if v is float:
		return num(v)
	if v is String or v is StringName:
		return JSON.stringify(str(v))
	if v is Vector2:
		return flat([v.x, v.y])
	if v is Vector3:
		return flat([v.x, v.y, v.z])
	if v is Color:
		return flat([v.r, v.g, v.b])
	if v is Array:
		var parts: PackedStringArray = []
		for x in v:
			parts.append(flat(x))
		return "[" + ", ".join(parts) + "]"
	if v is Dictionary:
		var parts: PackedStringArray = []
		for k in v:
			parts.append("%s: %s" % [JSON.stringify(str(k)), flat(v[k])])
		return "{" + ", ".join(parts) + "}"
	return JSON.stringify(v)


static func dumps(obj, ind: int = 0) -> String:
	var f := flat(obj)
	var container: bool = (obj is Array and not (obj as Array).is_empty()) or (obj is Dictionary and not (obj as Dictionary).is_empty())
	if f.length() + ind <= 118 or not container:
		return f
	var pad := " ".repeat(ind + 2)
	var items: PackedStringArray = []
	if obj is Dictionary:
		for k in obj:
			items.append("%s%s: %s" % [pad, JSON.stringify(str(k)), dumps(obj[k], ind + 2)])
		return "{\n" + ",\n".join(items) + "\n" + " ".repeat(ind) + "}"
	for x in obj:
		items.append(pad + dumps(x, ind + 2))
	return "[\n" + ",\n".join(items) + "\n" + " ".repeat(ind) + "]"
