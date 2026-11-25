extends SceneTree
## UF tests (docs/work-plans/editor-findings-20261103.md): a greyed button says why (UF-2), a pasted object gets a new name (UF-8).
## Run (from workspace/godot/editor):
##   ..\Godot_v4.7.2-stable_win64_console.exe --headless --path . -s res://tests/run_uf_tests.gd

var fails := 0
var checks := 0
var tmp := ""


func check(cond: bool, msg: String) -> void:
	checks += 1
	if cond:
		print("  ok   ", msg)
	else:
		fails += 1
		print("  FAIL ", msg)


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	tmp = Paths.workspace().path_join("build/uf_test")
	DirAccess.make_dir_recursive_absolute(tmp)
	test_reason_helper()
	test_new_project()
	test_new_earth()
	test_no_hand_disabled_ok()
	test_paste_names()
	test_paste_refs()
	test_paste_children()
	test_real_refusals()
	test_number_limits()
	test_value_slider()
	test_prop_editor()
	test_tool_props()
	test_past_limit_rule()
	test_overlap_parity()
	test_overlap_rule()
	test_snap_and_trace()
	test_weld()
	test_close_and_trim()
	await test_handles_and_draw()
	test_game_folder()
	print("%d checks, %d failed" % [checks, fails])
	EditorTeardown.run()
	quit(1 if fails > 0 else 0)


# --- UF-2 ------------------------------------------------------------------------------------------

func test_reason_helper() -> void:
	print("UF-2: the helpers")
	var d := ConfirmationDialog.new()
	root.add_child(d)
	DialogReason.set_ok(d, "Pick a file.")
	check(d.get_ok_button().disabled and d.get_ok_button().tooltip_text == "Pick a file." and DialogReason.label_of(d).text == "Pick a file.",
		"a reason greys OK and is its tooltip and the line beside it")
	DialogReason.set_ok(d, "")
	check(not d.get_ok_button().disabled and DialogReason.label_of(d).text == "" and d.get_ok_button().tooltip_text == "", "no reason: enabled, nothing shown")
	d.queue_free()
	var b := Button.new()
	b.tooltip_text = "Does a thing"
	DialogReason.set_greyed(b, "Select a layer first")
	check(b.disabled and b.tooltip_text.begins_with("Select a layer first\n") and b.tooltip_text.ends_with("Does a thing"), "the reason starts the tooltip, as a greyed action's")
	DialogReason.set_greyed(b, "")
	check(not b.disabled and b.tooltip_text == "Does a thing", "enabled again: its own tooltip is back")
	b.free()


func test_new_project() -> void:
	print("UF-2: New island says why Create is grey")
	var d := NewProjectDialog.new()
	root.add_child(d)
	d.projects_dir = tmp
	for row: Array in [["", "Type a name"], ["Bad Name", "must start with a letter"], ["9lives", "must start with a letter"]]:
		d.name_edit.text = row[0]
		d._update()
		var ok := d.get_ok_button()
		check(ok.disabled and ok.tooltip_text.contains(row[1]) and d.msg_label.text.contains(row[1]) and d.msg_label.get_parent().name == "ReasonRow",
			"'%s': grey, reason on the button and beside it" % row[0])
	d.name_edit.text = "good_name"
	d._update()
	check(not d.get_ok_button().disabled and d.msg_label.text == "", "a good name: enabled, no reason left behind")
	d.queue_free()


func test_new_earth() -> void:
	print("UF-2: New Earth project says why Create is grey")
	var d := NewEarthDialog.new()
	root.add_child(d)
	d.projects_dir = tmp
	d.window_id = "world"
	d.name_edit.text = "good_name"
	d._update()
	check(d.get_ok_button().disabled and d.msg_label.text == NewEarthDialog.WORLD_REASON and d.get_ok_button().tooltip_text == NewEarthDialog.WORLD_REASON, "the World window: its reason")
	d.window_id = "custom"
	d.name_edit.text = "Bad Name"
	d._update()
	check(d.get_ok_button().disabled and d.msg_label.text.contains("must start with a letter"), "a bad name: its reason")
	d.queue_free()


## Grep guard, as for shell.say: every OK button goes through DialogReason, so none can be grey without a reason.
func test_no_hand_disabled_ok() -> void:
	print("UF-2: no hand-disabled OK button in ui/")
	var bad: Array = []
	_scan("res://ui", bad)
	check(bad.is_empty(), "get_ok_button().disabled is written only by DialogReason: %s" % str(bad))


