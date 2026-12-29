// Offline test of the editor link's TCP protocol (src/features/editor_link_server.cpp) with a stub dispatcher, no game.
//   editor_link_test                    self-test, exit 0 = all checks passed
//   editor_link_test --serve PORT TOKEN stub server until stdin closes (for `python tools\game_link.py selftest`)
#include <winsock2.h>
#include <ws2tcpip.h>

#include <Windows.h>

#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <string>

#include "d1_stub.h"
#include "features/editor_link_server.h"
#include "features/sel_state.h"

namespace link = jc3mod::features::editor_link;

namespace {

std::atomic<int> g_camLost{0}, g_editorLost{0}, g_ldLost{0};
int g_failed = 0;

// The in-game selection (docs/work-plans/ingame-gizmos.md §2.6): the real sel_state grammar, plus `stub click U V` (a mouse-mode click:
// the canned pick -> a pushed sel_click event), `stub key delete|undo|redo`, `stub input mouse|fly`, `stub ev {json}` (any event).
std::string StubSel(const std::string& line, bool* handled) {
    static std::mutex m;
    static jc3mod::sel::State state;
    static bool mouse = false;
    *handled = true;
    const std::vector<std::string> a = d1_stub::Words(line);
    if (a.empty()) return *handled = false, "";
    if (a[0] == "stub" && a.size() >= 2) {
        if (a[1] == "click" && a.size() == 4) {
            std::vector<jc3mod::sel::ClickItem> items;
            std::string err;
            const std::string pick = d1_stub::Pick({"pick", a[2], a[3]});
            if (!jc3mod::sel::ClickFromPick(pick, &items, &err)) return "{\"ok\":false,\"error\":\"" + err + "\"}";
            link::PushEvent(jc3mod::sel::EvSelClick(items, false));
            return "{\"ok\":true}";
        }
        if (a[1] == "key" && a.size() == 3) return link::PushEvent(jc3mod::sel::EvKey(a[2].c_str())), "{\"ok\":true}";
        if (a[1] == "input" && a.size() == 3) {
            mouse = a[2] == "mouse";
            link::PushEvent(jc3mod::sel::EvInput(a[2].c_str()));
            return "{\"ok\":true}";
        }
        if (a[1] == "ev" && line.size() > 9) return link::PushEvent(line.substr(line.find("ev ") + 3)), "{\"ok\":true}";
        return "{\"ok\":false,\"error\":\"usage: stub click U V | key ACTION | input MODE | ev JSON\"}";
    }
    if (jc3mod::sel::IsObjEditCommand(a)) return jc3mod::sel::ObjEditStub(a);
    std::lock_guard<std::mutex> lock(m);
    jc3mod::sel::Effects fx;
    const std::string r = jc3mod::sel::Exec(&state, a, false, mouse ? "mouse" : "fly", &fx);
    if (r.empty()) *handled = false;
    return r;
}

std::string Stub(const std::string& line, bool) {
    bool handled = false;
    const std::string sr = StubSel(line, &handled);
    if (handled) return sr;
    const std::string d1 = d1_stub::Reply(line);
    if (!d1.empty()) return d1;
    if (line == "ping") return "{\"ok\":true,\"pid\":1}";
    if (line.rfind("s3d ", 0) == 0) {  // a kernel command: `s3d ground_region MS ...` answers after MS, as the sculpt worker does
        const int ms = atoi(line.c_str() + line.rfind(' ') + 1);
        if (ms > 0) Sleep(ms);
        return "{\"ok\":true,\"echo\":\"" + line + "\",\"caller\":\"" + link::CurrentCaller() + "\"}";
    }
    if (line == "status") return "{\"ok\":true,\"frames\":42,\"pos\":[1.00,2.00,3.00]}";
    if (line.rfind("cam target", 0) == 0 || line.rfind("cam lookat", 0) == 0 || line.rfind("cam goto", 0) == 0) return "{\"ok\":true,\"echo\":\"" + line + "\"}";
    if (line.rfind("cam ", 0) == 0) return "{\"ok\":true}";
    if (line == "editor on" || line == "editor off") return "{\"ok\":true,\"editor\":" + std::string(line == "editor on" ? "true" : "false") + "}";
    if (line == "editor bad") return "{\"ok\":false,\"error\":\"stub\"}";
    if (line == "fail") return "{\"ok\":false,\"error\":\"stub\"}";
    if (line == "caller") return "{\"ok\":true,\"caller\":\"" + link::CurrentCaller() + "\"}";  // what the `quit` log names
    return "{\"ok\":true,\"echo\":\"" + line + "\"}";
}

void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}

