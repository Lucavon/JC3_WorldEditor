class_name InspectorSections
extends RefCounted
## Section providers (docs/editor-architecture.md §12.5): a feature adds a custom block to the Inspector / property window of an entity kind
## without editing the panel. `register(kind, builder)`: builder.call(panel, doc, id) -> Control, shown under the schema rows. If the
## control has `refresh()`, the panel calls it whenever the entity changes. The first user is the edit entity's object table
## (EditObjectSection); the island layer's Shape section (SH1), a paint layer's swatch (M1) and a scatter set's model list (S1) follow.

static var _builders: Dictionary = {}  # kind -> Array of Callable
static var _demoted: Dictionary = {}  # kind -> Array of property names that a section replaces: their row moves to Advanced
static var _defaults_done := false


static func register(kind: String, builder: Callable) -> void:
	if not _builders.has(kind):
		_builders[kind] = []
	(_builders[kind] as Array).append(builder)


## The builders of a kind, built-in ones included.
static func for_kind(kind: String) -> Array:
	_ensure_defaults()
	return _builders.get(kind, [])


## A section replaces the row of `prop` (the raw JSON of the junction list): the row stays, under Advanced.
static func demote(kind: String, prop: String) -> void:
	if not _demoted.has(kind):
		_demoted[kind] = []
	(_demoted[kind] as Array).append(prop)


static func is_demoted(kind: String, prop: String) -> bool:
	_ensure_defaults()
	return (_demoted.get(kind, []) as Array).has(prop)


static func _ensure_defaults() -> void:
	if _defaults_done:
		return
	_defaults_done = true
	register("edit", EditObjectSection.build)
	for kind in ["prop", "light", "edit"]:  # GZ B-3: Wake physics for objects that are in the game
		register(kind, GamePhysicsSection.build)
	for kind: String in PrefabSection.KINDS:  # S3D-F: a prefab copy and its parts
		register(kind, PrefabSection.build)
	register("layer", Sculpt3dSection.build)  # S3D-E: the island layer's 3D sculpt (strokes, Clear in region, Bake now)
	register("road", TunnelSection.build)  # RD-11: the road's tunnels (bores) the build makes, or why not
	for kind in Junctions.KEYS:  # C1: the junction list (Re-snap / Remove) instead of the JSON row
		register(kind, JunctionSection.build)
		demote(kind, "junctions")


## Forgets every registration (tests); the built-in sections come back on the next lookup.
static func reset() -> void:
	_builders.clear()
	_demoted.clear()
	_defaults_done = false
