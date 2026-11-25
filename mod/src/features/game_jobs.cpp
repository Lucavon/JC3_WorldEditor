// Game-thread job queue with completion (see game_jobs.h).
#include "features/game_jobs.h"

#include <Windows.h>

#include <atomic>
#include <condition_variable>
#include <cstdio>
#include <deque>
#include <exception>
#include <memory>
#include <mutex>

#include "log.h"

namespace jc3mod::features::game_jobs {
namespace {

enum State { kQueued = 0, kRunning = 1, kDone = 2, kCancelled = 3 };

struct Entry {
    std::string what;
    Job fn;
    std::atomic<int> state{kQueued};
    std::mutex m;
    std::condition_variable cv;
    std::string result;
};

std::mutex g_lock;
std::deque<std::shared_ptr<Entry>> g_queue[kPointCount];
std::atomic<unsigned long long> g_queued{0}, g_ran{0}, g_timedOut{0}, g_failed{0};
std::atomic<void (*)()> g_tick[kPointCount] = {};
constexpr int kExtraTicks = 4;
std::atomic<void (*)()> g_extra[kPointCount][kExtraTicks] = {};  // AddTick: more per-frame functions per point

std::string Error(const std::string& msg) { return "{\"ok\":false,\"error\":" + Quote(msg) + "}"; }

void CallJob(const Job* fn, std::string* out) {
    try {
        *out = (*fn)();
    } catch (const std::exception& e) {
        *out = Error(std::string("exception: ") + e.what());
    } catch (...) {
        *out = Error("exception");
    }
}

// SEH only (no C++ objects needing unwinding in this frame).
bool GuardedCall(const Job* fn, std::string* out, unsigned long* code) {
    __try {
        CallJob(fn, out);
        return true;
    } __except (*code = GetExceptionCode(), EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

bool GuardedTick(void (*tick)(), unsigned long* code) {
    __try {
        tick();
        return true;
    } __except (*code = GetExceptionCode(), EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

}  // namespace

std::string Quote(const std::string& s) {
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

std::string Run(Point point, const char* what, Job job, unsigned timeout_ms) {
    auto e = std::make_shared<Entry>();
    e->what = what;
    e->fn = std::move(job);
    {
        std::lock_guard<std::mutex> lock(g_lock);
        g_queue[point].push_back(e);
    }
    ++g_queued;
    std::unique_lock<std::mutex> lock(e->m);
    if (!e->cv.wait_for(lock, std::chrono::milliseconds(timeout_ms), [&] { return e->state == kDone; })) {
        int expect = kQueued;
        if (e->state.compare_exchange_strong(expect, kCancelled)) {
            ++g_timedOut;
            static const char* const kWhere[] = {"post-sim", "location unload", "location load", "patch-system (UpdatePatchSystem)"};
            static_assert(sizeof kWhere / sizeof kWhere[0] == kPointCount, "a name per point");
            char b[160];
            snprintf(b, sizeof b, "timeout: %s did not run within %u ms (game paused, loading, or %s hook not installed)", what,
                     timeout_ms, kWhere[point]);
            return Error(b);
        }
        // Already running on the game thread: it finishes soon. Bounded, so a job stuck in an engine dialog (or a crash
        // dialog) cannot hang the channel thread; the entry is shared, so a late finish is harmless.
        if (!e->cv.wait_for(lock, std::chrono::seconds(10), [&] { return e->state == kDone; })) {
            ++g_timedOut;
            return Error(std::string("job '") + what + "' started but has not finished after 10 s (game thread stuck?)");
        }
    }
    return e->result;
}

void SetTick(Point point, void (*tick)()) { g_tick[point].store(tick, std::memory_order_release); }

bool AddTick(Point point, void (*tick)()) {
    for (auto& slot : g_extra[point]) {
        void (*empty)() = nullptr;
        if (slot.load() == tick || slot.compare_exchange_strong(empty, tick)) return true;
    }
    return false;
}

void Drain(Point point) {
    if (void (*tick)() = g_tick[point].load(std::memory_order_acquire)) {
        unsigned long code = 0;
        if (!GuardedTick(tick, &code)) {
            LOG("game_jobs: tick at point %d faulted (%08lx); removed", static_cast<int>(point), code);
            g_tick[point].compare_exchange_strong(tick, nullptr);
        }
    }
    for (auto& slot : g_extra[point]) {
        if (void (*tick)() = slot.load(std::memory_order_acquire)) {
            unsigned long code = 0;
            if (!GuardedTick(tick, &code)) {
                LOG("game_jobs: extra tick at point %d faulted (%08lx); removed", static_cast<int>(point), code);
                slot.compare_exchange_strong(tick, nullptr);
            }
        }
    }
    std::deque<std::shared_ptr<Entry>> todo;
    {
        std::lock_guard<std::mutex> lock(g_lock);
        if (g_queue[point].empty()) return;
        todo.swap(g_queue[point]);
    }
    for (auto& e : todo) {
        int expect = kQueued;
        if (!e->state.compare_exchange_strong(expect, kRunning)) continue;  // cancelled by its waiter
        std::string out;
        unsigned long code = 0;
        if (!GuardedCall(&e->fn, &out, &code)) {
            char b[64];
            snprintf(b, sizeof b, "game thread exception %08lx in %s", code, e->what.c_str());
            LOG("game_jobs: %s", b);
            out = Error(b);
            ++g_failed;
        }
        ++g_ran;
        {
            std::lock_guard<std::mutex> lock(e->m);
            e->result = std::move(out);
            e->state = kDone;
        }
        e->cv.notify_all();
    }
}

Stats GetStats() { return Stats{g_queued, g_ran, g_timedOut, g_failed}; }

}  // namespace jc3mod::features::game_jobs