struct Client {
    SOCKET s = INVALID_SOCKET;
    std::string buf;
    explicit Client(uint16_t port) {
        s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        sockaddr_in a{};
        a.sin_family = AF_INET;
        a.sin_port = htons(port);
        a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        if (connect(s, reinterpret_cast<sockaddr*>(&a), sizeof a) != 0) {
            closesocket(s);
            s = INVALID_SOCKET;
        }
    }
    ~Client() {
        if (s != INVALID_SOCKET) closesocket(s);
    }
    void Send(const std::string& t) { send(s, t.data(), static_cast<int>(t.size()), 0); }
    // Next line; "" on timeout, "<closed>" when the server closed the connection.
    std::string Line(int timeout_ms = 2000) {
        const ULONGLONG end = GetTickCount64() + timeout_ms;
        for (;;) {
            const size_t nl = buf.find('\n');
            if (nl != std::string::npos) {
                std::string l = buf.substr(0, nl);
                buf.erase(0, nl + 1);
                return l;
            }
            const ULONGLONG now = GetTickCount64();
            if (now >= end) return "";
            fd_set rd;
            FD_ZERO(&rd);
            FD_SET(s, &rd);
            const int wait = static_cast<int>(end - now);
            timeval tv{wait / 1000, (wait % 1000) * 1000};
            if (select(0, &rd, nullptr, nullptr, &tv) <= 0) continue;
            char c[4096];
            const int n = recv(s, c, sizeof c, 0);
            if (n <= 0) return "<closed>";
            buf.append(c, static_cast<size_t>(n));
        }
    }
};

bool Starts(const std::string& s, const char* p) { return s.rfind(p, 0) == 0; }

