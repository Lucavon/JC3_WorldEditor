// Feature "harness": remote control over a local named pipe, for tools/game.py (docs/harness.md).
//
// A server thread owns \\.\pipe\<[harness] pipe> (local clients only, one at a time) and reads one command per
// line; every command gets exactly one JSON line back. Commands that change game state only set the request
// flags the hotkeys use (teleport, hot_reload, location_reload, npc_spawn), so they run on the same game threads
// as the hotkeys, without needing window focus.
//
// Screenshots: coords' engine-present hook hands us the Graphics::HDevice_t every frame. Its m_SwapChain (+0x20,
// May PDB; accepted only if the swap chain's device is HDevice::m_D3DDevice +0x28, which jc3-console-thingy uses on
// retail) gets its IDXGISwapChain::Present vtable slot replaced. The first Present after a request copies back
// buffer 0 to a staging texture on the render thread (it owns the immediate context there); the server thread
// encodes the pixels as PNG with WIC.
//
// Idle auto-close (`autoclose MIN`, armed by game.py start for games it launched; OLED burn-in protection): a watchdog
// posts WM_CLOSE once MIN minutes passed without a harness command, unless the game window is in the foreground and
// had user input within that time (someone is playing); if the game still runs 90 s later it terminates itself.
#include "features/harness.h"

#include <Windows.h>
#include <d3d11.h>
#include <dxgi.h>
#include <wincodec.h>
#include <TlHelp32.h>

#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <vector>

#include "config.h"
#include "features/camera.h"
#include "features/coords.h"
#include "features/editor_link_server.h"
#include "features/editor_ops.h"
#include "features/game_jobs.h"
#include "features/hot_reload.h"
#include "features/ld_select.h"
#include "features/fpv_hud.h"
#include "features/level_design.h"
#include "features/live_frame.h"
#include "features/live_objects.h"
#include "features/live_spawn.h"
#include "features/place_tool.h"
#include "features/ui_hd.h"
#include "features/sculpt3d_tool.h"
#include "features/live_locations.h"
#include "features/live_roads.h"
#include "features/house_live.h"
#include "features/settle_live.h"
#include "features/live_terrain.h"
#include "features/live_veg.h"
#include "features/location_reload.h"
#include "features/map_ui.h"
#include "features/ai_probe.h"
#include "features/spawn_probe.h"
#include "features/nav_probe.h"
#include "features/terrain_probe.h"
#include "features/world_size.h"
#include "features/craters.h"
#include "features/sculpt3d_live.h"
#include "features/npc_spawn.h"
#include "features/obj_damage.h"
#include "features/fpv.h"
#include "features/spawn_math.h"
#include "features/teleport.h"
#include "features/toggles.h"
#include "features/world_reload.h"
#include "features/world_time.h"
#include "log.h"

