class_name Parking
extends RefCounted
## SP: parking lot slots (kind `parking_lot`), a port of tools/re/population_place.lot_slots so that the map shows exactly the slots
## the build writes (tests/fixtures/sp_lot_slots.json, written by tools/editor/test_sp.py, is the shared table). The lot's frame: rows
## run along its local X, cars face its local +Z (a second row stands back to back, facing -Z); the entity yaw turns the lot like any
## entity (Transforms.rot). Also the car rectangles the map draws per slot (and for a single parked_vehicle).

const LAYOUT := {"perpendicular": [3.8, 5.6, 0.0], "angled": [4.4, 6.0, 45.0], "parallel": [6.5, 2.6, 90.0]}  # spacing, row gap, yaw offset
const MAX_SLOTS := 48
const MIXED_FLIP := [1, 2, 4]  # facing mixed: slot i of row r turns 180 when (3 i + r) % 7 is one of these (population_place.MIXED_FLIP)
const CAR := Vector2(2.2, 4.6)  # m: the rectangle drawn per slot (x across the car, y along it)


## [[world Vector2, yaw deg]] per slot for a lot centred at `pos` (world x/z) with world yaw `yaw`; [] when the props are invalid.
static func slots(props: Dictionary, pos: Vector2, yaw: float) -> Array:
	var layout: String = str(props.get("layout", "perpendicular"))
	if not LAYOUT.has(layout):
		return []
	var n := int(props.get("slots", 6))
	var rows := int(props.get("rows", 1))
	if rows < 1 or rows > 2 or n < 1 or n * rows > MAX_SLOTS:
		return []
	var lay: Array = LAYOUT[layout]
	var spacing := float(props["spacing"]) if props.get("spacing") != null and float(props["spacing"]) > 0.0 else float(lay[0])
	var gap := float(props["row_gap"]) if props.get("row_gap") != null and float(props["row_gap"]) > 0.0 else float(lay[1])
	var mixed := str(props.get("facing", "same")) == "mixed"
	var out: Array = []
	for r in rows:
		var lz := 0.0 if rows == 1 else (gap / 2.0 if r == 0 else -gap / 2.0)
		for i in n:
			var lx := (i - (n - 1) / 2.0) * spacing
			var y := yaw + (float(lay[2]) if r == 0 else 180.0 - float(lay[2]))
			if mixed and MIXED_FLIP.has((3 * i + r) % 7):
				y += 180.0
			out.append([pos + Transforms.rot(Vector2(lx, lz), yaw), fposmod(y + 180.0, 360.0) - 180.0])
	return out


## Four world corners of a car standing at `p` facing yaw (its +Z along the yaw, Transforms.rot).
static func car_corners(p: Vector2, yaw: float) -> PackedVector2Array:
	var h := CAR / 2.0
	var out := PackedVector2Array()
	for c: Vector2 in [Vector2(-h.x, -h.y), Vector2(h.x, -h.y), Vector2(h.x, h.y), Vector2(-h.x, h.y)]:
		out.append(p + Transforms.rot(c, yaw))
	return out


## Slots of an entity in world coordinates: a parking_lot's slots, a parked_vehicle's one car; [] for other kinds.
static func entity_slots(doc: Document, id: String) -> Array:
	var e: Entity = doc.get_entity(id)
	if e == null or not e.kind in ["parking_lot", "parked_vehicle"]:
		return []
	var xf: Array = doc.world_xf(id)
	if e.kind == "parked_vehicle":
		return [[xf[0], xf[1]]]
	return slots(e.props, xf[0], xf[1])
