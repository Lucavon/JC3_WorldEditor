// Feature "mods": mount mod archive folders (game0.tab/.arc, game1.tab/.arc, ...) as extra VFS sources.
//
// A mod package for the level editor (docs/asset-pipeline.md 5.4) is a folder with the same layout as patch_win64 or a
// DLC's arc folder. CreateVfs (0x140081ac0) mounts each `--vfs-archive <dir>` with
//   VfsMount(vfs, "mountN", prio, "archive", 1, dir, 6, allocatorId, 0)        (call at 0x140081e26)
// and the "archive" provider opens <dir>/game%d.tab/.arc. We redirect that call and, right before the first archive
// mount, mount every folder in [mods] paths the same way (same argument block, own mount name) at priority
// `priority + i`: lower wins, so with the defaults dropzone (100 with over_dlc) > mods (1000+) > DLCs (2000 - index) >
// patch (3001) > base (3002).
#include "features/mods.h"

#include <Windows.h>

#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

#include "code_patch.h"
#include "config.h"
#include "log.h"

namespace jc3mod::features::mods {
namespace {

constexpr uintptr_t kCallMountArchive = 0x140081e26;  // CreateVfs, case "vfs-archive"
constexpr uintptr_t kVfsMount = 0x14118c1d0;

// Same forwarding as features/dropzone.cpp: VfsMount hands &arg5 to the provider as its argument block.
using PFN_VfsMount = uint64_t (*)(void* vfs, const char* name, int prio, const char* provider, uint64_t a5,
                                  const char* path, uint64_t a7, uint64_t a8, uint64_t a9, uint64_t a10);
PFN_VfsMount g_origMount = nullptr;
bool g_mounted = false;
std::vector<std::string> g_paths;

uint64_t MountArchiveHook(void* vfs, const char* name, int prio, const char* provider, uint64_t a5, const char* path,
                          uint64_t a7, uint64_t a8, uint64_t a9, uint64_t a10) {
    if (!g_mounted) {
        g_mounted = true;
        const int base = config::Get().mods.priority;
        for (size_t i = 0; i < g_paths.size(); ++i) {
            char mount_name[32];
            std::snprintf(mount_name, sizeof(mount_name), "jc3mod_mod%zu", i);
            const uint64_t r = g_origMount(vfs, mount_name, base + static_cast<int>(i), provider, a5,
                                           g_paths[i].c_str(), a7, a8, a9, a10);
            LOG("mods: mounted '%s' as %s (%s) with priority %d -> %llu", g_paths[i].c_str(), mount_name, provider,
                base + static_cast<int>(i), static_cast<unsigned long long>(r));
        }
    }
    return g_origMount(vfs, name, prio, provider, a5, path, a7, a8, a9, a10);
}

// "mods\a;mods\b" -> {"mods\a", "mods\b"} (ANSI, as the VFS takes char paths).
std::vector<std::string> SplitPaths(const wchar_t* list) {
    std::vector<std::string> out;
    std::wstring cur;
    for (const wchar_t* p = list;; ++p) {
        if (*p == L';' || *p == L',' || *p == 0) {
            while (!cur.empty() && cur.back() == L' ') cur.pop_back();
            size_t s = cur.find_first_not_of(L' ');
            if (s != std::wstring::npos) {
                std::wstring w = cur.substr(s);
                int n = WideCharToMultiByte(CP_ACP, 0, w.c_str(), -1, nullptr, 0, nullptr, nullptr);
                std::string a(n > 0 ? n - 1 : 0, '\0');
                if (n > 1) WideCharToMultiByte(CP_ACP, 0, w.c_str(), -1, a.data(), n, nullptr, nullptr);
                out.push_back(a);
            }
            cur.clear();
            if (*p == 0) break;
        } else {
            cur.push_back(*p);
        }
    }
    return out;
}

}  // namespace

void Install() {
    const auto& c = config::Get().mods;
    if (!c.enabled) return;
    g_paths = SplitPaths(c.paths);
    if (g_paths.empty()) {
        LOG("mods: enabled but no paths");
        return;
    }
    if (RedirectCall(kCallMountArchive, kVfsMount, reinterpret_cast<void*>(&MountArchiveHook),
                     reinterpret_cast<void**>(&g_origMount))) {
        LOG("mods: installed (%zu folder(s), priority %d+)", g_paths.size(), c.priority);
    } else {
        LOG("mods: not installed (call site)");
    }
}

}  // namespace jc3mod::features::mods
