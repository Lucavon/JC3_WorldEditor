class_name CopyProjectDialog
extends ConfirmationDialog
## Asks for the name of a project's copy: File > Save as copy... (the copy is opened) and Duplicate in the project list (it only joins the list).

signal copy_requested(src: String, dst: String, copy_name: String, opens: bool)

var edit: LineEdit
var _msg: Label
var _src := ""
var _dir := ""
var _opens := true


func _init() -> void:
	var v := VBoxContainer.new()
	add_child(v)
	var l := Label.new()
	l.text = "Name of the copy (lower-case letters, digits, _):"
	v.add_child(l)
	edit = LineEdit.new()
	edit.custom_minimum_size.x = 360
	edit.text_changed.connect(func(_t: String) -> void: _update())
	v.add_child(edit)
	register_text_enter(edit)
	_msg = Label.new()
	_msg.theme_type_variation = "SmallLabel"
	_msg.custom_minimum_size.x = 420
	_msg.autowrap_mode = TextServer.AUTOWRAP_ARBITRARY
	v.add_child(_msg)
	confirmed.connect(func() -> void:
		var nm := edit.text.strip_edges()
		copy_requested.emit(_src, _dir.path_join(nm + ".jc3proj"), nm, _opens))


## A copy of the project at `src` into the folder `dir`.
func open(src: String, src_name: String, dir: String, opens: bool) -> void:
	_src = src
	_dir = dir
	_opens = opens
	title = "Save as copy" if opens else "Duplicate %s" % src_name
	ok_button_text = "Copy and open" if opens else "Duplicate"
	edit.text = free_name(src_name + "_copy", dir)
	_update()
	popup_centered()
	edit.grab_focus()
	edit.select_all()


func _update() -> void:
	var nm := edit.text.strip_edges()
	_msg.text = NewProjectDialog.path_text(_dir, nm)
	DialogReason.set_ok(self, NewProjectDialog.name_error(nm, _dir), nm == "")


## `wanted`, or wanted_2, wanted_3 ... when the folder has a project of that name.
static func free_name(wanted: String, dir: String) -> String:
	var out := wanted
	var n := 2
	while DirAccess.dir_exists_absolute(dir.path_join(out + ".jc3proj")):
		out = "%s_%d" % [wanted, n]
		n += 1
	return out