namespace jc3mod::features::harness {
namespace {

constexpr size_t kDeviceSwapChain = 0x20;  // Graphics::HDevice_t::m_SwapChain
constexpr size_t kDeviceD3DDevice = 0x28;  // Graphics::HDevice_t::m_D3DDevice
constexpr size_t kSlotPresent = 8;         // IDXGISwapChain::Present
constexpr DWORD kShotTimeoutMs = 5000;

using PFN_Present = HRESULT(STDMETHODCALLTYPE*)(IDXGISwapChain*, UINT, UINT);

PFN_Present g_origPresent = nullptr;
thread_local std::string tl_pipeClient;  // the pipe thread's client (PipeClient), for the `quit` log
std::atomic<bool> g_hookTried{false};
std::atomic<bool> g_hooked{false};
std::atomic<uint64_t> g_frames{0};
std::wstring g_root;  // game folder, with trailing backslash
std::atomic<ULONGLONG> g_lastCommand{0};  // GetTickCount64 of the last pipe command
std::atomic<float> g_autocloseMin{0};     // 0 = off

// Command history for the overlay (ring buffer; polling commands like status are left out).
char g_history[kHistory][kHistoryChars];
int g_historyCount = 0, g_historyNext = 0;
SRWLOCK g_historyLock = SRWLOCK_INIT;
std::atomic<bool> g_historyShown{true};

// Screenshot hand-over: the server sets g_shotWanted, the render thread fills g_shot under g_shotLock and signals.
struct Shot {
    int width = 0, height = 0;  // after scaling
    int scale = 1;              // box-filter factor requested
    std::vector<uint8_t> bgr;   // 24-bit BGR, rows top-down, stride width * 3
    std::string error;
};
Shot g_shot;
SRWLOCK g_shotLock = SRWLOCK_INIT;
std::atomic<bool> g_shotWanted{false};
HANDLE g_shotDone = nullptr;
SRWLOCK g_shotCallLock = SRWLOCK_INIT;  // one `shot` at a time (pipe and editor_link both dispatch commands)

// --- render thread ---------------------------------------------------------------------------------------------

// Source pixel -> r, g, b (8 bit). False for formats we don't convert.
bool PixelReader(DXGI_FORMAT f, void (**read)(const uint8_t*, uint8_t*)) {
    switch (f) {
        case DXGI_FORMAT_R8G8B8A8_TYPELESS:
        case DXGI_FORMAT_R8G8B8A8_UNORM:
        case DXGI_FORMAT_R8G8B8A8_UNORM_SRGB:
            *read = [](const uint8_t* p, uint8_t* rgb) { rgb[0] = p[0], rgb[1] = p[1], rgb[2] = p[2]; };
            return true;
        case DXGI_FORMAT_B8G8R8A8_TYPELESS:
        case DXGI_FORMAT_B8G8R8A8_UNORM:
        case DXGI_FORMAT_B8G8R8A8_UNORM_SRGB:
        case DXGI_FORMAT_B8G8R8X8_TYPELESS:
        case DXGI_FORMAT_B8G8R8X8_UNORM:
        case DXGI_FORMAT_B8G8R8X8_UNORM_SRGB:
            *read = [](const uint8_t* p, uint8_t* rgb) { rgb[0] = p[2], rgb[1] = p[1], rgb[2] = p[0]; };
            return true;
        case DXGI_FORMAT_R10G10B10A2_TYPELESS:
        case DXGI_FORMAT_R10G10B10A2_UNORM:
            *read = [](const uint8_t* p, uint8_t* rgb) {
                const uint32_t v = *reinterpret_cast<const uint32_t*>(p);
                rgb[0] = static_cast<uint8_t>((v >> 2) & 0xff), rgb[1] = static_cast<uint8_t>((v >> 12) & 0xff),
                rgb[2] = static_cast<uint8_t>((v >> 22) & 0xff);
            };
            return true;
        default:
            return false;
    }
}

template <class T>
void Release(T*& p) {
    if (p) p->Release();
    p = nullptr;
}

void Capture(IDXGISwapChain* sc, Shot* s) {
    ID3D11Texture2D *back = nullptr, *resolved = nullptr, *staging = nullptr;
    ID3D11Device* dev = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    char err[128] = "";
    D3D11_TEXTURE2D_DESC d{};
    void (*read)(const uint8_t*, uint8_t*) = nullptr;
    if (FAILED(sc->GetBuffer(0, __uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&back)))) {
        snprintf(err, sizeof err, "GetBuffer failed");
    } else {
        back->GetDevice(&dev);
        dev->GetImmediateContext(&ctx);
        back->GetDesc(&d);
        if (!PixelReader(d.Format, &read)) snprintf(err, sizeof err, "back buffer format %d not supported", d.Format);
    }
    ID3D11Texture2D* src = back;
    if (!err[0] && d.SampleDesc.Count > 1) {
        D3D11_TEXTURE2D_DESC r = d;
        r.SampleDesc = {1, 0};
        r.Usage = D3D11_USAGE_DEFAULT;
        r.BindFlags = r.CPUAccessFlags = r.MiscFlags = 0;
        if (FAILED(dev->CreateTexture2D(&r, nullptr, &resolved))) {
            snprintf(err, sizeof err, "resolve texture failed");
        } else {
            ctx->ResolveSubresource(resolved, 0, back, 0, d.Format);
            src = resolved;
        }
    }
    if (!err[0]) {
        D3D11_TEXTURE2D_DESC st = d;
        st.SampleDesc = {1, 0};
        st.MipLevels = st.ArraySize = 1;
        st.Usage = D3D11_USAGE_STAGING;
        st.BindFlags = st.MiscFlags = 0;
        st.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        if (FAILED(dev->CreateTexture2D(&st, nullptr, &staging))) snprintf(err, sizeof err, "staging texture failed");
    }
    D3D11_MAPPED_SUBRESOURCE m{};
    if (!err[0]) {
        ctx->CopySubresourceRegion(staging, 0, 0, 0, 0, src, 0, nullptr);
        if (FAILED(ctx->Map(staging, 0, D3D11_MAP_READ, 0, &m))) snprintf(err, sizeof err, "Map failed");
    }
    if (!err[0]) {
        // Box filter by `scale` (1 = full size).
        const int k = s->scale;
        const int w = static_cast<int>(d.Width) / k, h = static_cast<int>(d.Height) / k;
        s->width = w;
        s->height = h;
        s->bgr.assign(static_cast<size_t>(w) * h * 3, 0);
        std::vector<uint32_t> acc(static_cast<size_t>(w) * 3);
        for (int y = 0; y < h; ++y) {
            std::fill(acc.begin(), acc.end(), 0u);
            for (int dy = 0; dy < k; ++dy) {
                const uint8_t* row = static_cast<const uint8_t*>(m.pData) + static_cast<size_t>(y * k + dy) * m.RowPitch;
                for (int x = 0; x < w * k; ++x) {
                    uint8_t rgb[3];
                    read(row + x * 4, rgb);
                    uint32_t* a = &acc[static_cast<size_t>(x / k) * 3];
                    a[0] += rgb[2], a[1] += rgb[1], a[2] += rgb[0];  // BGR
                }
            }
            uint8_t* out = &s->bgr[static_cast<size_t>(y) * w * 3];
            for (size_t i = 0; i < acc.size(); ++i) out[i] = static_cast<uint8_t>(acc[i] / (k * k));
        }
        ctx->Unmap(staging, 0);
    }
    s->error = err;
    Release(staging);
    Release(resolved);
    Release(back);
    Release(ctx);
    Release(dev);
}

HRESULT STDMETHODCALLTYPE PresentHook(IDXGISwapChain* sc, UINT sync, UINT flags) {
    g_frames.fetch_add(1, std::memory_order_relaxed);
    if (g_shotWanted.load() && !(flags & DXGI_PRESENT_TEST)) {
        AcquireSRWLockExclusive(&g_shotLock);
        if (g_shotWanted.exchange(false)) {
            Capture(sc, &g_shot);
            SetEvent(g_shotDone);
        }
        ReleaseSRWLockExclusive(&g_shotLock);
    }
    if (!(flags & DXGI_PRESENT_TEST)) live_frame::OnPresent(sc);  // D1 live view (cheap unless a frame is wanted)
    return g_origPresent(sc, sync, flags);
}

// SEH-only: reads the two HDevice fields.
bool ReadDevice(void* device, IDXGISwapChain** sc, ID3D11Device** dev) {
    __try {
        *sc = *reinterpret_cast<IDXGISwapChain**>(static_cast<uint8_t*>(device) + kDeviceSwapChain);
        *dev = *reinterpret_cast<ID3D11Device**>(static_cast<uint8_t*>(device) + kDeviceD3DDevice);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return *sc && *dev;
}

// False while the device has no swap chain yet (try again next frame); true once decided either way.
bool HookSwapChain(void* device) {
    IDXGISwapChain* sc = nullptr;
    ID3D11Device* dev = nullptr;
    if (!ReadDevice(device, &sc, &dev)) return false;
    ID3D11Device* scDev = nullptr;
    if (FAILED(sc->GetDevice(__uuidof(ID3D11Device), reinterpret_cast<void**>(&scDev))) || scDev != dev) {
        LOG("harness: HDevice+0x20 (%p) is not the swap chain of HDevice+0x28 (%p, got %p); no screenshots", sc, dev, scDev);
        Release(scDev);
        return true;
    }
    Release(scDev);
    auto slot = *reinterpret_cast<void***>(sc) + kSlotPresent;
    DWORD old;
    if (!VirtualProtect(slot, sizeof(void*), PAGE_READWRITE, &old)) {
        LOG("harness: VirtualProtect on the swap chain vtable failed (%lu)", GetLastError());
        return true;
    }
    g_origPresent = reinterpret_cast<PFN_Present>(*slot);
    *slot = reinterpret_cast<void*>(&PresentHook);
    VirtualProtect(slot, sizeof(void*), old, &old);
    g_hooked = true;
    LOG("harness: swap chain %p Present hooked (was %p)", sc, reinterpret_cast<void*>(g_origPresent));
    return true;
}

// --- server thread ---------------------------------------------------------------------------------------------

std::string Json(const std::string& s) {
    std::string o = "\"";
    for (unsigned char c : s) {
        if (c == '"' || c == '\\') {
            o += '\\';
            o += static_cast<char>(c);
        } else if (c < 0x20) {
            char b[8];
            snprintf(b, sizeof b, "\\u%04x", c);
            o += b;
        } else {
            o += static_cast<char>(c);
        }
    }
    return o + "\"";
}

std::string Error(const std::string& msg) { return "{\"ok\":false,\"error\":" + Json(msg) + "}"; }

std::string Narrow(const std::wstring& w) {
    int n = WideCharToMultiByte(CP_UTF8, 0, w.c_str(), -1, nullptr, 0, nullptr, nullptr);
    std::string s(n > 0 ? n - 1 : 0, '\0');
    if (n > 1) WideCharToMultiByte(CP_UTF8, 0, w.c_str(), -1, s.data(), n, nullptr, nullptr);
    return s;
}

std::wstring Widen(const std::string& s) {
    int n = MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, nullptr, 0);
    std::wstring w(n > 0 ? n - 1 : 0, L'\0');
    if (n > 1) MultiByteToWideChar(CP_UTF8, 0, s.c_str(), -1, w.data(), n);
    return w;
}

void MakeDirs(const std::wstring& dir) {
    for (size_t i = 3; i <= dir.size(); ++i) {
        if (i == dir.size() || dir[i] == L'\\' || dir[i] == L'/') CreateDirectoryW(dir.substr(0, i).c_str(), nullptr);
    }
}

std::string WritePng(const std::wstring& path, const Shot& s) {
    IWICImagingFactory* f = nullptr;
    IWICStream* stream = nullptr;
    IWICBitmapEncoder* enc = nullptr;
    IWICBitmapFrameEncode* frame = nullptr;
    HRESULT hr = CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&f));
    if (SUCCEEDED(hr)) hr = f->CreateStream(&stream);
    if (SUCCEEDED(hr)) hr = stream->InitializeFromFilename(path.c_str(), GENERIC_WRITE);
    if (SUCCEEDED(hr)) hr = f->CreateEncoder(GUID_ContainerFormatPng, nullptr, &enc);
    if (SUCCEEDED(hr)) hr = enc->Initialize(stream, WICBitmapEncoderNoCache);
    if (SUCCEEDED(hr)) hr = enc->CreateNewFrame(&frame, nullptr);
    if (SUCCEEDED(hr)) hr = frame->Initialize(nullptr);
    if (SUCCEEDED(hr)) hr = frame->SetSize(s.width, s.height);
    WICPixelFormatGUID fmt = GUID_WICPixelFormat24bppBGR;
    if (SUCCEEDED(hr)) hr = frame->SetPixelFormat(&fmt);
    if (SUCCEEDED(hr) && fmt != GUID_WICPixelFormat24bppBGR) hr = E_UNEXPECTED;
    if (SUCCEEDED(hr)) {
        hr = frame->WritePixels(s.height, s.width * 3, static_cast<UINT>(s.bgr.size()), const_cast<BYTE*>(s.bgr.data()));
    }
    if (SUCCEEDED(hr)) hr = frame->Commit();
    if (SUCCEEDED(hr)) hr = enc->Commit();
    Release(frame);
    Release(enc);
    Release(stream);
    Release(f);
    if (FAILED(hr)) {
        char b[64];
        snprintf(b, sizeof b, "PNG write failed (hr 0x%08lx)", static_cast<unsigned long>(hr));
        return b;
    }
    return "";
}

