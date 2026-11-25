// ui_hd, see ui_hd.h. D2D draws each layer into a WIC bitmap (software, premultiplied BGRA) when the layer is invalid; the pixels go to a
// D3D11 texture of ours (UpdateSubresource) and every visible layer is drawn as a textured quad over the back buffer in the present hook,
// under the engine's context mutex (docs: graphics-fidelity hdr.md "Both passes take the engine's context mutex"), with the context state
// saved and restored.
#include "features/ui_hd.h"

#include <Windows.h>
#include <d2d1.h>
#include <d3d11.h>
#include <dwrite.h>
#include <dxgi.h>
#include <wincodec.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <map>
#include <memory>
#include <mutex>

#include "code_patch.h"
#include "config.h"
#include "log.h"

namespace jc3mod::features::ui_hd {
namespace {

// The engine (retail exe, same constants as the graphics-fidelity branch's hdr.cpp): the HDevice's swap chain / D3D device, and the master
// HContext_t whose CRITICAL_SECTION every Graphics:: call takes.
constexpr size_t kDeviceSwapChain = 0x20, kDeviceD3DDevice = 0x28;
constexpr uintptr_t kGraphicsEngine = 0x142e2b6f0;
constexpr size_t kEngineContext = 0xeb8, kContextMutex = 0x8028;

template <class T>
void Release(T*& p) {
    if (p) p->Release();
    p = nullptr;
}

// --- layers ----------------------------------------------------------------------------------------------------------------------

struct Bmp {  // a D2D bitmap of one layer's render target
    ID2D1Bitmap* bmp = nullptr;
    int w = 0, h = 0;
};

}  // namespace

struct LayerImpl {
    std::string name;
    mutable std::mutex m;
    float w = 100, h = 100;
    Anchor anchor = Anchor::TopLeft;
    float dx = 0, dy = 0;
    int z = 0;
    int seq = 0;
    bool visible = false;
    float opacity = 1;
    std::function<void(Canvas&)> paint;
    bool dirty = true;
    um::HitMap hits;
    int paints = 0;
    Box screen;  // device px of the last frame
    // render-thread state (no lock needed: only OnPresent touches it)
    int pw = 0, ph = 0;
    float scale = 0;
    IWICBitmap* wicBmp = nullptr;
    ID2D1RenderTarget* rt = nullptr;
    ID3D11Texture2D* tex = nullptr;
    ID3D11ShaderResourceView* srv = nullptr;
    bool uploaded = false;
    std::map<std::string, Bmp> bitmaps;
};

namespace {

struct ImageRec {
    IWICBitmapSource* src = nullptr;  // converted to 32bpp premultiplied BGRA
    UINT w = 0, h = 0;
    bool failed = false;
};

struct Gpu {
    bool tried = false, ok = false;
    std::string status = "not started";
    ID2D1Factory* d2d = nullptr;
    IDWriteFactory* dw = nullptr;
    IWICImagingFactory* wic = nullptr;
    ID2D1SolidColorBrush* brushHolder = nullptr;
    ID3D11Device* dev = nullptr;
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    ID3D11Buffer* cb = nullptr;
    ID3D11RasterizerState* rs = nullptr;
    ID3D11BlendState* bs = nullptr;
    ID3D11DepthStencilState* ds = nullptr;
    ID3D11SamplerState* ss = nullptr;
    std::wstring family = L"Segoe UI";
    std::wstring monoFamily = L"Consolas";
    std::map<std::string, ImageRec> images;
    std::map<std::string, IDWriteTextFormat*> formats;
    IDWriteInlineObject* ellipsis = nullptr;
    int frames = 0;
    DXGI_FORMAT backFormat = DXGI_FORMAT_UNKNOWN;
    float scale = 1;
    int backW = 0, backH = 0;
};
Gpu g;
std::mutex g_registryM;
std::vector<std::unique_ptr<LayerImpl>> g_layers;
std::atomic<bool> g_ready{false};
std::atomic<bool> g_resetGpu{false};       // `uihd reset`: remake the GPU objects at the next frame (tests of the device-change path)
std::atomic<bool> g_forceFallback{false};  // `uihd fallback on`: Ready() says no, so the tools draw their old 5x7 UI (comparison shots)
std::atomic<float> g_scaleShown{1};
std::string g_status = "not started";  // guarded by g_registryM

}  // namespace

struct CanvasImpl {
    LayerImpl* layer = nullptr;
    ID2D1RenderTarget* rt = nullptr;
    ID2D1SolidColorBrush* brush = nullptr;
    float s = 1;
    bool pending = false;  // an image was still loading
    int imageBudget = 8;
    um::HitMap hits;
};

namespace {

// --- helpers ---------------------------------------------------------------------------------------------------------------------

std::wstring W(const std::string& s) {
    const std::u16string u = um::Utf16(s);
    return std::wstring(reinterpret_cast<const wchar_t*>(u.data()), u.size());
}

D2D1_COLOR_F D(Color c) { return D2D1::ColorF(c.r, c.g, c.b, c.a); }

void SetStatus(const std::string& s) {
    std::lock_guard<std::mutex> l(g_registryM);
    g_status = s;
}

// SEH-only: the engine's pointers.
bool ReadDevice(void* hdevice, IDXGISwapChain** sc, ID3D11Device** dev) {
    __try {
        *sc = *reinterpret_cast<IDXGISwapChain**>(static_cast<uint8_t*>(hdevice) + kDeviceSwapChain);
        *dev = *reinterpret_cast<ID3D11Device**>(static_cast<uint8_t*>(hdevice) + kDeviceD3DDevice);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return *sc && *dev;
}

CRITICAL_SECTION* ContextMutex() {
    __try {
        uint8_t* engine = *reinterpret_cast<uint8_t**>(ExeAddress(kGraphicsEngine));
        if (!engine) return nullptr;
        uint8_t* ctx = *reinterpret_cast<uint8_t**>(engine + kEngineContext);
        return ctx ? *reinterpret_cast<CRITICAL_SECTION**>(ctx + kContextMutex) : nullptr;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return nullptr;
    }
}

struct ContextLock {
    CRITICAL_SECTION* cs;
    ContextLock() : cs(ContextMutex()) {
        if (cs) EnterCriticalSection(cs);
    }
    ~ContextLock() {
        if (cs) LeaveCriticalSection(cs);
    }
};

// What the quad pass changes on the context, saved and put back (the engine keeps its own record of the bound state).
struct Saved {
    ID3D11RenderTargetView* rtv[D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT] = {};
    ID3D11DepthStencilView* dsv = nullptr;
    UINT viewports = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE;
    D3D11_VIEWPORT vp[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
    ID3D11RasterizerState* rs = nullptr;
    ID3D11BlendState* bs = nullptr;
    FLOAT blend[4];
    UINT mask = 0, stencil = 0;
    ID3D11DepthStencilState* ds = nullptr;
    ID3D11ShaderResourceView* srv = nullptr;
    ID3D11SamplerState* ss = nullptr;
    ID3D11Buffer *cbPs = nullptr, *cbVs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    ID3D11VertexShader* vs = nullptr;
    ID3D11GeometryShader* gs = nullptr;
    ID3D11HullShader* hs = nullptr;
    ID3D11DomainShader* dsh = nullptr;
    ID3D11InputLayout* layout = nullptr;
    D3D11_PRIMITIVE_TOPOLOGY topology{};
    void Save(ID3D11DeviceContext* c) {
        c->OMGetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, rtv, &dsv);
        c->RSGetViewports(&viewports, vp);
        c->RSGetState(&rs);
        c->OMGetBlendState(&bs, blend, &mask);
        c->OMGetDepthStencilState(&ds, &stencil);
        c->PSGetShaderResources(0, 1, &srv);
        c->PSGetSamplers(0, 1, &ss);
        c->PSGetConstantBuffers(0, 1, &cbPs);
        c->VSGetConstantBuffers(0, 1, &cbVs);
        c->PSGetShader(&ps, nullptr, nullptr);
        c->VSGetShader(&vs, nullptr, nullptr);
        c->GSGetShader(&gs, nullptr, nullptr);
        c->HSGetShader(&hs, nullptr, nullptr);
        c->DSGetShader(&dsh, nullptr, nullptr);
        c->IAGetInputLayout(&layout);
        c->IAGetPrimitiveTopology(&topology);
    }
    void Restore(ID3D11DeviceContext* c) {
        c->OMSetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, rtv, dsv);
        c->RSSetViewports(viewports, vp);
        c->RSSetState(rs);
        c->OMSetBlendState(bs, blend, mask);
        c->OMSetDepthStencilState(ds, stencil);
        c->PSSetShaderResources(0, 1, &srv);
        c->PSSetSamplers(0, 1, &ss);
        c->PSSetConstantBuffers(0, 1, &cbPs);
        c->VSSetConstantBuffers(0, 1, &cbVs);
        c->PSSetShader(ps, nullptr, 0);
        c->VSSetShader(vs, nullptr, 0);
        c->GSSetShader(gs, nullptr, 0);
        c->HSSetShader(hs, nullptr, 0);
        c->DSSetShader(dsh, nullptr, 0);
        c->IASetInputLayout(layout);
        c->IASetPrimitiveTopology(topology);
        for (auto*& r : rtv) Release(r);
        Release(dsv), Release(rs), Release(bs), Release(ds), Release(srv), Release(ss), Release(cbPs), Release(cbVs), Release(ps), Release(vs);
        Release(gs), Release(hs), Release(dsh), Release(layout);
    }
};

const char* kShader = R"(
cbuffer C : register(b0) { float4 rect; float4 tint; };
struct VO { float4 p : SV_Position; float2 uv : TEXCOORD0; };
VO vs(uint id : SV_VertexID) {
    float2 c = float2(id & 1, id >> 1);
    VO o;
    o.p = float4(lerp(rect.x, rect.z, c.x), lerp(rect.y, rect.w, c.y), 0, 1);
    o.uv = c;
    return o;
}
Texture2D t : register(t0);
SamplerState s : register(s0);
float4 ps(VO i) : SV_Target { return t.Sample(s, i.uv) * tint; }
)";

using PFN_D3DCompile = HRESULT(WINAPI*)(LPCVOID, SIZE_T, LPCSTR, const D3D_SHADER_MACRO*, ID3DInclude*, LPCSTR, LPCSTR, UINT, UINT, ID3DBlob**, ID3DBlob**);

bool InitFactories() {
    CoInitializeEx(nullptr, COINIT_MULTITHREADED);  // S_FALSE / RPC_E_CHANGED_MODE: the thread already has COM, fine
    if (FAILED(D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, &g.d2d))) {
        g.status = "Direct2D factory failed";
        return false;
    }
    if (FAILED(DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED, __uuidof(IDWriteFactory), reinterpret_cast<IUnknown**>(&g.dw)))) {
        g.status = "DirectWrite factory failed";
        return false;
    }
    if (FAILED(CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&g.wic)))) {
        g.status = "WIC factory failed";
        return false;
    }
    // Segoe UI Variable (Windows 11) when there, else Segoe UI.
    IDWriteFontCollection* col = nullptr;
    if (SUCCEEDED(g.dw->GetSystemFontCollection(&col, FALSE)) && col) {
        UINT idx = 0;
        BOOL found = FALSE;
        if (SUCCEEDED(col->FindFamilyName(L"Segoe UI Variable Text", &idx, &found)) && found) g.family = L"Segoe UI Variable Text";
        found = FALSE;
        if (SUCCEEDED(col->FindFamilyName(L"Cascadia Mono", &idx, &found)) && found) g.monoFamily = L"Cascadia Mono";
        col->Release();
    }
    return true;
}

