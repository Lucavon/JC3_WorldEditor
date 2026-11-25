# jc3-texel: the texel kernel (RS-2)

`terrain_gen.texel_classes(H, X, Z, Y, n, forest, soft)` with everything below it, bit for bit: the surface class of each texel and its painted material weights (`painted_weights`).
Report with the numbers and what RS-6 must do: `build/reports/opt-RS-2.md`. Rules for the port: `tools/native/PORTING.md`. What it mirrors, with the hash of its normalised AST: `reference.lock` (kernel `texel`).

```
cd tools/native
CARGO_TARGET_DIR="$PWD/../../build/native/target-rs-texel" CARGO_BUILD_JOBS=4 cargo test -p jc3-texel
python -E -P -B tools/native/parity/dump_texel.py          # corpus (7 sets) + synthetic cases -> build/opt/oracle/seams/texel/ (about 400 MB, 10 minutes)
python -E -P -B tools/native/parity/dump_texel_units.py    # numpy-level unit cases -> seams/texel_unit/
python -E -P -B tools/native/parity/prove_texel.py         # 32 mutations, each must make the tests fail
python -E -P -B tools/native/parity/bench_texel.py         # Gate 2: Python against the kernel, CPU seconds per patch
```

## Interface

| Type | What | Built |
| --- | --- | --- |
| `Tables` | `H`'s height reads (`Ground`), the style's palettes (`MAT`, `VARIANTS` as `[(material, ln prior)]`), noise tables, sites, waters, the coast rule, climate zones and raster, paint layers; `prepare()` checks and refuses | once per worker |
| `PatchData` | the patch's `MATS`, the climate's active zones, the coast windows Python built for its calls | per patch, inside `climate_scope` |
| `BlockIn` | **one Python `texel_classes` call**: X, Z, surface Y, normal Y, which windows serve it | per call |
| `Kernel::texel_classes` | all the blocks of a patch: `cls: u8` per texel (index in `CLASSES`) and `mem: f64` per texel and `MATS` column | |

A block is one Python call because Python decides some things per call: `material_weights` skips a zone whose largest weight in the call is below 1e-4, the climate raster window and
the corridor segments are cut to the call's box, and a coast window must hold the call's box. The texels inside a block are independent of each other and of every other block.

Everything that is a float comes in as a float64 array (JSON is not exact), including `ln(prior)` and the paint's CPython `sum`.

## What stays out

* `Coast` windows (`_window`, `_kind_window`: `earth_vec.distance_to`, five calls per patch): Python builds them and passes the arrays; the kernel samples them and checks the pad rule.
* `LIVE_BOX` (LT-5), an `H` that is not a plain heightmap island (folds), anything `Tables::prepare` or a call refuses: `KernelError::Refused` (code 2), Python does that patch.
  `tests/refusals.rs` lists the refusals.

## Tests

| Test | What |
| --- | --- |
| `parity_texel` | every seam case of `seams/texel/`: classes and weights, bit for bit |
| `parity_units` | `np.interp`, `argmax`, `np.mod`, `acos`, `atan2`, `degrees`, `Climate.pick`, `blend`, `shares` restricted to the active zones, against numpy and the reference |
| `refusals` | each refusal and its error code |
| `examples/bench_seam.rs` | Gate 2's kernel side (`bench_texel.py` runs it) |

`cargo` rebuilds on a newer file time only: put a source back with a new modification time (`prove_texel.py` does), or the next test runs the old build.