std::string ScreenshotLocked(const std::vector<std::string>& args) {
    if (!g_hooked) return Error("swap chain not hooked (no frame presented yet, or see jc3mod.log)");
    int scale = 1;
    std::string path;
    for (size_t i = 1; i < args.size(); ++i) {
        if (args[i] == "--scale" && i + 1 < args.size()) {
            scale = atoi(args[++i].c_str());
        } else {
            path += (path.empty() ? "" : " ") + args[i];  // the rest of the line: paths may contain spaces
        }
    }
    if (scale < 1 || scale > 8) return Error("scale must be 1..8");
    std::wstring wpath;
    if (path.empty()) {
        SYSTEMTIME t;
        GetLocalTime(&t);
        wchar_t name[64];
        swprintf(name, 64, L"shot_%04d%02d%02d_%02d%02d%02d_%03d.png", t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond,
                 t.wMilliseconds);
        std::wstring dir = config::Get().harness.shot_dir;
        if (dir.size() < 2 || dir[1] != L':') dir = g_root + dir;
        MakeDirs(dir);
        wpath = dir + L"\\" + name;
    } else {
        wpath = Widen(path);
        const size_t slash = wpath.find_last_of(L"\\/");
        if (slash != std::wstring::npos) MakeDirs(wpath.substr(0, slash));
    }

    AcquireSRWLockExclusive(&g_shotLock);
    g_shot = Shot{};
    g_shot.scale = scale;
    ResetEvent(g_shotDone);
    g_shotWanted = true;
    ReleaseSRWLockExclusive(&g_shotLock);
    if (WaitForSingleObject(g_shotDone, kShotTimeoutMs) != WAIT_OBJECT_0) {
        g_shotWanted = false;
        return Error("no frame presented within 5 s (minimised or loading?)");
    }
    AcquireSRWLockShared(&g_shotLock);
    std::string err = g_shot.error;
    if (err.empty()) err = WritePng(wpath, g_shot);
    const int w = g_shot.width, h = g_shot.height;
    ReleaseSRWLockShared(&g_shotLock);
    if (!err.empty()) return Error(err);
    char b[96];
    snprintf(b, sizeof b, ",\"width\":%d,\"height\":%d}", w, h);
    return "{\"ok\":true,\"path\":" + Json(Narrow(wpath)) + b;
}

