#pragma once

// SHA-1 of a byte range as 40 lower-case hex digits, the form Python's hashlib.sha1().hexdigest() gives (RL-7b: `rl graph` acknowledges
// the bytes it loaded with the sha1 the worker's `roads_graph` reply named, and the settle's plan compares it). Windows CNG (bcrypt), no
// hashing code of our own. "" when CNG fails.

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <Windows.h>
#include <bcrypt.h>

#include <cstdint>
#include <cstdio>
#include <string>

#pragma comment(lib, "bcrypt.lib")

namespace jc3mod::live_roads_sha1 {

inline std::string Sha1Hex(const void* data, size_t n) {
    BCRYPT_ALG_HANDLE alg = nullptr;
    BCRYPT_HASH_HANDLE h = nullptr;
    std::string hex;
    if (BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA1_ALGORITHM, nullptr, 0) != 0) return hex;
    if (BCryptCreateHash(alg, &h, nullptr, 0, nullptr, 0, 0) == 0) {
        const uint8_t* p = static_cast<const uint8_t*>(data);
        size_t left = n;
        bool ok = true;
        while (ok && left) {
            const ULONG chunk = left > 0x40000000u ? 0x40000000u : static_cast<ULONG>(left);
            ok = BCryptHashData(h, const_cast<PUCHAR>(p), chunk, 0) == 0;
            p += chunk;
            left -= chunk;
        }
        UCHAR out[20];
        if (ok && BCryptFinishHash(h, out, sizeof out, 0) == 0) {
            char b[41];
            for (int i = 0; i < 20; ++i) snprintf(b + 2 * i, 3, "%02x", out[i]);
            hex.assign(b, 40);
        }
        BCryptDestroyHash(h);
    }
    BCryptCloseAlgorithmProvider(alg, 0);
    return hex;
}

}  // namespace jc3mod::live_roads_sha1
