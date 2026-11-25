# tools/native: the Rust kernels

The kernels are how the tools compute terrain patches, the navmesh, the relief filters, the horizon maps, the block encoders and the landmark lookup. **They are required: there is no Python fallback** (since 2026-11-09). Python loads them through [tools/re/native.py](../re/native.py); the numeric rules they follow are in `PORTING.md`.

**Run cargo from this folder**: `.cargo/config.toml` is found from the current folder, not from `--manifest-path`. Give each session its own target folder, as an absolute path (a relative one starts here):

```bash
cd tools/native
CARGO_TARGET_DIR="$PWD/../../build/native/target-<session>" CARGO_BUILD_JOBS=4 cargo test -p jc3-<crate>
```

**One target folder per source copy, too.** Cargo decides what to rebuild from file times, not contents or paths. Build a scratch copy of `tools/native` and then the tree (or two copies) into the same `CARGO_TARGET_DIR`, and the second build can silently reuse the first one's artifacts, because the second copy's files are older. Its results are then the other copy's (S3D-K2, 2026-11-16: a "tree" run showed a scratch fix's result and looked like proof). Before comparing two kernels, give each copy its own target folder, or a fresh one.

| Crate (`-p`) | Folder | What | Python side |
| --- | --- | --- | --- |
| `jc3-core` | `crates/core` | The math every crate shares (below), the height sampler, the noise, the chamfer envelope | `native.py` |
| `jc3-texel`, `jc3-surface`, `jc3-mesher`, `jc3-buffers`, `jc3-patch` | `crates/<name>` | A terrain patch: texel classes, the per-quad surface loop, the mesher, layout / buffers / collision, the atlas textures and the ADF writer | `native_patch.py` |
| `jc3-nav` | `crates/nav` | The navmesh tiles, the footprint cutter over rectangles and merged outlines | `native_nav.py` |
| `jc3-raster` | `crates/raster` | Relief noise and detail, the waterline limit, box / min / max filters, the world and island horizon maps, BC4 and BC1 | `native_raster.py` |
| `jc3-landmark` | `crates/landmark` | The landmark bake's closest-triangle lookup | `native_landmark.py` |
| `jc3kern` | `crates/kern` | `jc3kern.dll`, the C ABI: one module per group above (`patch.rs`, `whole.rs`, `tex.rs`, `coastwin.rs`, `nav.rs`, `raster.rs`, `landmark.rs`), every entry in `catch_unwind` | |
| `jc3-cli` | `crates/cli` | Runs without Python | |

All crates of the plan's §8 are fetched once (`rayon`, `memmap2`, `flate2` + `libz-sys`, `bytemuck`, `serde`, `serde_json`, in `[workspace.dependencies]`: `name.workspace = true`). Cargo is set offline. A new crate is a `DECISION NEEDED`.

## Building and using the DLL

```bash
python tools/native/build.py --jobs 4     # build/native/bin/jc3kern-<source hash>.dll + build/native/current.json; a loaded DLL is never replaced
python -E -P tools/re/native.py status    # the DLL, the hash of the Rust sources per component, the locks
```

A PC without Rust copies `build/native/bin/` and `build/native/current.json` from one that built them (`tools/editor/pack_pc.py` carries both). Without a usable DLL every tool that needs a kernel stops with `NativeError` and says so; the DLL is built for x86-64-v3, so a CPU without AVX2 cannot build.

`current.json` names, per component (`core`, `patch`, `nav`, `raster`, `landmark`: `build.py` `COMPONENTS`), the hash of the Rust sources it was built from. Cache keys and step stamps hold that hash for every `native*.py` module their tool can import (`tools/re/srckey.py` `kernel_digests`), so **an edit of a kernel invalidates the caches it can change**: the terrain patch cache for `patch`, the navmesh step for `nav`, and so on. After an edit that is proved byte-equal on the corpus, `python tools/editor/cachekeys.py corpus` stamps the new digest and `rebless-all` re-keys the caches instead of rebuilding them.

## What still runs in Python, and why

One implementation per piece of work. Where Python still builds something, it is because the kernels have not got that feature, and it is routed up front (never after a kernel failed):

| Python | What it does |
| --- | --- |
| Trees, the far forest, plants and audio (the values; the one-call task carries them encoded), the heightmap bake, the checker, the editor's previews | Never ported |
| `terrain_carve.py`: the fold itself (cross sections, rasters, column tops, the self-intersection check) | Prepared once per run; the kernels read the arrays (`crates/core/src/fold.rs`) |

Every terrain patch and navmesh tile is the kernels': the whole patch in one call (`native_patch.whole_build`), the live ground (`material`), merged outlines, cliff folds, the sculpted source and the procedural island. A height field the sampler does not read (a test's own class) is `native.NativeError`; a test that needs a synthetic one bakes it (`tools/editor/test_t6.baked`).

