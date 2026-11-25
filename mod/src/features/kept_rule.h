#pragma once
// The stream-in rule for a kept live edit, one function for live roads (RL-1 persistence, live_roads_math.h) and live terrain (LT-2,
// live_terrain_apply_math.h): what a watched object holds, judged against the edit the registry keeps and the file it was made on.
// The registry holds only what the files lack (review #4, rl6-handles.md §10a / §11): a NEW instance that streams in holding the kept
// edit was read from a file that holds it (a settle / Play installed it), so the entry is done; kept with its old file CRC it would put
// the old edit back once the file returns to that base. Pure, so rl_test / lt2_test check it.
namespace jc3mod::kept_rule {

enum class Keep { kNone, kReapply, kDrop, kSynced };  // kSynced = drop the entry: the file holds the edit

// is_kept: the object holds the kept edit; is_file: it holds the file the edit was made on (only meaningful when file_known; no file
// seen yet = a fresh instance counts as the base); fresh: a new instance (streamed in again), not the one the edit was applied to.
//   fresh:         the file (or none known yet) -> re-apply; else the edit -> synced (drop: the file has it); else -> drop (a new
//                  file wins). The file comes first: where the CRCs cannot tell the edit from its file (a road's arrays-only edit:
//                  its CRC is matrix + spline) the edit must still be re-applied; for terrain (CRCs of every live array) that case is
//                  an edit equal to its file, and re-applying it writes the same bytes.
//   same instance: the edit -> nothing; the file -> re-apply (the game reset it); else -> drop (something else wrote it)
inline Keep Decide(bool is_kept, bool file_known, bool is_file, bool fresh) {
    if (fresh) {
        if (!file_known || is_file) return Keep::kReapply;
        return is_kept ? Keep::kSynced : Keep::kDrop;
    }
    if (is_kept) return Keep::kNone;
    return file_known && is_file ? Keep::kReapply : Keep::kDrop;
}

}  // namespace jc3mod::kept_rule