func _scan(dir: String, bad: Array) -> void:
	for f: String in DirAccess.get_files_at(dir):
		if f.ends_with(".gd") and f != "dialog_reason.gd":
			var text := FileAccess.get_file_as_string(dir.path_join(f))
			for line: String in text.split("\n"):
				if line.contains("get_ok_button().disabled ="):
					bad.append(f)
	for d: String in DirAccess.get_directories_at(dir):
		_scan(dir.path_join(d), bad)


# --- UF-8 ------------------------------------------------------------------------------------------

func make_doc() -> Document:
	var doc: Document = StubProjectLoader.new().make_test_project()
	doc.load_entity("road", "ent_r1", "ent_island", {"name": "main_road", "points": [[0.0, 1.0, 0.0], [50.0, 1.0, 0.0]]})
	doc.load_entity("road", "ent_r2", "ent_island", {"name": "side_road", "points": [[50.0, 1.0, 0.0], [50.0, 1.0, 50.0]],
		"junctions": [{"at": "start", "to": {"road": "main_road", "point": "end"}}]})
	doc.load_entity("bridge", "ent_b", "ent_island", {"name": "span", "pos": [10.0, 5.0, 10.0], "road": "main_road"})
	doc.load_entity("region", "ent_reg", "ent_island", {"name": "north", "province": "north_p", "label": "North"})
	doc.dirty = false
	return doc


func name_of(doc: Document, id: String) -> String:
	return str(doc.get_entity(id).props.get("name", ""))


func test_paste_names() -> void:
	print("UF-8: a copy gets a new name")
	var doc := make_doc()
	Clipboard.copy(doc, ["ent_r1"])
	var a: Array = Clipboard.paste(doc, Vector2(500, 500))
	var b: Array = Clipboard.paste(doc, Vector2(600, 600))
	check(name_of(doc, a[0]) == "main_road_2" and name_of(doc, b[0]) == "main_road_3", "road, road_2, road_3: %s, %s" % [name_of(doc, a[0]), name_of(doc, b[0])])
	check(name_of(doc, "ent_r1") == "main_road", "the original keeps its name")
	Clipboard.copy(doc, [a[0]])
	var c: Array = Clipboard.paste(doc, Vector2(700, 700))
	check(name_of(doc, c[0]) == "main_road_4", "a copy of road_2 continues the series, never road_2_2: %s" % name_of(doc, c[0]))
	Clipboard.copy(doc, ["ent_reg"])
	var r: Array = Clipboard.paste(doc, Vector2(0, 0))
	check(name_of(doc, r[0]) == "north_2" and str(doc.get_entity(r[0]).props.get("province")) == "north_p_2", "a region's own province name follows")
	doc.undo(doc.scope_of(r[0]))
	check(not doc.has_entity(r[0]), "one undo removes the copy")


func test_paste_refs() -> void:
	print("UF-8: what points at a name")
	var doc := make_doc()
	Clipboard.copy(doc, ["ent_r1", "ent_r2", "ent_b"])
	var ids: Array = Clipboard.paste(doc, Vector2(500, 500))
	var r2: Entity = doc.get_entity(ids[1])
	check((r2.props["junctions"] as Array)[0]["to"]["road"] == name_of(doc, ids[0]), "a join inside the copied set follows the copy")
	check(str(doc.get_entity(ids[2]).props.get("road")) == name_of(doc, ids[0]), "so does a bridge's road")
	check((doc.get_entity("ent_r2").props["junctions"] as Array)[0]["to"]["road"] == "main_road", "the original's join is untouched")
	var doc2 := make_doc()
	Clipboard.copy(doc2, ["ent_r2", "ent_b"])
	var alone: Array = Clipboard.paste(doc2, Vector2(500, 500))
	check(not doc2.get_entity(alone[0]).props.has("junctions"), "a join to a road outside the set is dropped: the copy lands elsewhere")
	check(not doc2.get_entity(alone[1]).props.has("road"), "a bridge's road outside the set is dropped")


# --- UF-1 ------------------------------------------------------------------------------------------

const SIZE := {"name": "size", "type": "float", "unit": "m", "min": 4.0, "max": 2048.0, "hard_min": 0.01, "default": 64.0}