// g_shot and g_shotDone serve one request at a time: a second client's `shot` waits for the first.
std::string Screenshot(const std::vector<std::string>& args) {
    AcquireSRWLockExclusive(&g_shotCallLock);
    std::string r = ScreenshotLocked(args);
    ReleaseSRWLockExclusive(&g_shotCallLock);
    return r;
}

HWND MainWindow() {
    struct Ctx {
        DWORD pid;
        HWND hwnd;
    } c{GetCurrentProcessId(), nullptr};
    EnumWindows(
        [](HWND w, LPARAM p) -> BOOL {
            auto c = reinterpret_cast<Ctx*>(p);
            DWORD pid = 0;
            GetWindowThreadProcessId(w, &pid);
            if (pid != c->pid || !IsWindowVisible(w) || GetWindow(w, GW_OWNER)) return TRUE;
            c->hwnd = w;
            return FALSE;
        },
        reinterpret_cast<LPARAM>(&c));
    return c.hwnd;
}

bool ParseFloat(const std::string& s, float* out) {
    char* end;
    *out = strtof(s.c_str(), &end);
    return end != s.c_str() && !*end && std::isfinite(*out);
}

std::string Status() {
    float pos[3];
    const bool player = coords::PlayerPosition(pos);
    bool pending = false, teleporting = false;
    const bool world = teleport::State(&pending, &teleporting);
    DWORD fg = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &fg);
    char b[1024];
    int n = snprintf(b, sizeof b, "{\"ok\":true,\"pid\":%lu,\"frames\":%llu,\"swapchain_hooked\":%s,\"focus\":%s,\"world\":%s,"
                     "\"fast_travel_pending\":%s,\"teleporting\":%s,\"player\":%s",
                     GetCurrentProcessId(), static_cast<unsigned long long>(g_frames.load()), g_hooked ? "true" : "false",
                     fg == GetCurrentProcessId() ? "true" : "false", world ? "true" : "false", pending ? "true" : "false",
                     teleporting ? "true" : "false", player ? "true" : "false");
    if (player) n += snprintf(b + n, sizeof b - n, ",\"pos\":[%.2f,%.2f,%.2f]", pos[0], pos[1], pos[2]);
    float g[3];
    if (teleport::PlayerGravity(g)) n += snprintf(b + n, sizeof b - n, ",\"gravity\":[%.2f,%.2f,%.2f]", g[0], g[1], g[2]);
    const float held = teleport::GravityScale();
    if (!std::isnan(held)) n += snprintf(b + n, sizeof b - n, ",\"gravity_held\":%.2f", held);
    if (g_autocloseMin > 0) {
        n += snprintf(b + n, sizeof b - n, ",\"autoclose_min\":%.1f", g_autocloseMin.load());
    }
    float cp[3], yaw, pitch, fov;
    int mode;
    if (camera::Current(cp, &yaw, &pitch, &fov, &mode)) {
        static const char* const kModes[] = {"game", "fixed", "orbit", "target", "lookat", "fly", "fpv"};
        n += snprintf(b + n, sizeof b - n, ",\"camera\":{\"mode\":\"%s\",\"pos\":[%.2f,%.2f,%.2f],\"yaw\":%.1f,\"pitch\":%.1f,\"fov\":%.1f}",
                      kModes[mode], cp[0], cp[1], cp[2], yaw, pitch, fov);
    }
    float hours, speed, time_hours;
    bool time_held;
    if (world_time::Current(&hours, &speed, &time_held, &time_hours)) {
        n += snprintf(b + n, sizeof b - n, ",\"time\":{\"hours\":%.3f,\"speed\":%.3f,\"held\":%s}", hours, speed,
                      time_held ? "true" : "false");
    }
    n += snprintf(b + n, sizeof b - n, ",\"editor\":%s", editor_ops::EditorModeOn() ? "true" : "false");
    snprintf(b + n, sizeof b - n, ",\"history\":%s", g_historyShown ? "true" : "false");
    return std::string(b) + ",\"ld\":" + level_design::Report() + ",\"sel\":" + ld_select::ReportJson() + ",\"toggles\":" +
           toggles::Report() + ",\"gates\":" + config::GatesJson() + "}";  // gates: every live-editing gate's effective value (config.h)
}

// Keeps a command for the overlay; a path (from the first word with a slash to the last slash, spaces included) is
// shortened to its file name.
void Remember(std::string line) {
    const size_t last = line.find_last_of("\\/");
    if (last != std::string::npos) {
        const size_t word = line.find_last_of(' ', line.find_first_of("\\/"));
        line = line.substr(0, word == std::string::npos ? 0 : word + 1) + line.substr(last + 1);
    }
    AcquireSRWLockExclusive(&g_historyLock);
    snprintf(g_history[g_historyNext], kHistoryChars, "%s", line.c_str());
    g_historyNext = (g_historyNext + 1) % kHistory;
    if (g_historyCount < kHistory) ++g_historyCount;
    ReleaseSRWLockExclusive(&g_historyLock);
}

// "on" / "off" as the only argument.
bool OnOff(const std::vector<std::string>& a, bool* on) {
    if (a.size() != 2 || (a[1] != "on" && a[1] != "off")) return false;
    *on = a[1] == "on";
    return true;
}

