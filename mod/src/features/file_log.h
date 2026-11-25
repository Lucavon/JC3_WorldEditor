#pragma once

namespace jc3mod::features::file_log {

// Diagnostic ([file_log] in jc3mod.ini): logs every file the game opens whose path contains `filter`
// (case-insensitive). Used to check which dropzone overrides the engine actually reads.
void Install();

}  // namespace jc3mod::features::file_log
