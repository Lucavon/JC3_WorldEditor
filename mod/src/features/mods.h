#pragma once

namespace jc3mod::features::mods {

// [mods] in jc3mod.ini, read once at startup: mounts each folder in `paths` (game%d.tab/.arc inside, like patch_win64)
// as an extra VFS archive source at `priority + i`, ahead of the DLCs (docs/asset-pipeline.md 5.4).
void Install();

}  // namespace jc3mod::features::mods
