class_name Placement
extends RefCounted
## E3 placement rules (no UI): which kinds the palette offers, the props of a new entity (schema defaults + what the builder
## requires), unique names, which layer / parent a world point belongs to, and drawn curves -> `points`.
## The UI (PlaceTool, Palette) calls these and adds the result with one Commands.AddEntity per entity (one undo step each).

const CELL := 4096.0

## Palette sections: [title, [kinds]]. Point kinds are placed by a click; CURVE_KINDS / AREA_KINDS are drawn point by point.
const SECTIONS := [
	["Objects", ["prop", "static", "building", "plant", "light", "bridge", "prefab", "chaos_object"]],  # B1c: bridge = two clicks (BridgeTool); the button shows once schema/kinds/bridge.json exists
	["Scenery", ["decal", "effect", "speaker", "ao_volume", "occluder"]],
	["Curves (draw)", ["road", "rail", "sea_lane", "river", "patrol_path", "air_spline"]],
	["Areas", ["region", "province", "settlement", "water_box", "water_area", "audio_zone", "detail_zone", "pad"]],
	["Gameplay / AI", ["restart_point", "traffic_zone", "road_obstacle", "traffic_rule", "landmark", "group"]],
	["Population", ["parked_vehicle", "parking_lot", "people_spot", "cover_point", "poi"]],  # X1: spawn rules and cover (population_place.py); SP: parking_lot
]
## Entries of the list that are no entity kind of their own: a ready-made form of `kind`, picked and placed like one (user, 2026-12-29: a chaos
## object was only to be had by placing another prop and turning it into one, which left sandbags that no build could destroy).
const ENTRIES := {
	"chaos_object": {"kind": "prop", "label": "Chaos object", "what": "chaos object", "tooltip": "A fuel tank, radar, generator, statue ... whose destruction counts for the settlement it stands in. It comes whole, with the game's own points. "},
}
## UI-6: search words of the kinds (the Assets search and F3 find "car park" -> Parking lot / Parked vehicle, "house" -> Building).
const KEYWORDS := {
	"prop": ["object", "crate", "barrel", "rock", "box", "model"], "static": ["wall", "fence", "ruin", "model"],
	"building": ["house", "home", "shed", "barn", "hut", "tower", "structure"], "plant": ["tree", "bush", "palm", "vegetation"],
	"light": ["lamp", "street light", "lantern"], "bridge": ["span", "crossing"], "decal": ["graffiti", "stain", "marking"],
	"effect": ["fire", "smoke", "particles", "steam"], "speaker": ["sound", "music", "audio"], "ao_volume": ["shadow", "rain"],
	"occluder": ["culling", "hide"], "road": ["street", "highway", "path", "lane"], "rail": ["train", "railway", "tracks"],
	"sea_lane": ["boat", "ship", "ferry"], "river": ["stream", "creek"], "patrol_path": ["guard", "patrol", "route"],
	"air_spline": ["plane", "helicopter", "flight"], "region": ["island border", "area"], "province": ["area", "zone"],
	"settlement": ["town", "village", "base", "outpost"], "water_box": ["lake", "pond", "pool", "water"], "water_area": ["waves", "sea"],
	"audio_zone": ["ambience", "sound"], "detail_zone": ["detail", "quality"], "pad": ["flat", "level", "plaza", "square", "car park"],
	"restart_point": ["spawn", "respawn", "checkpoint", "start"], "traffic_zone": ["cars", "traffic"], "road_obstacle": ["barrier", "block"],
	"traffic_rule": ["traffic", "speed"], "landmark": ["name", "label", "sign"], "group": ["folder", "collection"], "prefab": ["template", "blueprint", "saved", "reuse", "copy"],
	"parked_vehicle": ["car park", "car", "vehicle", "truck", "parked"], "parking_lot": ["car park", "parking", "cars"],
	"chaos_object": ["destroy", "destructible", "explode", "fuel tank", "radar", "generator", "statue", "transformer", "liberate", "chaos points"],
	"people_spot": ["npc", "civilians", "people", "crowd"], "cover_point": ["cover", "combat"], "poi": ["point of interest", "interest", "spot"],
}
const CURVE_KINDS := Curves.CURVE_KINDS
const AREA_KINDS := ["region", "province", "settlement"]  # drawn border loops
## Curves that are always a closed loop (rail: the r6 writer builds loops only) / may be closed by clicking the first point.
const ALWAYS_CLOSED := ["rail", "region", "province", "settlement"]
const CLOSABLE := ["road", "sea_lane"]
## Kinds whose name names game files: a lower-case identifier, unique in the layer (jc3proj.validate).
const FILE_NAMED := ["building", "rail", "road", "sea_lane", "region", "traffic_rule"]
## The prop the model browser fills, per kind (prop/static: the model catalogue; building: catalogue selections; the rest:
## the schema's enum options, which carry the vanilla use counts).
const BROWSER_KEY := {"prop": "asset", "static": "asset", "chaos_object": "asset", "building": "source", "plant": "species", "decal": "texture",
	"effect": "effect", "speaker": "sound", "ao_volume": "preset"}
