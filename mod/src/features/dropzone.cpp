// Feature "dropzone": let dropzone files override the DLC archives too.
//
// The VFS keeps its mounts sorted by priority, ascending, and the first mount holding a file wins (VfsMount
// 0x14118c1d0, comparator 0x14118a580: a.prio < b.prio). CreateVfs (0x140081ac0) mounts the command-line sources in
// order from 3000 up, so `--vfs-fs dropzone --vfs-archive patch_win64 --vfs-archive archives_win64 --vfs-fs .` gives
// dropzone 3000. Installed DLCs are mounted later by CDownloadableContentManager::ProcessDLC at 2000 - index
// (0x140b76c2d, base from 0x140060320), so every file a DLC archive ships beats dropzone. That's how the
// terrain horizon maps (all 32 are also in dlc_win64/mech_land_assault/arc/game3) ignored our overrides once the
// DLCs were mounted.
//
// We redirect the `--vfs-fs` mount call in CreateVfs (0x140081dae) and give a path containing "dropzone" priority
// `priority` (default 100: ahead of the DLCs and of everything else).
#include "features/dropzone.h"

#include <Windows.h>

#include <cstdint>

#include "code_patch.h"
#include "config.h"
#include "log.h"

namespace jc3mod::features::dropzone {
namespace {

constexpr uintptr_t kCallMountFs = 0x140081dae;  // CreateVfs, case "vfs-fs": VfsMount(vfs, "mountN", prio, "fs", 1, path, 0)
constexpr uintptr_t kVfsMount = 0x14118c1d0;

// VfsMount passes &arg5 on to the provider as its argument block, so all stack arguments are forwarded unchanged
// (slots past the ones the caller set are just copied from its frame).
using PFN_VfsMount = uint64_t (*)(void* vfs, const char* name, int prio, const char* provider, uint64_t a5,
                                  const char* path, uint64_t a7, uint64_t a8, uint64_t a9, uint64_t a10);
PFN_VfsMount g_origMount = nullptr;

bool IsDropzone(const char* path) {
    if (!path) return false;
    for (const char* p = path; *p; ++p) {
        if (_strnicmp(p, "dropzone", 8) == 0) return true;
    }
    return false;
}

uint64_t MountFsHook(void* vfs, const char* name, int prio, const char* provider, uint64_t a5, const char* path,
                     uint64_t a7, uint64_t a8, uint64_t a9, uint64_t a10) {
    if (IsDropzone(path)) {
        const int p = config::Get().dropzone.priority;
        LOG("dropzone: mounting '%s' as %s with priority %d instead of %d (DLC archives use 2000 - index)", path, name,
            p, prio);
        prio = p;
    }
    return g_origMount(vfs, name, prio, provider, a5, path, a7, a8, a9, a10);
}

}  // namespace

void Install() {
    if (!config::Get().dropzone.over_dlc) return;
    if (RedirectCall(kCallMountFs, kVfsMount, reinterpret_cast<void*>(&MountFsHook),
                     reinterpret_cast<void**>(&g_origMount))) {
        LOG("dropzone: installed (over_dlc, priority %d)", config::Get().dropzone.priority);
    } else {
        LOG("dropzone: not installed (call site)");
    }
}

}  // namespace jc3mod::features::dropzone