void ReleaseGpu() {
    Release(g.vs), Release(g.ps), Release(g.cb), Release(g.rs), Release(g.bs), Release(g.ds), Release(g.ss), Release(g.dev);
}

bool InitGpu(ID3D11Device* dev) {
    g.dev = dev;
    dev->AddRef();
    const HMODULE m = LoadLibraryW(L"d3dcompiler_47.dll");
    auto compile = m ? reinterpret_cast<PFN_D3DCompile>(GetProcAddress(m, "D3DCompile")) : nullptr;
    if (!compile) {
        g.status = "d3dcompiler_47.dll not available";
        return false;
    }
    ID3DBlob *vsb = nullptr, *psb = nullptr, *err = nullptr;
    if (FAILED(compile(kShader, strlen(kShader), "ui_hd", nullptr, nullptr, "vs", "vs_4_0", 0, 0, &vsb, &err)) ||
        FAILED(compile(kShader, strlen(kShader), "ui_hd", nullptr, nullptr, "ps", "ps_4_0", 0, 0, &psb, &err))) {
        g.status = std::string("shader compile failed: ") + (err ? static_cast<const char*>(err->GetBufferPointer()) : "?");
        Release(vsb), Release(psb), Release(err);
        return false;
    }
    bool ok = SUCCEEDED(dev->CreateVertexShader(vsb->GetBufferPointer(), vsb->GetBufferSize(), nullptr, &g.vs)) &&
              SUCCEEDED(dev->CreatePixelShader(psb->GetBufferPointer(), psb->GetBufferSize(), nullptr, &g.ps));
    Release(vsb), Release(psb), Release(err);
    D3D11_BUFFER_DESC bd{};
    bd.ByteWidth = 32, bd.Usage = D3D11_USAGE_DEFAULT, bd.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    D3D11_RASTERIZER_DESC rd{};
    rd.FillMode = D3D11_FILL_SOLID, rd.CullMode = D3D11_CULL_NONE, rd.DepthClipEnable = TRUE;
    D3D11_DEPTH_STENCIL_DESC dd{};
    D3D11_BLEND_DESC bl{};
    bl.RenderTarget[0].BlendEnable = TRUE;
    bl.RenderTarget[0].SrcBlend = D3D11_BLEND_ONE, bl.RenderTarget[0].DestBlend = D3D11_BLEND_INV_SRC_ALPHA, bl.RenderTarget[0].BlendOp = D3D11_BLEND_OP_ADD;
    bl.RenderTarget[0].SrcBlendAlpha = D3D11_BLEND_ONE, bl.RenderTarget[0].DestBlendAlpha = D3D11_BLEND_INV_SRC_ALPHA, bl.RenderTarget[0].BlendOpAlpha = D3D11_BLEND_OP_ADD;
    bl.RenderTarget[0].RenderTargetWriteMask = D3D11_COLOR_WRITE_ENABLE_ALL;
    D3D11_SAMPLER_DESC sd{};
    sd.Filter = D3D11_FILTER_MIN_MAG_MIP_POINT, sd.AddressU = sd.AddressV = sd.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP, sd.MaxLOD = D3D11_FLOAT32_MAX;
    ok = ok && SUCCEEDED(dev->CreateBuffer(&bd, nullptr, &g.cb)) && SUCCEEDED(dev->CreateRasterizerState(&rd, &g.rs)) &&
         SUCCEEDED(dev->CreateDepthStencilState(&dd, &g.ds)) && SUCCEEDED(dev->CreateBlendState(&bl, &g.bs)) && SUCCEEDED(dev->CreateSamplerState(&sd, &g.ss));
    if (!ok) g.status = "D3D11 shaders / states could not be made";
    return ok;
}