const MAX_BORDER_EDGE := 200.0  # m: drawn region / province borders are filled in to this spacing (the tool refuses > 256)
const RAIL_GRADE := 0.03  # max rail grade and lowest bed above sea (the island rail: r6_track.py path rail)
const RAIL_MIN_Y := 8.0
const AIR_ALTITUDE := 300.0  # m above the ground for drawn air splines (vanilla low-altitude paths fly at 1,250-1,900 world y)

## What the builder requires beyond the schema defaults (values from the island project and docs/roads.md §6b; `terrain:
## follow` puts every road point on the ground, so a drawn road passes the road rules wherever the ground allows it).
const EXTRA := {
	"prop": {"with": "prefab"},  # SLB: a vanilla prefab (street light) comes whole, a lone model stays alone (objects_place.prefab_nodes)
	"road": {"closed": false, "terrain": "follow", "preset": "Asphalt 2 Lanes", "shoulder": 8.0},
	"rail": {"half_width": 5.0, "shoulder": 14.0, "corridor": {"half": 6.0, "clear": 14.0}, "no_events": true},
	"sea_lane": {"closed": false},
	"traffic_rule": {"vehicle_tags": "ambient,ground,car,liberated,-highend"},  # a vanilla rule's tags (civilian cars)
	"audio_zone": {"radius": 50.0},
	"detail_zone": {"radius": 100.0},
	"water_area": {"radius": 200.0, "waves": 0.2},  # the build needs waves and / or swell: a calm area (vanilla shallows 0.21)
}

## UI-6: what is chosen before a curve is drawn (the type of road, the ground under a rail, the lane size): schema props of the kind,
## shown as the tool's "New <kind>" section and kept as tool settings, so the next road is drawn the same way.
const DRAW_CHOICES := {
	"road": ["preset", "terrain", "direction"],
	"rail": ["ground_material"],
	"sea_lane": ["size"],
	"river": ["width", "depth"],
	"patrol_path": ["width", "civilian"],
}


## The defs of the kind's DRAW_CHOICES, their defaults as a new one gets them (EXTRA over the schema's).
static func draw_choice_defs(kind: String) -> Array:
	var out: Array = []
	for n: String in DRAW_CHOICES.get(kind, []):
		var d := Schemas.prop_def(kind, n)
		if d.is_empty():
			continue
		d = d.duplicate(true)
		d.erase("optional")
		if EXTRA.get(kind, {}).has(n):
			d["default"] = EXTRA[kind][n]
		out.append(d)
	return out


static func is_drawn(kind: String) -> bool:
	return kind in CURVE_KINDS or kind in AREA_KINDS


## Zones (audio, detail, wave area) are placed as a circle by a click or drawn as a polygon outline (DrawCurveTool.polygon).
static func has_polygon_mode(kind: String) -> bool:
	return kind in Curves.ZONE_KINDS


