class_name MultiSource
extends PropertySource
## What the Inspector shows for SEVERAL entities (I2): the rows they have in common, scalar ones only (bool, int, float, enum) that are not
## readonly / advanced / identity (`name`, `id`, `kind`, `parent`, `pos`), plus a synthetic "Height (y)" row when all of them have a 3-part pos
## whose height is theirs to edit. A value they all share shows as it is; different values read as Mixed.instance (the widget shows a dash). An edit
## is applied to every entity by `apply_all()` as ONE undo step per section (one grouped step when they span layers), with the new values going
## through MoveRules where it is a move (height). Several rows of one drag / scrub merge into one step.

const HEIGHT := "@height"
const SKIP := ["id", "kind", "name", "parent", "pos"]
const SCALARS := ["bool", "int", "float", "enum"]
const NO_HEIGHT_KINDS := ["layer", "building", "region", "province"]  # as MapGizmos: a building's y is ignored by the build

var doc: Document
var ids: Array = []


func _init(p_doc: Document, p_ids: Array) -> void:
	doc = p_doc
	ids = p_ids.duplicate()


## The ids that still exist.
func live_ids() -> Array:
	return ids.filter(func(i: String) -> bool: return doc.has_entity(i))


func title() -> String:
	return "%d objects" % live_ids().size()


## The kind they all are ("" = mixed kinds).
func common_kind() -> String:
	var k := ""
	for i: String in live_ids():
		var kk := doc.get_entity(i).kind
		if k == "" or k == kk:
			k = kk
		else:
			return ""
	return k


func scope() -> String:
	var l := live_ids()
	return doc.scope_of(l[0]) if not l.is_empty() else "project"


func schema() -> Array:
	var l := live_ids()
	if l.size() < 2:
		return []
	var out: Array = []
	var first: Array = Schemas.props_of(Schemas.kind_of(doc.get_entity(l[0])))
	for d: Dictionary in first:
		if SKIP.has(d["name"]) or d.get("readonly", false) or d.get("advanced", false) or d.get("hidden", false) or not SCALARS.has(d["type"]):
			continue
		var common := true
		for i in range(1, l.size()):
			var other := Schemas.prop_def(Schemas.kind_of(doc.get_entity(l[i])), d["name"])
			if other.is_empty() or other.get("type") != d["type"] or (d["type"] == "enum" and not Schemas.same(other.get("options"), d.get("options"))):
				common = false
				break
		if common:
			out.append(d)
	if _has_height(l):
		out.append({"name": HEIGHT, "type": "float", "label": "Height (y)", "unit": "m", "step": 0.05, "group": "",
			"tooltip": "The height (pos y) of every selected entity; x and z stay."})
	return out


func _has_height(l: Array) -> bool:
	for i: String in l:
		var e := doc.get_entity(i)
		var p = e.props.get("pos")
		if NO_HEIGHT_KINDS.has(e.kind) or not (p is Vector3 or (p is Array and p.size() == 3)):
			return false
	return true


static func _y_of(pos) -> float:
	return pos.y if pos is Vector3 else float(pos[1])


## The shared value, Absent.instance when none of them has it set, Mixed.instance when they differ.
func get_value(name: String):
	var l := live_ids()
	var first = null
	var have := false
	for i: String in l:
		var v
		if name == HEIGHT:
			v = _y_of(doc.get_entity(i).props["pos"])
		else:
			v = doc.get_prop(i, name)
			if v is Absent:
				var d := Schemas.prop_def(Schemas.kind_of(doc.get_entity(i)), name)
				if not d.get("optional", false):
					v = Schemas.default_value(d)
		if not have:
			first = v
			have = true
		elif not _same(first, v):
			return Mixed.instance
	return first


static func _same(a, b) -> bool:
	if a is Absent or b is Absent:
		return a is Absent and b is Absent
	return Schemas.same(a, b)


## A multi-edit has no single command: use apply_all().
func set_value(_name: String, _value) -> Command:
	return null


## Sets `name` to `value` on every entity (Absent removes an optional value): one step per section. Returns how many entities changed.
func apply_all(name: String, value) -> int:
	var cmds: Array = []
	var n := 0
	for i: String in live_ids():
		var one: Array = []
		if name == HEIGHT:
			var p = doc.get_entity(i).props["pos"]
			if is_equal_approx(_y_of(p), float(value)):
				continue
			var np = Vector3(p.x, float(value), p.z) if p is Vector3 else [p[0], float(value), p[2]]
			one = MoveRules.commands_for(doc, i, np, false)
		else:
			var cur = doc.get_prop(i, name)
			if _same(cur, value):
				continue
			one = [Commands.SetProperty.new(i, name, value, false)]
		cmds.append_array(one)
		n += 1
	if cmds.is_empty():
		return 0
	var label: String = Schemas.label_of(Schemas.prop_def(Schemas.kind_of(doc.get_entity(live_ids()[0])), name)) if name != HEIGHT else "height"
	doc.execute_batch(cmds, "Set %s of %d objects" % [label, n], "multi:%s:%s" % [name, ",".join(live_ids())])
	return n