func test_number_limits() -> void:
	print("UF-1: past a limit is a warning, only what cannot exist is refused")
	check(NumberLimits.note(SIZE, 999.0)["level"] == "", "999 m is inside")
	var n := NumberLimits.note(SIZE, 9999.0)
	check(n["level"] == "warn" and str(n["text"]).begins_with("9999 m is above the usual 2048 m"), "past max: a warning: " + str(n["text"]))
	check(NumberLimits.note(SIZE, 1.0)["level"] == "warn", "below min: a warning")
	check(NumberLimits.note(SIZE, 0.0)["level"] == "error", "0 m cannot exist here (hard_min)")
	check(NumberLimits.note({"min": 0, "max": 1}, -0.5)["level"] == "error" and NumberLimits.note({"min": 0, "max": 1}, 3.0)["level"] == "warn", "a range from 0 up cannot go negative; above it can")
	check(NumberLimits.note({"min": -1, "max": 10}, -5.0)["level"] == "warn", "a range that starts below 0 has no such floor")
	check(NumberLimits.note({"min": 0, "max": 255, "hard_max": 255, "limit": "8 bits"}, 256.0)["text"].contains("8 bits"), "a real format limit says why")
	var s := SpinBox.new()
	root.add_child(s)  # (a Range outside the tree emits no value_changed)
	s.value = 5.0
	NumberGuard.spin(s, 1.0, 10.0, "too much")
	s.value = 50.0
	check(is_equal_approx(s.value, 50.0) and s.tooltip_text.contains("too much") and s.modulate != Color.WHITE, "guard_spin: a hand-made box takes the value, amber, with the reason")
	s.value = 5.0
	check(s.modulate == Color.WHITE, "back in range: plain again")
	s.queue_free()


func _type_into(b: ValueSlider, text: String) -> void:
	b._start_edit()
	b._edit.text = text
	b._end_edit(true)


func test_value_slider() -> void:
	print("UF-1: the bar")
	var b := ValueSlider.new()
	root.add_child(b)
	b.min_value = 4.0
	b.max_value = 2048.0
	b.exp_edit = true
	b.unit = "m"
	b.limits = SIZE
	var got: Array = []
	var why: Array = []
	b.value_changed.connect(func(v: float) -> void: got.append(v))
	b.refused.connect(func(t: String) -> void: why.append(t))
	_type_into(b, "999")
	check(got == [999.0] and b.text() == "999 m", "999 typed: 999 m")
	_type_into(b, "9999 m")
	check(got.back() == 9999.0 and b.is_past_limit() and b._ratio() == 1.0, "past the bar's end: kept, amber, the bar is full")
	_type_into(b, "-5")
	check(got.back() == 9999.0 and why.size() == 1 and why[0].contains("can't be used"), "what cannot exist: refused, with the reason")
	check(b._get_cursor_shape(b._number_rect().get_center()) == Control.CURSOR_IBEAM, "over the number the cursor says it can be typed")
	b.set_value_no_signal(77777.0)
	check(b.value == 77777.0, "a stored value past the bar is shown as it is")
	b.queue_free()


func test_prop_editor() -> void:
	print("UF-1: a spin box row")
	var d := {"name": "glow", "type": "float", "min": 0.0, "max": 50.0, "hard_max": 1000.0}
	var ed := PropEditor.new(d)
	root.add_child(ed)
	var got: Array = []
	var err: Array = []
	ed.edited.connect(func(v) -> void: got.append(v))
	ed.error_changed.connect(func(t: String) -> void: err.append(t))
	ed.set_value(10.0)
	ed._spins[0].value = 80.0
	check(got.back() == 80.0 and ed._spins[0].tooltip_text.contains("above the usual 50"), "past max: applied, the reason in the tooltip")
	ed._spins[0].value = 5000.0
	check(got.back() == 80.0 and is_equal_approx(ed._spins[0].value, 80.0) and err.back().contains("can't be used"), "past hard_max: not applied, back to the old value, the red line")
	ed.set_value(99.0)
	check(ed._spins[0].value == 99.0 and got.size() == 1, "a file's value past max is shown, no edit emitted")
	ed.queue_free()
	var bar := PropEditor.new(SIZE.merged({"slider": [8.0, 512.0]}), true)
	root.add_child(bar)
	var lines: Array = []
	bar.limit_line = true
	bar.limit_changed.connect(func(t: String) -> void: lines.append(t))
	bar.set_value(64.0)
	check(bar._bar.max_value == 512.0 and bar._bar.tooltip_text.contains("Click to type"), "a tool row: the bar spans `slider`, its tooltip says it can be typed")
	_type_into(bar._bar, "3000")
	check(lines.back().contains("above the usual 2048"), "a tool row has its own amber line")
	bar.queue_free()