static func kind_available(kind: String) -> bool:
	return Schemas.kinds().has(kind_of(kind)) and (kind != "chaos_object" or not ModelCatalog.entries(kind).is_empty())


## The entity kind an entry of the list places (itself, but for ENTRIES).
static func kind_of(entry: String) -> String:
	return str(ENTRIES[entry]["kind"]) if ENTRIES.has(entry) else entry


## The entry's name and first tooltip sentence in the list, the Add menu and the search.
static func entry_label(entry: String) -> String:
	return str(ENTRIES[entry]["label"]) if ENTRIES.has(entry) else Schemas.kind_label(entry)


static func entry_tooltip(entry: String) -> String:
	return str(ENTRIES[entry]["tooltip"]) if ENTRIES.has(entry) else str(Schemas.kinds().get(entry, {}).get("tooltip", ""))


# --- layers -------------------------------------------------------------------------------------

## [nx, nz] LOD 12 cells of a layer (terrain.cells, nested or dotted; [1, 1] when absent).
static func layer_cells(doc: Document, layer: String) -> Vector2:
	var e: Entity = doc.get_entity(layer)
	if e == null:
		return Vector2(1, 1)
	var c = e.props.get("terrain.cells")
	if c == null and e.props.get("terrain") is Dictionary:
		c = e.props["terrain"].get("cells")
	if c is Array and c.size() == 2:
		return Vector2(maxf(1.0, float(c[0])), maxf(1.0, float(c[1])))
	return Vector2(1, 1)


static func is_island(doc: Document, layer: String) -> bool:
	var e: Entity = doc.get_entity(layer)
	return e != null and e.kind == "layer" and str(e.props.get("kind", "island")) == "island"


## An island layer the build makes (kind island, not switched off): the live feeds work on these.
static func is_live_island(doc: Document, layer: String) -> bool:
	return is_island(doc, layer) and bool(doc.get_entity(layer).props.get("enabled", true))


## The first of them ("" = none).
static func live_island(doc: Document) -> String:
	for lid: String in doc.ids_of_kind("layer"):
		if is_live_island(doc, lid):
			return lid
	return ""


## World rectangle (X/Z) an island layer covers.
static func layer_rect(doc: Document, layer: String) -> Rect2:
	return Rect2(Document.xz(doc.get_entity(layer).props.get("origin", [0, 0])), layer_cells(doc, layer) * CELL)


## The island layer a new entity at world point w belongs to: the one whose cells hold w, else the selection's layer, else the
## first island layer ("" when the project has none).
static func layer_at(doc: Document, w: Vector2, selected: String = "") -> String:
	var first := ""
	for l: String in doc.ids_of_kind("layer"):
		if not is_island(doc, l):
			continue
		if first == "":
			first = l
		if layer_rect(doc, l).has_point(w):
			return l
	var sl := doc.layer_of(selected) if selected != "" else ""
	if sl != "" and is_island(doc, sl):
		return sl
	return first


## Kinds a selected group takes as children (a new one is placed into the group: parent_for).
const GROUP_CHILD_KINDS := ["prop", "static", "plant", "light", "decal", "effect", "speaker", "ao_volume", "occluder", "group"]


