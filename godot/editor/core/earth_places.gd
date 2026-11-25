class_name EarthPlaces
extends RefCounted
## W5 item 2: the place index of a project with its own world, so "Paris" finds Paris instead of an X / Z. The rows are the generated Earth data's regions,
## countries (provinces) and cities with their names in every language the data carries (build/earth/<profile>/places.json, made by
## `earth_import.py --places` from regions.json and capitals.json; the editor makes it when it is missing or older than its sources). Rows are in WORLD X / Z.
## The Find search (FinderPanel) lists the matches under "Places"; a click moves the map there. Plain data (core rule 1.1).

const VERSION := 2  ## the index file's version (tools/editor/earth_import.py PLACES_VERSION); another one is rebuilt
const CITY := "city"
const KIND_LABELS := {"city": "city", "province": "country", "region": "region"}
const KIND_RANK := {"city": 0, "province": 1, "region": 2}

static var _tried := {}  ## places.json paths already (re)built this session: one attempt each

var rows: Array = []  ## [{kind, id, name, names, x, z, bbox: Rect2, iso, parent, hay}]
var profile := ""
var path := ""


static func earth_root() -> String:
	return OS.get_environment("JC3_EARTH_ROOT") if OS.has_environment("JC3_EARTH_ROOT") else Paths.workspace().path_join("build/earth")


## The index of the document's world: empty for the vanilla world and for a world no generated data was made for.
static func for_doc(doc: Document, build_missing := true) -> EarthPlaces:
	var wb := WorldBounds.of_doc(doc)
	return EarthPlaces.new() if wb.is_vanilla() else for_world(wb.rect, build_missing)


static func for_world(world: Rect2, build_missing := true) -> EarthPlaces:
	var root := earth_root()
	var d := DirAccess.open(root)
	if d == null:
		return EarthPlaces.new()
	var dirs: Array = Array(d.get_directories())
	dirs.sort()
	for name: String in dirs:
		var dir := root.path_join(name)
		var has_source := FileAccess.file_exists(dir.path_join("regions.json")) or FileAccess.file_exists(dir.path_join("capitals.json"))
		if not has_source:
			continue
		var file := dir.path_join("places.json")
		if build_missing and (not FileAccess.file_exists(file) or is_stale(dir)) and not _tried.has(file):
			_tried[file] = true
			EarthImport.run(["--places", "--profile", name])
		if not FileAccess.file_exists(file):
			continue
		var p := parse(FileAccess.get_file_as_string(file), world)
		if p != null:
			p.profile = name
			p.path = file
			return p
	return EarthPlaces.new()


## True when places.json is not made from the sources as they are now (size or time of regions.json / capitals.json differ).
static func is_stale(dir: String) -> bool:
	var doc = JSON.parse_string(FileAccess.get_file_as_string(dir.path_join("places.json")))
	if not (doc is Dictionary) or int(doc.get("version", 0)) != VERSION:
		return true
	var stamps: Dictionary = doc.get("stamps", {})
	for key: String in ["regions", "capitals"]:
		var f := dir.path_join(key + ".json")
		var have := FileAccess.file_exists(f)
		if have != stamps.has(key):
			return true
		if have:
			var st: Array = stamps[key]
			var fa := FileAccess.open(f, FileAccess.READ)
			var size := fa.get_length() if fa != null else -1
			if int(st[0]) != size or absi(int(st[1]) - int(FileAccess.get_modified_time(f))) > 2:
				return true
	return false


## The index of places.json text for a world (null when the file is another window's or unreadable).
static func parse(text: String, world: Rect2) -> EarthPlaces:
	var doc = JSON.parse_string(text)
	if not (doc is Dictionary) or doc.get("format") != "earth-places":
		return null
	var w = doc.get("window")
	if not (w is Dictionary) or not (w.get("origin") is Array) or (w["origin"] as Array).size() < 2:
		return null
	if not is_equal_approx(float(w.get("size", 0)), world.size.x) or not Vector2(float(w["origin"][0]), float(w["origin"][1])).is_equal_approx(world.position):
		return null
	var out := EarthPlaces.new()
	for r: Dictionary in doc.get("places", []):
		var b: Array = r.get("bbox", [r["x"], r["z"], r["x"], r["z"]])
		var hay: Array = [fold(str(r["name"]))]
		for lang: String in r.get("names", {}):
			var n := fold(str(r["names"][lang]))
			if not hay.has(n):
				hay.append(n)
		if str(r.get("iso", "")) != "":
			hay.append(fold(str(r["iso"])))
		out.rows.append({"kind": str(r["kind"]), "id": str(r["id"]), "name": str(r["name"]), "names": r.get("names", {}), "x": float(r["x"]), "z": float(r["z"]),
			"bbox": Rect2(Vector2(float(b[0]), float(b[1])), Vector2(float(b[2]) - float(b[0]), float(b[3]) - float(b[1]))), "iso": str(r.get("iso", "")),
			"parent": str(r.get("parent", "")), "hay": hay})
	return out