func test_tool_props() -> void:
	print("UF-1: tool settings and the keys")
	DirAccess.remove_absolute(tmp.path_join("ts.cfg"))
	var ts := ToolSettings.new(tmp.path_join("ts.cfg"), tmp.path_join("none.cfg"))  # never the user's real user://tool_settings.cfg
	var bp := BrushSets.brush(ts, "terrain")
	bp.apply("size", 9999.0)
	check(float(bp.get_value("size")) == 9999.0, "the brush keeps a typed 9999 m")
	var b := Brush.new()
	BrushSets.apply_to(bp, b)
	check(b.radius == 4999.5, "and paints with it")
	bp.apply("size", -3.0)
	check(float(bp.get_value("size")) == 0.01, "a value that cannot exist goes no further than hard_min (from a file; the widget refuses it)")
	bp.apply("size", 2000.0)
	bp.step("size", 1)
	check(float(bp.get_value("size")) == 2048.0, "a key stops at the usual range")
	bp.step("size", 1)
	check(float(bp.get_value("size")) == 2048.0, "and stays there")
	bp.apply("size", 9999.0)
	bp.step("size", 1)
	check(float(bp.get_value("size")) == 9999.0, "from past it, a key never goes further out")
	bp.step("size", -1)
	check(float(bp.get_value("size")) < 9999.0, "a key steps back in")


func test_past_limit_rule() -> void:
	print("UF-1: a value past its range is a warning at its field")
	var d := {"name": "glow", "type": "float", "label": "Glow", "min": 0.0, "max": 50.0}
	var r := SchemaRules.limit_rule("light", d)
	check(r["id"] == "light.glow.past_limit" and r["severity"] == "warning" and r["field"] == "glow", "rule id, severity (never blocks), field")
	var doc: Document = StubProjectLoader.new().make_test_project()
	doc.load_entity("light", "ent_l", "ent_island", {"name": "l", "glow": 80.0, "pos": [0.0, 0.0, 0.0]})
	var hit = r["check"].call(doc, "ent_l")
	check(hit is Dictionary and str(hit["text"]).contains("above the usual 50"), "the text names the value: " + str(hit))
	doc.get_entity("ent_l").props["glow"] = 20.0
	check(r["check"].call(doc, "ent_l") == false, "in range: nothing")


# --- UF-6 ------------------------------------------------------------------------------------------

func loop_of(a: Array) -> PackedVector2Array:
	var out := PackedVector2Array()
	for q: Array in a:
		out.append(Vector2(float(q[0]), float(q[1])))
	return out


func test_overlap_parity() -> void:
	print("UF-6: the fixture both sides read (tools/editor/test_uf.py)")
	var d: Dictionary = JSON.parse_string(FileAccess.get_file_as_string("res://tests/fixtures/overlap/cases.json"))
	for c: Dictionary in d["cases"]:
		var got := not BorderOverlap.pieces(loop_of(c["a"]), loop_of(c["b"])).is_empty()
		check(got == bool(c["overlap"]), "%s: %s" % [c["name"], "overlap" if got else "no overlap"])


func border_points(a: Array) -> Array:
	return a.map(func(q: Array) -> Array: return [float(q[0]), 0.0, float(q[1])])


func border_doc() -> Document:
	var doc: Document = StubProjectLoader.new().make_test_project()
	doc.load_entity("region", "ent_reg", "ent_island", {"name": "reg", "pos": [12288.0, 0.0, -4096.0], "points": border_points([[-500, -500], [1500, -500], [1500, 1500], [-500, 1500]])})
	doc.load_entity("province", "ent_a", "ent_reg", {"name": "a", "label": "A", "pos": [0.0, 0.0, 0.0], "points": border_points([[0, 0], [100, 0], [100, 100], [0, 100]])})
	doc.load_entity("province", "ent_b", "ent_reg", {"name": "b", "label": "B", "pos": [0.0, 0.0, 0.0], "points": border_points([[100, 0], [200, 0], [200, 100], [100, 100]])})
	doc.dirty = false
	return doc


