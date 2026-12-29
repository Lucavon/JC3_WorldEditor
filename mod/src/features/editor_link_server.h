#pragma once

#include <cstdint>
#include <functional>
#include <string>

namespace jc3mod::features::editor_link {

// The TCP side of the editor link (docs/research/L1_live_link.md §1), without any game code, so tests can run it with a
// stub dispatcher (mod/tests/editor_link_test.cpp). Protocol, one line each way:
//   client: hello <token> [name] [quiet]      first line; anything else (wrong token, an HTTP request) closes silently
//   server: {"ok":true,"proto":1,"session":N,...}
//   client: [#ID ]<command>                    a harness command (docs/harness.md); the reply echoes "id":ID first
//   client: watch pose HZ | watch off          the server pushes {"ev":"pose",...status fields...} HZ times a second
//   client: bye                                closes
// Replies come in the order of the commands, with one exception: a command with an #ID that waits for the sculpt kernel (`s3d load`, `s3d
// ground_region` ...: seconds) runs beside the session, and until it is answered commands with an #ID that have nothing to do with the
// ground (GroundLaneTakes) are answered at once, as are events and poses. A client that sends no ids sees the plain order.
// The camera has an owner: the last session that sent a `cam` command other than `cam off`. When the owner disconnects,
// on_camera_owner_lost runs (the game gets its camera back). Editor mode likewise: the session whose `editor on` succeeded
// owns it until `editor off`; when that session disconnects, on_editor_owner_lost runs (gravity, visibility, god restored). Level design mode (`ld on` ... `ld off`) likewise
// (on_ld_owner_lost). A line longer than 64 KB closes the connection.
struct ServerOptions {
    uint16_t port = 27315;  // 0 = any free port (tests)
    std::string token;
    int max_clients = 4;
    std::function<std::string(const std::string& line, bool quiet)> dispatch;  // -> one JSON line, no newline
    std::function<bool()> enabled;                   // checked on accept and every 0.5 s per session
    std::function<void()> on_camera_owner_lost;
    std::function<void()> on_editor_owner_lost;      // the session that turned `editor on` disconnected (L1b)
    std::function<void()> on_ld_owner_lost;          // the session that turned `ld on` disconnected (LD-a)
    std::function<std::string()> hello_extra;        // extra JSON members for the hello reply, e.g. "\"pid\":12"
};

// Game -> editor events (docs/work-plans/ingame-gizmos.md §2.6): `json` is one complete JSON object line ({"ev":"sel_click",...}),
// sent to every greeted session within ~30 ms, in order. Any thread. Events pushed before a session said hello are not replayed; a
// ring of the last 256 is kept (a session that falls further behind loses the oldest).
void PushEvent(const std::string& json);

// Starts the listener thread on 127.0.0.1 (never other interfaces). False + *err if the socket can't be bound.
bool Start(const ServerOptions& o, std::string* err);
uint16_t BoundPort();
// Closes the listener and every session (tests).
void Stop();

// On a session's thread (inside dispatch): "link session N 'name'"; "" on any other thread. For logs (who sent `quit`).
std::string CurrentCaller();

// Protocol helpers, exposed for the tests.
bool LooksLikeHttp(const std::string& line);
bool CheckHello(const std::string& line, const std::string& token, std::string* name, bool* quiet);
bool TakeId(std::string* line, long long* id);  // strips a leading "#ID " and returns the id
std::string WithId(const std::string& json, long long id);
// Whether a command line goes to the session's ground lane; busy = the lane has work (see above).
bool GroundLaneTakes(const std::string& line, bool busy);

}  // namespace jc3mod::features::editor_link
