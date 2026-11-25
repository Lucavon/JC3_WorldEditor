JC3 special-mods: every mod lives here, the mod merger writes the game's dropzone folder.

  special-mods\<mod>\            one folder per mod, laid out like dropzone (textures\..., terrain\..., ...)
                                 or with the files under <mod>\dropzone\; optional <mod>\mod.json
  special-mods\<mod>.zip         a zipped mod (extracted with safety checks into _state\zips\)
  special-mods\profiles\*.json   which mods are used and in which order (later wins), plus conflict picks
  special-mods\merge.cmd         opens the selection window (tick mods, drag to order, Merge / Install)
  special-mods\_state\           the merger's own files (staging, reports, cache, install record, one backup)
  special-mods\_unmanaged\       files that were in dropzone without a mod, moved here when you agreed

Do not edit dropzone by hand: the merger is its only writer and replaces what it wrote on every install.
To keep a hand-made file, put it in a mod folder of its own. "Undo last install" restores the previous dropzone.

mod.json (all optional): {"name": "...", "version": "...", "author": "...", "description": "...",
                          "root": "subfolder with the dropzone layout", "ignore": ["glob", ...]}

Details: workspace\docs\modmerge.md
