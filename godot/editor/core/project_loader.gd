class_name ProjectLoader
extends RefCounted
## The one loader interface. Switching to the real .jc3proj format (docs/editor-project-format.md)
## = write a subclass and change ProjectLoader.create() below. Nothing else in the editor knows the format.

var why := ""  ## the reason the last load_project returned null or save_project failed, for the user ("" = none to give)


func load_project(_path: String) -> Document:
	push_error("ProjectLoader.load_project not implemented")
	return null


func save_project(_doc: Document, _path: String) -> Error:
	return ERR_UNAVAILABLE


## Default project location for the running app.
func default_path() -> String:
	return ""


static func create() -> ProjectLoader:
	return JC3ProjLoader.new()
