class_name GroundColours
extends RefCounted
## S3D-V: the 3D view's ground colour at a point, an APPROXIMATION of the game's terrain materials (the view says so): sea bed under
## water, sand at the waterline, grass / scrub / forest green by height, rock on steep slopes, snow high up. An Earth layer's climate
## zone (ClimateZones) tints the green: boreal darker, steppe / desert dry. Pure, static (tests/run_s3dv_tests.gd).

const SEA := 1024.0
const BED := Color(0.32, 0.36, 0.33)
const SAND := Color(0.76, 0.70, 0.52)
const GRASS := Color(0.40, 0.53, 0.25)
const FOREST := Color(0.27, 0.41, 0.19)
const HIGH := Color(0.47, 0.47, 0.36)  ## alpine meadow / scrub
const ROCK := Color(0.47, 0.44, 0.40)
const SNOW := Color(0.92, 0.93, 0.95)
const ZONE_TINT := {"mediterranean": Color(0.52, 0.52, 0.30), "temperate": GRASS, "continental": Color(0.40, 0.48, 0.24),
	"boreal": Color(0.20, 0.32, 0.20), "arctic": Color(0.62, 0.64, 0.60), "tundra": Color(0.50, 0.50, 0.38),
	"steppe": Color(0.62, 0.58, 0.38), "desert": Color(0.80, 0.68, 0.46)}
## The rest of the 3D view's world (scene colours, not UI: the UI's come from EditorTheme tokens).
const SKY := Color(0.62, 0.74, 0.86)
const AMBIENT := Color(0.55, 0.6, 0.68)
const FOG := Color(0.66, 0.76, 0.86)
const WATER := Color(0.12, 0.32, 0.44, 0.86)
const ROAD := Color(0.18, 0.18, 0.19)
const RAIL := Color(0.33, 0.27, 0.22)
const BUILDING := Color(0.75, 0.72, 0.66)  ## boxes of buildings / landmarks / statics without a preview model
const PROP := Color(0.85, 0.62, 0.30)  ## boxes of everything else
const SAND_ABOVE := 3.0  ## m above sea level that are beach
const SNOW_ABOVE := 1400.0  ## m above sea level where snow starts (blends in over 200 m)
const ROCK_SLOPE := 0.72  ## normal.y below this = rock (about 44 degrees), blended over 0.12


## y = world height (sea 1024), up = the normal's y (1 flat, 0 vertical), zone = a climate zone id ("" = none).
static func colour(y: float, up: float, zone: String = "") -> Color:
	var h := y - SEA
	if h < -0.5:
		return BED.lerp(SAND, clampf(1.0 + h / 6.0, 0.0, 1.0))
	var green: Color = ZONE_TINT.get(zone, GRASS)
	var c: Color
	if h < SAND_ABOVE:
		c = SAND
	else:
		var t := clampf((h - SAND_ABOVE) / 4.0, 0.0, 1.0)
		var veg := green.lerp(FOREST if zone == "" else green.darkened(0.25), clampf((h - 60.0) / 300.0, 0.0, 1.0))
		veg = veg.lerp(HIGH, clampf((h - 700.0) / 500.0, 0.0, 1.0))
		c = SAND.lerp(veg, t)
	c = c.lerp(ROCK, clampf((ROCK_SLOPE - up) / 0.12, 0.0, 1.0))
	c = c.lerp(SNOW, clampf((h - SNOW_ABOVE) / 200.0, 0.0, 1.0) * clampf((up - 0.55) / 0.2, 0.0, 1.0))
	return c