- **Reference locks.** `crates/*/reference.lock` names the Python a kernel still shares constants and helpers with (texel tables, the fold data) with the hash of their normalised AST. `python tools/re/native.py lock` lists the ones that changed since the kernel was matched to them; `--renew` records the new hashes once the kernel does what the Python now does. Nothing at run time reads the locks; `parity/test_native.py` fails on a stale one.

A kernel that refuses its input (a mesh guard on the last rung of a patch's ladder, a table past its limits, a footprint cut that meets the grid exactly) fails that patch or step with its text. Table limits of the texel kernel: 64 variants in a palette, 64 climate zones, 64 paint layers (`crates/texel/src/lib.rs`).

## Tests and proofs

| What | Command | Needs |
| --- | --- | --- |
| Each crate against recorded cases, bit for bit | `cargo test -p jc3-<crate>` | `build/opt/oracle/seams/<kernel>/*.seam` (recorded from the Python reference while it existed; a PC without them passes with a note) |
| The loader's errors, the wrappers' types, the locks | `python -E -P tools/native/parity/test_native.py` | The DLL |
| Patches end to end: routes, ladder, failures by injection, against the goldens | `python -E -P tools/native/parity/test_patch_wiring.py` | The corpus (`build/opt/oracle`) |
| Navmesh end to end | `python -E -P tools/native/parity/test_nav_wiring.py` | The corpus |
| Every corpus patch against its golden | `python -E -P tools/bench/oracle.py check <set> --jobs 4`, or `tools/native/parity/corpus_patch.py <set>` for the route of every patch | The corpus |
| A mutation of a crate's source must fail its tests | `parity/mutate_buffers.py`, `mutate_mesher.py`, `mutate_surface.py` | The recorded cases |

Faults for the tests: `JC3_NATIVE_FAULT=panic|crash|abort|noavx2|nodll|badabi`; `patch-panic|patch-crash|patch-abort` fire inside a patch of a worker; `run-panic|run-crash|run-abort|run-decline` with `JC3_NATIVE_FAULT_AT=<lod>_<px>_<pz>` hit one patch only. `JC3_RUN=off` sends the one process' patches to the workers (the same kernels, one call per patch).

**The reference.** The kernels were ported from Python functions and proved byte-equal to them (the `opt-*` reports in `build/reports/`). The Python twins of the leaf kernels were deleted on 2026-11-09; the last commit that has them, and the scripts that recorded cases from them (`parity/dump_*.py`, `prove_*.py`, `bench_*.py`), is `bd9cc56`. What stands for the reference now: the recorded cases and the goldens of tag `opt-baseline-2` under `build/opt/oracle/` (on the main PC and in pack 2; not in git).

## What `jc3-core` offers

| Module | What | numpy / CPython rule it follows |
| --- | --- | --- |
| `crt` | `exp`, `hypot`, `atan`, `sin`, `cos`, `acos`, `atan2`, `pow`, `tanh`: the `ucrtbase.dll` calls numpy makes | `np.exp` and so on. `tanh` is the C runtime's, not `np.tanh` (at most one ulp apart, on 20 % of arguments): procedural island only |
| `npmath` | `min_np`, `max_np` (equal values take `b`, NaN propagates), `clip_np`, `trunc_i64` (`.astype(np.int64)`), `np_sum`, `pairwise_sum` | numpy's elementwise rules. `np_sum` = `a.sum(-1)` of one contiguous row; `a.sum(0)` is a plain left-to-right add per row. `f64::round_ties_even` is `np.round` |
| `noise` | `Noise::new(table)`, `.value(x, z)`, `.fbm(x, z, octaves, lac, gain)` | `terrain_gen.Noise`; the table comes from Python |
| `sampler` | `HeightSampler::height(x, z)`, `.heights(...)`, `.seabed(x, z)`, `smoothstep`, `Grid`, `Base`, `Island`, `Sculpt` | `HeightmapIsland.__call__`, `Island.__call__`, `terrain_sculpt.Deltas` |
| `envelope` | `lower_envelope(h, rows, cols, a1, a2, a5, rounds, col0)` | The chamfer lower envelope (`earth_vec.lower_envelope` calls it) |
| `npy` | `read`, `from_bytes`, `NpyMap` (read-only map) | `.npy` files |
| `types` | `PatchContext`, `PatchId`, `ControlMesh`, `ControlQuad`, `ControlVertex`, `QuadInfoRaw`, `VertexRef`, `VertexRaw`, `TerrainPrimitive`, `QuadRecord` | The `#[repr(C)]` ones are the packed bytes |
| `error` | `KernelError`: `Refused`, `BadInput`, `Io` | Codes 2, 3, 4 at the ABI (1 = a panic) |
| `seam` | `case_files(kernel)`, `Case::open`, `.array::<T>(name)`, `.num(key)`, `assert_bits(what, got, want)` | Reads recorded cases, compares bits |
| `zlib` (feature `zlib`) | `compress(src, level, &mut out)`, `version()` | `zlib.compress(data, 9)`, through libz-sys (1.3.2; bytes equal to Python's 1.3.1 on the whole corpus) |
