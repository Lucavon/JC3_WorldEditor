// D1 live view frames (see live_frame.h).
//
// Render thread, per Present while a frame is wanted (two Presents per frame, so the GPU copy is done before we read):
//   Present N:   back buffer (resolved first if multisampled) -> persistent staging texture (CopyResource, async on the GPU)
//   Present N+k: Map(staging, READ, DO_NOT_WAIT); DXGI_ERROR_WAS_STILL_DRAWING = try again next Present (no stall);
//                mapped rows -> CPU buffer (memcpy, ~1 ms at 1080p), Unmap, signal the waiting channel thread.
// The staging/resolve textures live until the back buffer's size or format changes. harness' `shot` keeps its own
// synchronous path (one PNG on disk); this one never waits for the GPU on the render thread.
#include "features/live_frame.h"

#include <Windows.h>
#include <d3d11.h>
#include <dxgi.h>
#include <objbase.h>

#include <atomic>
#include <cstdio>
#include <string>

#include "features/frame_codec.h"
#include "log.h"

namespace jc3mod::features::live_frame {
namespace {

constexpr DWORD kWaitMs = 2000;
constexpr int kMaxLateFrames = 60;  // Presents to wait for the GPU copy before giving up
constexpr float kQuality = 0.70f;

template <class T>
void Release(T*& p) {
    if (p) p->Release();
    p = nullptr;
}

double NowMs() {
    static LARGE_INTEGER f = [] {
        LARGE_INTEGER v;
        QueryPerformanceFrequency(&v);
        return v;
    }();
    LARGE_INTEGER c;
    QueryPerformanceCounter(&c);
    return static_cast<double>(c.QuadPart) * 1000.0 / static_cast<double>(f.QuadPart);
}

bool FormatOf(DXGI_FORMAT f, frame_codec::PixelFormat* out) {
    switch (f) {
        case DXGI_FORMAT_R8G8B8A8_TYPELESS:
        case DXGI_FORMAT_R8G8B8A8_UNORM:
        case DXGI_FORMAT_R8G8B8A8_UNORM_SRGB:
            *out = frame_codec::kRGBA8;
            return true;
        case DXGI_FORMAT_B8G8R8A8_TYPELESS:
        case DXGI_FORMAT_B8G8R8A8_UNORM:
        case DXGI_FORMAT_B8G8R8A8_UNORM_SRGB:
        case DXGI_FORMAT_B8G8R8X8_TYPELESS:
        case DXGI_FORMAT_B8G8R8X8_UNORM:
        case DXGI_FORMAT_B8G8R8X8_UNORM_SRGB:
            *out = frame_codec::kBGRA8;
            return true;
        case DXGI_FORMAT_R10G10B10A2_TYPELESS:
        case DXGI_FORMAT_R10G10B10A2_UNORM:
            *out = frame_codec::kRGB10A2;
            return true;
        default:
            return false;
    }
}

// Render-thread state.
ID3D11Texture2D* g_staging = nullptr;
ID3D11Texture2D* g_resolve = nullptr;
D3D11_TEXTURE2D_DESC g_desc{};
bool g_pending = false;  // a GPU copy into g_staging waits to be mapped
int g_late = 0;          // Presents since the copy
double g_renderMs = 0;   // render-thread time spent on this frame

// Hand-over to the channel thread.
std::atomic<bool> g_want{false};
SRWLOCK g_outLock = SRWLOCK_INIT;
frame_codec::RawFrame g_out;
std::string g_err;
int g_outLate = 0;
double g_outRenderMs = 0;
HANDLE g_done = CreateEventW(nullptr, TRUE, FALSE, nullptr);
SRWLOCK g_callLock = SRWLOCK_INIT;
std::atomic<int> g_seq{0};  // per copy, render thread
int g_outSeq = 0;
bool g_outHasView = false;
camera::RenderView g_outView{};

// The cameras of the last kViews frames, by seq (ring, under g_viewLock).
struct View {
    int seq = 0;
    camera::RenderView v{};
};
View g_views[kViews];
SRWLOCK g_viewLock = SRWLOCK_INIT;

void Finish(const char* err) {
    AcquireSRWLockExclusive(&g_outLock);
    g_err = err ? err : "";
    g_outLate = g_late;
    g_outRenderMs = g_renderMs;
    ReleaseSRWLockExclusive(&g_outLock);
    g_pending = false;
    SetEvent(g_done);
}

void StartCopy(IDXGISwapChain* sc) {
    const double t0 = NowMs();
    ID3D11Texture2D* back = nullptr;
    ID3D11Device* dev = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    if (FAILED(sc->GetBuffer(0, __uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&back)))) {
        Finish("GetBuffer failed");
        return;
    }
    back->GetDevice(&dev);
    dev->GetImmediateContext(&ctx);
    D3D11_TEXTURE2D_DESC d{};
    back->GetDesc(&d);
    frame_codec::PixelFormat pf;
    const char* err = nullptr;
    if (!FormatOf(d.Format, &pf)) err = "back buffer format not supported";
    if (!err && (d.Width != g_desc.Width || d.Height != g_desc.Height || d.Format != g_desc.Format ||
                 d.SampleDesc.Count != g_desc.SampleDesc.Count)) {
        Release(g_staging);
        Release(g_resolve);
        D3D11_TEXTURE2D_DESC st = d;
        st.SampleDesc = {1, 0};
        st.MipLevels = st.ArraySize = 1;
        st.Usage = D3D11_USAGE_STAGING;
        st.BindFlags = st.MiscFlags = 0;
        st.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        if (FAILED(dev->CreateTexture2D(&st, nullptr, &g_staging))) err = "staging texture failed";
        if (!err && d.SampleDesc.Count > 1) {
            D3D11_TEXTURE2D_DESC r = st;
            r.Usage = D3D11_USAGE_DEFAULT;
            r.CPUAccessFlags = 0;
            if (FAILED(dev->CreateTexture2D(&r, nullptr, &g_resolve))) err = "resolve texture failed";
        }
        g_desc = err ? D3D11_TEXTURE2D_DESC{} : d;
        if (!err) LOG("live_frame: staging %ux%u format %d samples %u", d.Width, d.Height, d.Format, d.SampleDesc.Count);
    }
    if (!err) {
        if (g_resolve) {
            ctx->ResolveSubresource(g_resolve, 0, back, 0, d.Format);
            ctx->CopyResource(g_staging, g_resolve);
        } else {
            ctx->CopyResource(g_staging, back);
        }
        camera::RenderView view{};
        const bool has_view = camera::LastRenderView(&view);  // the camera this back buffer was drawn with
        const int seq = ++g_seq;
        if (has_view) {
            AcquireSRWLockExclusive(&g_viewLock);
            g_views[seq % kViews] = View{seq, view};
            ReleaseSRWLockExclusive(&g_viewLock);
        }
        AcquireSRWLockExclusive(&g_outLock);
        g_out.width = static_cast<int>(d.Width), g_out.height = static_cast<int>(d.Height), g_out.format = pf;
        g_outSeq = seq, g_outHasView = has_view, g_outView = view;
        ReleaseSRWLockExclusive(&g_outLock);
        g_pending = true;
        g_late = 0;
    }
    Release(ctx);
    Release(dev);
    Release(back);
    g_renderMs = NowMs() - t0;
    if (err) Finish(err);
}

void TryMap(IDXGISwapChain*) {
    const double t0 = NowMs();
    ID3D11Device* dev = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    g_staging->GetDevice(&dev);
    dev->GetImmediateContext(&ctx);
    D3D11_MAPPED_SUBRESOURCE m{};
    const HRESULT hr = ctx->Map(g_staging, 0, D3D11_MAP_READ, D3D11_MAP_FLAG_DO_NOT_WAIT, &m);
    if (hr == DXGI_ERROR_WAS_STILL_DRAWING) {
        if (++g_late > kMaxLateFrames) Finish("GPU copy not ready after 60 frames");
    } else if (FAILED(hr)) {
        Finish("Map failed");
    } else {
        AcquireSRWLockExclusive(&g_outLock);
        const size_t row = static_cast<size_t>(g_out.width) * 4;
        g_out.pitch = static_cast<int>(row);
        g_out.data.resize(row * g_out.height);
        for (int y = 0; y < g_out.height; ++y) {
            memcpy(&g_out.data[row * y], static_cast<const uint8_t*>(m.pData) + static_cast<size_t>(y) * m.RowPitch, row);
        }
        ReleaseSRWLockExclusive(&g_outLock);
        ctx->Unmap(g_staging, 0);
        g_renderMs += NowMs() - t0;
        Finish(nullptr);
    }
    Release(ctx);
    Release(dev);
}

std::string Error(const std::string& msg) { return "{\"ok\":false,\"error\":\"" + msg + "\"}"; }

}  // namespace