## Parent for a new entity: the layer, except province (its region: the one under w or the selected region), landmark (the
## selected building) and, with a group selected, that group (GROUP_CHILD_KINDS). "" = cannot be placed here (the reason via why()):
## only outside every island layer. R3 (plan §R3.1 "edit freely"): a province without a region in the layer, a landmark without its
## building and an audio zone in a layer without terrain audio auto are PLACED (under the layer) and marked by their validator rules
## (province.needs_region, landmark.needs_building, audio_zone.needs_terrain_audio), with the fixes in the map callout.
static func parent_for(doc: Document, kind: String, w: Vector2, selected: String = "") -> String:
	var layer := layer_at(doc, w, selected)
	if kind == "province":
		var sel_e: Entity = doc.get_entity(selected)
		if sel_e != null and sel_e.kind == "region":
			return selected
		if sel_e != null and sel_e.kind == "province":
			return sel_e.parent
		var regs := doc.ids_of_kind("region").filter(func(r: String) -> bool: return doc.layer_of(r) == layer)
		for r: String in regs:  # R3-f: the region whose border holds the province (a region without points covers its layer)
			var loop := Curves.world_points(doc, r)
			if loop.size() < 3 or Geometry2D.is_point_in_polygon(w, loop):
				return r
		return regs[0] if not regs.is_empty() else layer  # (outside every region: the first one; the builder marks it)
	if kind == "landmark":
		var b: Entity = doc.get_entity(selected)
		return selected if b != null and b.kind == "building" else layer  # (else marked: landmark.needs_building)
	var sg: Entity = doc.get_entity(selected)  # GRP: with a group selected, point kinds are placed INTO it (the layer is the fallback)
	if sg != null and sg.kind == "group" and kind in GROUP_CHILD_KINDS and doc.layer_of(selected) == layer:
		return selected
	return layer


## Why parent_for found no parent: the only case left is a point outside every island layer (R3: meaning rules mark, never refuse).
static func why(_kind: String) -> String:
	return "the project has no island layer: add one first (Add › Island layer)"


# --- names --------------------------------------------------------------------------------------

## Lower-case identifier from free text (model stem, kind).
static func ident(s: String) -> String:
	var out := ""
	for ch in s.to_lower():
		out += ch if (ch >= "a" and ch <= "z") or (ch >= "0" and ch <= "9") else "_"
	while out.find("__") >= 0:
		out = out.replace("__", "_")
	out = out.strip_edges().trim_prefix("_").trim_suffix("_")
	return out if out != "" else "entity"


## `base`, else base_2, base_3 ... : unused by any entity of the layer (the builder's rule for file-named kinds; kept for all).
static func unique_name(doc: Document, layer: String, base: String) -> String:
	var used := {}
	for e: Entity in doc.entities.values():
		if e.kind != "layer" and (layer == "" or doc.layer_of(e.id) == layer):
			used[str(e.props.get("name", ""))] = true
	if not used.has(base):
		return base
	var i := 2
	while used.has("%s_%d" % [base, i]):
		i += 1
	return "%s_%d" % [base, i]


## Name stem of a new entity: the model / preset's stem when the browser chose one, else the kind.
static func name_base(kind: String, preset: Dictionary) -> String:
	var key: String = BROWSER_KEY.get(kind, "")
	if preset.has("_name"):
		return ident(str(preset["_name"]))
	if key != "" and preset.get(key) is String and preset[key] != "":
		var stem: String = str(preset[key]).get_file()
		return ident(stem.get_basename() if stem.find(".") >= 0 else stem)
	if kind == "region":
		return "Region_Ed"
	if kind == "prefab" and preset.get("prefab") is String:  # S3D-F: a copy is named after its prefab
		return ident(str(preset["prefab"]))
	return ident(kind)


# --- props ----------------------------------------------------------------------------------------

## JSON-shaped value (the project files keep plain arrays; the property window reads both).
static func plain(v):
	if v is Vector2:
		return [v.x, v.y]
	if v is Vector3:
		return [v.x, v.y, v.z]
	if v is Color:
		return [v.r, v.g, v.b]
	if v is Array or v is Dictionary:
		return v.duplicate(true)
	return v


