class_name ClimateZones
extends RefCounted
## The climate zones of an Earth layer (tools/re/earth_climate.py, docs/work-plans/europe-biomes.md): the order and colours the map overlay, its legend
## and the Inspector's zone table share, and where a project's zone raster lives. COLOURS must match earth_climate.COLOURS (the overlay picture's palette).

const ZONES: Array[String] = ["mediterranean", "temperate", "continental", "boreal", "arctic", "tundra", "steppe", "desert"]
const LABELS := {
	"mediterranean": "Mediterranean", "temperate": "Temperate", "continental": "Continental", "boreal": "Boreal",
	"arctic": "Arctic winter", "tundra": "Tundra and high mountain", "steppe": "Steppe", "desert": "Desert",
}
const COLOURS := {
	"mediterranean": Color8(214, 160, 60), "temperate": Color8(70, 165, 70), "continental": Color8(150, 195, 90), "boreal": Color8(30, 95, 75),
	"arctic": Color8(225, 240, 255), "tundra": Color8(150, 135, 150), "steppe": Color8(210, 200, 110), "desert": Color8(240, 215, 150),
}


## The layer's `terrain.climate` table ({} = the layer has none). Layers keep their rows flat ("terrain.climate") or nested, like the other terrain rows.
static func table_of(e: Entity) -> Dictionary:
	if e == null:
		return {}
	var c = e.props.get("terrain.climate")
	if c == null and e.props.get("terrain") is Dictionary:
		c = (e.props["terrain"] as Dictionary).get("climate")
	return c if c is Dictionary else {}


## The absolute folder of the first climate raster in the project ("" = no layer has one). `raster` is relative to the workspace.
static func folder_of(doc: Document) -> String:
	if doc == null:
		return ""
	for id: String in doc.ids_of_kind("layer"):
		var raster := str(table_of(doc.get_entity(id)).get("raster", ""))
		if raster != "":
			return raster if raster.is_absolute_path() else Paths.workspace().path_join(raster)
	return ""


## The nearest zone to a colour of the overlay picture: its most common zone there, for the status line.
static func zone_of_colour(c: Color) -> String:
	var best := ""
	var best_d := INF
	for z: String in ZONES:
		var k: Color = COLOURS[z]
		var d := (Vector3(c.r, c.g, c.b) - Vector3(k.r, k.g, k.b)).length_squared()
		if d < best_d:
			best_d = d
			best = z
	return best


static func legend_rows() -> Array:
	var rows: Array = [["## Climate zones"]]
	for z: String in ZONES:
		rows.append([str(LABELS[z]), COLOURS[z]])
	return rows