func test_overlap_rule() -> void:
	print("UF-6: the rule and what it marks")
	var doc := border_doc()
	var o := BorderOverlap.of(doc)
	check(o.hits("ent_a").is_empty() and o.all_pieces().is_empty(), "neighbours sharing an edge: nothing")
	doc.set_property("ent_b", "points", border_points([[80, 0], [200, 0], [200, 100], [80, 100]]))
	var h := o.hits("ent_a")
	check(h.size() == 1 and h[0]["other"] == "ent_b" and o.all_pieces().size() == 1, "an edit that makes them overlap is seen at once")
	var r := BorderOverlap.rule("province")
	var hit = r["check"].call(doc, "ent_a")
	check(r["id"] == "province.overlap" and r["severity"] == "error" and hit is Dictionary and str(hit["text"]).contains("Overlaps") and (hit["pos"] as Vector2).distance_to(Vector2(90, 50)) < 1.0,
		"rule province.overlap: error, says with whom, and where: %s" % str(hit))
	doc.set_property("ent_b", "points", border_points([[150, 0], [200, 0], [200, 100], [150, 100]]))
	check(o.hits("ent_a").is_empty() and r["check"].call(doc, "ent_a") == false, "moved apart: gone")
	doc.load_entity("province", "ent_c", "ent_island", {"name": "c", "pos": [0.0, 0.0, 0.0], "points": border_points([[50, 0], [150, 0], [150, 100], [50, 100]])})
	doc.bus.entity_added.emit("ent_c")
	check(o.hits("ent_a").is_empty(), "provinces only count against their own region's (the build's rule)")


# --- UF-7 ------------------------------------------------------------------------------------------

func test_snap_and_trace() -> void:
	print("UF-7: snap and trace")
	var doc := border_doc()
	var v := BorderSnap.find(doc, Vector2(102, 3), 10.0, ["ent_reg"])
	check(v["vertex"] >= 0 and v["w"] == Vector2(100, 0), "a vertex first: %s" % str(v))
	var e := BorderSnap.find(doc, Vector2(200.5, 50), 10.0, ["ent_reg"])
	check(e["id"] == "ent_b" and e["vertex"] == -1 and (e["w"] as Vector2).is_equal_approx(Vector2(200, 50)), "then an edge: %s" % str(e))
	check(BorderSnap.find(doc, Vector2(300, 300), 10.0, ["ent_reg"]).is_empty(), "nothing in reach")
	check(BorderSnap.find(doc, Vector2(102, 3), 10.0, ["ent_reg", "ent_a", "ent_b"]).is_empty(), "exclude")
	var loop := PackedVector2Array([Vector2(0, 0), Vector2(100, 0), Vector2(200, 0), Vector2(200, 100), Vector2(0, 100)])
	var hit := func(i: int) -> Dictionary: return {"w": loop[i], "vertex": i, "edge": -1, "t": 0.0}
	check(BorderSnap.trace(loop, hit.call(0), hit.call(2)) == PackedVector2Array([Vector2(100, 0)]), "the short way round")
	check(BorderSnap.trace(loop, hit.call(2), hit.call(0)) == PackedVector2Array([Vector2(100, 0)]), "the short way, backwards")
	check(BorderSnap.trace(loop, hit.call(0), hit.call(2), true) == PackedVector2Array([Vector2(0, 100), Vector2(200, 100)]), "the long way")
	var on_edge := {"w": Vector2(50, 0), "vertex": -1, "edge": 0, "t": 0.5}
	check(BorderSnap.trace(loop, on_edge, hit.call(2)) == PackedVector2Array([Vector2(100, 0)]), "from a place on an edge")
	check(BorderSnap.trace(loop, hit.call(0), hit.call(1)).is_empty(), "neighbours on the loop: nothing between")


func test_weld() -> void:
	print("UF-7: weld")
	var doc := border_doc()
	doc.set_property("ent_b", "points", border_points([[100.01, 0.005], [200, 0], [200, 100], [100, 40], [100, 100]]))
	for c: Command in BorderSnap.weld_cmds(doc, "ent_b"):
		doc.execute(c)
	var a := Curves.world_points(doc, "ent_a")
	var b := Curves.world_points(doc, "ent_b")
	check(b[0] == Vector2(100, 0), "a point 1 cm off lands exactly on the neighbour's: %s" % str(b[0]))
	check(a.size() == 5 and a.has(Vector2(100, 40)), "a point on the neighbour's edge goes into that edge too: %s" % str(a))
	check(BorderOverlap.of(doc).hits("ent_a").is_empty(), "and that is no overlap")
	var doc2 := border_doc()
	doc2.set_property("ent_a", "points", border_points([[0, 0], [100, 0], [100, 60], [100, 100], [0, 100]]))
	for c: Command in BorderSnap.weld_cmds(doc2, "ent_b"):
		doc2.execute(c)
	check(Curves.world_points(doc2, "ent_b").has(Vector2(100, 60)), "the other way round: a neighbour's point on my edge goes into mine")
	var doc3 := border_doc()
	doc3.set_property("ent_b", "points", border_points([[100, 0], [200, 0], [200, 100], [100, 100]]))
	check(BorderSnap.weld_cmds(doc3, "ent_b").is_empty(), "already sharing: nothing to do")
	doc3.load_entity("province", "ent_o", "ent_reg", {"name": "o", "pos": [37.123, 0.0, 11.457], "points": border_points([[0, 0], [10, 0], [10, 10], [0, 10]])})
	doc3.bus.entity_added.emit("ent_o")
	var q: Array = BorderSnap.local_exact(doc3, "ent_o", Vector2(100, 0), [0.0, 0.0, 0.0])
	var back := Vector2(37.123 + float(q[0]), 11.457 + float(q[2]))
	check(back.distance_to(Vector2(100, 0)) < 0.0002, "another frame: within 0.2 mm of the same world place: %s" % str(back))