## Props of a new entity (common fields + kind props, file order): name, pos, yaw, then every required schema prop with its
## default (schema, else the most used vanilla value), then EXTRA and the browser's preset (keys starting with "_" are hints,
## not props). Optional props stay absent (the builder's default), exactly as a property window leaves them.
static func new_props(doc: Document, kind: String, layer: String, local_pos: Vector3, preset: Dictionary = {}) -> Dictionary:
	var props := {}
	var base := name_base(kind, preset)
	if kind == "landmark" and doc.has_entity(str(preset.get("of", ""))):  # as the island's: <building>_landmark
		base = ident(str(doc.get_prop(preset["of"], "name"))) + "_landmark"
	props["name"] = unique_name(doc, layer, base)
	props["pos"] = [snappedf(local_pos.x, 0.01), snappedf(local_pos.y, 0.01), snappedf(local_pos.z, 0.01)]
	props["yaw"] = 0
	for d: Dictionary in Schemas.kinds().get(kind, {}).get("props", []):
		if d.get("optional", false) or d.get("readonly", false) or not d.has("default") or d["default"] == null:
			continue
		props[d["name"]] = plain(Schemas.default_value(d))
	for k in EXTRA.get(kind, {}):
		props[k] = plain(EXTRA[kind][k])
	if kind == "region":
		var n := str(props["name"]).trim_prefix("Region_")
		props["label"] = "Region " + n
		props["province"] = "Province_" + n
		props["province_label"] = "Province " + n
	elif kind == "province" or kind == "settlement":
		props["label"] = str(props["name"]).capitalize()
	for k in preset:
		if not str(k).begins_with("_"):
			props[k] = plain(preset[k])
	# a model without a vanilla template nor its own _col.pfxc needs a generated hull (objects_place.py)
	if kind == "prop" and preset.get("_col", true) == false and int(preset.get("_n", 0)) == 0 and not props.has("collision"):
		props["collision"] = "hull"
	return props


## World y of a new entity's ground / surface (NAN height = no build yet: sea level).
static func world_y(h: float) -> float:
	return HeightField.SEA + (h if not is_nan(h) else 0.0)


## Local pos of a point entity at world X/Z w under parent: ground kinds keep y = 0 (height above the ground); kinds whose y is
## a world height (water box surface, traffic zone, road obstacle) get the ground's world height.
static func local_pos(doc: Document, kind: String, parent: String, w: Vector2, h: float) -> Vector3:
	var p: Array = doc.world_xf(parent) if parent != "" else [Vector2.ZERO, 0.0]
	var l := Document.rot(w - p[0], -p[1])
	var y := 0.0
	if kind in ["water_box", "traffic_zone", "road_obstacle"]:
		y = world_y(h)
	if kind == "landmark" and parent != "" and doc.get_entity(parent).kind == "building":
		return Vector3.ZERO  # on its building (a landmark without one stays where it was clicked)
	return Vector3(l.x, y, l.y)


## Is the drawn curve a closed loop (rail / region / province always; road / sea lane when the user closed it)?
static func closed_for(kind: String, user_closed: bool) -> bool:
	return kind in ALWAYS_CLOSED or kind in Curves.ZONE_KINDS or (kind in CLOSABLE and user_closed)


## Minimum clicked points of a curve / loop.
static func min_points(kind: String, closed: bool) -> int:
	if kind == "air_spline" or kind == "province":
		return 4
	return 3 if closed else 2  # (a drawn zone outline is closed: 3)


## Fills in border points so no edge is longer than MAX_BORDER_EDGE (region / province borders; closed loop).
static func densify_loop(pts: Array) -> Array:
	var out: Array = []
	for i in pts.size():
		var a: Vector2 = pts[i]
		var b: Vector2 = pts[(i + 1) % pts.size()]
		out.append(a)
		var n := int(ceil(a.distance_to(b) / MAX_BORDER_EDGE))
		for k in range(1, n):
			out.append(a.lerp(b, float(k) / n))
	return out


