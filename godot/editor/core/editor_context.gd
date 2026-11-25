class_name EditorContext
extends RefCounted
## A2: the one object features get instead of argument lists (docs/editor-architecture.md §12.2). The shell builds it in main.gd and
## every feature node takes `setup(ctx)` (old `setup(doc, map, ...)` signatures are converted when their owner touches them).
## core/* never references a ui/* class (rule 1.1), so the fields that hold UI objects (shell, tools, runner) are untyped on purpose.

## The document (the only mutable model).
var doc: Document
## The selection service (core/selection.gd): ids, primary, changed signal. Created with the context; tree, map, palette, Follow read it.
var selection: Selection
## The one game link (created by the shell, not by a view). Views show its state; they don't own it.
var link: GameLink
## The map's ToolManager (ui/map/tool_manager.gd; set by MapView.setup).
var tools
## The shell: dock slots, menus, status bar (ui/shell/shell.gd, class Shell); untyped: a ui class.
var shell
## The one shortcut table (core/shortcuts.gd).
var shortcuts: Shortcuts
## UI-1a: the one action model (core/actions.gd): label, handler, available() reason, checked(); every menu / button / search reads it.
var actions: Actions
## UI-2: the one messages service (core/messages.gd): messages with a level, problems per source, long jobs.
var messages: Messages
## R3-a: the one list of project-state problems (core/validator.gd): schema rules, editor checks, background checks; Messages shows
## it as source "checks". Rules about runtime / job states stay in messages.set_problems.
var validator: Validator
## UI-4: the four modes (Objects, Terrain, Paint, Scatter; core/editor_modes.gd): the current one, each one's last tool.
var modes: EditorModes
## UI-3: the declared tool setting sets (ToolProps), shared by the tools that reference them; user://tool_settings.cfg.
var tool_settings: ToolSettings
## UI-0: the user's editor preferences (Interface scale, ...; user://editor_prefs.cfg).
var prefs: EditorPrefs
## The one background-process runner (ui/build_runner.gd, class BuildRunner; untyped: a ui class). Jobs only; the UI never waits for a process.
var runner
## Paths of the open project: {dir, build, workspace, game}; absolute, "/" separators; "" when unknown (stub project).
var project: Dictionary = {}
## VE: the one vanilla object index (tiles load on demand: Pick, the vanilla map layer, live move share its cache).
var vanilla_index := VanillaIndex.new()
## VE: the last build's objects.json (entity <-> game object id); users call objects.load_file(ObjectsMap.path_in(project.build)).
var objects := ObjectsMap.new()
## VE: an `edit` moves its vanilla object (offset / position follow the marker): its MoveRules rule, registered with the context.
var _edit_move_rule := VanillaEdits.register_rules()
## PH: the ONE sculpted-ground lookup (source export + sculpt deltas); placement, live move and Follow share it (the export is large).
var ground := SculptGround.new()
## PF: the game bar's GamePick (set by GameOverlay; null without a map): the one `pick` sender, others call pick_point().
var game_pick
## The terrain sculpt service (the brush feature registers itself: `prepare() -> bool`, `channel(id)`, `stamps`, `note_stroke(rect)`);
## untyped so core never names a UI class (A1 rule). null until the brush feature is installed.
var sculpt
## LT-4: the live terrain service (set by GameOverlay; null without a map).
var live_terrain: LiveTerrain
## S3D-F: the prefab service (core/prefabs/prefab_service.gd; made by the Assets panel): library, copies, overrides, Edit prefab. null in bare tests.
var prefabs: PrefabService
## S3D-E: the settle controller (ui/play/settle_controller.gd; set by main.gd): "Bake 3D sculpt now" starts a settle through it and learns whether one could start.
var settle_ctl


## Fills `project` from the project directory and the document's project.json meta (build.out is relative to workspace/).
func set_project(dir: String) -> void:
	project = project_paths(dir, doc.meta.get("project", {}) if doc != null else {})


static func project_paths(dir: String, pj: Dictionary) -> Dictionary:
	return {"dir": dir, "build": build_dir_of(pj), "workspace": Paths.workspace(), "game": Paths.game_dir()}


## Build directory (absolute) of a project.json dictionary: build.out relative to workspace/, default build/<name>.
static func build_dir_of(pj: Dictionary) -> String:
	var out: String = pj.get("build", {}).get("out", "build/" + str(pj.get("name", "")))
	return Paths.workspace().path_join(out).simplify_path()
