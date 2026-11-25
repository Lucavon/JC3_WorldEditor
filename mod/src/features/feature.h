// A feature is one self-contained mod (e.g. "waves"). Conventions:
//
//  - It has its own [section] in jc3mod.ini (struct in config.h) with an `enabled` switch.
//  - Install() runs once from DllMain, before any game code. It places the feature's hooks
//    unconditionally (cheap), so the feature can be switched on/off while the game runs.
//  - Every hook reads config::Get() and passes straight through to the original when the feature
//    is disabled. A feature that has to push state into the game when settings change (like waves)
//    watches config::Version() from a hook that runs on the right game thread.
//  - Install() must be DllMain-safe: no LoadLibrary, no waiting on threads, no game calls.
#pragma once

namespace jc3mod {

struct Feature {
    const char* name;
    void (*install)();
};

}  // namespace jc3mod
