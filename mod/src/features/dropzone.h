#pragma once

namespace jc3mod::features::dropzone {

// [dropzone] in jc3mod.ini, read once at startup: mounts the `--vfs-fs <...dropzone...>` folder ahead of the DLC
// archives, which otherwise override it (docs/setup.md "Mount priorities").
void Install();

}  // namespace jc3mod::features::dropzone
