#pragma once
#include <cstdint>

namespace jc3mod {

// Absolute VAs in docs are for the default image base; the exe has relocations.
constexpr uintptr_t kExeImageBase = 0x140000000;
// PE timestamp of the retail build every address in docs/ belongs to (docs/binary-overview.md).
constexpr uint32_t kExeTimestamp = 1468490780;

// Runtime address of a documented VA in JustCause3.exe.
uintptr_t ExeAddress(uintptr_t va);

// True if the running exe is the build our addresses are for. Code patches must check this.
bool ExeIsKnownBuild();

// Redirects one direct call (`E8 rel32` at `site_va`) to `replacement`, through a small
// `jmp [rip]` trampoline allocated within +-2 GB of the exe (the DLL itself is usually farther away).
// Refuses (returns false) unless the instruction at the site is exactly a call to `expected_target_va`.
// On success, *original receives the runtime address of the old callee.
bool RedirectCall(uintptr_t site_va, uintptr_t expected_target_va, void* replacement, void** original);

// Overwrites `size` bytes at `va` with `replacement`, only if they currently equal `expected`.
bool PatchBytes(uintptr_t va, const void* expected, const void* replacement, size_t size);

}  // namespace jc3mod