IDWriteTextFormat* Format(const TextStyle& st, Align al, float scale) {
    char key[96];
    snprintf(key, sizeof key, "%.2f|%d|%d|%d|%d", st.size * scale, st.weight, st.italic ? 1 : 0, st.mono ? 1 : 0, static_cast<int>(al));
    auto it = g.formats.find(key);
    if (it != g.formats.end()) return it->second;
    IDWriteTextFormat* f = nullptr;
    if (FAILED(g.dw->CreateTextFormat(st.mono ? g.monoFamily.c_str() : g.family.c_str(), nullptr, static_cast<DWRITE_FONT_WEIGHT>(st.weight), st.italic ? DWRITE_FONT_STYLE_ITALIC : DWRITE_FONT_STYLE_NORMAL,
                                      DWRITE_FONT_STRETCH_NORMAL, st.size * scale, L"en-us", &f)) || !f) {
        return nullptr;
    }
    f->SetWordWrapping(DWRITE_WORD_WRAPPING_NO_WRAP);
    f->SetParagraphAlignment(DWRITE_PARAGRAPH_ALIGNMENT_CENTER);
    f->SetTextAlignment(al == Align::Left ? DWRITE_TEXT_ALIGNMENT_LEADING : (al == Align::Center ? DWRITE_TEXT_ALIGNMENT_CENTER : DWRITE_TEXT_ALIGNMENT_TRAILING));
    if (!g.ellipsis) g.dw->CreateEllipsisTrimmingSign(f, &g.ellipsis);
    const DWRITE_TRIMMING trim{DWRITE_TRIMMING_GRANULARITY_CHARACTER, 0, 0};
    f->SetTrimming(&trim, g.ellipsis);
    g.formats[key] = f;
    return f;
}

// An image file as a converted WIC source (decoded once per path).
ImageRec* LoadImageRec(const std::string& path) {
    auto it = g.images.find(path);
    if (it != g.images.end()) return it->second.failed ? nullptr : &it->second;
    ImageRec rec;
    IWICBitmapDecoder* dec = nullptr;
    IWICBitmapFrameDecode* fr = nullptr;
    IWICFormatConverter* conv = nullptr;
    if (SUCCEEDED(g.wic->CreateDecoderFromFilename(W(path).c_str(), nullptr, GENERIC_READ, WICDecodeMetadataCacheOnDemand, &dec)) && SUCCEEDED(dec->GetFrame(0, &fr)) &&
        SUCCEEDED(g.wic->CreateFormatConverter(&conv)) &&
        SUCCEEDED(conv->Initialize(fr, GUID_WICPixelFormat32bppPBGRA, WICBitmapDitherTypeNone, nullptr, 0, WICBitmapPaletteTypeCustom)) && SUCCEEDED(conv->GetSize(&rec.w, &rec.h))) {
        rec.src = conv;
    } else {
        Release(conv);
        rec.failed = true;
    }
    Release(fr), Release(dec);
    auto& slot = g.images[path];
    slot = rec;
    return slot.failed ? nullptr : &slot;
}

