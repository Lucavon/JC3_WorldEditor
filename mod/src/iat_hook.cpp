#include "iat_hook.h"

#include <Psapi.h>

#include <cstring>

namespace jc3mod {

static bool InModule(HMODULE mod, const void* p) {
    MODULEINFO mi{};
    if (!mod || !GetModuleInformation(GetCurrentProcess(), mod, &mi, sizeof(mi))) return false;
    auto base = static_cast<const char*>(mi.lpBaseOfDll);
    return p >= base && p < base + mi.SizeOfImage;
}

void* HookIat(HMODULE module, const char* dll, const char* func, void* replacement, bool* was_bound) {
    auto base = reinterpret_cast<BYTE*>(module);
    auto dos = reinterpret_cast<IMAGE_DOS_HEADER*>(base);
    auto nt = reinterpret_cast<IMAGE_NT_HEADERS*>(base + dos->e_lfanew);
    const auto& dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    if (!dir.VirtualAddress) return nullptr;

    for (auto imp = reinterpret_cast<IMAGE_IMPORT_DESCRIPTOR*>(base + dir.VirtualAddress); imp->Name; ++imp) {
        if (_stricmp(reinterpret_cast<char*>(base + imp->Name), dll) != 0) continue;

        auto names = reinterpret_cast<IMAGE_THUNK_DATA*>(base + (imp->OriginalFirstThunk ? imp->OriginalFirstThunk : imp->FirstThunk));
        auto slots = reinterpret_cast<IMAGE_THUNK_DATA*>(base + imp->FirstThunk);
        for (; names->u1.AddressOfData; ++names, ++slots) {
            if (IMAGE_SNAP_BY_ORDINAL(names->u1.Ordinal)) continue;
            auto ibn = reinterpret_cast<IMAGE_IMPORT_BY_NAME*>(base + names->u1.AddressOfData);
            if (strcmp(reinterpret_cast<char*>(ibn->Name), func) != 0) continue;

            void** slot = reinterpret_cast<void**>(&slots->u1.Function);
            void* previous = *slot;
            if (was_bound) *was_bound = InModule(GetModuleHandleA(dll), previous);

            DWORD old;
            VirtualProtect(slot, sizeof(void*), PAGE_READWRITE, &old);
            *slot = replacement;
            VirtualProtect(slot, sizeof(void*), old, &old);
            return previous;
        }
    }
    return nullptr;
}

}  // namespace jc3mod
