#pragma once
#include <Windows.h>

namespace jc3mod {

// Redirects `module`'s import of `dll!func` to `replacement`.
// Returns the address the slot held before patching (the bound target), or nullptr if the
// import wasn't found. `was_bound` reports whether that address lies inside `dll`; if not, the
// loader hasn't snapped the slot yet and the returned value is not callable.
void* HookIat(HMODULE module, const char* dll, const char* func, void* replacement, bool* was_bound = nullptr);

}  // namespace jc3mod
