#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace jc3mod::features::frame_codec {

// D1 `frame`: the CPU side of the live view picture, game-independent (the DLL, the stub server and mod/tests/d1_test.cpp
// use it). A raw frame is the back buffer as copied off the GPU; Shrink box-filters it to at most max_w pixels wide
// (integer factor), EncodeJpeg makes a baseline JPEG in memory with WIC (COM must be initialised on the calling thread).
enum PixelFormat { kRGBA8 = 0, kBGRA8 = 1, kRGB10A2 = 2 };

struct RawFrame {
    int width = 0, height = 0, pitch = 0;  // pitch = bytes per row
    PixelFormat format = kRGBA8;
    std::vector<uint8_t> data;             // height * pitch bytes, rows top-down, 4 bytes per pixel
};

// 24-bit BGR, rows top-down, stride width * 3.
struct Image {
    int width = 0, height = 0;
    std::vector<uint8_t> bgr;
};

// The integer box-filter factor that makes `width` at most max_w wide (>= 1).
int ShrinkFactor(int width, int max_w);
// Box filter by ShrinkFactor; false for an empty/invalid frame.
bool Shrink(const RawFrame& f, int max_w, Image* out);
// quality 0..1 (WIC ImageQuality). Empty string + *err on failure.
std::string EncodeJpeg(const Image& img, float quality, std::string* err);
// For the tests: JPEG bytes -> BGR image (WIC). False on failure.
bool DecodeJpeg(const std::string& jpg, Image* out);
std::string Base64(const std::string& bytes);
// A synthetic test picture (colour bars + gradient + a frame counter band), for the stub server and the tests.
RawFrame TestPattern(int width, int height, int seq);

}  // namespace jc3mod::features::frame_codec