// The image scaled (high quality) to w x h device pixels as a D2D bitmap of this layer's render target.
ID2D1Bitmap* ImageBitmap(LayerImpl* L, const std::string& path, int w, int h) {
    char suffix[40];
    snprintf(suffix, sizeof suffix, "|%dx%d", w, h);
    const std::string key = path + suffix;
    auto it = L->bitmaps.find(key);
    if (it != L->bitmaps.end()) return it->second.bmp;
    ImageRec* r = LoadImageRec(path);
    if (!r) return nullptr;
    IWICBitmapScaler* sc = nullptr;
    ID2D1Bitmap* b = nullptr;
    if (SUCCEEDED(g.wic->CreateBitmapScaler(&sc)) && SUCCEEDED(sc->Initialize(r->src, static_cast<UINT>(w), static_cast<UINT>(h), WICBitmapInterpolationModeHighQualityCubic))) {
        L->rt->CreateBitmapFromWicBitmap(sc, nullptr, &b);
    }
    Release(sc);
    L->bitmaps[key] = Bmp{b, w, h};
    return b;
}

void FreeLayerTarget(LayerImpl* L) {
    for (auto& kv : L->bitmaps) Release(kv.second.bmp);
    L->bitmaps.clear();
    Release(L->rt), Release(L->wicBmp), Release(L->srv), Release(L->tex);
    L->pw = L->ph = 0;
    L->uploaded = false;
}

bool MakeLayerTarget(LayerImpl* L, int pw, int ph) {
    FreeLayerTarget(L);
    if (FAILED(g.wic->CreateBitmap(static_cast<UINT>(pw), static_cast<UINT>(ph), GUID_WICPixelFormat32bppPBGRA, WICBitmapCacheOnDemand, &L->wicBmp))) return false;
    const D2D1_RENDER_TARGET_PROPERTIES rp = D2D1::RenderTargetProperties(D2D1_RENDER_TARGET_TYPE_SOFTWARE, D2D1::PixelFormat(DXGI_FORMAT_B8G8R8A8_UNORM, D2D1_ALPHA_MODE_PREMULTIPLIED), 96, 96);
    if (FAILED(g.d2d->CreateWicBitmapRenderTarget(L->wicBmp, rp, &L->rt))) return false;
    L->rt->SetTextAntialiasMode(D2D1_TEXT_ANTIALIAS_MODE_GRAYSCALE);
    D3D11_TEXTURE2D_DESC td{};
    td.Width = static_cast<UINT>(pw), td.Height = static_cast<UINT>(ph), td.MipLevels = td.ArraySize = 1, td.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    td.SampleDesc = {1, 0}, td.Usage = D3D11_USAGE_DEFAULT, td.BindFlags = D3D11_BIND_SHADER_RESOURCE;
    if (FAILED(g.dev->CreateTexture2D(&td, nullptr, &L->tex)) || FAILED(g.dev->CreateShaderResourceView(L->tex, nullptr, &L->srv))) return false;
    L->pw = pw, L->ph = ph;
    return true;
}

// Paints one layer into its WIC bitmap. True when the pixels are new.
bool PaintLayer(LayerImpl* L, float scale) {
    float lw, lh;
    std::function<void(Canvas&)> fn;
    {
        std::lock_guard<std::mutex> l(L->m);
        lw = L->w, lh = L->h;
        fn = L->paint;
    }
    if (!fn) return false;
    const int pw = um::TexSize(lw, scale), ph = um::TexSize(lh, scale);
    if (pw != L->pw || ph != L->ph || !L->rt) {
        if (!MakeLayerTarget(L, pw, ph)) {
            LOG("ui_hd: layer '%s' target %dx%d could not be made", L->name.c_str(), pw, ph);
            FreeLayerTarget(L);
            std::lock_guard<std::mutex> l(L->m);
            L->dirty = false;
            return false;
        }
    }
    CanvasImpl ci;
    ci.layer = L;
    ci.rt = L->rt;
    ci.s = scale;
    L->rt->CreateSolidColorBrush(D2D1::ColorF(0, 0, 0, 1), &ci.brush);
    L->rt->BeginDraw();
    L->rt->Clear(D2D1::ColorF(0, 0, 0, 0));
    Canvas canvas(&ci);
    fn(canvas);
    const HRESULT hr = L->rt->EndDraw();
    Release(ci.brush);
    if (FAILED(hr)) {
        LOG("ui_hd: layer '%s' EndDraw failed 0x%08lx", L->name.c_str(), static_cast<unsigned long>(hr));
        if (hr == D2DERR_RECREATE_TARGET) FreeLayerTarget(L);
    }
    L->scale = scale;
    {
        std::lock_guard<std::mutex> l(L->m);
        L->hits = std::move(ci.hits);
        L->dirty = ci.pending;  // an image still loading: paint again next frame
        ++L->paints;
    }
    // the pixels to the texture (the context lock is taken by the caller)
    return L->rt != nullptr;
}

bool Upload(LayerImpl* L, ID3D11DeviceContext* ctx) {
    if (!L->wicBmp || !L->tex) return false;
    IWICBitmapLock* lock = nullptr;
    const WICRect r{0, 0, L->pw, L->ph};
    if (FAILED(L->wicBmp->Lock(&r, WICBitmapLockRead, &lock))) return false;
    UINT stride = 0, size = 0;
    BYTE* data = nullptr;
    lock->GetStride(&stride);
    lock->GetDataPointer(&size, &data);
    if (data) ctx->UpdateSubresource(L->tex, 0, nullptr, data, stride, 0);
    lock->Release();
    L->uploaded = data != nullptr;
    return L->uploaded;
}

