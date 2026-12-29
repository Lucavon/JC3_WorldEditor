// Offline checks of `world water`'s pure pieces (features/water_reload_math.h). Run: ctest --test-dir build/mod -R water_test
// Argument (optional): a water_mod.ddsc to read.
#include <cstdio>
#include <vector>

#include "features/water_reload_math.h"

namespace wr = jc3mod::water_reload;

int g_fail = 0;
#define CHECK(c) \
    do { \
        if (!(c)) ++g_fail, std::printf("%s:%d: %s\n", __FILE__, __LINE__, #c); \
    } while (0)

std::vector<uint8_t> Avtx(uint16_t w, uint8_t mips) {
    std::vector<uint8_t> d(wr::kAvtxHeader);
    const uint32_t fmt = 71, at = 0x80;
    memcpy(d.data(), "AVTX", 4);
    memcpy(d.data() + 8, &fmt, 4);
    memcpy(d.data() + 12, &w, 2);
    memcpy(d.data() + 14, &w, 2);
    d[20] = d[21] = mips;
    memcpy(d.data() + 32, &at, 4);
    for (int m = 0; m < mips; ++m) {
        const size_t b = ((w >> m) + 3) / 4;
        d.resize(d.size() + b * b * 8);
    }
    return d;
}

int main(int argc, char** argv) {
    wr::Texture t;
    const char* why = "";
    auto d = Avtx(1024, 11);
    CHECK(d.size() == 0x80 + 699064);  // (vanilla's data size)
    CHECK(wr::ReadTexture(d.data(), d.size(), wr::kBc1, &t, &why) && t.size == 1024 && t.mips == 11);
    CHECK(t.offset[0] == 0x80 && t.pitch[0] == 2048 && t.offset[1] == 0x80 + 524288 && t.pitch[1] == 1024 && t.pitch[10] == 8 && t.offset[10] + 8 == d.size());
    CHECK(!wr::ReadTexture(d.data(), d.size() - 1, wr::kBc1, &t, &why));
    CHECK(!wr::ReadTexture(d.data(), 16, wr::kBc1, &t, &why));
    auto bad = d;
    bad[20] = 12;
    CHECK(!wr::ReadTexture(bad.data(), bad.size(), wr::kBc1, &t, &why));  // (more mips than the size has)
    bad = d;
    bad[21] = 9;
    CHECK(!wr::ReadTexture(bad.data(), bad.size(), wr::kBc1, &t, &why));  // (mips in another file)
    bad = d;
    bad[8] = 77;
    CHECK(!wr::ReadTexture(bad.data(), bad.size(), wr::kBc1, &t, &why));
    d = Avtx(2048, 1);  // (a terrain shadow map)
    CHECK(!wr::ReadTexture(d.data(), d.size(), wr::kBc4, &t, &why));
    d[8] = 80;
    CHECK(wr::ReadTexture(d.data(), d.size(), wr::kBc4, &t, &why) && t.mips == 1 && t.pitch[0] == 4096 && d.size() == 0x80 + (2u << 20));
    d = Avtx(2048, 12);  // (a 65 km world's)
    CHECK(wr::ReadTexture(d.data(), d.size(), wr::kBc1, &t, &why) && t.size == 2048);

    std::vector<uint8_t> block(0x20bfd0, 7), a(wr::kMapBytes, 1), b(wr::kMapBytes, 2), c(wr::kCullBytes, 3);
    CHECK(wr::Ready(block.data()));
    block[wr::kSwellReady] = 0;
    CHECK(!wr::Ready(block.data()));
    wr::SetMaps(block.data(), a.data(), b.data(), c.data());
    CHECK(block[wr::kCull - 1] == 7 && block[wr::kCull] == 3 && block[wr::kCull + wr::kCullBytes - 1] == 3 && block[wr::kCull + wr::kCullBytes] == 7);
    CHECK(block[wr::kWaves - 1] == 7 && block[wr::kWaves] == 1 && block[wr::kWaves + wr::kMapBytes - 1] == 1);
    CHECK(block[wr::kSwellReady] == 0 && block[wr::kSwell] == 2 && block[wr::kSwell + wr::kMapBytes - 1] == 2 && block[wr::kSwell + wr::kMapBytes] == 7);

    if (argc > 1) {
        FILE* f = nullptr;
        std::vector<uint8_t> file(8 << 20);
        CHECK(fopen_s(&f, argv[1], "rb") == 0 && f);
        if (f) {
            file.resize(fread(file.data(), 1, file.size(), f));
            fclose(f);
            why = "";
            CHECK(wr::ReadTexture(file.data(), file.size(), wr::kBc1, &t, &why));
            std::printf("%s: %u x %u, %u mips %s\n", argv[1], t.size, t.size, t.mips, why);
        }
    }
    std::printf("water_test: %d failure(s)\n", g_fail);
    return g_fail != 0;
}
