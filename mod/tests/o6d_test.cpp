// Offline test of the O6d pieces that need no game (features/light_reload_math.h, docs/research/O6_distant_lod.md §6):
//   - the block reset before CreateStaticLightRepresentation runs again (a fake CLightManager with three cell blocks)
//   - the light-list check that runs before the old list is thrown away, on a real list when one is given:
//     o6d_test [all_lightobjects.light_infoc ...]   (CTest passes the vanilla copy of build/o6/raw when it exists)
#include <cstdio>
#include <cstring>
#include <vector>

#include "features/light_reload_math.h"

namespace lr = jc3mod::light_reload;

namespace {

int g_failed = 0;

void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}

uint32_t& U32At(uint8_t* p, size_t off) { return *reinterpret_cast<uint32_t*>(p + off); }

void TestReset() {
    std::vector<uint8_t> lm(lr::kCounts + 4 * lr::kCells, 0);
    uint8_t blocks[3][0x60] = {};
    int arrays[3] = {1, 2, 3};
    // cell 0: a block with vertices; cell 33: a block whose array is already gone; cell 63: a block with a dirty array
    *reinterpret_cast<uint8_t**>(&lm[lr::kBlocks + 8 * 0]) = blocks[0];
    *reinterpret_cast<uint8_t**>(&lm[lr::kBlocks + 8 * 33]) = blocks[1];
    *reinterpret_cast<uint8_t**>(&lm[lr::kBlocks + 8 * 63]) = blocks[2];
    *reinterpret_cast<void**>(blocks[0] + lr::kBlockCpu) = &arrays[0];
    *reinterpret_cast<void**>(blocks[2] + lr::kBlockCpu) = &arrays[2];
    for (auto& b : blocks) {
        U32At(b, lr::kBlockCount) = 196;
        U32At(b, lr::kBlockDirty) = 5;
        U32At(b, lr::kBlockDrawn) = 196;
        *reinterpret_cast<void**>(b + lr::kBlockVb) = &arrays[1];  // the GPU buffer stays: ReBuildVertices replaces it
    }
    std::vector<void*> freed;
    const lr::BlockReset r = lr::ResetBlocks(lm.data(), [&](void* p) { freed.push_back(p); });
    Check(r.blocks == 3 && r.arrays == 2, "reset: 3 blocks, 2 CPU arrays freed");
    Check(freed.size() == 2 && freed[0] == &arrays[0] && freed[1] == &arrays[2], "reset: the freed pointers are the blocks' arrays");
    bool zero = true, vb = true;
    for (auto& b : blocks) {
        zero = zero && !*reinterpret_cast<void**>(b + lr::kBlockCpu) && !U32At(b, lr::kBlockCount) && !U32At(b, lr::kBlockDirty) &&
               !U32At(b, lr::kBlockDrawn);
        vb = vb && *reinterpret_cast<void**>(b + lr::kBlockVb) == &arrays[1];
    }
    Check(zero, "reset: array null, count / dirty / drawn 0 in every block");
    Check(vb, "reset: vertex buffers untouched");
    Check(lr::kMapSize == lr::kMap + 0x10, "layout: map size = map + 0x10 (std::_Tree _Mysize)");
}

void TestCheckSynthetic() {
    std::vector<uint8_t> f(0x100, 0);
    auto put = [&](size_t off, uint32_t v) { memcpy(&f[off], &v, 4); };
    put(0, lr::kAdfMagic);
    put(4, 4);
    put(8, 1);
    put(12, 0x40);
    put(0x44, lr::kAllLightsType);
    put(0x48, 0x50);
    put(0x4c, 0x28);
    const char* why = nullptr;
    const uint32_t t = lr::CheckHead(f.data(), f.size(), &why);
    Check(t == 0x40 && lr::CheckInstance(&f[t], f.size(), &why), "check: a minimal AllLights file passes");
    put(0x44, 0x12345678);
    Check(!lr::CheckInstance(&f[t], f.size(), &why) && why && strstr(why, "AllLights"), "check: another type is refused");
    put(0, 0);
    Check(lr::CheckHead(f.data(), f.size(), &why) == 0 && why && strstr(why, "ADF"), "check: not ADF is refused");
    put(0, lr::kAdfMagic);
    put(12, 0xF8);
    Check(lr::CheckHead(f.data(), f.size(), &why) == 0, "check: instance table past the end is refused");
    Check(lr::CheckHead(f.data(), 0x18, &why) == 0, "check: a truncated file is refused");
}

void TestCheckFile(const char* path) {
    FILE* fp = nullptr;
    if (fopen_s(&fp, path, "rb") != 0 || !fp) {
        printf("skip  %s (not found)\n", path);
        return;
    }
    std::vector<uint8_t> d;
    uint8_t buf[65536];
    size_t n;
    while ((n = fread(buf, 1, sizeof buf, fp)) > 0) d.insert(d.end(), buf, buf + n);
    fclose(fp);
    const char* why = "";
    const uint32_t t = lr::CheckHead(d.data(), d.size(), &why);
    const bool ok = t && lr::CheckInstance(&d[t], d.size(), &why);
    char what[600];
    snprintf(what, sizeof what, "check: %s (%zu bytes) passes%s%s", path, d.size(), ok ? "" : ": ", ok ? "" : why);
    Check(ok, what);
}

}  // namespace

int main(int argc, char** argv) {
    TestReset();
    TestCheckSynthetic();
    for (int i = 1; i < argc; ++i) TestCheckFile(argv[i]);
    printf("%s\n", g_failed ? "FAILED" : "all passed");
    return g_failed ? 1 : 0;
}