// --- demo layer (`uihd demo on`) ---------------------------------------------------------------------------------------------------

Layer* g_demo = nullptr;
std::string g_demoImage;

void PaintDemo(Canvas& c) {
    const Box all{0, 0, 520, 560};
    c.Shadow(all, 8, 10, Color{0, 0, 0, 0.45f});
    c.Fill(all, tok::panel, 8);
    c.Stroke(all, tok::border, 1, 8);
    Box b = um::Inset(all, 14);
    const Box head = um::CutTop(&b, 30, 8);
    c.Text(head, "ui_hd demo: sharp text, shapes, images", TextStyle{16, 600}, tok::text);
    c.Fill(um::CutTop(&b, 1, 10), tok::border);
    for (int i = 0; i < 5; ++i) {
        const float sizes[5] = {11, 12, 14, 16, 20};
        char buf[96];
        snprintf(buf, sizeof buf, "The quick brown fox jumps over the lazy dog %.0f px", sizes[i]);
        c.Text(um::CutTop(&b, sizes[i] + 8, 2), buf, TextStyle{sizes[i], 400}, i < 2 ? tok::dim : tok::text);
    }
    c.Text(um::CutTop(&b, 24, 4), "Semibold, bold, italic, mono: 0123456789 äöü € ÆØ", TextStyle{14, 700}, tok::accent);
    c.Text(um::CutTop(&b, 22, 10), "x = 12.50 m   yaw 105   y = 1163.12", TextStyle{13, 400, false, true}, tok::dim);
    Box row = um::CutTop(&b, 30, 10);
    const char* names[3] = {"Button", "Hovered", "Active"};
    for (int i = 0; i < 3; ++i) {
        Box bt = um::Column(row, i, 3, 8);
        c.Fill(bt, i == 2 ? WithAlpha(tok::accent, 0.28f) : (i == 1 ? tok::hover : tok::button), 4);
        c.Stroke(bt, i == 2 ? WithAlpha(tok::accent, 0.7f) : tok::border, 1, 4);
        c.Text(bt, names[i], TextStyle{13, 400}, i == 2 ? tok::text : tok::dim, Align::Center);
        c.Hit(100 + i, bt);
    }
    Box imgrow = b;
    const Box img = um::CutLeft(&imgrow, 160, 12);
    c.Fill(img, tok::input, 4);
    if (!g_demoImage.empty()) c.Image(g_demoImage, um::Inset(img, 4), 1, 4);
    c.Text(um::CutTop(&imgrow, 22), "An image through WIC", TextStyle{13, 600}, tok::text);
    c.Text(um::CutTop(&imgrow, 20), "resampled to the device size", TextStyle{12, 400}, tok::dim);
    c.Disc(imgrow.x + 12, imgrow.y + 30, 6, tok::ok);
    c.Ring(imgrow.x + 36, imgrow.y + 30, 6, tok::warn, 2);
    c.Line(imgrow.x + 56, imgrow.y + 24, imgrow.x + 120, imgrow.y + 38, tok::live, 2);
}

}  // namespace

// --- Canvas ------------------------------------------------------------------------------------------------------------------------

float Canvas::Scale() const { return p_->s; }
void Canvas::Clear() { p_->rt->Clear(D2D1::ColorF(0, 0, 0, 0)); }

static D2D1_RECT_F R(const CanvasImpl* p, const Box& b) { return D2D1::RectF(b.x * p->s, b.y * p->s, (b.x + b.w) * p->s, (b.y + b.h) * p->s); }

void Canvas::Fill(const Box& b, Color c, float radius) {
    p_->brush->SetColor(D(c));
    if (radius > 0) p_->rt->FillRoundedRectangle(D2D1::RoundedRect(R(p_, b), radius * p_->s, radius * p_->s), p_->brush);
    else p_->rt->FillRectangle(R(p_, b), p_->brush);
}

void Canvas::Stroke(const Box& b, Color c, float width, float radius) {
    p_->brush->SetColor(D(c));
    const float w = std::max(1.0f, width * p_->s);
    D2D1_RECT_F r = R(p_, b);
    r.left += w * 0.5f, r.top += w * 0.5f, r.right -= w * 0.5f, r.bottom -= w * 0.5f;  // the stroke stays inside the box
    if (radius > 0) p_->rt->DrawRoundedRectangle(D2D1::RoundedRect(r, radius * p_->s, radius * p_->s), p_->brush, w);
    else p_->rt->DrawRectangle(r, p_->brush, w);
}

void Canvas::Line(float x0, float y0, float x1, float y1, Color c, float width) {
    p_->brush->SetColor(D(c));
    p_->rt->DrawLine(D2D1::Point2F(x0 * p_->s, y0 * p_->s), D2D1::Point2F(x1 * p_->s, y1 * p_->s), p_->brush, std::max(1.0f, width * p_->s));
}

void Canvas::Disc(float cx, float cy, float r, Color c) {
    p_->brush->SetColor(D(c));
    p_->rt->FillEllipse(D2D1::Ellipse(D2D1::Point2F(cx * p_->s, cy * p_->s), r * p_->s, r * p_->s), p_->brush);
}

void Canvas::Ring(float cx, float cy, float r, Color c, float width) {
    p_->brush->SetColor(D(c));
    p_->rt->DrawEllipse(D2D1::Ellipse(D2D1::Point2F(cx * p_->s, cy * p_->s), r * p_->s, r * p_->s), p_->brush, std::max(1.0f, width * p_->s));
}

