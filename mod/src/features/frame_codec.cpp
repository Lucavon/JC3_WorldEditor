// D1 frame codec (see frame_codec.h): box filter, WIC JPEG in memory, base64.
#include "features/frame_codec.h"

#include <Windows.h>
#include <objbase.h>
#include <wincodec.h>

#include <algorithm>
#include <cstdio>

namespace jc3mod::features::frame_codec {
namespace {

template <class T>
void Release(T*& p) {
    if (p) p->Release();
    p = nullptr;
}

inline void ReadRgb(PixelFormat f, const uint8_t* p, uint32_t* r, uint32_t* g, uint32_t* b) {
    switch (f) {
        case kBGRA8:
            *r = p[2], *g = p[1], *b = p[0];
            return;
        case kRGB10A2: {
            const uint32_t v = *reinterpret_cast<const uint32_t*>(p);
            *r = (v >> 2) & 0xff, *g = (v >> 12) & 0xff, *b = (v >> 22) & 0xff;
            return;
        }
        default:
            *r = p[0], *g = p[1], *b = p[2];
    }
}

}  // namespace

int ShrinkFactor(int width, int max_w) {
    if (max_w < 1) max_w = 1;
    const int k = (width + max_w - 1) / max_w;
    return k < 1 ? 1 : k;
}

bool Shrink(const RawFrame& f, int max_w, Image* out) {
    if (f.width < 1 || f.height < 1 || f.pitch < f.width * 4 ||
        f.data.size() < static_cast<size_t>(f.pitch) * static_cast<size_t>(f.height)) {
        return false;
    }
    const int k = ShrinkFactor(f.width, max_w);
    const int w = f.width / k, h = f.height / k;
    if (w < 1 || h < 1) return false;
    out->width = w;
    out->height = h;
    out->bgr.assign(static_cast<size_t>(w) * h * 3, 0);
    std::vector<uint32_t> acc(static_cast<size_t>(w) * 3);
    const uint32_t kk = static_cast<uint32_t>(k * k);
    for (int y = 0; y < h; ++y) {
        std::fill(acc.begin(), acc.end(), 0u);
        for (int dy = 0; dy < k; ++dy) {
            const uint8_t* row = f.data.data() + static_cast<size_t>(y * k + dy) * f.pitch;
            for (int x = 0; x < w * k; ++x) {
                uint32_t r, g, b;
                ReadRgb(f.format, row + x * 4, &r, &g, &b);
                uint32_t* a = &acc[static_cast<size_t>(x / k) * 3];
                a[0] += b, a[1] += g, a[2] += r;
            }
        }
        uint8_t* o = &out->bgr[static_cast<size_t>(y) * w * 3];
        for (size_t i = 0; i < acc.size(); ++i) o[i] = static_cast<uint8_t>(acc[i] / kk);
    }
    return true;
}

std::string EncodeJpeg(const Image& img, float quality, std::string* err) {
    IWICImagingFactory* f = nullptr;
    IStream* stream = nullptr;
    IWICBitmapEncoder* enc = nullptr;
    IWICBitmapFrameEncode* frame = nullptr;
    IPropertyBag2* props = nullptr;
    HRESULT hr = CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&f));
    if (SUCCEEDED(hr)) hr = CreateStreamOnHGlobal(nullptr, TRUE, &stream);
    if (SUCCEEDED(hr)) hr = f->CreateEncoder(GUID_ContainerFormatJpeg, nullptr, &enc);
    if (SUCCEEDED(hr)) hr = enc->Initialize(stream, WICBitmapEncoderNoCache);
    if (SUCCEEDED(hr)) hr = enc->CreateNewFrame(&frame, &props);
    if (SUCCEEDED(hr) && props) {
        PROPBAG2 opt{};
        opt.pstrName = const_cast<LPOLESTR>(L"ImageQuality");
        VARIANT v;
        VariantInit(&v);
        v.vt = VT_R4;
        v.fltVal = quality < 0 ? 0.0f : (quality > 1 ? 1.0f : quality);
        props->Write(1, &opt, &v);
    }
    if (SUCCEEDED(hr)) hr = frame->Initialize(props);
    if (SUCCEEDED(hr)) hr = frame->SetSize(img.width, img.height);
    WICPixelFormatGUID fmt = GUID_WICPixelFormat24bppBGR;
    if (SUCCEEDED(hr)) hr = frame->SetPixelFormat(&fmt);
    if (SUCCEEDED(hr) && fmt != GUID_WICPixelFormat24bppBGR) hr = E_UNEXPECTED;
    if (SUCCEEDED(hr)) {
        hr = frame->WritePixels(img.height, img.width * 3, static_cast<UINT>(img.bgr.size()), const_cast<BYTE*>(img.bgr.data()));
    }
    if (SUCCEEDED(hr)) hr = frame->Commit();
    if (SUCCEEDED(hr)) hr = enc->Commit();
    std::string out;
    if (SUCCEEDED(hr)) {
        HGLOBAL g = nullptr;
        STATSTG st{};
        hr = stream->Stat(&st, STATFLAG_NONAME);
        if (SUCCEEDED(hr)) hr = GetHGlobalFromStream(stream, &g);
        if (SUCCEEDED(hr)) {
            const void* p = GlobalLock(g);
            if (p) out.assign(static_cast<const char*>(p), static_cast<size_t>(st.cbSize.QuadPart));
            GlobalUnlock(g);
        }
    }
    Release(props);
    Release(frame);
    Release(enc);
    Release(stream);
    Release(f);
    if (FAILED(hr) || out.empty()) {
        char b[64];
        snprintf(b, sizeof b, "JPEG encode failed (hr 0x%08lx)", static_cast<unsigned long>(hr));
        if (err) *err = b;
        return "";
    }
    return out;
}

