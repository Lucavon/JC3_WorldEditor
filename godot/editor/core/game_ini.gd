class_name GameIni
extends RefCounted
## U1: the one setting the editor changes in the game's `jc3mod.ini`: `[editor_link] enabled` (Play writes it: it opens the link itself). The live features (terrain, roads,
## junctions, trees, level design ...) are on in the game unless its ini kills one; the game reports its switches (`GameLink.gates`) and the editor writes none of them.
## The edit is targeted: the file's text is kept byte for byte except the value of that one line (a missing key is inserted under its
## section, a missing section appended).
## Pure text functions (read_enabled, with_enabled) are static so the tests run them on a temp copy; enable_link() is the file side.

const SECTION := "editor_link"
const KEY := "enabled"


## The ini the editor edits. Never the real one in a test run: JC3_INI_FILE overrides, and a headless run without it gets a file that does
## not exist (so Play's "switch the link on" cannot touch a game folder from a test).
static func default_path() -> String:
	var env := OS.get_environment("JC3_INI_FILE")
	if env != "":
		return env
	if DisplayServer.get_name() == "headless":
		return Paths.workspace().path_join("build/no_game.ini").simplify_path()
	return real_path()


static func real_path() -> String:
	return Paths.game_dir().path_join("jc3mod.ini")


## 1 / 0 = the value of [editor_link] enabled, -1 = section or key absent (the DLL's default is off).
static func read_enabled(text: String, section: String = SECTION, key: String = KEY) -> int:
	var loc := _find(text.split("\n"), section, key)
	if loc["key_line"] < 0:
		return -1
	var m := _key_rx(key).search(text.split("\n")[loc["key_line"]])
	return 1 if m != null and m.get_string(2).strip_edges() != "0" and m.get_string(2).strip_edges() != "" else 0


## The text with [editor_link] enabled set to on/off and nothing else changed. Line endings are kept (\r\n stays \r\n).
static func with_enabled(text: String, on: bool, section: String = SECTION, key: String = KEY) -> String:
	var lines := text.split("\n")
	var loc := _find(lines, section, key)
	var v := "1" if on else "0"
	if loc["key_line"] >= 0:
		var m := _key_rx(key).search(lines[loc["key_line"]])
		var cr := "\r" if lines[loc["key_line"]].ends_with("\r") else ""
		lines[loc["key_line"]] = m.get_string(1) + v + m.get_string(3).trim_suffix("\r") + cr
	else:
		var eol := "\r\n" if text.contains("\r\n") else "\n"
		if loc["section_line"] >= 0:
			lines.insert(loc["section_line"] + 1, "%s=%s%s" % [key, v, "\r" if eol == "\r\n" else ""])
		else:
			var body := text
			if body != "" and not body.ends_with("\n"):
				body += eol
			return body + ("" if body == "" else eol) + "[%s]%s%s=%s%s" % [section, eol, key, v, eol]
	return "\n".join(lines)


static func _key_rx(key: String = KEY) -> RegEx:
	return RegEx.create_from_string("^(\\s*" + key + "\\s*=\\s*)([^;#\\r\\n]*?)(\\s*(?:[;#].*)?\\r?)$")


## {section_line, key_line} of [editor_link] and its `enabled` key (-1 = absent).
static func _find(lines: PackedStringArray, section: String = SECTION, key_name: String = KEY) -> Dictionary:
	var sec := -1
	var key := -1
	var rx := _key_rx(key_name)
	var in_sec := false
	for i in lines.size():
		var l := lines[i].strip_edges()
		if l.begins_with("["):
			in_sec = l.to_lower() == "[" + section + "]"
			if in_sec and sec < 0:
				sec = i
		elif in_sec and key < 0 and rx.search(lines[i]) != null:
			key = i
	return {"section_line": sec, "key_line": key}


## Reads the ini. {ok, enabled (-1 unknown), text, error}.
static func read(path: String = "") -> Dictionary:
	path = default_path() if path == "" else path
	if not FileAccess.file_exists(path):
		return {"ok": false, "enabled": -1, "text": "", "error": "no jc3mod.ini at " + path}
	var t := FileAccess.get_file_as_string(path)
	if t.to_utf8_buffer() != FileAccess.get_file_as_bytes(path):
		return {"ok": false, "enabled": -1, "text": "", "error": "%s is not plain UTF-8 text: set [editor_link] enabled=1 by hand" % path}
	return {"ok": true, "enabled": read_enabled(t), "text": t, "error": ""}


## Sets [editor_link] enabled=1 in the ini (only that line; the rest of the file is untouched). {ok, changed, error}.
static func enable_link(path: String = "") -> Dictionary:
	return set_link(true, path)


static func set_link(on: bool, path: String = "") -> Dictionary:
	path = default_path() if path == "" else path
	var r := read(path)
	if not r["ok"]:
		return {"ok": false, "changed": false, "error": r["error"]}
	if (r["enabled"] == 1) == on and r["enabled"] != -1:
		return {"ok": true, "changed": false, "error": ""}
	var new_text := with_enabled(r["text"], on)
	var f := FileAccess.open(path, FileAccess.WRITE)
	if f == null:
		return {"ok": false, "changed": false, "error": "cannot write %s (%s)" % [path, error_string(FileAccess.get_open_error())]}
	f.store_string(new_text)
	f.close()
	return {"ok": true, "changed": true, "error": ""}