// S3D-G: path geometry from the render target's own factory (one per call; icons are a handful of points).
static void PathFill(CanvasImpl* p, const float* xy, int n, Color c, bool fill, float width, bool closed) {
    if (n < 2 || (fill && n < 3)) return;
    ID2D1Factory* f = nullptr;
    p->rt->GetFactory(&f);
    if (!f) return;
    ID2D1PathGeometry* geo = nullptr;
    ID2D1GeometrySink* sink = nullptr;
    if (SUCCEEDED(f->CreatePathGeometry(&geo)) && SUCCEEDED(geo->Open(&sink))) {
        sink->BeginFigure(D2D1::Point2F(xy[0] * p->s, xy[1] * p->s), fill ? D2D1_FIGURE_BEGIN_FILLED : D2D1_FIGURE_BEGIN_HOLLOW);
        for (int i = 1; i < n; ++i) sink->AddLine(D2D1::Point2F(xy[2 * i] * p->s, xy[2 * i + 1] * p->s));
        sink->EndFigure(fill || closed ? D2D1_FIGURE_END_CLOSED : D2D1_FIGURE_END_OPEN);
        if (SUCCEEDED(sink->Close())) {
            p->brush->SetColor(D(c));
            if (fill) {
                p->rt->FillGeometry(geo, p->brush);
            } else {
                p->rt->DrawGeometry(geo, p->brush, std::max(1.0f, width * p->s));
            }
        }
    }
    if (sink) sink->Release();
    if (geo) geo->Release();
    f->Release();
}
void Canvas::Polygon(const float* xy, int n, Color c) { PathFill(p_, xy, n, c, true, 0, true); }
void Canvas::Polyline(const float* xy, int n, Color c, float width, bool closed) { PathFill(p_, xy, n, c, false, width, closed); }

void Canvas::Shadow(const Box& b, float radius, float spread, Color c) {
    constexpr int kSteps = 6;
    for (int i = kSteps; i >= 1; --i) {
        const float t = static_cast<float>(i) / kSteps;  // 1 = outermost
        const float grow = spread * t;
        const Box o{b.x - grow, b.y - grow + spread * 0.35f, b.w + 2 * grow, b.h + 2 * grow};
        Fill(o, WithAlpha(c, c.a * (1.0f - t) * 0.35f / 1.0f), radius + grow);
    }
}

void Canvas::Text(const Box& b, const std::string& utf8, const TextStyle& st, Color c, Align a) {
    if (utf8.empty() || b.w <= 0 || b.h <= 0) return;
    IDWriteTextFormat* f = Format(st, a, p_->s);
    if (!f) return;
    const std::wstring w = W(utf8);
    p_->brush->SetColor(D(c));
    p_->rt->DrawText(w.c_str(), static_cast<UINT32>(w.size()), f, R(p_, b), p_->brush, D2D1_DRAW_TEXT_OPTIONS_CLIP, DWRITE_MEASURING_MODE_NATURAL);
}

float Canvas::TextWidth(const std::string& utf8, const TextStyle& st) {
    IDWriteTextFormat* f = Format(st, Align::Left, p_->s);
    if (!f || utf8.empty()) return 0;
    const std::wstring w = W(utf8);
    IDWriteTextLayout* tl = nullptr;
    float width = 0;
    if (SUCCEEDED(g.dw->CreateTextLayout(w.c_str(), static_cast<UINT32>(w.size()), f, 100000.0f, 1000.0f, &tl)) && tl) {
        DWRITE_TEXT_METRICS m{};
        if (SUCCEEDED(tl->GetMetrics(&m))) width = m.widthIncludingTrailingWhitespace / p_->s;
        tl->Release();
    }
    return width;
}

void Canvas::Image(const std::string& path, const Box& b, float opacity, float radius) {
    if (path.empty() || b.w <= 0 || b.h <= 0) return;
    if (g.images.find(path) == g.images.end()) {
        if (p_->imageBudget <= 0) {
            p_->pending = true;
            return;
        }
        --p_->imageBudget;
    }
    ImageRec* r = LoadImageRec(path);
    if (!r) return;
    // fit (contain), device size
    const float sx = b.w * p_->s / static_cast<float>(r->w), sy = b.h * p_->s / static_cast<float>(r->h);
    const float k = std::min(sx, sy);
    const int w = std::max(1, static_cast<int>(std::lround(static_cast<float>(r->w) * k))), h = std::max(1, static_cast<int>(std::lround(static_cast<float>(r->h) * k)));
    ID2D1Bitmap* bmp = ImageBitmap(p_->layer, path, w, h);
    if (!bmp) return;
    const float x = std::floor(b.x * p_->s + (b.w * p_->s - static_cast<float>(w)) * 0.5f + 0.5f), y = std::floor(b.y * p_->s + (b.h * p_->s - static_cast<float>(h)) * 0.5f + 0.5f);
    const D2D1_RECT_F dst = D2D1::RectF(x, y, x + static_cast<float>(w), y + static_cast<float>(h));
    if (radius <= 0) {
        p_->rt->DrawBitmap(bmp, dst, opacity, D2D1_BITMAP_INTERPOLATION_MODE_NEAREST_NEIGHBOR);  // 1:1 already
        return;
    }
    ID2D1BitmapBrush* br = nullptr;
    if (SUCCEEDED(p_->rt->CreateBitmapBrush(bmp, &br)) && br) {
        br->SetTransform(D2D1::Matrix3x2F::Translation(x, y));
        br->SetOpacity(opacity);
        br->SetInterpolationMode(D2D1_BITMAP_INTERPOLATION_MODE_NEAREST_NEIGHBOR);
        p_->rt->FillRoundedRectangle(D2D1::RoundedRect(dst, radius * p_->s, radius * p_->s), br);
        br->Release();
    }
}

void Canvas::Hit(int id, const Box& b) { p_->hits.Add(id, b); }

// --- Layer -------------------------------------------------------------------------------------------------------------------------