// quiet: not shown in the overlay history (editor_link streaming); check_enabled: refuse while [harness] enabled=0 (the
// pipe; editor_link has its own switch).
std::string Handle(const std::string& line, bool quiet, bool check_enabled) {
    std::vector<std::string> a;
    for (size_t i = 0; i < line.size();) {
        while (i < line.size() && line[i] == ' ') ++i;
        size_t j = i;
        while (j < line.size() && line[j] != ' ') ++j;
        if (j > i) a.push_back(line.substr(i, j - i));
        i = j;
    }
    if (a.empty()) return Error("empty command");
    const std::string& cmd = a[0];
    // Idle clock of the auto-close: every pipe command, and every link command except `status`: the link's pose watch asks for
    // it 10 times a second, which kept a connected but idle editor's game open forever. KA: the editor pings while in use.
    if (check_enabled || cmd != "status") g_lastCommand = GetTickCount64();
    if (check_enabled && !config::Get().harness.enabled) return Error("harness disabled ([harness] enabled=0)");
    if (!quiet && cmd != "status" && cmd != "ping" && cmd != "autoclose") Remember(line);
    if (cmd == "autoclose") {
        float m;
        if (a.size() != 2 || !ParseFloat(a[1], &m) || m < 0) return Error("usage: autoclose MINUTES (0 = off)");
        g_autocloseMin = m;
        LOG("harness: auto-close after %.1f idle minutes%s", m, m > 0 ? "" : " (off)");
        return "{\"ok\":true}";
    }
    if (cmd == "ping") {
        char b[128];
        snprintf(b, sizeof b, "{\"ok\":true,\"pid\":%lu,\"build\":\"" __DATE__ " " __TIME__ "\"}", GetCurrentProcessId());
        return b;
    }
    if (cmd == "status") return Status();
    if (cmd == "tp") {
        float x, y, z, heading = 0;
        if (a.size() < 4 || !ParseFloat(a[1], &x) || !ParseFloat(a[2], &y) || !ParseFloat(a[3], &z) ||
            (a.size() > 5 && !ParseFloat(a[5], &heading))) {
            return Error("usage: tp X Y Z [load|fast|instant [HEADING]]");
        }
        int mode = -1;
        if (a.size() > 4) mode = a[4] == "load" ? 2 : (a[4] == "instant" ? 1 : (a[4] == "fast" ? 0 : -2));
        if (mode == -2) return Error("mode must be load, fast or instant");
        LOG("harness: tp %.1f %.1f %.1f %s heading %.0f", x, y, z, a.size() > 4 ? a[4].c_str() : "(ini mode)", heading);
        teleport::RequestTo(x, y, z, heading, mode);
        if (level_design::FlycamBusy()) {  // LD fly camera: no fast travel / load (it never finished: black screen); the camera jumps
            return "{\"ok\":true,\"mode\":\"flycam\",\"note\":\"level design fly camera on: the camera jumps to X, Y + 2, Z (no fast "
                   "travel or load screen) and Rico follows it; ld set flycam 0 lands him there\"}";
        }
        const int eff = mode == -1 ? config::Get().teleport.mode : mode;
        float dist;
        if (eff == Config::Teleport::kInstant && !teleport::InstantInRange(x, z, &dist)) {
            char b[160];
            snprintf(b, sizeof b, "{\"ok\":true,\"mode\":\"load\",\"fallback\":\"instant hop of %.0f m > %.0f m (or no player): load mode\"}",
                     std::isinf(dist) ? -1.0f : dist, teleport::kInstantRangeM);
            return b;
        }
        return "{\"ok\":true}";
    }
    if (cmd == "reload" && a.size() == 2 && a[1] == "terrain") {
        LOG("harness: reload terrain");
        hot_reload::RequestReload();
        return "{\"ok\":true}";
    }
    if (cmd == "reload" && a.size() == 2 && a[1] == "locations") {
        LOG("harness: reload locations");
        location_reload::RequestReload();
        return "{\"ok\":true}";
    }
    if (cmd == "reload" && a.size() >= 3 && a[1] == "locations") {
        // reload locations FILTER [FILTER ...]: this call only, replies with the flagged locations (L1b)
        std::string filter;
        for (size_t i = 2; i < a.size(); ++i) filter += (i > 2 ? "," : "") + a[i];
        LOG("harness: reload locations %s", filter.c_str());
        return location_reload::ReloadLocations(filter);
    }
    if (cmd == "reload" && a.size() == 2 && a[1] == "status") return location_reload::ReloadStatus();
    if (cmd == "reload") return Error("usage: reload terrain | reload locations [FILTER ...] | reload status");
    if (cmd == "world") {
        // world <cmd> [args]: a world_reload command on the game thread (docs/hot-reload.md); replies with its log lines
        if (a.size() < 2) return Error("usage: world locreset|horizon|ghf [x z]|roads|vegx N|locenable SUB 0|1|... (see world_reload.cpp)");
        const size_t at = line.find(a[1], line.find(cmd) + cmd.size());
        return world_reload::Exec(line.substr(at));
    }
    if (cmd == "ground") {
        std::vector<float> xz;
        for (size_t i = 1; i < a.size(); ++i) {
            float v;
            if (!ParseFloat(a[i], &v)) return Error("ground: bad number '" + a[i] + "'");
            xz.push_back(v);
        }
        return editor_ops::Ground(xz);
    }
    if (cmd == "editor") {
        if (a.size() != 2) return Error("usage: editor on|off|status");
        return editor_ops::EditorMode(a[1]);
    }
    if (cmd == "probe") {
        location_reload::RequestProbe();
        return "{\"ok\":true}";
    }
    if (cmd == "dump") {
        hot_reload::RequestDump();
        return "{\"ok\":true}";
    }
    if (cmd == "spawn" && a.size() > 1 && a[1] == "at") {
        // DV: spawn at X Y Z HEADING TAGS (docs/harness.md): a tag expression at a place, e.g. a car to drive
        float x, y, z, h;
        std::string tags, err;
        if (!spawn_math::ParseSpawnAt(a, &x, &y, &z, &h, &tags, &err)) return Error(err);
        alignas(16) float m[16];
        spawn_math::HeadingMatrix(x, y, z, h, m);
        const int id = npc_spawn::RequestSpawnAt(tags.c_str(), m);
        if (!id) return Error("spawn queue full (8 waiting): try again in a moment");
        return "{\"ok\":true,\"req\":" + std::to_string(id) + "}";
    }
    if (cmd == "spawn") {
        const int slot = a.size() > 1 ? atoi(a[1].c_str()) : 0;
        if (!npc_spawn::RequestSpawn(slot - 1)) return Error("usage: spawn 1..4 (slot needs tagsN in [npc_spawn])");
        return "{\"ok\":true}";
    }
    if (cmd == "npcs") {
        // npcs | npcs clear: positions of the NPCs spawned through npc_spawn (docs/harness.md)
        if (a.size() > 1 && a[1] == "clear") {
            npc_spawn::ForgetAll();
            return "{\"ok\":true}";
        }
        return "{\"ok\":true,\"npcs\":" + npc_spawn::Report() + "}";
    }
    if (cmd == "navcut") return "{\"ok\":true,\"cut\":" + nav_probe::CutReport() + "}";
    if (cmd == "navtrace") {
        if (a.size() != 2 || (a[1] != "on" && a[1] != "off")) return Error("usage: navtrace on|off");
        nav_probe::SetTrace(a[1] == "on");
        return "{\"ok\":true}";
    }
    if (cmd == "navprobe") return "{\"ok\":true,\"tiles\":" + nav_probe::Report() + "}";
    if (cmd == "worldsize") return "{\"ok\":true,\"status\":\"" + world_size::Status() + "\"}";  // WS: docs/research/WS_world_scale.md §5
    if (cmd == "terrainprobe") return terrain_probe::Handle(a);
    if (cmd == "crater") return a.size() == 2 && a[1] == "hooks" ? craters::Status() : live_terrain::HandleCrater(a);  // CR (CR_craters.md)
    if (cmd == "navreload" && a.size() == 2 && a[1] == "status") return "{\"ok\":true,\"pending\":" + std::to_string(nav_probe::Pending()) + "}";
    if (cmd == "navreload") {  // LT-6R: navreload X Z [X Z ...] (nav_probe.h)
        std::vector<std::pair<int, int>> t;
        for (size_t i = 1; i + 1 < a.size(); i += 2) t.emplace_back(atoi(a[i].c_str()), atoi(a[i + 1].c_str()));
        if (t.empty() || a.size() % 2 == 0) return Error("usage: navreload X Z [X Z ...] (navmesh tile indices, 512 m)");
        return nav_probe::Reload(t);
    }
    if (cmd == "aiprobe") return "{\"ok\":true," + ai_probe::Report().substr(0) + "}";
    if (cmd == "spawned") return spawn_probe::Handle(a);  // SP: what the spawn system holds (parked cars, people, traffic)
    if (cmd == "shot") return Screenshot(a);
    if (cmd == "fpv" && !fpv_hud::Handles(a)) return fpv::Handle(a);  // FPV-1..5: drone probe / camera / flight / gun / kamikaze ([fpv] enabled=1)
    if (cmd == "obj" && a.size() > 1 && a[1] == "damage") return obj_damage::Handle(a);  // test helper: damage through the hit path (G4)
    if ((cmd == "pick" || cmd == "obj") && !level_design::Handles(a)) return live_objects::Handle(a);  // D1 (docs/research/L1_live_link.md §5e)
    if (cmd == "lspawn") return live_spawn::Handle(a);
    if (cmd == "s3d" && sculpt3d_tool::Handles(a)) return sculpt3d_tool::Handle(a);  // S3D-G: s3d mode|set|load|apply|undo|redo|state|stroke|export
    if (cmd == "uihd") return ui_hd::Handle(a);  // S3D-P: the high-resolution UI layer (ui_hd.h)
    if (cmd == "place") return place_tool::Handle(a);  // S3D-P: the in-game click-to-place (place_tool.h)
    if (cmd == "s3d" && sculpt3d_live::Handles(a)) return sculpt3d_live::Handle(a);  // S3D-ENG: live patch swap (sculpt3d_live.h)
    if (cmd == "lt") return live_terrain::Handle(a);  // LT-0: read-only live terrain probe ([live_terrain] enabled=1)  // LS: instant placement (docs/live-spawn.md)
    if (cmd == "loc") return live_locations::Handle(a);  // LO-0: read-only location probe ([live_locations] enabled=1)
    if (cmd == "lo") return live_locations::HandleLo(a);  // LO-1/2: bundle loader + objects into a loaded own location (+ add=1)
    if (cmd == "rl") return live_roads::Handle(a);  // RL-0/1: live roads probe / list / set ([live_roads] enabled=1, + set=1)
    if (cmd == "veg") return live_veg::Handle(a);  // RL-10: baked trees / plants as the game holds them ([live_veg] enabled=1)
    if (cmd == "house") return house_live::Handle(a);  // HL-1: a building location moved live as one ([house_live] enabled=1)
    if (cmd == "settle") return settle_live::Handle(a);  // SL: settlement / province / region records live ([settle_live] enabled=1)
    if (cmd == "frame") {
        if (!g_hooked) return Error("swap chain not hooked ([harness] enabled=1 needed for frames; or no frame presented yet)");
        return live_frame::Frame(a.size() > 1 ? atoi(a[1].c_str()) : 640);
    }
    if (fpv_hud::Handles(a)) return fpv_hud::Handle(a);  // FPV-6: fpv hud demo (docs/research/FPV_drones.md)
    if (level_design::Handles(a)) return level_design::Handle(a);  // LD-a: ld, flycam, marker, cam goto
    if (cmd == "cam") {
        // cam off | cam fixed X Y Z YAW PITCH [FOV] | cam orbit YAW PITCH DIST [HEIGHT [FOV]]
        // cam target X Y Z [DIST [YAW [PITCH [FOV [TAU]]]]] | cam lookat X Y Z TX TY TZ [FOV [TAU]]   ('-' = keep/default)
        const char* usage =
            "usage: cam off | cam fixed X Y Z YAW PITCH [FOV] | cam orbit YAW PITCH DIST [HEIGHT [FOV]] | "
            "cam target X Y Z [DIST [YAW [PITCH [FOV [TAU]]]]] | cam lookat X Y Z TX TY TZ [FOV [TAU]]";
        const bool smooth = a.size() >= 2 && (a[1] == "target" || a[1] == "lookat");
        float v[10];
        for (float& f : v) f = NAN;
        size_t nv = 0;
        for (size_t i = 2; i < a.size() && nv < 10; ++i, ++nv) {
            if (smooth && a[i] == "-") continue;  // NaN = keep
            if (!ParseFloat(a[i], &v[nv])) return Error("cam: bad number '" + a[i] + "'");
        }
        if (a.size() == 2 && a[1] == "off") {
            camera::Off();
        } else if (a.size() >= 2 && a[1] == "fixed" && nv >= 5) {
            camera::SetFixed(v[0], v[1], v[2], v[3], v[4], nv > 5 ? v[5] : 0);
        } else if (a.size() >= 2 && a[1] == "orbit" && nv >= 3) {
            camera::SetOrbit(v[0], v[1], v[2], nv > 3 ? v[3] : 1.6f, nv > 4 ? v[4] : 0);
        } else if (a.size() >= 2 && a[1] == "target" && nv >= 3 && nv <= 8 && !std::isnan(v[0]) && !std::isnan(v[1]) && !std::isnan(v[2])) {
            camera::SetTarget(v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7]);
        } else if (a.size() >= 2 && a[1] == "lookat" && nv >= 6 && nv <= 8 && !std::isnan(v[0]) && !std::isnan(v[1]) &&
                   !std::isnan(v[2]) && !std::isnan(v[3]) && !std::isnan(v[4]) && !std::isnan(v[5])) {
            camera::SetLookAt(v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7]);
        } else {
            return Error(usage);
        }
        return "{\"ok\":true}";
    }
    if (cmd == "gravity") {
        float s;
        if (a.size() == 2 && a[1] == "game") {
            teleport::SetGravityScale(NAN);
        } else if (a.size() == 2 && (a[1] == "off" || a[1] == "on")) {
            teleport::SetGravityScale(a[1] == "off" ? 0.0f : 1.0f);
        } else if (a.size() == 2 && ParseFloat(a[1], &s)) {
            teleport::SetGravityScale(s);
        } else {
            return Error("usage: gravity off|on|game|SCALE  (off = 0, on = 1 x default held, game = the game's own)");
        }
        return "{\"ok\":true}";
    }
    if (cmd == "time") {
        // time HOURS [run] | time run
        float h;
        if (a.size() == 2 && a[1] == "run") {
            world_time::Release();
        } else if ((a.size() == 2 || (a.size() == 3 && a[2] == "run")) && ParseFloat(a[1], &h) && h >= 0 && h <= 24) {
            LOG("harness: time %.3f%s", h, a.size() == 3 ? " run" : " (held)");
            world_time::Set(h, a.size() == 2);
        } else {
            return Error("usage: time HOURS [run] | time run  (0..24; held unless 'run'; 'time run' lets the clock go)");
        }
        return "{\"ok\":true}";
    }
    if (cmd == "map") {  // docs/harness.md "PDA map"
        const char* usage = "usage: map open|close|status | map goto X Z [ZOOM] | map zoom ZOOM  (ZOOM 0 = far .. 6 = close) | map select X Z | map waypoint [clear]";
        if (a.size() == 2 && a[1] == "open") {
            map_ui::Open();
        } else if (a.size() == 2 && a[1] == "close") {
            map_ui::Close();
        } else if (a.size() == 2 && a[1] == "status") {
        } else if ((a.size() == 4 || a.size() == 5) && a[1] == "goto") {
            const int zoom = a.size() == 5 ? atoi(a[4].c_str()) : -1;
            if (zoom < -1 || zoom > 6) return Error(usage);
            map_ui::Goto(strtof(a[2].c_str(), nullptr), strtof(a[3].c_str(), nullptr), zoom);
        } else if ((a.size() == 2 || (a.size() == 3 && a[2] == "clear")) && a[1] == "waypoint") {
            map_ui::Waypoint(a.size() == 2);
        } else if (a.size() == 4 && a[1] == "select") {
            map_ui::Select(strtof(a[2].c_str(), nullptr), strtof(a[3].c_str(), nullptr));
        } else if (a.size() == 3 && a[1] == "zoom") {
            const int zoom = atoi(a[2].c_str());
            if (zoom < 0 || zoom > 6) return Error(usage);
            map_ui::Zoom(zoom);
        } else {
            return Error(usage);
        }
        return "{\"ok\":true,\"map\":" + map_ui::Report() + "}";
    }
    if (cmd == "overlay" && a.size() == 2 && (a[1] == "on" || a[1] == "off")) {
        coords::SetVisible(a[1] == "on");
        return "{\"ok\":true}";
    }
    // Toggles (docs/harness.md "Toggles"): each takes on|off.
    bool on;
    struct Switch {
        const char* name;
        void (*set)(bool);
    };
    static const Switch kSwitches[] = {
        {"background", toggles::SetBackground}, {"sound", toggles::SetSound},
        {"fog", toggles::SetFog},               {"foliage", toggles::SetFoliage},
        {"invisible", toggles::SetInvisible},   {"god", toggles::SetInvulnerable},
        {"history", [](bool v) { g_historyShown = v; }}, {"haze", toggles::SetHaze},
    };
    for (const Switch& s : kSwitches) {
        if (cmd != s.name) continue;
        if (!OnOff(a, &on)) return Error(std::string("usage: ") + s.name + " on|off");
        s.set(on);
        return "{\"ok\":true}";
    }
    if (cmd == "heat") {  // test helper: raise (or set) the heat level as the game's AISetHeatLevel does
        if (a.size() == 2 && a[1].size() == 1 && a[1][0] >= '0' && a[1][0] <= '5') {
            toggles::RequestHeat(a[1][0] - '0');
            return "{\"ok\":true}";
        }
        return Error("usage: heat 0..5  (sets the heat level through CHeatManager::SetHeat_ThreadSafe)");
    }
    if (cmd == "weather") {
        static const char* const kNames[] = {"game", "clear", "rain", "snow"};
        for (int w = 0; w < 4; ++w) {
            if (a.size() == 2 && a[1] == kNames[w]) {
                toggles::SetWeather(static_cast<toggles::Weather>(w));
                return "{\"ok\":true}";
            }
        }
        return Error("usage: weather clear|rain|snow|game  (game = the weather system's own)");
    }
    if (cmd == "mark") {
        LOG("harness: mark %s", line.size() > 5 ? line.c_str() + 5 : "");
        return "{\"ok\":true}";
    }
    if (cmd == "quit") {
        HWND w = MainWindow();
        std::string from = editor_link::CurrentCaller();
        if (from.empty()) from = tl_pipeClient.empty() ? "an unknown caller" : tl_pipeClient;
        LOG("harness: quit requested (window %p) from %s", static_cast<void*>(w), from.c_str());
        if (!w) return Error("no game window");
        PostMessageW(w, WM_CLOSE, 0, 0);
        return "{\"ok\":true}";
    }
    return Error("unknown command '" + cmd +
                 "' (ping status tp reload probe dump spawn npcs navprobe navcut aiprobe shot cam gravity time overlay history background "
                 "sound fog haze foliage weather invisible god heat map mark ld flycam marker autoclose quit; editor link: world ground editor reload status pick obj "
                 "frame)");
}

