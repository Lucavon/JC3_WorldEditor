class_name EditorTeardown
extends RefCounted
## What must be let go of before the engine shuts down (roadmap §1.9, WP EXIT). An object kept in a static var (a cache of RefCounted objects,
## a RegEx, a Callable, a Texture) is freed after the scripts it belongs to and can crash the engine at exit (0xC0000005 after the suite's last
## line). The rule: static vars hold plain data only; every cache gets a `clear()`; this class calls them all. Main runs it when it leaves the
## tree, and every test suite runs it just before `quit()`. Safe to call twice and in the middle of a run (the caches refill on demand;
## the registries are filled again by the next EditorContext).


## `vanilla_index` (the editor's VanillaIndex, when there is one) first waits for its tile loads on the WorkerThreadPool.
static func run(vanilla_index = null) -> void:
	if vanilla_index != null:
		vanilla_index.shutdown()
	HeightField.clear_cache()
	ModelCatalog.clear()
	ObjectInfo.clear()
	Footprint.clear_cache()
	ModelBrowser.clear_icons()
	InspectorSections.reset()
	InspectorWidgets.reset()
	ShapeSection.clear()
	CellPicker.clear()
	MoveRules.reset()
	EditorIcons.release()