## World heights for the curve points: road / patrol path on the ground, rail on the ground smoothed along the loop, at least
## RAIL_MIN_Y above sea and no steeper than RAIL_GRADE (the build cuts / fills the bed to it), sea lane at sea level, river at the ground + 0.5 m, air spline AIR_ALTITUDE above.
static func curve_heights(kind: String, world_pts: Array, heights: Array, closed: bool) -> Array:
	var ys: Array = []
	for i in world_pts.size():
		var h: float = heights[i] if i < heights.size() else NAN
		match kind:
			"sea_lane":
				ys.append(HeightField.SEA)
			"river":
				ys.append(world_y(h) + 0.5)
			"air_spline":
				ys.append(world_y(maxf(0.0, h if not is_nan(h) else 0.0)) + AIR_ALTITUDE)
			_:
				ys.append(world_y(h))
	if kind == "rail" and ys.size() >= 3:
		var sm: Array = []
		var n := ys.size()
		for i in n:
			var acc := 0.0
			var cnt := 0
			for k in range(-2, 3):
				var j := i + k
				if closed:
					j = posmod(j, n)
				elif j < 0 or j >= n:
					continue
				acc += float(ys[j])
				cnt += 1
			sm.append(acc / cnt)
		ys = grade_limited(world_pts, sm, RAIL_GRADE, closed)
		var low: float = ys.min()
		if low < HeightField.SEA + RAIL_MIN_Y:  # lift the whole loop (keeps its grades)
			ys = ys.map(func(v): return float(v) + HeightField.SEA + RAIL_MIN_Y - low)
	return ys


## Heights no steeper than max_grade (m per m) between neighbouring points (a loop includes the last -> first edge): every
## too steep edge moves both ends half way towards each other, repeated until none is left (converges: each pass shrinks the
## worst excess; the mean height stays).
static func grade_limited(pts: Array, ys: Array, max_grade: float, closed: bool) -> Array:
	var y: Array = ys.duplicate()
	var n := y.size()
	var edges := n if closed else n - 1
	for _pass in 2000:
		var worst := 0.0
		for i in edges:
			var j := (i + 1) % n
			var lim := (pts[i] as Vector2).distance_to(pts[j]) * max_grade
			var dy := float(y[j]) - float(y[i])
			var ex := absf(dy) - lim
			if ex > 0.0:
				var s := signf(dy) * ex * 0.5
				y[i] = float(y[i]) + s
				y[j] = float(y[j]) - s
				worst = maxf(worst, ex)
		if worst < 1e-5:
			break
	return y


## Total length (m) of a polyline of world X/Z points.
static func length_of(pts: Array, closed: bool) -> float:
	var s := 0.0
	for i in range(1, pts.size()):
		s += (pts[i] as Vector2).distance_to(pts[i - 1])
	if closed and pts.size() > 2:
		s += (pts[0] as Vector2).distance_to(pts[pts.size() - 1])
	return s


## Road / rail / sea lane `segments` (CRoadObjects / graph edges): ~ one per 300 m; a loop at least 3, never more than points.
static func segments_for(pts: Array, closed: bool) -> int:
	var n := pts.size()
	var k := int(ceil(length_of(pts, closed) / 300.0))
	if closed:
		return clampi(maxi(k, 3), 3, maxi(3, n))
	return clampi(k, 1, maxi(1, n - 1))


## Props of a drawn curve / loop: the point-kind props (pos = [0, 0, 0] in the parent's frame) plus `points` [x, y, z] in that
## frame (y = world height, region / province: 0), `closed` for roads / sea lanes, `segments` where the kind has them.
static func curve_props(doc: Document, kind: String, parent: String, world_pts: Array, heights: Array, user_closed: bool,
		preset: Dictionary = {}) -> Dictionary:
	var closed := closed_for(kind, user_closed)
	var pts2: Array = world_pts.duplicate()
	if kind in AREA_KINDS:
		pts2 = densify_loop(pts2)
	var layer := doc.layer_of(parent) if parent != "" else ""
	var props := new_props(doc, kind, layer, Vector3.ZERO, preset)
	var xf: Array = doc.world_xf(parent) if parent != "" else [Vector2.ZERO, 0.0]
	var is_zone := kind in Curves.ZONE_KINDS  # a drawn zone outline: shape "polygon", corners in the parent's frame (y unused)
	var ys: Array = [] if kind in AREA_KINDS or is_zone else curve_heights(kind, world_pts, heights, closed)
	var pts: Array = []
	for i in pts2.size():
		var l := Document.rot((pts2[i] as Vector2) - xf[0], -xf[1])
		var y := 0.0 if ys.is_empty() else snappedf(float(ys[i]), 0.001)
		pts.append([snappedf(l.x, 0.001), y, snappedf(l.y, 0.001)])
	props["points"] = pts
	if is_zone:
		props["shape"] = "polygon"
		props.erase("radius")
		props.erase("size")
	if kind in CLOSABLE:
		props["closed"] = closed
	if kind in ["road", "rail", "sea_lane"]:
		props["segments"] = segments_for(world_pts, closed)
	return props