// "pipe client pid 1234 python.exe <- 990 bash.exe <- 870 claude.exe": the client and up to 3 parents (who ran game.py).
std::string PipeClient(HANDLE pipe) {
    ULONG pid = 0;
    if (!GetNamedPipeClientProcessId(pipe, &pid)) return "pipe client (pid unknown)";
    std::string out = "pipe client pid";
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    for (int depth = 0; pid && depth < 4; ++depth) {
        DWORD parent = 0;
        wchar_t exe[MAX_PATH] = L"?";
        PROCESSENTRY32W pe{sizeof pe};
        if (snap != INVALID_HANDLE_VALUE && Process32FirstW(snap, &pe)) {
            do {
                if (pe.th32ProcessID == pid) {
                    parent = pe.th32ParentProcessID;
                    wcsncpy_s(exe, pe.szExeFile, _TRUNCATE);
                    break;
                }
            } while (Process32NextW(snap, &pe));
        }
        char part[MAX_PATH + 32];
        snprintf(part, sizeof part, "%s %lu %ls", depth ? " <-" : "", static_cast<unsigned long>(pid), exe);
        out += part;
        pid = parent;
    }
    if (snap != INVALID_HANDLE_VALUE) CloseHandle(snap);
    return out;
}

void Serve(HANDLE pipe) {
    tl_pipeClient = PipeClient(pipe);
    std::string buf;
    char chunk[4096];
    for (;;) {
        DWORD got = 0;
        if (!ReadFile(pipe, chunk, sizeof chunk, &got, nullptr) || !got) return;
        buf.append(chunk, got);
        for (size_t nl; (nl = buf.find('\n')) != std::string::npos;) {
            std::string line = buf.substr(0, nl);
            buf.erase(0, nl + 1);
            if (!line.empty() && line.back() == '\r') line.pop_back();
            const std::string reply = Handle(line, false, true) + "\n";
            DWORD put = 0;
            if (!WriteFile(pipe, reply.data(), static_cast<DWORD>(reply.size()), &put, nullptr)) return;
        }
        if (buf.size() > 65536) return;  // no newline in 64 KB: not our client
    }
}

