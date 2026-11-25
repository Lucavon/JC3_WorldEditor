# jc3-mesher (RS-4)

`terrain_mesh_adaptive.heightfield_mesh` (`fine=None`), `rim_cuts`, `_cut`, `constrain`, `settle`, the over-split loop, the groups, and `uniform_mesh`, in Rust. The output is
`jc3_core::ControlMesh`: what RS-3's `write_mesh` / `mesh_loop` and RS-5's `plan_adaptive` take. Report with the numbers: `build/reports/opt-RS-4.md`.

```rust
use jc3_mesher::*;

let patch = Patch::new(9, px, pz, ox, oz);            // ox, oz = worldlayout.patch_origin(px, pz, 512): the caller has them
let p = MeshParams::new(budget, tol, Diagonal::Best, Directions::Slope, tan_from, tan_to);
//                                                      tan_from / tan_to = math.tan(math.radians(SLOPE_FROM / SLOPE_TO)), computed by Python
let out = heightfield_mesh(&sampler, &patch, &p)?;     // out.mesh: ControlMesh, out.stats: which branches ran
let grid = uniform_mesh(&sampler, &patch, 24, true, tan_from, tan_to)?;
```

* `Directions::{Vertical, Slope, Rim}` (`Directions::parse` takes the Python words), `Diagonal::{Best, Fixed}` (`Diagonal::parse`).
* **Refusals** are `MesherError { guard, text }` (`Guard::code()`, 1 to 5, stable); `KernelError::from` gives `Refused` (code 2) for the ABI. `TooManyQuads` is the one
  `MESH_GUARDS` text ("quads >") the mesher can raise: `write_patch_ladder` goes on to the next rung. `Fold`, `NotLod9`, `BadDirections` and `BadGrid` are the caller's
  (`supports()` refuses a fold before anything runs; the constructors here refuse the rest).
* `MeshParams::leaf_shuffle` is a test hook: iterate Python's `leaves` set in a shuffled order. The mesh does not change (tests/parity_mesher.rs).
* Only a plain heightmap island (`jc3_core::HeightSampler`) is meshed. A fold (`H.fold`, `fine=`) stays in Python.

Tests: `cargo test -p jc3-mesher` from `tools/native` (seam dumps: `python -E -P tools/native/parity/dump_mesher.py`, then `--synthetic`). Mutation checks:
`parity/mutate_mesher.py`. Speed: `examples/bench_mesher.rs` and `parity/bench_mesher.py`.
