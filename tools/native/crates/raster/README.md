# jc3-raster: RS-10, the raster kernels on the CPU

Stage 1 (the crate and its seam parity) and stage 2 (the wiring) are done: `crates/kern/src/raster.rs` exports the kernels as `jc3_raster_*`, `tools/re/native_raster.py` wraps them behind the Python functions (dispatch lines in `earth_vec.py`, `terrain_shape.py`, `terrain_coast.py`, `earth_relief.py`, `terrain_gen_maps_world.py`), and the byte proof is in `build/reports/opt-RS-10.md`. Reports: `build/reports/opt-RS-10-crate.md` (stage 1), `opt-RS-10.md` (stage 2). Rules: `tools/native/PORTING.md` and the plan's §5.

| Rust | Python it mirrors | Dtypes (all C-contiguous, row-major) | Seam dumps (`build/opt/oracle/seams/raster/`) and test |
| --- | --- | --- | --- |
| `noise::noise_slice(x, z, seed, out, opts)` | `terrain_shape.noise` (+ `_hash`) | f64 in, f64 out | `noise/`, `parity_noise.rs` |
| `detail(x, z, rough, &DetailParams, out, opts)`, `detail_with`, `rough_branch` | `earth_relief.detail` (+ `_rot`, `RIDGE_MEAN`) | x, z f64; rough f32 or `None`; out f32 | `detail/`, `parity_detail.rs` |
| `waterline_limit(h, rows, cols, step, band, sweeps, opts)` | `terrain_coast.waterline_limit` (+ `_smoothstep`) | f32 in, f32 out | `waterline_limit/`, `parity_waterline.rs` |
| `box_mean`, `local_std`, `square_filter`, `closing` | `earth_vec` of the same names (+ `_slide`) | box_mean: f32 or f64 in, f64 out; local_std: f32 in and out; square_filter and closing: f32 or f64, same type out | `box_mean/ local_std/ square_filter/ closing/`, `parity_filters.rs` |
| `horizon_lines(g, n, side, ux, uz, tan_e, opts)`, `horizon_lines_into` (a buffer of `nq * ns`) | `terrain_gen_maps_world.horizon_lines` (+ `sample_grid`) | g f32 (n x n), H f32 | `horizon/` (one file per slice: grid, line field, values, BC4 bytes), `parity_horizon.rs` |
| `horizon_values(lines, nq, ns, s_lo, q_lo, side, n, ux, uz, tan_e, g, gn, opts)`, `horizon_values_into` | `horizon_values` | f32 in and out | same files |
| `horizon_encode(vals, n, bias, opts)` | the tail of `horizon_slice`: `vals - bias`, `clip(v / 4096 * 255)`, `image_to_blocks`, `bc4_encode_blocks` | f32 in, BC4 bytes out | same files, and `bc4/horizon_*` |
| `bc4_encode_blocks(v, out, opts)` | `bc4_encode_blocks` | v: N x 16 f32; out: N x 8 u8 | `bc4/`, `parity_horizon.rs` |
| `bc1_encode_blocks(px, out, opts)` | `bc1_encode_blocks` (+ `to565_v`, `from565_v`) | px: N x 16 x 3 f32; out: N x 8 u8 | `bc1/` (the numpy `einsum` stages included), `eigh3/`, `parity_bc1.rs` |
| `image_to_blocks(a, h, w, c)` | `image_to_blocks` | any `Copy` | used by the above |
| `eigh3::top_axis` | `np.linalg.eigh(cov)[1][:, :, -1]` (float64 LAPACK `dsyevd`, n = 3) | f64 | `eigh3/`, `parity_bc1.rs` |

`reference.lock` has one entry per kernel (`raster_noise`, `raster_detail`, `raster_waterline_limit`, `raster_filters`, `raster_horizon`, `raster_bc4`, `raster_bc1`), renewed after the seam proof on the unchanged baseline sources. The wiring edits some of those Python functions (a dispatch line), which trips the guard: renew after its byte proof (`python -E -P tools/re/native.py lock --renew raster_detail ...`).

## Opts

`Opts { jobs, chunk }` decides speed and nothing else. `jobs <= 1` runs on the calling thread with no rayon (the DLL's pool workers do that); more runs on a pool of that size, cached per size. `chunk` is the unit of work, in what each kernel says: elements (noise, detail), rows (waterline, filters), lines (horizon_lines), output rows (horizon_values), block rows (horizon_encode), blocks (bc1, bc4). `chunk == 0` is the default. The tests run every kernel at 1, 3, 4, 5 and 8 threads and chunks from 1 to 5,001.

## Traps this crate met (add to PORTING.md at the wiring)

- **`np.linalg.eigh` of a float32 stack runs in float64** and casts the result. So BC1's axis is a float64 `dsyevd` rounded to float32, and `eigh3` ports that path. The sign of the vector is arbitrary and unused (the two endpoints swap with it and are sorted); the port's sign differs from numpy's on 5 % of matrices. A component that is exactly 0 in theory is rounding noise in float64 and the port has a different residue (3 matrices of 73,478, all of structured blocks; BC1 bytes still equal): see the report.
- **`np.einsum` without `optimize` is a plain C loop**: `"nki,nkj->nij"` and `"nki,ni->nk"` add left to right, starting from +0 (not from the first product), with no fused multiply-add. A column of -0 products sums to +0 (found by the stage test, invisible in the output bytes).
- **`p.mean(1)` over a middle axis** adds the 16 pixels left to right (not pairwise), then divides.
- **`sum(list of floats)`** is Neumaier-compensated since Python 3.12 (`pyfloat::py_sum`); for the default wavelengths it equals a plain sum, for others it does not.
- **`x ** y` on Python floats** is the C runtime's `pow` (`pyfloat::pow`).
- **`np.sign(+-0)` is +0**, `np.clip` keeps `x` on a tie, `np.maximum` / `np.minimum` give `b` on a tie: all through `jc3_core::{clip_np, max_np, min_np}`.
- A float32 array with a Python float is float32: `(e1 - e0)` of a smoothstep is computed in float64 and rounded once to float32.
- `f64::max` skips NaN. `eigh3::top_axis` looks at every entry for that reason.

## Tests and tools

```bash
python -E -P -B tools/native/parity/dump_raster.py              # 470 MB into build/opt/oracle/seams/raster/ (about 20 s); words: noise relief horizon bc
cd tools/native && CARGO_TARGET_DIR="$PWD/../../build/native/target-rs-raster" cargo test -p jc3-raster -- --nocapture
python -E -P -B tools/native/parity/bench_raster.py numpy       # the numpy side of the CPU-second comparison; it prints the cargo command for the Rust side, then `compare`
```

`tests/independence.rs` needs no dumps. The dumps come from the frozen bundle `build/opt/ref` (imported read-only, no bytecode written) and from `build/opt/oracle/europe/in/heightmap.npy`.
