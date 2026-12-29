// Editor link TCP server (see editor_link_server.h). Game-independent: the game wiring is in editor_link.cpp.
//
// One listener thread accepts on 127.0.0.1; every session gets its own thread that reads lines with select() (30 ms
// tick: enabled check, watch + pushed events) and answers on the same thread. Commands that wait for the sculpt kernel (it replays the
// whole stroke log: seconds) run on the session's second thread, its ground lane (class GroundLane), so that the events, the pose and the
// commands of the user's hands go on meanwhile. Whole lines only: a mutex per session keeps replies and events apart.
#include <winsock2.h>
#include <ws2tcpip.h>

#include "features/editor_link_server.h"

#include <Windows.h>

#include <atomic>
#include <condition_variable>
#include <cstdio>
#include <cstring>
#include <deque>
#include <mutex>
#include <thread>
#include <vector>

#include "log.h"

namespace jc3mod::features::editor_link {
namespace {

constexpr size_t kMaxLine = 65536;

ServerOptions g_opt;
SOCKET g_listen = INVALID_SOCKET;
std::atomic<uint16_t> g_port{0};
std::atomic<bool> g_stopping{false};
std::atomic<int> g_clients{0};
std::atomic<int> g_nextSession{1};
std::atomic<int> g_cameraOwner{0};  // session id, 0 = nobody
std::atomic<int> g_editorOwner{0};
std::atomic<int> g_ldOwner{0};
std::mutex g_socketsLock;
constexpr int kEventTickMs = 30;     // how soon a pushed event leaves
constexpr size_t kEventRing = 256;
std::mutex g_eventLock;
std::vector<std::pair<unsigned long long, std::string>> g_events;  // (seq, json), oldest first
unsigned long long g_eventSeq = 0;
std::vector<SOCKET> g_sockets;

bool SendAll(SOCKET s, const std::string& line) {
    const std::string out = line + "\n";
    size_t done = 0;
    while (done < out.size()) {
        const int n = send(s, out.data() + done, static_cast<int>(out.size() - done), 0);
        if (n <= 0) return false;
        done += static_cast<size_t>(n);
    }
    return true;
}

std::vector<std::string> Words(const std::string& line) {
    std::vector<std::string> w;
    for (size_t i = 0; i < line.size();) {
        while (i < line.size() && line[i] == ' ') ++i;
        size_t j = i;
        while (j < line.size() && line[j] != ' ') ++j;
        if (j > i) w.push_back(line.substr(i, j - i));
        i = j;
    }
    return w;
}

struct Session {
    int id = 0;
    SOCKET c = INVALID_SOCKET;
    std::mutex send;      // one line at a time: the session's thread and its ground lane both answer
    bool closed = false;  // (send) the socket is gone: the lane still finishes what was asked, without a reply
    unsigned long long eventSeq = 0;  // last event sent
    std::string name;
    bool hello = false, quiet = false;
    int watchMs = 0;  // 0 = no pose events
    ULONGLONG nextWatch = 0;
};

// One command line of a greeted session -> the reply (empty = close the connection).
std::string Command(Session* s, std::string line) {
    long long id = -1;
    const bool has_id = TakeId(&line, &id);
    const std::vector<std::string> w = Words(line);
    std::string reply;
    if (w.empty()) {
        reply = "{\"ok\":false,\"error\":\"empty command\"}";
    } else if (w[0] == "watch") {
        int hz = 0;
        if (w.size() == 2 && w[1] == "off") {
            s->watchMs = 0;
            reply = "{\"ok\":true}";
        } else if (w.size() == 3 && w[1] == "pose" && (hz = atoi(w[2].c_str())) >= 1 && hz <= 60) {
            s->watchMs = 1000 / hz;
            s->nextWatch = GetTickCount64();
            reply = "{\"ok\":true}";
        } else {
            reply = "{\"ok\":false,\"error\":\"usage: watch pose HZ (1..60) | watch off\"}";
        }
    } else if (w[0] == "bye") {
        reply = "{\"ok\":true}";
    } else {
        reply = g_opt.dispatch(line, s->quiet);
        const bool ok = reply.rfind("{\"ok\":true", 0) == 0;
        if (w[0] == "cam" && ok) g_cameraOwner = (w.size() == 2 && w[1] == "off") ? 0 : s->id;
        if (w[0] == "editor" && ok && w.size() == 2) {
            if (w[1] == "on") g_editorOwner = s->id;
            if (w[1] == "off") g_editorOwner = 0;
        }
        if (w[0] == "ld" && ok && w.size() >= 2) {
            if (w[1] == "on") g_ldOwner = s->id;
            if (w[1] == "off") g_ldOwner = 0;
        }
    }
    return has_id ? WithId(reply, id) : reply;
}

// One line to the session's client, from either of its threads. False when the socket failed.
bool Reply(Session* s, const std::string& line) {
    std::lock_guard<std::mutex> lock(s->send);
    return !s->closed && SendAll(s->c, line);
}

// Status reply -> pose event ({"ok":true,... -> {"ev":"pose",...).
std::string PoseEvent() {
    std::string r = g_opt.dispatch("status", true);
    const char* ok = "{\"ok\":true";
    if (r.rfind(ok, 0) != 0) return "{\"ev\":\"pose\",\"error\":" + (r.size() > 1 ? r : std::string("null")) + "}";
    return "{\"ev\":\"pose\"" + r.substr(strlen(ok));
}

// Sends the events this session has not seen. False when the socket failed.
bool SendEvents(Session* s) {
    std::vector<std::string> out;
    {
        std::lock_guard<std::mutex> lock(g_eventLock);
        for (const auto& e : g_events) {
            if (e.first > s->eventSeq) out.push_back(e.second), s->eventSeq = e.first;
        }
    }
    for (const std::string& e : out) {
        if (!Reply(s, e)) return false;
    }
    return true;
}

thread_local const Session* tl_session = nullptr;  // the session this thread serves (CurrentCaller)

// The session's second thread. Without it one `s3d ground_region` (5.8 s with 76 strokes) held back every event of the session: the end of
// a road point's drag reached the editor only after it, and nothing the user did in the game or the editor had an effect until then.
// Started by the first kernel command that has an #ID (its reply is matched by id, not by order) and kept until the session ends. While it
// has work, whatever could depend on the ground waits its turn behind it, in the order sent (GroundLaneTakes); the rest passes.
class GroundLane {
public:
    explicit GroundLane(Session* s) : s_(s) {}
    ~GroundLane() { Finish(); }
    bool Busy() {
        std::lock_guard<std::mutex> lock(m_);
        return working_ || !todo_.empty();
    }
    void Push(const std::string& line) {
        {
            std::lock_guard<std::mutex> lock(m_);
            todo_.push_back(line);
        }
        if (!t_.joinable()) t_ = std::thread([this] { Run(); });
        cv_.notify_all();
    }
    // Runs what is left and ends the thread.
    void Finish() {
        if (!t_.joinable()) return;
        {
            std::lock_guard<std::mutex> lock(m_);
            stop_ = true;
        }
        cv_.notify_all();
        t_.join();
        stop_ = false;
    }

private:
    void Run() {
        tl_session = s_;
        std::unique_lock<std::mutex> l(m_);
        for (;;) {
            cv_.wait(l, [this] { return stop_ || !todo_.empty(); });
            if (todo_.empty()) return;
            const std::string line = todo_.front();
            todo_.pop_front();
            working_ = true;
            l.unlock();
            const std::string reply = Command(s_, line);
            l.lock();
            working_ = false;  // before the reply: what the client sends after it finds the lane free
            l.unlock();
            Reply(s_, reply);
            l.lock();
        }
    }
    Session* s_;
    std::mutex m_;
    std::condition_variable cv_;
    std::deque<std::string> todo_;
    bool working_ = false, stop_ = false;
    std::thread t_;
};

void Forget(SOCKET c) {
    std::lock_guard<std::mutex> lock(g_socketsLock);
    for (size_t i = 0; i < g_sockets.size(); ++i) {
        if (g_sockets[i] == c) {
            g_sockets[i] = g_sockets.back();
            g_sockets.pop_back();
            break;
        }
    }
}

void Serve(SOCKET c) {
    Session s;
    s.id = g_nextSession++;
    s.c = c;
    tl_session = &s;
    GroundLane lane(&s);
    std::string buf;
    char chunk[4096];
    const char* why = "closed by client";
    for (bool open = true; open;) {
        if (g_stopping || (g_opt.enabled && !g_opt.enabled())) {
            why = "link disabled";
            break;
        }
        int wait = kEventTickMs;
        if (s.hello && !SendEvents(&s)) break;
        const ULONGLONG now = GetTickCount64();
        if (s.watchMs) {
            if (now >= s.nextWatch) {
                if (!Reply(&s, PoseEvent())) break;
                s.nextWatch += s.watchMs;
                if (s.nextWatch < now) s.nextWatch = now + s.watchMs;  // fell behind: don't burst
            }
            const int until = static_cast<int>(s.nextWatch > now ? s.nextWatch - now : 0);
            if (until < wait) wait = until;
        }
        fd_set rd;
        FD_ZERO(&rd);
        FD_SET(c, &rd);
        timeval tv{wait / 1000, (wait % 1000) * 1000};
        const int sel = select(0, &rd, nullptr, nullptr, &tv);
        if (sel < 0) break;
        if (sel == 0) continue;
        const int got = recv(c, chunk, sizeof chunk, 0);
        if (got <= 0) break;
        buf.append(chunk, static_cast<size_t>(got));
        for (size_t nl; open && (nl = buf.find('\n')) != std::string::npos;) {
            std::string line = buf.substr(0, nl);
            buf.erase(0, nl + 1);
            if (!line.empty() && line.back() == '\r') line.pop_back();
            if (!s.hello) {
                if (LooksLikeHttp(line) || !CheckHello(line, g_opt.token, &s.name, &s.quiet)) {
                    why = "no valid hello";
                    open = false;
                    break;
                }
                s.hello = true;
                {
                    std::lock_guard<std::mutex> lock(g_eventLock);
                    s.eventSeq = g_eventSeq;  // no replay of what happened before the hello
                }
                char b[96];
                snprintf(b, sizeof b, "{\"ok\":true,\"proto\":1,\"session\":%d", s.id);
                std::string extra = g_opt.hello_extra ? g_opt.hello_extra() : "";
                if (!Reply(&s, b + (extra.empty() ? "" : "," + extra) + "}")) open = false;
                LOG("editor_link: session %d hello from '%s'%s", s.id, s.name.c_str(), s.quiet ? " (quiet)" : "");
                continue;
            }
            const bool bye = Words(line).size() == 1 && Words(line)[0] == "bye";
            if (bye) lane.Finish();
            if (GroundLaneTakes(line, lane.Busy())) {
                lane.Push(line);
                continue;
            }
            if (!Reply(&s, Command(&s, line))) open = false;
            if (bye) {
                why = "bye";
                open = false;
            }
        }
        if (buf.size() > kMaxLine) {
            why = "line over 64 KB";
            break;
        }
    }
    if (s.hello) LOG("editor_link: session %d ('%s') ends: %s", s.id, s.name.c_str(), why);
    int me = s.id;
    if (g_cameraOwner.compare_exchange_strong(me, 0) && g_opt.on_camera_owner_lost) {
        LOG("editor_link: session %d owned the camera: handing it back to the game", s.id);
        g_opt.on_camera_owner_lost();
    }
    me = s.id;
    if (g_editorOwner.compare_exchange_strong(me, 0) && g_opt.on_editor_owner_lost) {
        LOG("editor_link: session %d owned editor mode: restoring the game", s.id);
        g_opt.on_editor_owner_lost();
    }
    me = s.id;
    if (g_ldOwner.compare_exchange_strong(me, 0) && g_opt.on_ld_owner_lost) {
        LOG("editor_link: session %d owned level design mode: ending it", s.id);
        g_opt.on_ld_owner_lost();
    }
    Forget(c);
    {
        std::lock_guard<std::mutex> lock(s.send);
        s.closed = true;
        closesocket(c);
    }
    lane.Finish();  // what was asked for before the end still happens (after the camera went back: that does not wait for it)
    --g_clients;
}

void Listen() {
    for (;;) {
        SOCKET c = accept(g_listen, nullptr, nullptr);
        if (c == INVALID_SOCKET) {
            if (g_stopping) return;
            Sleep(100);
            continue;
        }
        if ((g_opt.enabled && !g_opt.enabled()) || g_clients >= g_opt.max_clients) {
            closesocket(c);  // disabled or full: refuse without a word
            continue;
        }
        ++g_clients;
        {
            std::lock_guard<std::mutex> lock(g_socketsLock);
            g_sockets.push_back(c);
        }
        std::thread(Serve, c).detach();
    }
}

}  // namespace

bool LooksLikeHttp(const std::string& line) {
    for (const char* m : {"GET ", "POST ", "PUT ", "HEAD ", "OPTIONS ", "DELETE ", "PATCH ", "CONNECT ", "TRACE "}) {
        if (line.rfind(m, 0) == 0) return true;
    }
    return line.find(" HTTP/") != std::string::npos;
}

bool CheckHello(const std::string& line, const std::string& token, std::string* name, bool* quiet) {
    const std::vector<std::string> w = Words(line);
    if (w.size() < 2 || w[0] != "hello" || token.empty() || w[1] != token) return false;
    *name = w.size() > 2 ? w[2] : "";
    *quiet = false;
    for (size_t i = 3; i < w.size(); ++i) *quiet |= w[i] == "quiet";
    return true;
}

bool TakeId(std::string* line, long long* id) {
    if (line->empty() || (*line)[0] != '#') return false;
    char* end = nullptr;
    const long long v = strtoll(line->c_str() + 1, &end, 10);
    if (end == line->c_str() + 1 || (*end != ' ' && *end != 0)) return false;
    *id = v;
    line->erase(0, static_cast<size_t>(end - line->c_str()));
    while (!line->empty() && (*line)[0] == ' ') line->erase(0, 1);
    return true;
}

bool GroundLaneTakes(const std::string& line, bool busy) {
    std::string l = line;
    long long id = 0;
    const bool has_id = TakeId(&l, &id);
    const std::vector<std::string> w = Words(l);
    auto in = [](const std::string& x, std::initializer_list<const char*> of) {
        for (const char* o : of) {
            if (x == o) return true;
        }
        return false;
    };
    if (!busy)  // the commands that wait for the kernel's worker (sculpt3d_tool WorkerCall) or for finished patches (sculpt3d_live)
        return has_id && w.size() >= 2 && w[0] == "s3d" &&
               in(w[1], {"load", "apply", "preview", "ground", "ground_region", "clear", "undo", "redo", "bake", "revert"});
    // Busy: only what neither reads nor changes the ground passes (the camera, the selection, roads, objects that are there); `lo` waits, as
    // new objects count on the `world locadd` before them. Without an id the client counts on the order of the replies.
    return !has_id || w.empty() ||
           !in(w[0], {"ping", "status", "watch", "cam", "editor", "ld", "sel", "gizmo", "marker", "pick", "obj", "house", "rl"});
}

std::string CurrentCaller() {
    if (!tl_session) return "";
    return "link session " + std::to_string(tl_session->id) + " '" + tl_session->name + "'";
}

std::string WithId(const std::string& json, long long id) {
    if (json.empty() || json[0] != '{') return json;
    char b[40];
    snprintf(b, sizeof b, "{\"id\":%lld%s", id, json.size() > 2 ? "," : "");
    return b + json.substr(1);
}

void PushEvent(const std::string& json) {
    std::lock_guard<std::mutex> lock(g_eventLock);
    g_events.emplace_back(++g_eventSeq, json);
    if (g_events.size() > kEventRing) g_events.erase(g_events.begin(), g_events.begin() + (g_events.size() - kEventRing));
}

bool Start(const ServerOptions& o, std::string* err) {
    WSADATA wsa;
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) {
        *err = "WSAStartup failed";
        return false;
    }
    g_opt = o;
    g_stopping = false;
    g_listen = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (g_listen == INVALID_SOCKET) {
        *err = "socket failed";
        return false;
    }
    BOOL yes = TRUE;
    setsockopt(g_listen, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, reinterpret_cast<const char*>(&yes), sizeof yes);
    sockaddr_in a{};
    a.sin_family = AF_INET;
    a.sin_port = htons(o.port);
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);  // never other interfaces
    if (bind(g_listen, reinterpret_cast<sockaddr*>(&a), sizeof a) != 0 || listen(g_listen, 8) != 0) {
        char b[80];
        snprintf(b, sizeof b, "bind/listen on 127.0.0.1:%u failed (WSA %d)", o.port, WSAGetLastError());
        *err = b;
        closesocket(g_listen);
        g_listen = INVALID_SOCKET;
        return false;
    }
    int len = sizeof a;
    getsockname(g_listen, reinterpret_cast<sockaddr*>(&a), &len);
    g_port = ntohs(a.sin_port);
    std::thread(Listen).detach();
    return true;
}

uint16_t BoundPort() { return g_port; }

void Stop() {
    g_stopping = true;
    if (g_listen != INVALID_SOCKET) closesocket(g_listen);
    g_listen = INVALID_SOCKET;
    std::lock_guard<std::mutex> lock(g_socketsLock);
    for (SOCKET c : g_sockets) shutdown(c, SD_BOTH);
}

}  // namespace jc3mod::features::editor_link