void Layer::SetSize(float w, float h) {
    std::lock_guard<std::mutex> l(p_->m);
    if (p_->w != w || p_->h != h) p_->w = w, p_->h = h, p_->dirty = true;
}
void Layer::SetAnchor(Anchor a, float dx, float dy) {
    std::lock_guard<std::mutex> l(p_->m);
    p_->anchor = a, p_->dx = dx, p_->dy = dy;
}
void Layer::SetZ(int z) {
    std::lock_guard<std::mutex> l(p_->m);
    p_->z = z;
}
void Layer::SetVisible(bool v) {
    std::lock_guard<std::mutex> l(p_->m);
    p_->visible = v;
}
bool Layer::Visible() const {
    std::lock_guard<std::mutex> l(p_->m);
    return p_->visible;
}
void Layer::SetOpacity(float a) {
    std::lock_guard<std::mutex> l(p_->m);
    p_->opacity = std::min(1.0f, std::max(0.0f, a));
}
void Layer::SetPaint(std::function<void(Canvas&)> fn) {
    std::lock_guard<std::mutex> l(p_->m);
    p_->paint = std::move(fn);
    p_->dirty = true;
}
void Layer::Invalidate() {
    std::lock_guard<std::mutex> l(p_->m);
    p_->dirty = true;
}
int Layer::HitAt(float sx, float sy) const {
    std::lock_guard<std::mutex> l(p_->m);
    if (!p_->visible) return -1;
    const float s = g_scaleShown.load();
    return p_->hits.At((sx - p_->screen.x) / s, (sy - p_->screen.y) / s);
}
bool Layer::Contains(float sx, float sy) const {
    std::lock_guard<std::mutex> l(p_->m);
    return p_->visible && p_->screen.Contains(sx, sy);
}
Box Layer::ScreenBox() const {
    std::lock_guard<std::mutex> l(p_->m);
    return p_->screen;
}
bool Layer::FindHit(int id, Box* out) const {
    std::lock_guard<std::mutex> l(p_->m);
    Box b;
    if (!p_->visible || !p_->hits.Find(id, &b)) return false;
    const float s = g_scaleShown.load();
    *out = Box{p_->screen.x + b.x * s, p_->screen.y + b.y * s, b.w * s, b.h * s};
    return true;
}
int Layer::PaintCount() const {
    std::lock_guard<std::mutex> l(p_->m);
    return p_->paints;
}

Layer* CreateLayer(const char* name) {
    std::lock_guard<std::mutex> l(g_registryM);
    auto up = std::make_unique<LayerImpl>();
    up->name = name ? name : "layer";
    up->seq = static_cast<int>(g_layers.size());
    LayerImpl* raw = up.get();
    g_layers.push_back(std::move(up));
    return new Layer(raw);  // handles are never freed (layers live for the process)
}

bool Ready() { return g_ready.load() && !g_forceFallback.load(); }
float Scale() { return g_scaleShown.load(); }
bool Enabled() { return config::Get().ui_hd.enabled; }
const char* Status() {
    static thread_local std::string s;
    std::lock_guard<std::mutex> l(g_registryM);
    s = g_status;
    return s.c_str();
}

// --- the present pass --------------------------------------------------------------------------------------------------------------