## Lower case without accents, so "Zurich" finds "Zürich" and "Malaga" "Málaga" (the data has 11 languages; the Cyrillic, Japanese and Arabic names match as typed).
static func fold(s: String) -> String:
	var t := s.to_lower()
	for pair: Array in [["ß", "ss"], ["æ", "ae"], ["œ", "oe"], ["ø", "o"], ["ł", "l"], ["đ", "d"], ["ð", "d"], ["þ", "th"], ["ı", "i"]]:
		t = t.replace(pair[0], pair[1])
	return TextServerManager.get_primary_interface().strip_diacritics(t) if TextServerManager.get_primary_interface() != null else t


func is_empty() -> bool:
	return rows.is_empty()


## What to say when a search found nothing: what the index holds and what to try (an empty panel says nothing). `with_places`: the search also looks at places.
func empty_hint(text: String, with_places := true) -> String:
	if not with_places or rows.is_empty():
		return "Nothing called '%s'. You can find kinds, tools, models, your own objects and vanilla objects near the view." % text
	var n := {"city": 0, "province": 0, "region": 0}
	for r: Dictionary in rows:
		n[r["kind"]] = int(n.get(r["kind"], 0)) + 1
	return "Nothing called '%s'. Places you can find: %d countries, %d regions and %d cities of the Earth data, by their name in any language (try Iceland, Switzerland, Berlin). Other cities are not in the data yet." % [
		text, int(n["province"]), int(n["region"]), int(n["city"])]


## The places matching `text` (every word must occur in the name or in one of its translations), best first: an exact name, then a name that starts with the
## text, then a name that contains it, then a translation; a city before a country before a region. At most `limit` rows.
func search(text: String, limit := 12) -> Array:
	var words: PackedStringArray = fold(text).split(" ", false)
	if words.is_empty():
		return []
	var q := " ".join(words)
	var scored: Array = []
	for r: Dictionary in rows:
		var ok := true
		for w: String in words:
			var found := false
			for h: String in r["hay"]:
				if h.contains(w):
					found = true
					break
			if not found:
				ok = false
				break
		if not ok:
			continue
		var tier := 6  ## 0 the name is the text, 1 a translation is, 2 / 3 the name / a translation starts with it, 4 / 5 contains it
		for i in (r["hay"] as Array).size():
			var h: String = r["hay"][i]
			var t := 0 if h == q else 2 if h.begins_with(q) else 4 if h.contains(q) else 6
			if t < 6:
				t += 1 if i > 0 else 0
			tier = mini(tier, t)
		scored.append([tier, KIND_RANK.get(r["kind"], 3), r])
	scored.sort_custom(func(a: Array, b: Array) -> bool:
		if a[0] != b[0]:
			return a[0] < b[0]
		if a[1] != b[1]:
			return a[1] < b[1]
		return str((a[2] as Dictionary)["name"]) < str((b[2] as Dictionary)["name"]))
	var out: Array = []
	for s: Array in scored:
		out.append(s[2])
		if out.size() >= limit:
			break
	return out


## The rectangle to show for a place (a city's neighbourhood, a country's whole outline), at least 800 m across.
static func view_rect(r: Dictionary) -> Rect2:
	var b: Rect2 = r["bbox"]
	var c := b.get_center()
	var size := Vector2(maxf(b.size.x, 800.0), maxf(b.size.y, 800.0))
	return Rect2(c - size * 0.5, size)


## "city in France", "country in Western Europe", "region": the second line of a result.
static func describe(r: Dictionary) -> String:
	var k: String = KIND_LABELS.get(r["kind"], r["kind"])
	if r["kind"] == "city" and str(r["iso"]) != "":
		return k + " (" + str(r["iso"]) + ")"
	if str(r["parent"]) != "":
		return "%s in %s" % [k, r["parent"]]
	return k


## "X -5455, Z 1097", "-5455 1097", "x:-5455 z:1097" or "-5455,1097" as a world point; null when the text is not two numbers.
static func parse_xz(text: String):
	var rx := RegEx.create_from_string("^\\s*(?:x\\s*[:=]?\\s*)?(-?\\d+(?:\\.\\d+)?)\\s*[,; ]\\s*(?:z\\s*[:=]?\\s*)?(-?\\d+(?:\\.\\d+)?)\\s*$")
	var m := rx.search(text.to_lower())
	if m == null:
		return null
	return Vector2(float(m.get_string(1)), float(m.get_string(2)))