func test_close_and_trim() -> void:
	print("UF-7: Close gaps; UF-6: Trim")
	var doc := border_doc()
	doc.set_property("ent_b", "points", border_points([[110, 0], [200, 0], [200, 100], [110, 100]]))
	check(BorderSnap.close_gaps(doc, "ent_b", 32.0) == 2, "the two near points moved")
	var b := Curves.world_points(doc, "ent_b")
	check(b.has(Vector2(100, 0)) and b.has(Vector2(100, 100)), "onto the neighbour: %s" % str(b))
	check(not BorderSnap.trimmed(doc, "ent_b") is PackedVector2Array, "nothing to trim: greyed with the reason: %s" % str(BorderSnap.trimmed(doc, "ent_b")))
	doc.undo(doc.scope_of("ent_b"))
	check(Curves.world_points(doc, "ent_b")[0] == Vector2(110, 0), "one undo step")
	check(BorderSnap.close_gaps(doc, "ent_b", 1.0) == 0, "nothing in reach: 0")
	var d2 := border_doc()
	d2.set_property("ent_b", "points", border_points([[80, 0], [200, 0], [200, 100], [80, 100]]))
	check(BorderSnap.trim(d2, "ent_b"), "an overlap: trimmed")
	check(BorderOverlap.of(d2).hits("ent_b").is_empty(), "and gone")
	check(BorderOverlap.box_of(Curves.world_points(d2, "ent_b")).position.x > 99.9, "the border now starts at the neighbour's")
	d2.undo(d2.scope_of("ent_b"))
	check(not BorderOverlap.of(d2).hits("ent_b").is_empty(), "one undo step")
	var d3 := border_doc()
	d3.set_property("ent_b", "points", border_points([[10, 10], [20, 10], [20, 20], [10, 20]]))
	check(BorderSnap.trimmed(d3, "ent_b") is String, "wholly inside: no shape would stay: a reason")


func test_handles_and_draw() -> void:
	print("UF-7: dragging a point, drawing a border")
	var host := Control.new()
	root.add_child(host)
	var map := MapView.new()
	host.add_child(map)
	var ctx := EditorContext.new()
	ctx.doc = border_doc()
	ctx.selection = Selection.new()
	ctx.selection.bind(ctx.doc)
	ctx.link = GameLink.new()
	ctx.link.enabled = false
	map.setup(ctx.doc, ctx)
	await process_frame
	map.center = Vector2.ZERO
	map.scale_px = 1.0
	var doc := ctx.doc
	var h: ShapeHandles = map.handles
	h._drag_id = "ent_a"
	h.drag_index = 2
	h._grab_shared("ent_a", 2)
	check(h.shared.size() == 1 and h.shared[0][0] == "ent_b", "the corner of A is shared with B: %s" % str(h.shared))
	doc.begin_interaction("drag")
	h.motion(Vector2(120, 130))
	check(Curves.world_points(doc, "ent_b").has(Vector2(120, 130)), "it moves on both borders")
	check(h.shared_note().contains("shared with b"), "the status bar names the neighbour: " + h.shared_note())
	h.finish_drag()
	doc.end_interaction()
	h.release()
	doc.undo(doc.scope_of("ent_a"))
	check(Curves.world_points(doc, "ent_b").has(Vector2(100, 100)), "one undo step for both")
	h._drag_id = "ent_a"
	h.drag_index = 2
	h._grab_shared("ent_a", 2)
	h.force_free = true
	doc.begin_interaction("drag")
	h.motion(Vector2(120, 130))
	doc.end_interaction()
	h.release()
	h.force_free = false
	check(Curves.world_points(doc, "ent_a").has(Vector2(120, 130)) and Curves.world_points(doc, "ent_b").has(Vector2(100, 100)), "Alt: this border's point alone")
	doc.undo(doc.scope_of("ent_a"))
	doc.set_property("ent_b", "points", border_points([[150, 0], [200, 0], [200, 100], [150, 100]]))
	h._drag_id = "ent_b"
	h.drag_index = 0
	h._grab_shared("ent_b", 0)
	doc.begin_interaction("drag")
	h.motion(Vector2(102, 2))
	check(Curves.world_points(doc, "ent_b")[0] == Vector2(100, 0) and h.snap_ring == Vector2(100, 0), "a dragged point snaps onto the neighbour, ring on it")
	h.finish_drag()
	doc.end_interaction()
	h.release()
	var t := DrawCurveTool.new()
	t.kind = "province"
	t.label = "province"
	t.doc = doc
	var click := func(w: Vector2, shift := false) -> void:
		var e := InputEventMouseButton.new()
		e.button_index = MOUSE_BUTTON_LEFT
		e.pressed = true
		e.shift_pressed = shift
		e.position = map.world_to_screen(w)
		t.input(map, e)
	map.scale_px = 1.0
	map.center = Vector2(100, 50)
	doc.set_property("ent_a", "points", border_points([[0, 0], [100, 0], [100, 50], [100, 100], [0, 100]]))
	click.call(Vector2(101, 1))
	click.call(Vector2(101, 99))
	check(t.points == [Vector2(100, 0), Vector2(100, 50), Vector2(100, 100)], "two clicks on a neighbour: the new border follows it, the point between included: %s" % str(t.points))
	t.points.clear()
	t._last_hit = {}
	host.queue_free()
	await process_frame