void OnPresent(void* hdevice) {
    const Config::UiHd cfg = config::Get().ui_hd;
    if (!cfg.enabled || !hdevice) return;
    if (g.tried && !g.ok) return;
    IDXGISwapChain* sc = nullptr;
    ID3D11Device* dev = nullptr;
    if (!ReadDevice(hdevice, &sc, &dev)) return;
    if (g.ok && (dev != g.dev || g_resetGpu.exchange(false))) {  // another device (a reset, a recreated swap chain) or `uihd reset`: our textures and shaders belong to the old one
        LOG("ui_hd: the D3D device changed (%p -> %p): remaking the GPU objects", static_cast<void*>(g.dev), static_cast<void*>(dev));
        {
            std::lock_guard<std::mutex> l(g_registryM);
            for (auto& up : g_layers) {
                FreeLayerTarget(up.get());
                std::lock_guard<std::mutex> ll(up->m);
                up->dirty = true;
            }
        }
        ReleaseGpu();
        g.ok = InitGpu(dev);
        SetStatus(g.ok ? "ok" : g.status);
        if (!g.ok) {
            g_ready = false;
            return;
        }
    }
    if (!g.tried) {
        g.tried = true;
        g.ok = InitFactories() && InitGpu(dev);
        SetStatus(g.ok ? "ok" : g.status);
        LOG("ui_hd: %s", g.ok ? "started (Direct2D + DirectWrite + WIC, own D3D11 quad pass)" : ("NOT running: " + g.status).c_str());
        if (!g.ok) return;
    }
    ID3D11Texture2D* back = nullptr;
    if (FAILED(sc->GetBuffer(0, __uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&back))) || !back) return;
    D3D11_TEXTURE2D_DESC bd{};
    back->GetDesc(&bd);
    if (bd.SampleDesc.Count != 1) {
        Release(back);
        SetStatus("the back buffer is multisampled");
        return;
    }
    g.backFormat = bd.Format, g.backW = static_cast<int>(bd.Width), g.backH = static_cast<int>(bd.Height);
    const float scale = um::UiScale(static_cast<float>(bd.Height), cfg.scale);
    g.scale = scale;
    g_scaleShown = scale;
    if (!g_ready.exchange(true)) LOG("ui_hd: ready (back buffer %dx%d format %d, scale %.2f)", g.backW, g.backH, static_cast<int>(g.backFormat), scale);
    // 1. the layers: which are visible, which are invalid (paint outside the context lock: it is CPU work)
    std::vector<LayerImpl*> vis;
    {
        std::lock_guard<std::mutex> l(g_registryM);
        for (auto& up : g_layers) {
            std::lock_guard<std::mutex> ll(up->m);
            if (up->visible && up->paint) vis.push_back(up.get());
        }
    }
    if (vis.empty()) {
        Release(back);
        return;
    }
    std::stable_sort(vis.begin(), vis.end(), [](const LayerImpl* a, const LayerImpl* b) { return a->z < b->z; });
    std::vector<LayerImpl*> fresh;
    for (LayerImpl* L : vis) {
        bool dirty;
        {
            std::lock_guard<std::mutex> l(L->m);
            dirty = L->dirty;
        }
        if (dirty || L->scale != scale || !L->rt) {
            if (PaintLayer(L, scale)) fresh.push_back(L);
        }
    }
    // 2. the draw, under the context mutex
    ID3D11RenderTargetView* rtv = nullptr;
    if (FAILED(dev->CreateRenderTargetView(back, nullptr, &rtv)) || !rtv) {
        Release(back);
        SetStatus("no render target view on the back buffer");
        return;
    }
    ID3D11DeviceContext* ctx = nullptr;
    dev->GetImmediateContext(&ctx);
    if (ctx) {
        ContextLock lock;
        for (LayerImpl* L : fresh) Upload(L, ctx);
        Saved saved;
        saved.Save(ctx);
        const D3D11_VIEWPORT vp{0, 0, static_cast<float>(bd.Width), static_cast<float>(bd.Height), 0, 1};
        ID3D11RenderTargetView* targets[D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT] = {rtv};
        ctx->OMSetRenderTargets(D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT, targets, nullptr);
        ctx->RSSetViewports(1, &vp);
        ctx->RSSetState(g.rs);
        const FLOAT blend[4] = {};
        ctx->OMSetBlendState(g.bs, blend, 0xffffffff);
        ctx->OMSetDepthStencilState(g.ds, 0);
        ctx->IASetInputLayout(nullptr);
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP);
        ctx->VSSetShader(g.vs, nullptr, 0);
        ctx->GSSetShader(nullptr, nullptr, 0);
        ctx->HSSetShader(nullptr, nullptr, 0);
        ctx->DSSetShader(nullptr, nullptr, 0);
        ctx->PSSetShader(g.ps, nullptr, 0);
        ctx->PSSetSamplers(0, 1, &g.ss);
        ctx->VSSetConstantBuffers(0, 1, &g.cb);
        ctx->PSSetConstantBuffers(0, 1, &g.cb);
        for (LayerImpl* L : vis) {
            if (!L->srv || !L->uploaded) continue;
            float px, py, op;
            Anchor an;
            float dx, dy, lw, lh;
            {
                std::lock_guard<std::mutex> l(L->m);
                an = L->anchor, dx = L->dx, dy = L->dy, lw = L->w, lh = L->h, op = L->opacity;
            }
            (void)lw, (void)lh;
            um::Place(an, static_cast<float>(bd.Width), static_cast<float>(bd.Height), static_cast<float>(L->pw), static_cast<float>(L->ph), dx, dy, &px, &py);
            {
                std::lock_guard<std::mutex> l(L->m);
                L->screen = Box{px, py, static_cast<float>(L->pw), static_cast<float>(L->ph)};
            }
            float cbv[8];
            um::Ndc(px, py, static_cast<float>(L->pw), static_cast<float>(L->ph), static_cast<float>(bd.Width), static_cast<float>(bd.Height), cbv);
            cbv[4] = cbv[5] = cbv[6] = cbv[7] = op;  // premultiplied: the opacity scales every channel
            ctx->UpdateSubresource(g.cb, 0, nullptr, cbv, 0, 0);
            ctx->PSSetShaderResources(0, 1, &L->srv);
            ctx->Draw(4, 0);
        }
        saved.Restore(ctx);
        ctx->Release();
    }
    Release(rtv);
    Release(back);
    ++g.frames;
}

// --- commands ----------------------------------------------------------------------------------------------------------------------

bool Handles(const std::vector<std::string>& a) { return !a.empty() && a[0] == "uihd"; }

std::string Handle(const std::vector<std::string>& a) {
    auto err = [](const std::string& m) { return "{\"ok\":false,\"error\":\"" + m + "\"}"; };
    if (a.size() < 2) return err("usage: uihd status | demo on|off [IMAGE_PNG] | repaint | fallback on|off | reset");
    if (a[1] == "status") {
        size_t n = 0, v = 0;
        {
            std::lock_guard<std::mutex> l(g_registryM);
            n = g_layers.size();
            for (auto& up : g_layers) {
                std::lock_guard<std::mutex> ll(up->m);
                v += up->visible ? 1 : 0;
            }
        }
        char b[400];
        snprintf(b, sizeof b, "{\"ok\":true,\"enabled\":%d,\"ready\":%d,\"status\":\"%s\",\"layers\":%zu,\"visible\":%zu,\"scale\":%.3f,\"back\":[%d,%d],\"format\":%d,\"frames\":%d,\"family\":\"%ls\"}",
                Enabled() ? 1 : 0, Ready() ? 1 : 0, Status(), n, v, Scale(), g.backW, g.backH, static_cast<int>(g.backFormat), g.frames, g.family.c_str());
        return b;
    }
    if (a[1] == "demo") {
        if (!g_demo) {
            g_demo = CreateLayer("ui_hd_demo");
            g_demo->SetSize(520, 560);
            g_demo->SetAnchor(Anchor::Center);
            g_demo->SetZ(100);
            g_demo->SetPaint(PaintDemo);
        }
        const bool on = a.size() < 3 || a[2] != "off";
        if (a.size() > 3) {  // the rest of the line is the path (it may contain blanks)
            g_demoImage.clear();
            for (size_t i = 3; i < a.size(); ++i) g_demoImage += (i > 3 ? " " : "") + a[i];
        }
        g_demo->Invalidate();
        g_demo->SetVisible(on);
        return "{\"ok\":true}";
    }
    if (a[1] == "reset") {
        g_resetGpu = true;
        return "{\"ok\":true}";
    }
    if (a[1] == "fallback") {
        g_forceFallback = a.size() < 3 || a[2] != "off";
        return "{\"ok\":true}";
    }
    if (a[1] == "repaint") {
        std::lock_guard<std::mutex> l(g_registryM);
        for (auto& up : g_layers) {
            std::lock_guard<std::mutex> ll(up->m);
            up->dirty = true;
        }
        return "{\"ok\":true}";
    }
    return err("unknown uihd command");
}

}  // namespace jc3mod::features::ui_hd
