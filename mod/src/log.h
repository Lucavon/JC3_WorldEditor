#pragma once

namespace jc3mod::log {

// Opens <dir>\jc3mod.log (truncating it). Safe to call log::Write before Init; output is dropped.
void Init(const wchar_t* dir);
void Write(const char* fmt, ...);

}  // namespace jc3mod::log

#define LOG(...) ::jc3mod::log::Write(__VA_ARGS__)
