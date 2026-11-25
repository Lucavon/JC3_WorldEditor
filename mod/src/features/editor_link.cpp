// Feature "editor_link": localhost TCP channel for the Godot editor (docs/research/L1_live_link.md §1).
//
// The socket protocol lives in editor_link_server.cpp (game-independent, tested offline by mod/tests/editor_link_test.cpp);
// this file wires it to the game: commands go to harness::Dispatch (the pipe's handler, so both channels share one
// vocabulary), the camera is handed back (`cam off`) when the session that set it disconnects, and the port + a random
// token are published in <game>\jc3mod_link.json. A client must send `hello <token>` first, which keeps web pages (which
// can POST to localhost ports) out.
//
// `enabled` is live: the listener starts the first time it is 1; while it is 0 new connections are refused and open
// sessions close within 0.5 s. `port` and `max_clients` are read when the listener starts.
#define _CRT_RAND_S  // rand_s, before any CRT header
#include "features/editor_link.h"

#include <Windows.h>

#include <cstdio>
#include <cstdlib>
#include <string>

#include "config.h"
#include "features/editor_link_server.h"
#include "features/harness.h"
#include "features/level_design.h"
#include "log.h"

namespace jc3mod::features::editor_link {
namespace {

std::wstring g_root;  // game folder, with trailing backslash

std::string MakeToken() {
    std::string t;
    for (int i = 0; i < 4; ++i) {
        unsigned int v = 0;
        rand_s(&v);  // RtlGenRandom
        char b[9];
        snprintf(b, sizeof b, "%08x", v);
        t += b;
    }
    return t;
}

// Readers take the whole file; write it next to the exe in one go (temp + replace).
void WriteLinkFile(unsigned port, const std::string& token) {
    char json[256];
    snprintf(json, sizeof json, "{\"proto\":1,\"port\":%u,\"token\":\"%s\",\"pid\":%lu,\"build\":\"" __DATE__ " " __TIME__ "\"}\n",
             port, token.c_str(), GetCurrentProcessId());
    const std::wstring path = g_root + L"jc3mod_link.json", tmp = path + L".tmp";
    FILE* f = nullptr;
    if (_wfopen_s(&f, tmp.c_str(), L"wb") != 0 || !f) {
        LOG("editor_link: cannot write %ls", tmp.c_str());
        return;
    }
    fputs(json, f);
    fclose(f);
    if (!MoveFileExW(tmp.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING)) {
        LOG("editor_link: cannot replace %ls (%lu)", path.c_str(), GetLastError());
    }
}

DWORD WINAPI StartThread(void*) {
    while (!config::Get().editor_link.enabled) Sleep(500);
    const Config::EditorLink c = config::Get().editor_link;
    ServerOptions o;
    o.port = static_cast<uint16_t>(c.port);
    o.token = MakeToken();
    o.max_clients = c.max_clients < 1 ? 1 : c.max_clients;
    o.dispatch = [](const std::string& line, bool quiet) { return harness::Dispatch(line, quiet); };
    o.enabled = [] { return config::Get().editor_link.enabled; };
    o.on_camera_owner_lost = [] { harness::Dispatch("cam off", true); };
    o.on_editor_owner_lost = [] { harness::Dispatch("editor off", true); };
    o.on_ld_owner_lost = [] { level_design::OwnerLost(); };
    o.hello_extra = [] {
        char b[96];
        snprintf(b, sizeof b, "\"pid\":%lu,\"build\":\"" __DATE__ " " __TIME__ "\"", GetCurrentProcessId());
        return std::string(b);
    };
    for (;;) {
        std::string err;
        if (Start(o, &err)) break;
        LOG("editor_link: %s; retrying in 5 s", err.c_str());
        Sleep(5000);
    }
    WriteLinkFile(BoundPort(), o.token);
    LOG("editor_link: listening on 127.0.0.1:%u (max %d clients), token in %lsjc3mod_link.json", BoundPort(), o.max_clients,
        g_root.c_str());
    return 0;
}

}  // namespace

void Install() {
    wchar_t exe[MAX_PATH];
    GetModuleFileNameW(nullptr, exe, MAX_PATH);
    g_root = exe;
    g_root = g_root.substr(0, g_root.find_last_of(L'\\') + 1);
    // Creating (not waiting on) a thread is fine under the loader lock; Winsock starts in that thread.
    if (HANDLE t = CreateThread(nullptr, 0, StartThread, nullptr, 0, nullptr)) CloseHandle(t);
    LOG("editor_link: installed (listens once [editor_link] enabled=1)");
}

}  // namespace jc3mod::features::editor_link