# --- PF: placement feel --------------------------------------------------------------------------

const ROAD_SNAP_M := 25.0  ## PF: a road obstacle snaps to a road this close
const OBSTACLE_NODE_M := 5.0  ## PF: kept this far from an edge's ends (traffic ignores an obstacle within 3 m of a graph node)
const TILT_KINDS := ["prop", "static", "light", "group"]  ## kinds whose frame may tilt (common.json tilt / roll)


## A road obstacle's place: the nearest point of a road within max_m, on an edge but never within OBSTACLE_NODE_M of its ends
## (mid-edge: a graph node there would make the AI ignore it), at the road's height, turned along it.
## {road, pos: Vector2, y: float (world height, NAN when the road has none), yaw, dist} or {} (no road near).
static func snap_to_road(doc: Document, w: Vector2, max_m: float = ROAD_SNAP_M) -> Dictionary:
	var best := {}
	var bd := max_m
	for id: String in doc.entities:
		if doc.get_entity(id).kind != "road" or not Curves.is_curve(doc, id):
			continue
		var c := AlongCurve.curve_of(doc, id)
		var path := Array(c["pts"])
		var hs: Array = c["heights"].duplicate()
		if c["closed"] and path.size() >= 3:
			path.append(path[0])
			if not hs.is_empty():
				hs.append(hs[0])
		for i in range(path.size() - 1):
			var a: Vector2 = path[i]
			var b: Vector2 = path[i + 1]
			var l := a.distance_to(b)
			if l <= 0.0:
				continue
			var q := Geometry2D.get_closest_point_to_segment(w, a, b)
			var d := q.distance_to(w)
			if d >= bd:
				continue
			bd = d
			var keep := minf(OBSTACLE_NODE_M / l, 0.5)
			var t := clampf(a.distance_to(q) / l, keep, 1.0 - keep)
			best = {"road": id, "pos": a.lerp(b, t), "y": lerpf(float(hs[i]), float(hs[i + 1]), t) if hs.size() == path.size() else NAN,
				"yaw": AlongCurve.yaw_of(b - a), "dist": d}
	return best


## Tilt and roll (degrees, common.json: tilt raises the local +X end, roll turns +Y towards +Z) that lay something facing
## world yaw `yaw` onto the ground's slope at w. ground(w) -> height above sea (NAN = unknown: flat). Vector2(tilt, roll).
static func slope_tilt(ground: Callable, w: Vector2, yaw: float, step: float = 1.5) -> Vector2:
	var lx := Document.rot(Vector2(1, 0), yaw)
	var lz := Document.rot(Vector2(0, 1), yaw)
	var hx1 := float(ground.call(w + lx * step))
	var hx0 := float(ground.call(w - lx * step))
	var hz1 := float(ground.call(w + lz * step))
	var hz0 := float(ground.call(w - lz * step))
	if is_nan(hx1) or is_nan(hx0) or is_nan(hz1) or is_nan(hz0):
		return Vector2.ZERO
	var tilt := rad_to_deg(atan((hx1 - hx0) / (2.0 * step)))
	var roll := -rad_to_deg(atan((hz1 - hz0) / (2.0 * step)))
	return Vector2(snappedf(tilt, 0.1), snappedf(roll, 0.1))
