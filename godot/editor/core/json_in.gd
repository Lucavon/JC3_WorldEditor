class_name JsonIn
extends RefCounted
## JSON reader that keeps the int / float distinction (Godot's JSON.parse makes every number a float),
## so unedited project files save back byte-identical ("5" stays 5, "5.0" stays 5.0).
## Returns null and sets `error` on malformed input.

var error := ""
var _s: String
var _i := 0


static func parse(text: String):
	var r := try_parse(text)
	if not r[0]:
		push_error("JSON: " + r[1])
		return null
	return r[1]


## [ok, value-or-error-message]; no error output (for text boxes the user is typing in).
static func try_parse(text: String) -> Array:
	var p := JsonIn.new()
	p._s = text
	var v = p._value()
	p._ws()
	if p.error == "" and p._i < p._s.length():
		p.error = "trailing data at %d" % p._i
	if p.error != "":
		return [false, p.error]
	return [true, v]


func _ws() -> void:
	while _i < _s.length() and _s.unicode_at(_i) in [32, 9, 10, 13]:
		_i += 1


func _fail(msg: String) -> void:
	if error == "":
		error = "%s at %d" % [msg, _i]


func _value():
	_ws()
	if _i >= _s.length():
		_fail("unexpected end")
		return null
	var c := _s[_i]
	match c:
		"{":
			return _object()
		"[":
			return _array()
		"\"":
			return _string()
		"t":
			return _literal("true", true)
		"f":
			return _literal("false", false)
		"n":
			return _literal("null", null)
	return _number()


func _literal(word: String, v):
	if _s.substr(_i, word.length()) != word:
		_fail("bad literal")
		return null
	_i += word.length()
	return v


func _number():
	var start := _i
	var is_float := false
	while _i < _s.length() and _s[_i] in "+-0123456789.eE":
		if _s[_i] in ".eE":
			is_float = true
		_i += 1
	if start == _i:
		_fail("unexpected character")
		return null
	var t := _s.substr(start, _i - start)
	return t.to_float() if is_float else t.to_int()


func _string() -> String:
	# let Godot decode the escapes: find the closing quote, then parse that slice
	var start := _i
	_i += 1
	while _i < _s.length() and _s[_i] != "\"":
		_i += 2 if _s[_i] == "\\" else 1
	if _i >= _s.length():
		_fail("unterminated string")
		return ""
	_i += 1
	var v = JSON.parse_string(_s.substr(start, _i - start))
	if v is String:
		return v
	_fail("bad string")
	return ""


func _array() -> Array:
	var out: Array = []
	_i += 1
	_ws()
	if _i < _s.length() and _s[_i] == "]":
		_i += 1
		return out
	while error == "":
		out.append(_value())
		_ws()
		if _i < _s.length() and _s[_i] == ",":
			_i += 1
		elif _i < _s.length() and _s[_i] == "]":
			_i += 1
			break
		else:
			_fail("expected , or ]")
	return out


func _object() -> Dictionary:
	var out := {}
	_i += 1
	_ws()
	if _i < _s.length() and _s[_i] == "}":
		_i += 1
		return out
	while error == "":
		_ws()
		if _i >= _s.length() or _s[_i] != "\"":
			_fail("expected key")
			break
		var k := _string()
		_ws()
		if _i >= _s.length() or _s[_i] != ":":
			_fail("expected :")
			break
		_i += 1
		out[k] = _value()
		_ws()
		if _i < _s.length() and _s[_i] == ",":
			_i += 1
		elif _i < _s.length() and _s[_i] == "}":
			_i += 1
			break
		else:
			_fail("expected , or }")
	return out
