// A few independent pieces of work at once: `fn(i)` for i < n on n - 1 threads of its own and the caller's. Each runs under SEH: a fault in one (a foreign
// DLL) ends that piece, not the game. False = one faulted. For pieces of milliseconds (a patch to mesh, to convert); the pieces must not take locks they
// could leave held.
#pragma once
#include <Windows.h>

#include <atomic>
#include <cstddef>
#include <thread>
#include <vector>

namespace jc3mod {

namespace parallel_detail {
template <class F>
struct Piece {
    const F* fn;
    size_t i;
};
template <class F>
void Call(void* p) {
    auto* c = static_cast<Piece<F>*>(p);
    (*c->fn)(c->i);
}
inline bool Seh(void (*fn)(void*), void* p) {
    __try {
        fn(p);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}
}  // namespace parallel_detail

template <class F>
bool ParallelFor(size_t n, const F& fn) {
    std::atomic<bool> ok{true};
    const auto one = [&](size_t i) {
        parallel_detail::Piece<F> p{&fn, i};
        if (!parallel_detail::Seh(&parallel_detail::Call<F>, &p)) ok = false;
    };
    std::vector<std::thread> t;
    for (size_t i = 1; i < n; ++i) t.emplace_back(one, i);
    if (n) one(0);
    for (auto& x : t) x.join();
    return ok;
}

}  // namespace jc3mod
