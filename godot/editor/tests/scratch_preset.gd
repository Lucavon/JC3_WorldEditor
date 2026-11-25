extends SceneTree
## Scratch (S3D-F): what preset the catalogue gives the ammo crate and whether the brush may scale it.
const CRATE := "models/jc_environments/props/military/ammo_caches/ammo_caches_cache_02_crate.lod"


func _initialize() -> void:
	_run.call_deferred()


func _run() -> void:
	Schemas.use_dir(JC3ProjLoader.new().schema_path())
	var ctx := EditorContext.new()
	ctx.doc = Document.new()
	var gp := GamePlace.new()
	gp.setup(ctx, null)
	var e := gp.entry_of(CRATE)
	print("SCR entry empty: ", e.is_empty(), " available: ", ModelCatalog.available())
	var preset: Dictionary = ModelCatalog.preset_of("prop", e) if not e.is_empty() else {"asset": CRATE}
	print("SCR preset: ", JSON.stringify(preset))
	print("SCR can_scale: ", gp._can_scale(CRATE))
	quit(0)