bool UserPlaying(ULONGLONG window_ms) {
    DWORD fg = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &fg);
    LASTINPUTINFO li{sizeof li, 0};
    return fg == GetCurrentProcessId() && GetLastInputInfo(&li) && GetTickCount() - li.dwTime < window_ms;
}

DWORD WINAPI WatchdogThread(void*) {
    ULONGLONG closing_since = 0;
    for (;;) {
        Sleep(15000);
        const float m = g_autocloseMin;
        if (m <= 0) continue;
        const ULONGLONG now = GetTickCount64(), limit = static_cast<ULONGLONG>(m * 60000.0f);
        if (closing_since) {
            if (now - closing_since > 90000) {
                LOG("harness: auto-close: still running 90 s after WM_CLOSE, terminating");
                TerminateProcess(GetCurrentProcess(), 0);
            }
            continue;
        }
        if (now - g_lastCommand < limit) continue;
        if (UserPlaying(limit)) {
            g_lastCommand = now;  // someone is playing: the idle clock starts again
            continue;
        }
        HWND w = MainWindow();
        LOG("harness: auto-close: no harness command for %.1f min and nobody playing, closing (window %p)", m,
            static_cast<void*>(w));
        if (w) PostMessageW(w, WM_CLOSE, 0, 0);
        closing_since = now;
    }
}

