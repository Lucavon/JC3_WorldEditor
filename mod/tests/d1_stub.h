#pragma once
// Canned D1 replies (pick / obj get / obj move / frame) for the stub server (editor_link_test --serve), so the editor's
// live features (LM, PK, LV) develop and test without the game. Same reply shapes as features/live_objects.cpp and
// live_frame.cpp. The ids are real ones of build/verify_n/out/objects.json and the vanilla index:
//   pick U V: V > 0.9 = no hit; U < 0.25 = terrain; U > 0.75 = a vanilla object (the 51x49 farm street lamp);
//             0.25..0.75 = our container `cargo_container_a_full` (island_props, entity ent_ddf9c9126549)
//   obj get <oid>: the container, the lamp and any oid moved before are found (identity rotation at their position, or the
//                  last moved matrix); "000000000bad" = a refused class; anything else = not loaded
//   obj move <oid> <16 floats> [<oid> <16 floats> ...] [any]: remembered for obj get; "000000000bad" refused unless `any`;
//             n > 1 = {"ok","n","moved","results":[...]}
//   frame [W]: a real JPEG of frame_codec::TestPattern at W x W*9/16, seq counting up, cam = the camera of Cam()
//   pick ... @SEQ: as pick, the reply's cam carries "seq":SEQ (SEQ must be one of the last 8 frames, else an error)
#include <Windows.h>
#include <objbase.h>

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <map>
#include <mutex>
#include <string>
#include <vector>

#include "features/frame_codec.h"
#include "features/pick_math.h"