# --- UF-3 ------------------------------------------------------------------------------------------

func test_game_folder() -> void:
	print("UF-3: the warning")
	check(GameFolderCheck.warning_text({"foreign": [], "changed": [], "missing": []}) == "", "clean: nothing to say")
	check(GameFolderCheck.warning_text({"foreign": ["a", "b"]}).contains("2 files"), "foreign files are counted")
	check(GameFolderCheck.warning_text({"changed": ["a"], "foreign": []}).contains("1 file the editor installed is"), "changed files too")
	check(GameFolderCheck.parse("noise\n{\"state\": \"clean\"}\n")["state"] == "clean" and GameFolderCheck.parse("no json").is_empty(), "the merger's answer")
	check(not GameFolderCheck.allowed(), "a suite never looks at the real game folder")
	var c := GameFolderCheck.new()
	root.add_child(c)
	var ctx := EditorContext.new()
	ctx.messages = Messages.new()
	c.ctx = ctx
	c.cfg_path = tmp.path_join("game_folder.cfg")
	DirAccess.remove_absolute(c.cfg_path)
	var toasts: Array = []
	ctx.messages.posted.connect(func(m: Dictionary) -> void: toasts.append(m))
	var d := {"state": "foreign", "foreign": ["global/mod.bin"], "changed": [], "missing": []}
	c.apply(d)
	check(ctx.messages.problems("game_folder").size() == 1 and toasts.size() == 1, "foreign files: a problem and one toast")
	check(ctx.messages.problems("game_folder")[0]["severity"] == "warning" and str(ctx.messages.problems("game_folder")[0]["action"]["action"]) == "build.show_foreign_files", "a warning (never blocks) with the fix")
	c.keep()
	toasts.clear()
	c.apply(d)
	check(toasts.is_empty() and ctx.messages.problems("game_folder").size() == 1, "kept: no toast, still listed")
	c.apply({"state": "foreign", "foreign": ["global/mod.bin", "global/two.bin"], "changed": [], "missing": []})
	check(toasts.size() == 1, "one new file warns again")
	c.apply({"state": "clean", "foreign": [], "changed": [], "missing": []})
	check(ctx.messages.problems("game_folder").is_empty(), "clean: the problem is gone")
	c.apply({"state": "interrupted", "foreign": [], "changed": [], "missing": []})
	check(str(ctx.messages.problems("game_folder")[0]["text"]).contains("interrupted"), "an interrupted install is its own message")
	check(GameFolderCheck.grouped(["global/a", "global/b", "top.bin"]).size() == 2, "the list groups by top folder")
	# the real merger on a stand-in game folder
	var stand_in := tmp.path_join("game")
	DirAccess.make_dir_recursive_absolute(stand_in.path_join("dropzone/global"))
	var f := FileAccess.open(stand_in.path_join("dropzone/global/other_mod.bin"), FileAccess.WRITE)
	f.store_string("x")
	f.close()
	OS.set_environment("JC3_GAME_ROOT", stand_in)
	var real := GameFolderCheck.parse(c._merger(["check", "--json"]))
	check(str(real.get("state")) == "foreign" and (real.get("foreign", []) as Array).has("global/other_mod.bin"), "modmerge.py check through the editor's call: %s" % str(real))
	var moved := GameFolderCheck.parse(c._merger(["move-unmanaged", "--json"]))
	check(str(moved.get("stamp", "")) != "" and not FileAccess.file_exists(stand_in.path_join("dropzone/global/other_mod.bin")), "Move aside: the file left the mod folder: %s" % str(moved))
	c._merger(["restore-unmanaged", str(moved.get("stamp", ""))])
	check(FileAccess.file_exists(stand_in.path_join("dropzone/global/other_mod.bin")), "Undo: it is back")
	DirAccess.remove_absolute(stand_in.path_join("dropzone/global/other_mod.bin"))
	OS.unset_environment("JC3_GAME_ROOT")
	c.queue_free()


