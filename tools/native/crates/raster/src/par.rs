//! Threads and chunks. Every kernel of this crate is elementwise over its output (a node, a texel, a line, a block, a row of a sweep), so the
//! split into chunks and the number of threads decide only the speed: the tests run each kernel at several of both and compare bits.
//!
//! `Opts::jobs <= 1` runs on the calling thread with no rayon at all (the DLL's pool workers call one kernel each, plan section 4 "Threads").
//! More jobs run on a pool of exactly that many threads, cached per size, so a caller never gets the global pool's all-core default.

use rayon::prelude::*;
use rayon::ThreadPool;
use std::collections::HashMap;
use std::sync::{Arc, Mutex, OnceLock};

/// How a kernel runs. Never changes the bytes it produces.
#[derive(Clone, Copy, Debug)]
pub struct Opts {
    /// Threads: 0 or 1 = the calling thread.
    pub jobs: usize,
    /// Elements (or rows, lines, blocks: the kernel says) per unit of work; 0 = the kernel's own default.
    pub chunk: usize,
}

impl Default for Opts {
    fn default() -> Self {
        Opts { jobs: 1, chunk: 0 }
    }
}

impl Opts {
    pub fn jobs(jobs: usize) -> Opts {
        Opts { jobs, chunk: 0 }
    }
    pub fn with_chunk(self, chunk: usize) -> Opts {
        Opts { chunk, ..self }
    }
    /// `chunk`, or `default` when it is 0.
    pub fn chunk_or(&self, default: usize) -> usize {
        if self.chunk == 0 {
            default
        } else {
            self.chunk
        }
    }
}

fn pool(jobs: usize) -> Arc<ThreadPool> {
    static POOLS: OnceLock<Mutex<HashMap<usize, Arc<ThreadPool>>>> = OnceLock::new();
    let mut m = POOLS.get_or_init(|| Mutex::new(HashMap::new())).lock().unwrap();
    m.entry(jobs).or_insert_with(|| Arc::new(rayon::ThreadPoolBuilder::new().num_threads(jobs).build().expect("thread pool"))).clone()
}

/// `f(chunk index, chunk)` over `data` in pieces of `chunk` elements (the last may be shorter). Pieces never overlap, so any order and any thread count give one result.
pub fn for_chunks<T: Send, F: Fn(usize, &mut [T]) + Sync + Send>(opts: Opts, data: &mut [T], chunk: usize, f: F) {
    let chunk = chunk.max(1);
    if opts.jobs <= 1 {
        for (i, c) in data.chunks_mut(chunk).enumerate() {
            f(i, c);
        }
    } else {
        pool(opts.jobs).install(|| data.par_chunks_mut(chunk).enumerate().for_each(|(i, c)| f(i, c)));
    }
}

/// `f(i)` for `i` in `0..count`, in any order on any thread (the calls must write disjoint places).
pub fn for_each_index<F: Fn(usize) + Sync + Send>(opts: Opts, count: usize, f: F) {
    if opts.jobs <= 1 {
        (0..count).for_each(f);
    } else {
        pool(opts.jobs).install(|| (0..count).into_par_iter().for_each(f));
    }
}

/// A mutable slice that several threads write to at DISJOINT indexes (a column strip of a row-major array is not one contiguous piece).
pub struct Disjoint<'a, T>(*mut T, usize, std::marker::PhantomData<&'a mut [T]>);
unsafe impl<T: Send> Send for Disjoint<'_, T> {}
unsafe impl<T: Send> Sync for Disjoint<'_, T> {}

impl<'a, T: Copy> Disjoint<'a, T> {
    pub fn new(s: &'a mut [T]) -> Self {
        Disjoint(s.as_mut_ptr(), s.len(), std::marker::PhantomData)
    }
    /// Writes `v` at `i`. The caller guarantees that no other thread writes `i` meanwhile.
    #[inline(always)]
    pub fn set(&self, i: usize, v: T) {
        assert!(i < self.1);
        unsafe { *self.0.add(i) = v }
    }
}

/// `f(chunk index, chunk of a, chunk of b)` over two slices cut at the same places.
pub fn for_chunks2<T: Send, U: Send, F: Fn(usize, &mut [T], &mut [U]) + Sync + Send>(opts: Opts, a: &mut [T], b: &mut [U], chunk_a: usize, chunk_b: usize, f: F) {
    let (chunk_a, chunk_b) = (chunk_a.max(1), chunk_b.max(1));
    if opts.jobs <= 1 {
        for (i, (x, y)) in a.chunks_mut(chunk_a).zip(b.chunks_mut(chunk_b)).enumerate() {
            f(i, x, y);
        }
    } else {
        pool(opts.jobs).install(|| a.par_chunks_mut(chunk_a).zip(b.par_chunks_mut(chunk_b)).enumerate().for_each(|(i, (x, y))| f(i, x, y)));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chunks_cover_everything_once() {
        for jobs in [1, 2, 5] {
            let mut v = vec![0u32; 1000];
            for_chunks(Opts::jobs(jobs), &mut v, 77, |i, c| c.iter_mut().for_each(|x| *x += i as u32 + 1));
            assert!(v.iter().enumerate().all(|(k, &x)| x == (k / 77) as u32 + 1));
        }
    }
}

/// `f` on a pool of exactly `jobs` threads (the cached one of that size).
pub fn install<R: Send, F: FnOnce() -> R + Send>(jobs: usize, f: F) -> R {
    pool(jobs).install(f)
}