bool ViewOfFrame(int seq, camera::RenderView* out) {
    AcquireSRWLockShared(&g_viewLock);
    const View& v = g_views[seq % kViews];
    const bool ok = seq > 0 && v.seq == seq;
    if (ok) *out = v.v;
    ReleaseSRWLockShared(&g_viewLock);
    return ok;
}

void OnPresent(IDXGISwapChain* sc) {
    if (g_pending) {
        TryMap(sc);
    } else if (g_want.exchange(false)) {
        StartCopy(sc);
    }
}

std::string Frame(int max_w) {
    if (max_w < 64 || max_w > 960) return Error("usage: frame [W]  (W 64..960, default 640)");
    AcquireSRWLockExclusive(&g_callLock);
    const double t0 = NowMs();
    ResetEvent(g_done);
    g_want = true;
    if (WaitForSingleObject(g_done, kWaitMs) != WAIT_OBJECT_0) {
        g_want = false;  // a copy that already started still completes and signals; the next call resets the event
        ReleaseSRWLockExclusive(&g_callLock);
        return Error("no frame within 2 s (needs [harness] enabled=1 for the Present hook; game minimised or loading?)");
    }
    frame_codec::Image img;
    std::string err;
    int src_w = 0, src_h = 0, late = 0, seq = 0;
    double render_ms = 0;
    bool has_view = false;
    camera::RenderView view{};
    AcquireSRWLockShared(&g_outLock);
    err = g_err;
    src_w = g_out.width, src_h = g_out.height, late = g_outLate, render_ms = g_outRenderMs;
    seq = g_outSeq, has_view = g_outHasView, view = g_outView;
    const bool ok = err.empty() && frame_codec::Shrink(g_out, max_w, &img);
    ReleaseSRWLockShared(&g_outLock);
    ReleaseSRWLockExclusive(&g_callLock);
    if (!err.empty()) return Error(err);
    if (!ok) return Error("empty frame");
    const HRESULT co = CoInitializeEx(nullptr, COINIT_MULTITHREADED);  // WIC on this channel thread (S_FALSE: already)
    const std::string jpg = frame_codec::EncodeJpeg(img, kQuality, &err);
    if (SUCCEEDED(co)) CoUninitialize();
    if (jpg.empty()) return Error(err);
    std::string cam = "null";
    if (has_view) {
        char c[64];
        cam = "{\"xf\":[";
        for (int i = 0; i < 16; ++i) {
            snprintf(c, sizeof c, "%s%.5f", i ? "," : "", view.xf[i]);
            cam += c;
        }
        snprintf(c, sizeof c, "],\"fov_deg\":%.3f,\"aspect\":%.4f}", view.fov_rad * 57.29578f, view.aspect);
        cam += c;
    }
    char b[256];
    snprintf(b, sizeof b,
             "{\"ok\":true,\"w\":%d,\"h\":%d,\"src_w\":%d,\"src_h\":%d,\"seq\":%d,\"ms\":%.1f,\"copy_ms\":%.2f,\"frames_late\":%d,"
             "\"bytes\":%zu,\"cam\":",
             img.width, img.height, src_w, src_h, seq, NowMs() - t0, render_ms, late, jpg.size());
    return b + cam + ",\"jpg_b64\":\"" + frame_codec::Base64(jpg) + "\"}";
}

}  // namespace jc3mod::features::live_frame