func test_paste_children() -> void:
	print("UF-8: children get new names too")
	var doc: Document = StubProjectLoader.new().make_test_project()
	doc.load_entity("building", "ent_h", "ent_island", {"name": "house", "pos": [10.0, 0.0, 10.0]})
	doc.load_entity("landmark", "ent_h_l", "ent_h", {"name": "house_landmark", "pos": [0.0, 0.0, 0.0]})
	doc.load_entity("group", "ent_g", "ent_h", {"name": "yard", "pos": [0.0, 0.0, 0.0]})
	doc.load_entity("prop", "ent_p1", "ent_g", {"name": "crate", "asset": "a.lod", "pos": [1.0, 0.0, 0.0]})
	doc.load_entity("prop", "ent_p2", "ent_g", {"name": "crate", "asset": "a.lod", "pos": [2.0, 0.0, 0.0]})
	var names_before := {}
	for e: Entity in doc.entities.values():
		names_before[e.id] = str(e.props.get("name", ""))
	Clipboard.copy(doc, ["ent_h"])
	for round_ in 2:
		Clipboard.paste(doc, Vector2(500.0 + 100.0 * round_, 500.0))
	var seen := {}
	var dupes: Array = []
	for e: Entity in doc.entities.values():
		if e.id in ["ent_p1", "ent_p2"]:
			continue  # (the two crates with one name are this fixture's own, from before the paste)
		var nm := str(e.props.get("name", ""))
		if nm != "" and seen.has(nm):
			dupes.append(nm)
		seen[nm] = true
	check(dupes.is_empty(), "two pastes of a house with children: no name twice: %s" % str(dupes))
	check(seen.has("house_landmark_2") and seen.has("house_landmark_3") and seen.has("yard_2") and seen.has("yard_3"), "each child has its own next name: %s" % str(seen.keys()))
	check(seen.has("crate_2") and seen.has("crate_3") and seen.has("crate_4") and seen.has("crate_5"), "two children with one name in the copied set get two names")
	check(names_before.keys().all(func(id: String) -> bool: return str(doc.get_entity(id).props.get("name", "")) == names_before[id]), "the originals keep their names")


## The fields the builder really refuses past their limit refuse at the field too, with the reason, instead of warning and failing the build later.
func test_real_refusals() -> void:
	print("UF-1: what the build refuses, the field refuses")
	var defs := func(rel: String) -> Dictionary:
		var out := {}
		var d: Dictionary = JSON.parse_string(FileAccess.get_file_as_string(Paths.workspace().path_join("tools/editor/schema/" + rel)))
		for x: Dictionary in d["props"]:
			out[x["name"]] = x
		return out
	var island: Dictionary = defs.call("layers/island.json")
	var water: Dictionary = defs.call("kinds/water_area.json")
	for row: Array in [[island["terrain.mesh_budget"], 9000.0, 4000.0], [island["vegetation.near_range"], 2.0, 1.0], [island["vegetation.near_density"], 0.05, 1.0],
			[island["pda.light_elevation"], 90.0, 45.0], [water["waves"], 1.5, 0.5], [water["swell"], 1.5, 0.5]]:
		var d: Dictionary = row[0]
		var n := NumberLimits.note(d, row[1])
		check(n["level"] == "error" and str(n["text"]).contains(str(d["limit"])), "%s = %s: refused, says why: %s" % [d["name"], str(row[1]), str(n["text"])])
		check(NumberLimits.note(d, row[2])["level"] == "", "%s = %s: fine" % [d["name"], str(row[2])])
