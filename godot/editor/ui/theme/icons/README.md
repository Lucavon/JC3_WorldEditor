# Editor icons

- `godot/`: Godot Engine's editor icons, unchanged, from the official repository `godotengine/godot`, tag `4.7.2-stable`
  (commit `ed1daf0bf001b61586d9930840f2f1394092c079`), folder `editor/icons/`. MIT licence: `godot/LICENSE.txt`
  (Copyright (c) 2014-present Godot Engine contributors; (c) 2007-2014 Juan Linietsky, Ariel Manzur). Downloaded with the
  user's approval on 2026-10-26 (UI redesign plan §13 Q1).
- `own/`: icons drawn for this editor in the same style (16 x 16 view box, fill `#e0e0e0`): terrain tools, modes, Rico, Level
  design, live, game camera, ...

`.gdignore` keeps Godot's importer out of this folder: `EditorIcons` (`ui/theme/editor_icons.gd`) reads the SVG text and
rasterises it at the size and colour a control asks for (crisp at every Interface scale, tinted by replacing `#e0e0e0`).
Ids are mapped in `EditorIcons.MAP`; a new icon = one SVG + one map row.