DWORD WINAPI ServerThread(void*) {
    CoInitializeEx(nullptr, COINIT_MULTITHREADED);  // WIC
    const std::wstring name = L"\\\\.\\pipe\\" + std::wstring(config::Get().harness.pipe);
    bool logged = false;
    for (;;) {
        if (!config::Get().harness.enabled) {
            Sleep(500);
            continue;
        }
        HANDLE p = CreateNamedPipeW(name.c_str(), PIPE_ACCESS_DUPLEX,
                                    PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS, 1, 65536,
                                    65536, 0, nullptr);
        if (p == INVALID_HANDLE_VALUE) {
            LOG("harness: CreateNamedPipe %ls failed (%lu)", name.c_str(), GetLastError());
            Sleep(2000);
            continue;
        }
        if (!logged) {
            LOG("harness: listening on %ls", name.c_str());
            logged = true;
        }
        if (ConnectNamedPipe(p, nullptr) || GetLastError() == ERROR_PIPE_CONNECTED) Serve(p);
        DisconnectNamedPipe(p);
        CloseHandle(p);
    }
}

}  // namespace

void OnEnginePresent(void* device) {
    if (!g_hookTried.load(std::memory_order_relaxed) && device && config::Get().harness.enabled) {
        g_hookTried = HookSwapChain(device);
    }
}

unsigned long long FrameCount() { return g_frames.load(std::memory_order_relaxed); }

std::string Dispatch(const std::string& line, bool quiet) { return Handle(line, quiet, false); }

int RecentCommands(char out[kHistory][kHistoryChars]) {
    if (!g_historyShown) return 0;
    AcquireSRWLockShared(&g_historyLock);
    const int n = g_historyCount;
    for (int i = 0; i < n; ++i) memcpy(out[i], g_history[(g_historyNext - n + i + kHistory) % kHistory], kHistoryChars);
    ReleaseSRWLockShared(&g_historyLock);
    return n;
}

void Install() {
    wchar_t exe[MAX_PATH];
    GetModuleFileNameW(nullptr, exe, MAX_PATH);
    g_root = exe;
    g_root = g_root.substr(0, g_root.find_last_of(L'\\') + 1);
    g_shotDone = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    g_lastCommand = GetTickCount64();
    if (HANDLE t = CreateThread(nullptr, 0, WatchdogThread, nullptr, 0, nullptr)) CloseHandle(t);
    // Creating (not waiting on) a thread is fine under the loader lock.
    if (HANDLE t = CreateThread(nullptr, 0, ServerThread, nullptr, 0, nullptr)) CloseHandle(t);
    LOG("harness: installed");
}

}  // namespace jc3mod::features::harness