int SelfTest() {
    // pure helpers
    std::string name;
    bool quiet = false;
    Check(link::CheckHello("hello abc editor quiet", "abc", &name, &quiet) && name == "editor" && quiet, "hello parse");
    Check(!link::CheckHello("hello abd", "abc", &name, &quiet), "hello wrong token");
    Check(!link::CheckHello("hello abc", "", &name, &quiet), "hello with empty server token refused");
    Check(link::LooksLikeHttp("POST / HTTP/1.1") && link::LooksLikeHttp("GET /x HTTP/1.0") && !link::LooksLikeHttp("status"),
          "http detection");
    std::string l = "#17 status";
    long long id = 0;
    Check(link::TakeId(&l, &id) && id == 17 && l == "status", "id prefix");
    l = "#x status";
    Check(!link::TakeId(&l, &id) && l == "#x status", "bad id prefix left alone");
    Check(link::WithId("{\"ok\":true}", 5) == "{\"id\":5,\"ok\":true}" && link::WithId("{}", 5) == "{\"id\":5}", "WithId");

    link::ServerOptions o;
    o.port = 0;
    o.token = "t0k";
    o.max_clients = 2;
    o.dispatch = Stub;
    o.on_camera_owner_lost = [] { ++g_camLost; };
    o.on_editor_owner_lost = [] { ++g_editorLost; };
    o.on_ld_owner_lost = [] { ++g_ldLost; };
    o.hello_extra = [] { return std::string("\"pid\":1"); };
    std::string err;
    if (!link::Start(o, &err)) {
        printf("FAIL  start: %s\n", err.c_str());
        return 1;
    }
    const uint16_t port = link::BoundPort();
    printf("stub server on 127.0.0.1:%u\n", port);
    {
        Client c(port);
        c.Send("hello wrong\nping\n");
        Check(c.Line() == "<closed>", "wrong token: closed without a reply");
    }
    {
        Client c(port);
        c.Send("POST / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\nquit\n");
        Check(c.Line() == "<closed>", "HTTP request: closed without a reply");
    }
    {
        Client c(port);
        c.Send("hello t0k test\r\n");
        const std::string h = c.Line();
        Check(Starts(h, "{\"ok\":true,\"proto\":1,\"session\":") && h.find("\"pid\":1}") != std::string::npos, "hello reply");
        c.Send("#7 ping\nstatus\nfail\n");
        Check(c.Line() == "{\"id\":7,\"ok\":true,\"pid\":1}", "#id echoed first");
        Check(Starts(c.Line(), "{\"ok\":true,\"frames\":42"), "plain command");
        Check(Starts(c.Line(), "{\"ok\":false"), "error reply passed through");
        c.Send("watch pose 20\n");
        Check(c.Line() == "{\"ok\":true}", "watch reply");
        int poses = 0;
        const ULONGLONG t0 = GetTickCount64();
        while (GetTickCount64() - t0 < 600) {
            const std::string e = c.Line(300);
            if (Starts(e, "{\"ev\":\"pose\",\"frames\":42")) ++poses;
        }
        Check(poses >= 6 && poses <= 16, ("pose events at 20 Hz for 0.6 s: " + std::to_string(poses)).c_str());
        c.Send("watch off\n");
        std::string r;
        do r = c.Line(); while (Starts(r, "{\"ev\""));
        Check(r == "{\"ok\":true}", "watch off");
        Check(c.Line(700) == "", "no events after watch off");
        c.Send("watch pose 99\n");
        Check(Starts(c.Line(), "{\"ok\":false"), "watch rate out of range refused");
        c.Send("cam fixed 1 2 3 0 0\n");
        Check(c.Line() == "{\"ok\":true}", "cam command");
    }
    Sleep(300);
    Check(g_camLost == 1, "camera handed back when its owner disconnects");
    {
        Client c(port);
        c.Send("hello t0k a\ncam fixed 1 2 3 0 0\ncam off\nbye\n");
        c.Line(), c.Line(), c.Line();
        Check(c.Line() == "{\"ok\":true}" && c.Line() == "<closed>", "bye closes");
    }
    Sleep(300);
    Check(g_camLost == 1, "no hand-back after cam off");
    {
        // L1b: editor mode has an owner like the camera
        Client c(port);
        c.Send("hello t0k ed\neditor on\neditor bad\n");
        c.Line();
        Check(c.Line() == "{\"ok\":true,\"editor\":true}", "editor on reply");
        c.Line();
    }
    Sleep(300);
    Check(g_editorLost == 1, "editor mode restored when its owner disconnects");
    {
        Client c(port);
        c.Send("hello t0k ed\neditor on\neditor off\nbye\n");
        c.Line(), c.Line(), c.Line(), c.Line();
    }
    Sleep(300);
    Check(g_editorLost == 1, "no restore after editor off");
    {
        // LD-a: level design mode has an owner like editor mode (`ld set` / `ld status` do not take ownership)
        Client c(port);
        c.Send("hello t0k ld\nld set hud 1\nld on hud=0 flycam=1\nld status\n");
        c.Line(), c.Line(), c.Line(), c.Line();
    }
    Sleep(300);
    Check(g_ldLost == 1, "level design mode ended when its owner disconnects");
    {
        Client c(port);
        c.Send("hello t0k ld\nld set hud 1\nld status\nld on\nld off\nbye\n");
        for (int i = 0; i < 6; ++i) c.Line();
    }
    Sleep(300);
    Check(g_ldLost == 1, "no ld end after ld off (nor for ld set / status alone)");
    {
        Client a(port), b(port);
        a.Send("hello t0k a\n");
        b.Send("hello t0k b\n");
        Check(Starts(a.Line(), "{\"ok\":true") && Starts(b.Line(), "{\"ok\":true"), "two clients at once");
        Client x(port);
        x.Send("hello t0k x\n");
        Check(x.Line() == "<closed>", "third client refused (max_clients 2)");
        a.Send("ping\n");
        b.Send("ping\n");
        Check(Starts(a.Line(), "{\"ok\":true,\"pid\"") && Starts(b.Line(), "{\"ok\":true,\"pid\""), "both still served");
    }
    Sleep(300);
    {
        Client c(port);
        c.Send("hello t0k quitter\ncaller\n");
        c.Line();
        const std::string r = c.Line();
        Check(r.find("link session ") != std::string::npos && r.find("'quitter'") != std::string::npos, "dispatch knows its session (quit source log)");
        Check(link::CurrentCaller().empty(), "no caller outside a session thread");
    }
    Sleep(300);
    {
        // D1 canned replies (tests/d1_stub.h)
        Client c(port);
        c.Send("hello t0k d1\npick\npick 0.1 0.5\npick 0.5 0.95\nobj get 63c509f58e48\nobj get 000000000001\n");
        c.Line();
        Check(Starts(c.Line(), "{\"ok\":true,\"hit\":true,\"kind\":\"object\""), "stub pick: our container at the crosshair");
        Check(Starts(c.Line(), "{\"ok\":true,\"hit\":true,\"kind\":\"terrain\""), "stub pick left: terrain");
        Check(Starts(c.Line(), "{\"ok\":true,\"hit\":false"), "stub pick bottom: no hit");
        Check(Starts(c.Line(), "{\"ok\":true,\"found\":true"), "stub obj get: container found");
        Check(Starts(c.Line(), "{\"ok\":true,\"found\":false"), "stub obj get: unknown not found");
        c.Send("obj move 63c509f58e48 1 0 0 0 0 1 0 0 0 0 1 0 5 6 7 1\nobj get x:63c509f58e48\n"
               "obj move 000000000bad 1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1\nframe 320\n");
        Check(c.Line().find("\"route\":\"rigid_static\"") != std::string::npos, "stub obj move");
        Check(c.Line().find("\"xf\":[1.0000,0.0000,0.0000,0.0000,0.0000,1.0000,0.0000,0.0000,0.0000,0.0000,1.0000,0.0000,5.0000,"
                            "6.0000,7.0000,1.0000]") != std::string::npos,
              "stub obj get after move (loc:oid form)");
        Check(Starts(c.Line(), "{\"ok\":false"), "stub obj move: refused class");
        const std::string f = c.Line(5000);
        Check(Starts(f, "{\"ok\":true,\"w\":320,\"h\":180") && f.find("\"jpg_b64\":\"/9j/") != std::string::npos, "stub frame: JPEG");
    }
    Sleep(300);
    {
        // in-game selection (stub): sel / gizmo grammar, pushed events (sel_click, key, input, gizmo)
        Client c(port), d(port);
        c.Send("hello t0k sel\n");
        d.Send("hello t0k sel2\n");
        c.Line();
        d.Line();
        c.Send("sel get\nsel set 0 63c509f58e48:e\nsel set 0 63c509f58e48:e 22c44c0a93ed\nsel name 63c509f58e48 My chair\n"
               "gizmo mode rotate\ngizmo snap 0.5 15 0\nobj hide 63c509f58e48\nobj scale 63c509f58e48 abc\nsel clear\n");
        Check(c.Line().find("\"items\":[],\"primary\":-1") != std::string::npos, "stub sel get: empty");
        const std::string s1 = c.Line();
        Check(s1.find("\"oid\":\"63c509f58e48\"") != std::string::npos && s1.find("\"editable\":true") != std::string::npos, "stub sel set");
        Check(c.Line().find("\"oid\":\"22c44c0a93ed\"") != std::string::npos, "stub sel set N = 2 (SL-B1: a group)");
        Check(c.Line().find("\"name\":\"My chair\"") != std::string::npos, "stub sel name");
        Check(c.Line().find("\"gizmo\":{\"mode\":\"rotate\"") != std::string::npos, "stub gizmo mode");
        Check(c.Line().find("\"snap\":[0.5,15,0]") != std::string::npos, "stub gizmo snap");
        Check(c.Line().find("\"collision\":\"removed with the body\"") != std::string::npos, "stub obj hide");
        Check(c.Line().find("usage: obj scale") != std::string::npos, "stub obj scale: usage");
        Check(c.Line().find("\"items\":[],\"primary\":-1") != std::string::npos, "stub sel clear");
        c.Send("stub click 0.5 0.5\nstub key undo\nstub input mouse\nstub click 0.1 0.5\n");
        Check(Starts(c.Line(), "{\"ok\":true"), "stub click ok");
        const std::string ev = d.Line();
        Check(Starts(ev, "{\"ev\":\"sel_click\",\"items\":[{\"oid\":\"63c509f58e48\",\"loc\":\"locations/world_locations/jc3mod_island/island_props\","
                         "\"kind\":\"object\"") && ev.find("\"add\":false}") != std::string::npos,
              "sel_click event reaches the other session");
        Check(d.Line() == "{\"ev\":\"key\",\"action\":\"undo\"}", "key event");
        Check(d.Line() == "{\"ev\":\"input\",\"mode\":\"mouse\"}", "input event");
        Check(d.Line().find("\"items\":[]") != std::string::npos, "terrain click = sel_click with no items");
    }
    Sleep(300);
    {
        // A kernel command (`s3d ground_region`: 5.8 s in the user's log of 2026-12-29) must not hold back what the user does meanwhile:
        // the events of a road point's drag, the pose, roads and the camera. Whatever could depend on the ground keeps its place behind it.
        Check(link::GroundLaneTakes("#1 s3d ground_region a.bin 768 768 0 0 1 k", false) && !link::GroundLaneTakes("s3d ground_region a.bin", false) &&
                  !link::GroundLaneTakes("#1 s3d state", false) && !link::GroundLaneTakes("#1 lt apply x", false),
              "only a kernel command with an id starts the ground lane");
        Check(link::GroundLaneTakes("#1 lt apply x", true) && link::GroundLaneTakes("#1 s3d state", true) && link::GroundLaneTakes("status", true) &&
                  !link::GroundLaneTakes("#1 rl handles clear", true) && !link::GroundLaneTakes("#1 status", true),
              "behind it: what could depend on the ground, and what has no id");
        Client c(port);
        c.Send("hello t0k lane\nwatch pose 20\n");
        c.Line(), c.Line();
        const ULONGLONG t0 = GetTickCount64();
        c.Send("#1 s3d ground_region 700\n#2 lt apply x\n#3 rl handles set a\n#4 s3d ground_region 1\n#5 rl set y\n");
        link::PushEvent("{\"ev\":\"rl_edit\",\"kind\":\"move\",\"phase\":\"end\"}");
        std::string order, first;
        int poses = 0;
        ULONGLONG t_ev = 0, t_rl = 0, t_s3d = 0;
        while (order.size() < 6 && GetTickCount64() - t0 < 4000) {
            const std::string e = c.Line(300);
            const ULONGLONG t = 1 + GetTickCount64() - t0;
            if (Starts(e, "{\"ev\":\"pose\"")) poses += t < 650;
            else if (Starts(e, "{\"ev\":\"rl_edit\"")) order += 'e', t_ev = t;
            else if (Starts(e, "{\"id\":")) {
                order += e[6];
                if (e[6] == '3') t_rl = t;
                if (e[6] == '1') t_s3d = t, first = e;
            }
        }
        Check(t_ev && t_ev < 300, ("an event leaves while the kernel works: after " + std::to_string(t_ev) + " ms").c_str());
        Check(t_rl && t_rl < 300, ("a road command is answered meanwhile: after " + std::to_string(t_rl) + " ms").c_str());
        Check(t_s3d >= 650 && poses >= 5, ("the pose goes on: " + std::to_string(poses) + " in " + std::to_string(t_s3d) + " ms").c_str());
        Check(order.find('1') < order.find('2') && order.find('2') < order.find('4') && order.find('5') < order.find('1') && order.size() == 6,
              ("the ground's commands keep their order, the roads' theirs: " + order).c_str());
        Check(first.find("'lane'") != std::string::npos, "the lane knows its session too");
        c.Send("watch off\n");
        std::string r;
        do r = c.Line(); while (Starts(r, "{\"ev\""));
        c.Send("#6 s3d ground_region 200\nbye\n");
        Check(Starts(c.Line(), "{\"id\":6,") && c.Line() == "{\"ok\":true}" && c.Line() == "<closed>", "bye waits for the kernel's reply");
        const int cam = g_camLost;
        {
            Client d(port);
            d.Send("hello t0k gone\n#1 cam fixed 1 2 3 0 0\n#2 s3d ground_region 900\n");
            d.Line(), d.Line();
        }
        Sleep(300);
        Check(g_camLost == cam + 1, "a client that goes away meanwhile: the camera goes back at once");
        Sleep(800);
    }
    Sleep(300);
    {
        Client c(port);
        c.Send("hello t0k big\n");
        c.Line();
        c.Send(std::string(70000, 'x'));
        Check(c.Line() == "<closed>", "line over 64 KB closes");
    }
    link::Stop();
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "ALL PASS", g_failed);
    return g_failed ? 1 : 0;
}

}  // namespace

int main(int argc, char** argv) {
    setvbuf(stdout, nullptr, _IONBF, 0);
    if (argc == 4 && strcmp(argv[1], "--serve") == 0) {
        link::ServerOptions o;
        o.port = static_cast<uint16_t>(atoi(argv[2]));
        o.token = argv[3];
        o.dispatch = Stub;
        o.on_camera_owner_lost = [] { printf("camera owner lost\n"); };
        o.on_editor_owner_lost = [] { printf("editor owner lost\n"); };
        o.on_ld_owner_lost = [] { printf("ld owner lost\n"); };
        std::string err;
        if (!link::Start(o, &err)) {
            printf("start failed: %s\n", err.c_str());
            return 1;
        }
        printf("serving on 127.0.0.1:%u\n", link::BoundPort());
        while (getchar() != EOF) {
        }
        link::Stop();
        return 0;
    }
    return SelfTest();
}