namespace d1_stub {

constexpr const char* kContainerOid = "63c509f58e48";
constexpr const char* kContainerLoc = "locations/world_locations/jc3mod_island/island_props";
constexpr float kContainerPos[3] = {-9815.0f, 1177.0042f, 5262.0f};
constexpr const char* kLampOid = "22c44c0a93ed";
constexpr const char* kLampLoc = "locations/world_locations/51x49/51x49_house";
constexpr float kLampPos[3] = {9890.3604f, 1127.1055f, 9140.376f};
constexpr const char* kRefusedOid = "000000000bad";

inline std::mutex& Lock() {
    static std::mutex m;
    return m;
}
inline std::map<std::string, std::vector<float>>& Moved() {
    static std::map<std::string, std::vector<float>> m;
    return m;
}

inline std::vector<std::string> Words(const std::string& line) {
    std::vector<std::string> a;
    for (size_t i = 0; i < line.size();) {
        while (i < line.size() && line[i] == ' ') ++i;
        size_t j = i;
        while (j < line.size() && line[j] != ' ') ++j;
        if (j > i) a.push_back(line.substr(i, j - i));
        i = j;
    }
    return a;
}

inline std::string Floats(const float* v, int n) {
    std::string o = "[";
    char b[32];
    for (int i = 0; i < n; ++i) {
        snprintf(b, sizeof b, "%.4f", v[i]);
        o += (i ? "," : "") + std::string(b);
    }
    return o + "]";
}

inline std::string Ids(const std::string& oid) {
    uint64_t v = strtoull(oid.c_str(), nullptr, 16);
    char b[96];
    snprintf(b, sizeof b, ",\"oid\":\"%s\",\"oid_raw\":\"%016llx\",\"ud\":0", oid.c_str(),
             static_cast<unsigned long long>(jc3mod::pick_math::KeyFromOid48(v)));
    return b;
}

inline int& LastFrameSeq() {
    static int seq = 0;
    return seq;
}

inline std::string Cam(int seq = 0) {
    char b[48];
    snprintf(b, sizeof b, ",\"seq\":%d}", seq);
    return ",\"ray\":{\"origin\":[-9815.00,1200.00,5302.00],\"dir\":[0.00000,-0.49000,-0.87000]},\"cam\":{\"fov_deg\":50.000,"
           "\"aspect\":1.7778,\"factor_r\":0.8290,\"factor_u\":0.4663,\"w\":1920,\"h\":1080" + std::string(b);
}

inline std::string Pick(std::vector<std::string> a) {
    int seq = 0;
    if (a.size() > 1 && a.back().size() > 1 && a.back()[0] == '@') {
        seq = atoi(a.back().c_str() + 1);
        a.pop_back();
        std::lock_guard<std::mutex> l(Lock());
        if (seq <= 0 || seq > LastFrameSeq() || seq <= LastFrameSeq() - 8) {
            return "{\"ok\":false,\"error\":\"frame " + std::to_string(seq) + " is too old (the last 8 frames are kept)\"}";
        }
    }
    float u = 0.5f, v = 0.5f;
    if (a.size() >= 3) u = strtof(a[1].c_str(), nullptr), v = strtof(a[2].c_str(), nullptr);
    if (a.size() == 2 || a.size() > 4 || u < 0 || u > 1 || v < 0 || v > 1) {
        return "{\"ok\":false,\"error\":\"usage: pick [U V [MAXDIST]]\"}";
    }
    if (v > 0.9f) return "{\"ok\":true,\"hit\":false" + Cam(seq) + "}";
    if (u < 0.25f) {
        return "{\"ok\":true,\"hit\":true,\"kind\":\"terrain\",\"pos\":[-9790.000,1170.500,5240.000],\"normal\":[0.0000,1.0000,0.0000],"
               "\"dist\":61.200,\"body\":17,\"shape_key\":4" + Cam(seq) + "}";
    }
    const bool lamp = u > 0.75f;
    const float* p = lamp ? kLampPos : kContainerPos;
    char b[200];
    snprintf(b, sizeof b, "{\"ok\":true,\"hit\":true,\"kind\":\"object\",\"pos\":[%.3f,%.3f,%.3f],\"normal\":[0.0000,0.0000,1.0000],"
             "\"dist\":42.000,\"body\":%d,\"shape_key\":0", p[0], p[1] + 1.2f, p[2], lamp ? 905 : 812);
    return b + Ids(lamp ? kLampOid : kContainerOid) + ",\"cls\":\"CRigidObject\",\"loc\":\"" + (lamp ? kLampLoc : kContainerLoc) +
           "\"" + Cam(seq) + "}";
}

inline std::string Obj(const std::vector<std::string>& a) {
    if (a.size() < 3) return "{\"ok\":false,\"error\":\"usage: obj get <oid> | obj move <oid> <16 floats> [any]\"}";
    std::string oid = a[2];
    const size_t colon = oid.rfind(':');
    if (colon != std::string::npos) oid = oid.substr(colon + 1);
    uint64_t v = 0;
    if (!jc3mod::pick_math::ParseOid(a[2].c_str(), &v)) {
        return "{\"ok\":false,\"error\":\"usage: obj get <oid> | obj move <oid> <16 floats> [any]  (<oid> = 12 hex or <loc>:<oid48>)\"}";
    }
    char hex[16];
    snprintf(hex, sizeof hex, "%012llx", static_cast<unsigned long long>(v));
    oid = hex;
    std::lock_guard<std::mutex> l(Lock());
    if (a[1] == "move") {
        const bool any = a.back() == "any";
        const size_t words = a.size() - 2 - (any ? 1 : 0);
        if (words == 0 || words % 17 != 0 || words / 17 > 64) {
            return "{\"ok\":false,\"error\":\"usage: obj move <oid> <16 floats> [<oid> <16 floats> ...] [any]  (1..64 objects per line)\"}";
        }
        std::string list;
        int moved = 0;
        for (size_t k = 0; k < words / 17; ++k) {
            const size_t at = 2 + k * 17;
            uint64_t ov = 0;
            if (!jc3mod::pick_math::ParseOid(a[at].c_str(), &ov)) return "{\"ok\":false,\"error\":\"obj move: bad oid\"}";
            char h[16];
            snprintf(h, sizeof h, "%012llx", static_cast<unsigned long long>(ov));
            const std::string o = h;
            std::string r;
            if (o == kRefusedOid && !any) {
                r = "{\"ok\":false,\"oid\":\"" + o + "\",\"error\":\"class CStubThing is not cleared for live moves (CRigidObject "
                    "family only; `any` tries SetTransform)\"}";
            } else {
                std::vector<float> xf(16);
                for (int i = 0; i < 16; ++i) xf[i] = strtof(a[at + 1 + i].c_str(), nullptr);
                Moved()[o] = xf;
                ++moved;
                r = "{\"ok\":true" + Ids(o) + ",\"cls\":\"CRigidObject\",\"route\":\"" + (any ? "generic" : "rigid_static") +
                    "\",\"children\":0,\"orthonormalized\":false}";
            }
            if (words == 17) return r;
            list += (list.empty() ? "" : ",") + r;
        }
        char b[64];
        snprintf(b, sizeof b, "{\"ok\":true,\"n\":%zu,\"moved\":%d,\"results\":[", words / 17, moved);
        return b + list + "]}";
    }
    if (a[1] != "get" || a.size() != 3) return "{\"ok\":false,\"error\":\"usage: obj get <oid> | obj move <oid> <16 floats> [any]\"}";
    std::vector<float> xf(16, 0.0f);
    xf[0] = xf[5] = xf[10] = xf[15] = 1.0f;
    const bool known = oid == kContainerOid || oid == kLampOid || Moved().count(oid) || oid == kRefusedOid;
    if (!known) return "{\"ok\":true,\"found\":false,\"oid\":\"" + oid + "\"}";
    const float* p = oid == kLampOid ? kLampPos : kContainerPos;
    xf[12] = p[0], xf[13] = p[1], xf[14] = p[2];
    if (Moved().count(oid)) xf = Moved()[oid];
    if (oid == kRefusedOid) {
        return "{\"ok\":true,\"found\":true,\"hidden\":false" + Ids(oid) + ",\"cls\":\"CStubThing\",\"loc\":\"stub\",\"xf\":" + Floats(xf.data(), 16) +
               ",\"rigid\":false,\"children\":0,\"route\":\"refused: class CStubThing is not cleared for live moves\"}";
    }
    return "{\"ok\":true,\"found\":true,\"hidden\":false" + Ids(oid) + ",\"cls\":\"CRigidObject\",\"loc\":\"" +
           (oid == kLampOid ? kLampLoc : kContainerLoc) + "\",\"xf\":" + Floats(xf.data(), 16) +
           ",\"rigid\":true,\"motion\":0,\"has_body\":true,\"attached\":false,\"children\":0,\"route\":\"rigid_static\"}";
}

inline std::string Frame(const std::vector<std::string>& a) {
    int seq = 0;
    const int w = a.size() > 1 ? atoi(a[1].c_str()) : 640;
    if (w < 64 || w > 960) return "{\"ok\":false,\"error\":\"usage: frame [W]  (W 64..960, default 640)\"}";
    namespace fc = jc3mod::features::frame_codec;
    const DWORD t0 = GetTickCount();
    fc::Image img;
    {
        std::lock_guard<std::mutex> l(Lock());
        seq = ++LastFrameSeq();
    }
    fc::Shrink(fc::TestPattern(w, w * 9 / 16, seq), w, &img);
    const HRESULT co = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    std::string err;
    const std::string jpg = fc::EncodeJpeg(img, 0.7f, &err);
    if (SUCCEEDED(co)) CoUninitialize();
    if (jpg.empty()) return "{\"ok\":false,\"error\":\"" + err + "\"}";
    char b[256];
    snprintf(b, sizeof b, "{\"ok\":true,\"w\":%d,\"h\":%d,\"src_w\":%d,\"src_h\":%d,\"seq\":%d,\"ms\":%lu.0,\"copy_ms\":0.00,"
             "\"frames_late\":1,\"bytes\":%zu,\"cam\":{\"xf\":[1,0,0,0,0,0.8829,0.4695,0,0,-0.4695,0.8829,0,-9815,1200,5302,1],"
             "\"fov_deg\":50.000,\"aspect\":1.7778},\"jpg_b64\":\"", img.width, img.height, img.width, img.height, seq,
             GetTickCount() - t0, jpg.size());
    return b + fc::Base64(jpg) + "\"}";
}

// "" when the line is not a D1 command.
inline std::string Reply(const std::string& line) {
    const std::vector<std::string> a = Words(line);
    if (a.empty()) return "";
    if (a[0] == "pick") return Pick(a);
    if (a[0] == "obj") return Obj(a);
    if (a[0] == "frame") return Frame(a);
    return "";
}

}  // namespace d1_stub