bool DecodeJpeg(const std::string& jpg, Image* out) {
    IWICImagingFactory* f = nullptr;
    IWICStream* stream = nullptr;
    IWICBitmapDecoder* dec = nullptr;
    IWICBitmapFrameDecode* frame = nullptr;
    IWICFormatConverter* conv = nullptr;
    HRESULT hr = CoCreateInstance(CLSID_WICImagingFactory, nullptr, CLSCTX_INPROC_SERVER, IID_PPV_ARGS(&f));
    if (SUCCEEDED(hr)) hr = f->CreateStream(&stream);
    if (SUCCEEDED(hr)) {
        hr = stream->InitializeFromMemory(reinterpret_cast<BYTE*>(const_cast<char*>(jpg.data())), static_cast<DWORD>(jpg.size()));
    }
    if (SUCCEEDED(hr)) hr = f->CreateDecoderFromStream(stream, nullptr, WICDecodeMetadataCacheOnDemand, &dec);
    if (SUCCEEDED(hr)) hr = dec->GetFrame(0, &frame);
    if (SUCCEEDED(hr)) hr = f->CreateFormatConverter(&conv);
    if (SUCCEEDED(hr)) {
        hr = conv->Initialize(frame, GUID_WICPixelFormat24bppBGR, WICBitmapDitherTypeNone, nullptr, 0, WICBitmapPaletteTypeCustom);
    }
    UINT w = 0, h = 0;
    if (SUCCEEDED(hr)) hr = conv->GetSize(&w, &h);
    if (SUCCEEDED(hr)) {
        out->width = static_cast<int>(w);
        out->height = static_cast<int>(h);
        out->bgr.assign(static_cast<size_t>(w) * h * 3, 0);
        hr = conv->CopyPixels(nullptr, w * 3, static_cast<UINT>(out->bgr.size()), out->bgr.data());
    }
    Release(conv);
    Release(frame);
    Release(dec);
    Release(stream);
    Release(f);
    return SUCCEEDED(hr);
}

std::string Base64(const std::string& s) {
    static const char* const kAlpha = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string o;
    o.reserve((s.size() + 2) / 3 * 4);
    size_t i = 0;
    for (; i + 2 < s.size(); i += 3) {
        const uint32_t v = (static_cast<uint8_t>(s[i]) << 16) | (static_cast<uint8_t>(s[i + 1]) << 8) | static_cast<uint8_t>(s[i + 2]);
        o += kAlpha[v >> 18], o += kAlpha[(v >> 12) & 63], o += kAlpha[(v >> 6) & 63], o += kAlpha[v & 63];
    }
    if (i + 1 == s.size()) {
        const uint32_t v = static_cast<uint8_t>(s[i]) << 16;
        o += kAlpha[v >> 18], o += kAlpha[(v >> 12) & 63], o += "==";
    } else if (i + 2 == s.size()) {
        const uint32_t v = (static_cast<uint8_t>(s[i]) << 16) | (static_cast<uint8_t>(s[i + 1]) << 8);
        o += kAlpha[v >> 18], o += kAlpha[(v >> 12) & 63], o += kAlpha[(v >> 6) & 63], o += '=';
    }
    return o;
}

RawFrame TestPattern(int width, int height, int seq) {
    RawFrame f;
    f.width = width, f.height = height, f.pitch = width * 4, f.format = kRGBA8;
    f.data.assign(static_cast<size_t>(f.pitch) * height, 255);
    static const uint8_t kBars[8][3] = {{255, 255, 255}, {255, 255, 0}, {0, 255, 255}, {0, 255, 0},
                                        {255, 0, 255},   {255, 0, 0},   {0, 0, 255},   {0, 0, 0}};
    for (int y = 0; y < height; ++y) {
        for (int x = 0; x < width; ++x) {
            uint8_t* p = &f.data[static_cast<size_t>(y) * f.pitch + x * 4];
            if (y < height / 2) {
                const uint8_t* c = kBars[x * 8 / width];
                p[0] = c[0], p[1] = c[1], p[2] = c[2];
            } else if (y < height * 7 / 8) {
                p[0] = p[1] = p[2] = static_cast<uint8_t>(x * 255 / (width > 1 ? width - 1 : 1));
            } else {
                // moving band: seq picks which eighth is lit
                const bool lit = (x * 8 / width) == (seq & 7);
                p[0] = lit ? 255 : 30, p[1] = lit ? 160 : 30, p[2] = 30;
            }
        }
    }
    return f;
}

}  // namespace jc3mod::features::frame_codec
