# Porting the generator to Rust: the rules

**State since 2026-11-09: the kernels are the implementation, there is no Python fallback, no `JC3_NATIVE` mode and no shadow mode** (`README.md`). This file keeps
what the port found out about numpy's and CPython's arithmetic, kernel by kernel: the rules a kernel still has to follow wherever its bytes are compared with
recorded cases, goldens or caches, and the rules for whoever ports what Python still builds (the
trees). Where a section below says that Python "builds that call" after a refusal or that a lock "switches a kernel off", read: the patch or step fails with the
kernel's text, and the lock is only reported (`python tools/re/native.py lock`). The Python twins of the leaf kernels (RS-0's envelope, RS-10's raster kernels, the
landmark lookup, the island horizon) are deleted; their last commit is `bd9cc56`.

For RS-2 to RS-6 and RS-9. RS-6 wired RS-2 to RS-5 (the "Wiring" section); RS-9 added the whole patch ("RS-9 whole patch"). The plan is [optimization-plan.md](../../docs/work-plans/optimization-plan.md) (§4 architecture, §5 exactness). How to build, test and dump seams: [README.md](README.md). RS-1 wrote this from `build/reports/opt-RS-1.md` and RS-0's `build/reports/opt-RS-0.md`. *Measured* means bits compared on this machine (numpy 2.5.4, Ryzen 9800X3D). The small proofs are in `build/opt/rs1/prove_ops.py`, the older ones in `tools/native/parity/prove_*.py`. *Read* means from the source only.

## The rule behind all the others

Byte equality is what lets caches, goldens and recorded cases be reused, and what kept the port honest while Python could still build every patch (§4). So a port does what the Python does, **one IEEE operation at a time, in the same order, in the same type**.

- A numpy ufunc is one operation per element. `a * b + c` is a multiply, then an add. Rust compiles that the same way: it never contracts without `mul_add`. **Never use `mul_add`,** and don't let a helper or a crate do it.
- **Don't reorder, factor or simplify.** `x / c` is not `x * (1 / c)`. `a * s + a * t` is not `a * (s + t)`. `(1 - t) * a + t * b` is not `a + t * (b - a)`.
- Fusing loops is fine, because bits per element don't depend on the loop. Batching over a patch is fine except where a decision spans the batch (`displace`, below).
- **A reduction is order-sensitive.** `np.sum`, `max`, `sorted` and CPython's `sum` each have a rule below.
- **Compare bits, never values.** `assert_bits` treats -0 and +0 as different, which is what we want.
- A difference you can't explain is a port bug, not a tolerance. The classes in §5 have no tolerance for CPU kernels.

Compare in this order: seam arrays (`parity/`), patch bytes (`tools/bench/patchdiff.py`), world (`shadow`, `build.py diff`), `terrain_gen_check`, then in-game.

## The reference

Tag **`opt-baseline-2`**, bundle **`build/opt/ref2`**, goldens **`build/opt/oracle/<set>/golden2/`** (`tools/bench/oracle.py` uses them). The bundle is the Python tree at that tag and always runs with `JC3_NATIVE=off`. `build/opt/ref` and `golden/` are the old reference, for RS-8 and RS-10 only until Gate 3 (`JC3_REFERENCE=opt-baseline` asks for it by name).

RS-1 took BLAS out of the paths you port. **Don't bring it back.** `@`, `.dot`, `np.dot`, `np.inner`, `np.vdot`, `np.matmul`, `np.einsum`, `np.tensordot`, `np.convolve`, `np.correlate`, `np.linalg.solve` and a 1-D `np.linalg.norm` all go through BLAS (or LAPACK, or a `dot` loop). Its FMA kernels round differently from plain arithmetic, and differently per CPU and block size, so no port can match them. `np.linalg.norm(x, axis=k)` is plain ufuncs and stays.

A Python function that a kernel mirrors is listed in the crate's `reference.lock`. If you find a real bug in one, the fix goes through the orchestrator: the edit switches the kernel off until `python -E -P tools/re/native.py lock --renew KERNEL` after a byte proof on the corpus.

## What RS-1 changed: the canonical forms

All float64 unless stated. All measured equal to pure Python floats on 300,000 values, with the short-array tails tested too.

| Python | Where | Exactly this |
| --- | --- | --- |
| `tg.dot3(a, b)` | `metric()` in `build_patch` and `write_mesh` | `a0*b0 + a1*b1 + a2*b2`, left to right |
| `tg.norm3(a)` | Face normal length, 3-D quad edges | `sqrt(a0*a0 + a1*a1 + a2*a2)` |
| `tg.plane_dots(P, n)` | W slabs | `P.x*n.x + P.y*n.y + P.z*n.z` per point, left to right |
| `fn /= norm3(fn)` | Two-triangle path, no guard | Each component divided by the norm, not multiplied by a reciprocal. A zero normal gives NaN, as before |
| `fn / nl if nl > 1e-9 else (0, 1, 0)` | Fan path | Same division, with that guard |
| `sqrt(e.x*e.x + e.z*e.z)` | Texel spacing `sp` in `write_mesh` | Was `math.hypot`, CPython's own `vector_norm`, which differs on 16 % of arbitrary values |
| `ab[0]*ab[0] + ab[1]*ab[1]`, floored to `1e-9` | `Sites.corridor_dist` | Left to right |
| `Climate.blend(s, arr)` | Treeline, lowland edges, canopy, density | `v = s[0] as f64 * a[0]; for k in 1..nz { v = v + s[k] as f64 * a[k] }`. All zones, zero shares included, starting from the first term and not from 0 |
| `Climate.canopy_colour` | Far canopy | `blend` per channel |
| Far colour in `write_textures` | LOD 10+ colour | **float32**: `far = hm[0]*alb[0]; for k in 1..m { far = far + hm[k]*alb[k] }` per channel, then `np.round` |
| `Climate.shares` memo | Key is now the exact bytes of `x`, `z` and `active` | A plain cache. Rust has no memo and needs none |
| `np.argsort(-m, axis=-1, kind="stable")` | `duplex_from_memberships` | A stable sort, descending. Was numpy's default sort |
| `proj_slots.slots` | The 4-candidate limit, LOD 9 | `d.x*L.x + d.y*L.y + d.z*L.z` per direction, left to right, then the first of equal maxima. It decides exact ties, so the order matters |

`np.cross(b - a, c - a)` stays: `a1*b2 - a2*b1`, `a2*b0 - a0*b2`, `a0*b1 - a1*b0`, measured equal on 900,000 components. The fold's Newton solve (`fold::solve`) used LAPACK in Python; the kernel's partial-pivot LU in plain arithmetic gave the same file bytes on every patch compared (`build/reports/rust-stage2.md`).

## numpy, element by element

| Operation | What it really does | Rust |
| --- | --- | --- |
| `np.minimum(a, b)`, `np.maximum(a, b)` | Equal values give `b` (+0 and -0 included). NaN propagates. SIMD loops and tails agree, `accumulate` too with `a` the running value | `npmath::min_np`, `max_np`. Not `f64::min` |
| `np.clip(x, lo, hi)` | Keeps `x` on a tie, so `clip(-0.0, 0, 1)` stays -0.0. **It is not `min(max(x))`** | `npmath::clip_np`. RS-0's first port got this wrong |
| `a.sum(-1)` | `0 + pairwise(all)`: left to right below 8 elements, eight accumulators from 8 to 128. A row of only -0 gives +0. Float32 and float64. Differs from left-to-right on 23-35 % | `npmath::np_sum`. This is `memberships` (12 classes), softmax, `earth_climate.weights` and `Climate.shares` (8 zones) |
| `a.sum(0)` on a 2-D array | Plain left-to-right add per row | Plain loop |
| `np.cumsum` | A running add in the array's type | Plain loop, float32 for shares |
| `.astype(np.int64)` | Truncates. `i64::MIN` out of range and for NaN, where Rust's `as` saturates | `npmath::trunc_i64` |
| `np.round`, Python `round()` | Ties to even | `f64::round_ties_even` |
| `np.argsort(x)`, default kind | **Not stable, and its tie order depends on numpy's SIMD level.** On random rows with ties it differs from stable from k = 4 up with AVX2 (on nearly all rows from k = 16) and from k = 21 up without. This corrects §5, which says "equal to a stable sort". The duplex now asks for `kind="stable"` | Stable sort on `-m`, using `partial_cmp`, not `total_cmp` (-0 equals +0). A tie among zeros decides `cross` in the duplex, so it matters |
| `a.argmax(-1)`, `np.argmax` | First of equal maxima | First wins |
| `np.interp` | `slope * (x - xp) + fp` | Measured equal; clamps at the ends |
| `np.hypot`, `np.exp`, `np.sin`, `np.cos`, `np.arctan` | The `ucrtbase.dll` calls. 10^8 values | `crt::` |
| `np.arctan2`, `np.arccos`, `np.log`, `math.log`, `math.tan` | Equal to UCRT on 300,000 values each, but not in `crt` yet | Ask for them in `crt` through the orchestrator (`crates/core` is `rs-core`'s), or pass the constant in from Python |
| `np.degrees` | `x * (180 / pi)` | That constant, one multiply |
| `np.mod`, Python `%` | `fmod`, then add the divisor when the signs differ. Rust's `%` has the sign of the dividend | Write the rule |
| `np.tanh` | **Differs from UCRT on 21.8 %, and changes with numpy's SIMD level** | Stays in Python: `shore()`, the bake |
| float32 `np.exp`, `np.log`, `np.sin`, `np.cos` | numpy's own SIMD loops, which change with the SIMD level. Not UCRT `expf` (read) | Not on your paths: `s` in the softmax is float64. Don't pass float32 there |
| `x ** 2` | numpy's fast path, `x * x` (read) | `x * x`, never `powi` |

## CPython

| Operation | What it really does | Rust |
| --- | --- | --- |
| `math.hypot`, `math.dist` | `vector_norm`: scaled, FMA-based, differential correction. **Not** UCRT's `_hypot`; differs on 16-18 % | Gone from the texel and surface paths. RS-8 ports `math.dist` for the navmesh |
| `sum()` on Python floats | Compensated since 3.12, 10.9 % differ | `tree_mix`, `Paint` ground totals and `navmesh`. On arrays (`terrain_steep`, `Paint`) it is `0 + a + b`, plain |
| `max(a, b)`, `min(a, b)` | First wins on a tie | Matters only for ±0 |
| `sorted(key=...)` | Stable | `sort_by` with `partial_cmp`, never `sort_unstable` |
| `math.floor`, `math.ceil` | To a Python int, no range limit | `floor() as i64`, in range here |
| `struct.pack("<f", x)` | Double to float, round to nearest | `x as f32`. Python raises on overflow, which isn't reachable here |
| `int(x)` | Truncates | `trunc` |

## Types (NEP 50)

The type decides the rounding, so port each array's type as well as its formula.

- **A Python float is weak, a numpy float64 scalar is not.** `f32_array * 0.1` is float32 with `0.1` rounded to f32. `f32_array * np.float64(0.1)` is float64. Measured.
- **A comparison follows the same rule.** `tot > 1e-6` on float32 compares in float32 with `1e-6` as f32. `np.maximum(tot, 1e-6)` is float32.
- **float32 today:** `Climate.shares` and `earth_climate.weights` (the raster block, `fu`, `fv`, the renormalising), `np.cumsum(s)` in `Climate.pick`, `mem_full` and `hm`, `WEIGHT_MAX * ma`, `GRADE_K * (ma - mb)`, the far colour.
- **float64 today:** coordinates, heights, `H`, noise, `memberships`, `material_weights`, `Climate.blend`'s result. In `blend`, `s` is widened exactly before the multiply.
- `mem_full[...] = mem` rounds float64 to float32 at the assignment. The duplex works on the rounded values.
- `u[..., None] > np.cumsum(s)` in `Climate.pick` compares float64 `u` with the float32 sum widened. The zone is the **count** of true values, clamped to `nz - 1`.

## Kernel by kernel

### RS-2 texel (`crates/texel`)

`texel_classes` and below. `PatchContext` holds what `apply_style` and `climate_scope` set: `MATS` and the active zones **change per patch**, so every per-texel array's width is per patch. Pass constants in, don't compile them in.

| Python | Traps |
| --- | --- |
| `memberships` | `m.sum(-1)` over 12 classes through `np_sum`. The noise offsets are literal, in order. Same `x`, `z` for all noise |
| `material_weights`, `_spread` | Fields are made per material the first time they are needed, and the same material in two classes shares one field. `math.log(p)` is a constant per variant: pass it in. Softmax: `s.sum(-1)` through `np_sum`. `out[..., col[m]] += w * s[..., k]` in the listed order |
| `forest_cover` | `smoothstep` with array edges (`blend`). `np.hypot` per texel. Paint and waters multiply on after the clip |
| `Climate.shares` | `earth_climate.weights` in float32, then for a partial `active`: `s * active`, `tot = s.sum(-1)`, `np.where(tot > 1e-6, s / max(tot, 1e-6), lone)`. All float32. `lone` is the first active zone |
| `Climate.pick` | With one active zone it returns `s` as it is, not a new one-hot. Otherwise dither, then the count rule above |
| `Climate.uniform` | `fbm` of `x / DITHER_SCALE + 17.3`, `z / DITHER_SCALE - 4.1`, then `interp` through `_q`, then `clip`. `_q` comes from Python (§5: `np.percentile` once per process) |
| `Coast`, `Waters`, `Sites` | The coast windows can stay in Python: after OP-2a a patch needs about 5 `distance_to` calls through RS-0's `lower_envelope`. `Waters.mask`: `np.maximum` over the boxes in `reach` order |
| `Sites.corridor_dist` | Only segments near the query box are tested, so `d` beyond a corridor's reach depends on the batch. `clear`, `floor` and `road` saturate there, so their results don't (`terrain_sites.py` says so, measured in `docs/sync-speed.md`). Compare `clear`, `floor` and `road`, not `corridor_dist` itself. Above 4,096 points Python bins into 128 m cells; you don't need to |
| `Paint` | Last. Its Python-float totals use CPython's `sum` |

Climate comes early: all of Europe uses it, and RS-2 has it (`H.climate` is no longer refused).

Found by RS-2 (`build/reports/opt-RS-2.md` section 3), all proved bit for bit:

- **The kernel's unit is one Python call, not a patch.** `material_weights` skips a zone when `wz.max() < 1e-4` over the call's texels (a bed when `wb.max() < 1e-4`); the climate raster window and a corridor's segments are cut to the call's box. Texels with a small zone share are kept or dropped by what else is in their call: moving the test to `1e-9` changes 7 of 864,432 weights. So **keep the calls the Python makes** (one per quad tile at LOD 9 adaptive, one per cell at LOD 10-12), never concatenate them, never build a block from texels of two quads. Everything else may be batched.
- **Corridor distance.** Python tests only the segments within `clear + 1` of the call's box and above 4,096 texels bins the points into 128 m cells. `clear`, `floor` and `road` saturate inside that reach, so only they are compared. The kernel does the per-box test for every size and refuses a call over 4,096 texels where a corridor's pad or asphalt edge lies beyond the reach.
- **Coast windows.** Any window that holds a call's box plus the pad gives the same bits at the nodes a texel reads (OP-2a), so which window serves a call is the caller's choice. The kernel refuses a window that does not hold the call plus `Coast.pad` (`kpad` for the river-or-sea window).
- **Skipping zeros is exact.** The block-wide `.any()` shortcuts skip additions of `+0.0` or multiplications by 1.0, and no membership is ever -0.0, so the kernel skips per texel. `forest = (flat + mid) * f` with `f = 0.0` is **not** skipped: `mid` can be a few ulp below zero, which gives -0.0.
- **`h + SEA` is not `H`.** The water mask and the paint read `(H - SEA) + SEA`, which differs from `H` in the last bit for some heights.
- **`np.interp`** is `slope * (x - xp[j]) + fp[j]` with the last `j` with `xp[j] <= x`; **`np.mod`** by a positive divisor is `fmod` plus the divisor when the remainder is negative; **`argmax`** takes the first NaN, else the first maximum; `np.arccos` and `np.arctan2` are UCRT's `acos` and `atan2`, now in `jc3_core::crt`.
- Floats go through arrays, never JSON (a 17-digit float is not guaranteed to parse back to the same bits). After editing a source for a mutation test, **touch it**: cargo compares file times, and `copy2` keeps the old one.

### RS-3 surface (`crates/surface`)

The per-quad loop of `write_mesh` apart from classes.

| Python | Traps |
| --- | --- |
| `HeightSurface.displace` | **Keep the Newton per quad.** The `break` tests the quad's own largest step, so the iteration count is per quad and batching a patch changes bits (measured, §5). Vertical quads have an exact path. `np.where(np.abs(fp) > 0.05, fp, 0.05)`, then `clip(f / fp, -8, 8)`. `e = 0.25` |
| `_texels` | `np.arange(tl + 1) / (tl - 1)`: the gutter runs past 1. `bary` has two formulas, split by `s_ <= t_` |
| `sp` | The canonical form above, or the 3-D edges on a fold or a quad on edge. `eps = sp * 0.5` feeds `normal`, so a wrong `sp` shows up only in rare normal bytes: compare the raw normal at the seam |
| `surf.normal` | `np.linalg.norm(n, axis=-1)` is plain: `sqrt(x*x + y*y + z*z)` |
| `draw`, `d` | `np.round((d0 / drange + 1) * 65535 / 2)`, count the clamp, then clip, then `(draw * 2 / 65535 - 1) * drange`. Everything after this uses the reconstructed `d` |
| W slabs | `plane_dots` over the texels of that triangle's mask. A fan triangle thinner than a texel uses the whole tile. `lo - 2`, `hi + 2`, stored negated, as f32 by the writer |
| Fan quads | `fan_polygons`, `_fan_tris`, `_fan_map`, `_fan_base`, the centre vertices, and a group over 256 triangles turns its fans back into two triangles. Triangles per quad vary: don't assume 2 |
| Guards | A `raise SystemExit` in `write_mesh` whose text holds a `MESH_GUARDS` string sends the patch down `write_patch_ladder`; the others stop the patch. Return an error code for every one of them; Python then builds that patch and raises the real message |

Found by RS-3 (`build/reports/opt-RS-3.md` sections 4-6):

- **Fan weights are dyadic** (the quadtree halves, so the gaps between T vertices are powers of two): `1 - w0 - w1` is exact in any order, and a test cannot tell the orders apart. Keep the Python form.
- **Y never reaches the output as an exact double.** `Ys = plane + d` with `d` from the 16-bit `draw`, so an ulp-level change of the sampled height is absorbed. What shows in float is `n` and what is built on the reconstructed `d`. `edge_profile`'s blend and epsilon are only visible through values that move by a quantisation step.
- **`tmap` of a texel no fan triangle holds wraps** (`gl - 1` as u8), B and D stay zero there. It does not occur in the corpus.
- **The 256-triangle group budget cannot trip** (a fan has at most 64 triangles, a group two quads), but it is ported and tested with a lowered limit.
- **Guards are codes, not messages.** Ten `Guard` codes; `Refused` -> Python builds the patch and raises the real message. `st["miss"] > TEXEL_MISS` is checked by the caller, in Python, on the kernel's `miss`.

### RS-4 mesher (`crates/mesher`)

`heightfield_mesh` with `fine=None`, `rim_cuts`, `_cut`, `settle`, `constrain`, over-split, groups, `uniform_mesh`, directions `slope` and `vertical`.

- **C0 seam:** raw vertices, rim cuts, rim directions. RS-1 moved none of these, on all 511 corpus patches.
- No BLAS and no `math.hypot` here (read and measured by the audit). `np.linalg.norm(.., axis=-1)` in `slope_dirs` is plain. `slope_dirs` compares `np.hypot` through a `smoothstep` of `tan(radians(..))`: pass those two constants in.
- `int(round(...))` and `np.round` are ties to even. `yraw` clips after rounding.
- **Dict and set order.** The sorts at `todo`, `edges`, `owners` and `index` have explicit keys: keep them. `leaves` is a set, read through with no dependence found (§5): add the shuffled-order test the plan asks for.
- Folds stay in Python. `rim` directions are ported too (four lines on top of `slope`, bit-equal on all 28 rim and `rim-spheres` calls of the Europe corpus).
- **The mesher never raised "quads >" in Europe** (16,384 patches, six scans). The 38 patches that need a lower ladder rung fail in `write_mesh`'s sphere-code guards (RS-3), and the ladder calls the mesher again with `rim` or `vertical`. So the ladder is wired per call: a refusal at any kernel means Python builds that call.
- `Directions` and the sort keys of `edges`, `owners` and `index` are kept as in the Python; `leaves` (a set) is read through with a shuffled-order test (228 meshes in Python itself, 0 differ).

### RS-5 buffers and collision (`crates/buffers`)

- **`metric` decides everything downstream.** `order = sorted(range(nq), key=-metric)`: descending on the **double**, stable, so a tie keeps the mesh's quad order. The f32 in `QuadInfos` is only written. RS-1 found this is the one place a rounding flip travels far: two quads swapping ranks changes `Vertices`, `Indices`, `QuadInfos`, `TerrainPrimitive`, cull buckets and collision ids.
- **Atlas.** On the adaptive path `_pack` works per group, from `cm.groups`, so the atlas does not follow rank. On the grid path (`build_patch`) placement is by rank, so a swap moves tiles.
- `TerrainMaterialDuplexTexture`: `limit_cell_keys` looks across tile borders in the atlas, so a tile's neighbours decide its border cells.
- `gti`, `tstart`, `tri_ids` (`rank << 8 | local`), and centre vertices appended to `Vertices2`.
- `terrain_physics.build_tree`: `sorted(keys, key=centre)` is stable. `axis = max(range(3), key=...)`: first wins. Box centres come from Python floats through `.tolist()`. Root box rounded outward in float32.
- zlib level 9 through `jc3-core`'s `zlib` feature. libz-sys bundles 1.3.2 and Python has 1.3.1: bytes are proved equal on 7,968 corpus buffers, and you compare the same bytes again.

- **Fan quads belong to both RS-3 and RS-5.** RS-5's `plan_adaptive` / `plan_grid` own the layout (metric, rank, groups, the 256-triangle budget on a given polygon list, `ntri_q`, `tstart`, `_pack`, places, fan centres, vertex records) and `assemble` the buffers. RS-3's `fan_polygon_lists`, `mesh_loop` / `grid_loop` and `lattice` sit between them. Use RS-5's layout and `assemble` with RS-3's loop (the wiring in `crates/kern/src/patch.rs`).
- The 7 attempts the corpus reference itself fails (a 3-texel quad needs sphere code 2) have their layout compared; the loop refuses them.
- zlib 1.3.2 (libz-sys) and 1.3.1 (Python) gave 0 differing bytes on 11,506 buffers.

### Wiring (RS-6)

The kernels reach the generator through `tools/re/native_patch.py` and `crates/kern/src/patch.rs`: a worker per process (the sampler, the texel tables as a seam-format image, the climate raster as Python's mapped memory), then per patch `jc3_patch_adaptive` / `jc3_patch_grid` (mesher, layout, loop; the texels of every `texel_classes` call are kept), the coast windows in Python (`Coast._window`, `_kind_window`, one of each for the box of all calls), `jc3_patch_classes` (the kept calls, in the order Python makes them), `jc3_patch_finish` (buffers, zlib 9; collision) and `jc3_res_get` for the blobs. `write_textures`, trees, plants, audio and the ADF stay Python's (RS-9). Rules for whoever extends it:

- **The Python function body stays the fallback.** The dispatch is the first lines of `build_patch` and `build_patch_adaptive`; the rest of both is the code the kernels were ported from. Any `Refused`, a kernel out of date or a feature `supports()` does not know returns None and Python builds the call, and raises the real message of a guard, so `write_patch_ladder` and `MESH_GUARDS` see what they see without kernels. `tp` is not touched until every kernel has answered.
- A refusal (code 2) never switches the kernels off (it is a property of that patch); a panic (code 1) or a bad-input code does, for the rest of the process, with one line. A memory fault is `KernelCrash`.
- **Editing a mirrored Python function trips its lock.** Renew with `python -E -P tools/re/native.py lock --renew KERNEL ...` after `tools/native/parity/corpus_native.py SET` shows every patch identical with `JC3_NATIVE=on` on all 7 sets. RS-6 renewed `surface_grid` and `buffers_grid` (the dispatch in `build_patch`) before the proof, as the only way to run it, and the proof followed.
- `tools/native/parity/corpus_native.py SET --mode on|off|shadow:1` is `oracle.py check` with the log kept and the native counts (`native=full`, `native=py(reason)`) printed per LOD.

### RS-8 navmesh (`crates/nav`)

`navmesh_gen.build` (`terrain_polys`, the footprint cutter, `make_tile`, `assemble`, `build_face_tree`) and `navmesh.build` / `parse`. Bytes equal the reference's on every set (`build/reports/opt-RS-8.md`).

| Python | Traps |
| --- | --- |
| `sum()` of Python floats (`polygon_area_xz`, `centroid`, the cluster mean, the rectangle centre) | `pyfloat::py_sum`: int 0 start, `0 + first`, Neumaier from the second item, the compensation added once at the end. **Not** for `numpy.float64` items: CPython does not take those as exact floats and adds left to right (`plain_sum`): the slope test in `terrain_polys` is that case. Check which type a Python list holds before choosing |
| `math.dist`, `math.hypot` | `pyfloat::dist3`, `hypot2`: CPython's `vector_norm` with `mul_add`. The naive `sqrt(sum)` happened to give the same bytes on the corpus and differs on 6.6 % of the math seam: port it anyway |
| `sorted((ka, kb), key=repr)` in `subtract_rect` | The `repr` of the key tuples decides which end of a grid edge a crossing is measured from. `Key::repr` reproduces Python's text; keep the rectangle index in it |
| Vertex creation order in `terrain_polys` | Vertices are made even for polygons dropped later (slivers); the unused ones are removed at the end and the rest keeps creation order. Mirror the order of the `gv` / `cut` / `cut_vertex` calls |
| `min`, `max` of floats | First wins on a tie (matters for -0.0 in the tree boxes and the bounds) |
| `Polygon area >= 1e-3`, `abs(area) < 1e-3` | The same compensated sum as above, on Python floats |
| Hash of the face tree | `sorted` is stable; `axis = max(range(3), key=...)` takes the first of equal spreads |
| The vanilla merge | `assemble(..., extra)` appends once; Python assembles twice and gets the same numbers |
| Cliff folds (T6c) | `FoldField.buried` is a Python object: `navmesh_gen._gone_table` calls it for the tiles a fold reaches and hands the two arrays per tile over (`Cliffs::Table`) |
| Merged outlines (`merge_cuts`) | `Cut::Outline`: a rectangle's walk over m corners (`% m`, `rpos` modulo m), `_inside_poly`, and the group's `centre` from Python (a point inside, not the mean of the corners). The keys carry edge and corner indices up to m, so `u32`, printed as before |
| `settle_cuts` | Python keeps the loop, the merge and the heights of H; `polys::cut_failures` is the test per footprint window. A refusal is `AssertionError` in `native_nav` (`terrain_polys`, `cut_tri`) |

Wiring: `tools/re/native_nav.py`, `crates/kern/src/nav.rs`, `navmesh_gen._native_session` / `_phase1` / `_phase2`. Per tile status codes (0 / 1 answer, 2 refused, 3 bad input, 4 io); a code of 2 or more fails the step. `tools/native/parity/test_nav_wiring.py` runs every mode and failure.

### RS-10 raster (`crates/raster`, `crates/kern/src/raster.rs`, `tools/re/native_raster.py`)

`terrain_shape.noise`, `earth_relief.detail`, `terrain_coast.waterline_limit`, `earth_vec.{box_mean, local_std, square_filter, closing}`, `horizon_lines`, `horizon_values` and the tail of `horizon_slice`, `bc4_encode_blocks`, `bc1_encode_blocks`. Crate README: `crates/raster/README.md`; report: `build/reports/opt-RS-10.md`.

| Python | Traps |
| --- | --- |
| `detail` | `rough.max() > 0` decides the ridged branch for the whole call (`rough_branch`, or `detail_with` for a caller in pieces). `sum(w)` is CPython's compensated sum and `(l / lam[0]) ** hurst` the C runtime's `pow`: the default wavelengths hide the first, other ones do not. `rough` is float32: `0.5 * rough` and `1.0 - ...` are float32, the product with the float64 `f` is float64 |
| `terrain_shape.noise` | `_hash` is an int64 expression whose low 32 bits are all that count: u32 wrapping arithmetic, and an `ix` that `astype(np.int64)` pushed out of range is `i64::MIN` (`trunc_i64`) |
| `waterline_limit` | float32 throughout; Python floats (`step`, the smoothstep edges, 0.5, 0.02) are weak and rounded to float32 before each operation, `(e1 - e0)` once in float64. `np.sign(+-0)` is +0. Each sweep reads the previous array whole, so rows split freely. A `step` or `band` that is a numpy scalar is strong (float64 array): the wrapper declines it |
| `box_mean` | two plain `np.cumsum` in float64 (sequential, not pairwise), edge padding `k // 2` before and `(k - 1) // 2` after |
| `square_filter`, `closing` | van Herk exactly as `_slide` does it, `np.maximum` / `np.minimum` semantics (NaN propagates, a tie gives the later operand), horizontal pass then vertical |
| `horizon_lines` | float64 throughout, the grid float32 widened exactly; `np.maximum.accumulate` runs along the reversed line with the running value as the first operand. The kernel recomputes `(s_lo, q_lo, ns, nq)` and refuses a frame that is not the caller's, bit for bit |
| `horizon_values` | the texel pitch must be 16 m (the reference asserts it); the result is cast to float32 from `np.maximum(float64, float32)` |
| `bc4_encode_blocks` | float32 palette `((8 - k) * hi + (k - 1) * lo) / 7`; `argmin` takes the first minimum, a NaN counts as the smallest |
| `bc1_encode_blocks` | `p.mean(1)` adds the 16 pixels left to right; `np.einsum("nki,nkj->nij")` sums left to right **from +0** (a column of -0 products gives +0), no fused multiply-add; `np.linalg.eigh` of float32 runs in **float64** (`dsyevd`, `crates/raster/src/eigh3.rs`); the vector's sign is unused. Matrices whose vector has a component that is exactly 0 in theory differ in the float64 residue (3 of 73,478 in the proof; the bytes are equal). None of this is in the Python source, so the first call in a process self-tests the kernel against Python and switches it off on a difference |

### RS-9 whole patch (`crates/patch`, `crates/kern/src/whole.rs` + `coastwin.rs`, `tools/re/native_patch.py`)

(Since stage 2 the call-by-call exports of `patch.rs` are gone: this path is the only one.) After RS-6 the Python that was left per patch was `write_textures`, the coast windows, `terrain_edit.load` / `save` and the pool's spawn cost. RS-9 moves all of it into one Rust call per patch (`jc3_whole_run`, or a queue over a rayon pool, `jc3_run_*`): geometry, coast windows, texel classes, buffers, collision, atlas textures, the `TerrainPatch` and collision instances, and the ADF file. Python still does what is Python's for good: the cache key, the climate scope (`MATS`, the active zones), the steep-ground split, the trees, the forest, and the rungs of the ladder as data. Bytes are the contract, as before (`tools/native/parity/test_patch_wiring.py`, `corpus_patch.py`, `crates/patch/tests/roundtrip.rs`).

| Python | Traps |
| --- | --- |
| `AdfFile.to_bytes`, `Encoder` of `avadf` for `TerrainPatch` and `PhysicsStreamPatchType` | The encoder writes every value twice: in place (pass 0), then what it references (pass 1), then pass 0 again with the references known. Blocks start at a multiple of 16. **A plain-data inline array (`SourceChecksum`, `BoundingBox`) is written again in pass 1**, which leaves a 32-byte and a 24-byte copy before the first block. Pass 1 also aligns for a scalar member that follows the last array (`PhysicsStreamPatchType`: `ResourceContainerSizeUnpacked` after the array), which leaves up to 3 bytes at the instance's end and is part of its size. No array of a patch is empty (a compressed buffer never is), so the null-pointer quirk of empty arrays never comes up and the writer refuses one |
| The file around the instances | Not written from the types: Python makes a **skeleton** once per (LOD, kept blocks) by running `AdfFile.to_bytes` on the template's instances renamed as `_write_patch` renames them, and Rust reads its instance table (name and type words), its type table and its name table. Offsets, sizes, `Size` (the sum of the block headers' `MemorySize`) and the header are computed. Only blocks that `_write_patch` keeps are in it; a block that is not plain buffers (the tree tiles, `ForestMesh`, `VegetationDataBuffer`) is encoded by `avadf` in Python and handed over as bytes |
| `write_textures` (soft materials) | `WEIGHT_MAX * ma` and `GRADE_K * (ma - mb)` are float32; `np.round` ties to even; the top two materials are the first two of a stable descending sort (the first index wins a tie). The far colour is a left-to-right float32 sum per channel, rounded, then cast the way numpy casts float to uint8 (through an int). `hm.sum(-1) > 0` is `np_sum` of the texel's row, not "any". Textures are `aw x ah`, the colour, duplex and baked ones `ceil(aw / 2) x ceil(ah / 2)` in the data and `aw // 2` in the header. The duplex is empty (a zero-sized texture, 8 bytes of zlib) at LOD 11 and 12 |
| `limit_cell_keys`, `cell_keys`, `proj_slots.slots`, `quantise` | The key of a texel is `material << 10 | slot`, the slot from the normal at `2 * texel` (`u8 / 255 * 2 - 1`, channels 2, 1, 0) and the **projection type of that material**: Rust looks the slot up only for the types a texel has, in a table of 24,576 entries per type keyed by the cube face (the axis of the largest component, kept at +-1.0) and the two other coordinates on the shader's 64 steps (`round((v + 1) / 2 * 63)`); the result is what `argmax` of the dots over the list gives (first maximum). The loop drops the weakest B in each cell over four candidates and repeats until none is; the target set is unique per round, and `dropped` counts targets, including a cell whose weakest B was already none |
| `Coast._window`, `_kind_window`, `_water`, `distance_to`, `square_filter` | One window per patch, as `begin_patch` makes it: the lattice for the patch box +-8 m when the first query lies inside it, else for the query. `distance_to` is `lower_envelope` with `a1 = f32(1.0 * 4.0)`, `a2 = f32(4.0 * sqrt 2)`, `a5 = f32(4.0 * sqrt 5)` and `col0 = i0`, clipped with `min_np` to `f32(limit)`. `_smoothstep` of the kind window is **float32**, its edges Python floats rounded to float32 first. `water * (1.0 - ss)` is float32, `river > 0.5` a float32 compare. The water test is `(H - SEA) < level` and `Waters.mask(X, Z, y) > 0.5` with the **world** height `y` and the boxes that meet the lattice's extent |
| The ladder (`write_patch_ladder`) | The rungs are data (kind, directions, `RELAX`, the split of a grid). A refusal whose text holds a `MESH_GUARDS` string goes on to the next rung inside Rust; any other refusal, or the last rung's, declines the patch and Python builds it all and raises the real message. The buffers' guards are tried before the texel-miss check (the order of Python), and the classes (the costly part) only after both, so a refused rung costs the geometry and the buffers |

Python's side, in `native_patch.py`: `_pack` (the task: `MATS`, albedo, zones, rungs, the file's parts, the blobs), `whole_build` (a worker's patch), `RunSide` (the queue), `outcome` (a finished task, or why it was declined). `terrain_gen._runner_worker` is the one process (a spawned process with a rayon pool inside: a hard crash there is a process that ends, which the supervisor `_pool` sees), `_pool` its supervisor.

### Editor builds: the landmark lookup (`crates/landmark`, `crates/kern/src/landmark.rs`, `tools/re/native_landmark.py`)

Not part of the plan's packages: added 2026-11-06 to speed up the editor's builds. A changed building re-bakes its stand-in (`landmark.py`), and `source_lookup` (the closest source triangle per atlas sample, `_closest`) was about 90 % of that. The `@` in its cost (`N[qq] @ tn[ts].T`) was BLAS; it is now `(N[qq][:, None, :] * tn[ts][None]).sum(-1)` (no landmark byte changed on the island). Proof: `parity/prove_landmark.py <spec> <root> ...` (every lookup of a real build, Python against Rust at 1 and N threads; 7 projects, 12.4 M points, 0 different), test `parity/test_landmark_native.py`.

| Python | Traps |
| --- | --- |
| `_closest` | Every `.sum(-1)` of three is `np_sum`; `q = p - (s / nn) * nrm`; `(p - q) ** 2` is `x * x`; an edge point replaces the best only when strictly nearer (`de < bd`) |
| `source_lookup` | Python's cell key `(c0 + 2^20) << 42 \| (c1 + 2^20) << 21 \| (c2 + 2^20)` (wrapping, collisions included); a cell's triangles in ascending index (the stable sort), a triangle that collides with itself only once (same cost, so `argmin` keeps its answer); `argmin` takes the first minimum and a NaN wins; `cost[d > r] = inf` after the sum; `w_bit * (B != bits)` is `w_bit * 1.0` or `w_bit * 0.0`. Points are independent: threads change nothing |

### Editor builds: the island horizon (`crates/raster/src/island_horizon.rs`, export `jc3_raster_island_horizon`, `tools/re/native_raster.island_horizon`)

Added 2026-11-06. A layer in the vanilla maps square bakes its 32 horizon slices with `terrain_gen_maps.py` (not the world maps' line sweeps): about 57 CPU-s of a cold island build. The kernel does all of `_horizon_rect` for one rectangle (slabs, the ray march with `IslandGrid.sample`, the float32 result, the blocks and `bc4_encode_block`); Python still decodes the vanilla blocks (`horizon_fit.read_bc4`) and keeps the slices, the dirty tiles and the files. With the kernel, `bake_horizon` runs the slices in its own process on all cores (a pool's start-up cost more). Proof: `parity/prove_island_horizon.py` (full bake, dirty tiles, capped rays).

| Python | Traps |
| --- | --- |
| `_horizon_rect` | `s0` / `s1` start as float32 0 and inf and become float64 through `np.maximum` / `np.minimum` with the float64 slab ends; `old + 0.5` is float32, compared as float64; `new[ys, xs] = np.maximum(old, best)` rounds the float64 maximum to float32 on assignment; `changed` and `vals = new / 4096 * 255` are float32; the dirty blocks are reset to the vanilla bytes before the changed ones are encoded. `np.sort` of the two slab ends may order a signed zero either way: it never reaches a byte |
| `IslandGrid.sample` | float32 grid values times float64 weights, `((h00 (1 - ax) + h01 ax)(1 - az)) + ((h10 (1 - ax) + h11 ax) az)`; `astype(np.int32)` of the clipped index |
| `bc4_encode_block` | `hi = int(min(255, ceil(max)))`, `lo = int(max(0, floor(min)))`; the palette in float32 (`(8 - k) * hi + (k - 1) * lo) / 7`); `argmin` of float32 distances, first minimum |

### Stage 2 (2026-11-09, `build/reports/rust-stage2.md`)

- **The file.** Plants and audio are parts of the one call: Python fills the tiles (`terrain_gen.fill_plant_tiles`, `build_audio`), encodes them with `avadf`, and adds the audio block's length to `DynamicMemoryRequirements` itself: that is `_write_patch`'s second save.
- **Hard materials.** `textures::Hard`: the class index per half-resolution texel and, per class, the colour and duplex word (`native_patch._hard_tables`), the rest as on the soft path.
- **Live ground.** `FLAG_MATERIAL`: geometry, the buffers' guards without zlib, no collision, classes, the duplex before the limit (`raw_duplex`). `LIVE_BOX` skips calls exactly as `jc3_patch_classes` did (a skipped call does not write its shared row). It takes the build's ladder: `patch_material` on a patch the ladder had built used to raise `SystemExit`, which `lt_live` does not catch.
- **`np.tanh`.** The procedural island uses `crt::tanh`: `H` differs from Python's at about 0.05 % of the points by one ulp of ~1024 (2.3e-13 m). Measured: 277 island patches and 31 navmesh tiles byte for byte the same, `Y` being quantised to 16 bits before it reaches a file.
- **Sculpt.** `Deltas.nodes` floors its division (`div_euclid`); a node outside the index is 0.0, as outside a tile.
- **Folds.** `terrain_carve.py` builds the field; `core::fold` reads the rasters (`Grid`-independent: `HeightSampler.folds`, so `height` is the column top and `base_height` the ground). `mesher::fold` = `fold_mesh`, `rim_keys`, `open_edges`; the writer solves all fold quads in one batch (one Newton iteration count for the batch, as Python's `solve`). `det` and `solve` of `np.linalg` were LAPACK; here an LU with partial pivoting. A fold quad is never a fan.

### Still in Python

Trees, plants and audio (RNG), `build_forest`, `terrain_gen_vanilla`, the bake (`np.tanh`), the checker, the fold data (`terrain_carve.py`), `terrain_steep.split` (the steep-ground split of a uniform grid, 100 ms or more per patch). So these keep any BLAS they have until someone says otherwise; `build/reports/opt-RS-1.md` lists what is left.

## Practical traps from RS-0

- **Run cargo from `tools/native`.** `.cargo/config.toml` isn't found through `--manifest-path`. `CARGO_TARGET_DIR` must be absolute.
- Package names are `jc3-<crate>`, and `jc3kern` for the DLL.
- ctypes catches an access violation in a foreign call and raises `OSError`, so a memory fault doesn't kill the process by itself.
- A new crate is a `DECISION NEEDED`. Cargo is set offline.
- Set `JC3_NATIVE=off` in a dump script before anything imports the generator.
- Corpus runs side by side: `--jobs 4`, below-normal priority, `CARGO_BUILD_JOBS=4`, 6 GB free.

## Function table

Each crate's session edits only its own rows when a kernel lands.

| Python | Rust | Parity test | Status |
| --- | --- | --- | --- |
| `earth_vec.lower_envelope` | `jc3_core::envelope::lower_envelope` | `crates/core/tests/parity_lower_envelope.rs` | Ported, RS-0 |
| `HeightmapIsland.__call__`, `_uv`, `_bilinear`, `seabed`, `smoothstep` | `jc3_core::sampler` | `parity/prove_h.py`, `cargo test -p jc3-core` | Ported, RS-0; wired, RS-6 (`native.HSampler`, behind the whole patch pipeline) |
| `navmesh_gen.terrain_polys`, `subtract_rect(s)`, `ear_clip`, `rect_corners` | `jc3_nav::polys` | `crates/nav/tests/parity_nav.rs` | Ported and wired, RS-8 |
| `navmesh_gen.make_tile`, `assemble`, `build_face_tree`, `polygon_area_xz` | `jc3_nav::maketile`, `facetree` | `parity_nav.rs` | Ported and wired, RS-8 |
| `navmesh.build`, `parse`, `tile_uid` | `jc3_nav::tile` | `crates/nav/tests/vanilla_roundtrip.rs` (1,366 vanilla tiles) | Ported and wired, RS-8 |
| `navmesh_gen._tile_exists`, `_tile_write`, the driver of `build` | `jc3_nav::world`, `crates/kern/src/nav.rs` | `parity_nav.rs`, `parity/test_nav_wiring.py` | Wired, RS-8 (`native_nav.py`) |
| CPython `sum`, `math.dist`, `math.hypot` | `jc3_nav::pyfloat` | `crates/nav/tests/parity_nav_math.rs` | Ported, RS-8 |
| `Noise.value`, `Noise.fbm` | `jc3_core::noise` | `parity/prove_h.py` | Ported, RS-0 |
| `texel_classes`, `memberships`, `material_weights`, `_spread`, `forest_cover`, `Coast` (`dist`, `kind_dist`, `bank`, `river_bed`), `Climate` (`pick`, `shares`, `uniform`, `blend`, `weights`), `Waters`, `Sites`, `Paint` | `crates/texel` | `crates/texel/tests/` (`parity_texel`, `parity_units`, `refusals`) | Ported, RS-2; wired, RS-6 (`jc3_patch_classes`) |
| `HeightSurface`, `slope_dirs`, `_texels`, the `write_mesh` quad loop, `fan_polygons`, `_fan_tris`, `_fan_map`, `_fan_base`, `build_patch`'s grid path, `edge_profile` | `crates/surface` | `crates/surface/tests/` (`parity_surface`, `guards_surface`) | Ported, RS-3; wired, RS-6 (`jc3_patch_adaptive`, `jc3_patch_grid`) |
| `heightfield_mesh` (`fine=None`), `rim_cuts`, `_cut`, `uniform_mesh` | `crates/mesher` | `crates/mesher/tests/` (`parity_mesher`, `neighbours_mesher`, `units_mesher`) | Ported, RS-4; wired, RS-6 (`jc3_patch_adaptive`) |
| `_pack`, `write_mesh` buffers, `build_patch` buffers, `terrain_gen.build_collision`, `terrain_physics.build_tree`, `build_packfile` | `crates/buffers` | `crates/buffers/tests/` (`parity_buffers`, `parity_collision`, `vanilla_packfiles`) | Ported, RS-5; wired, RS-6 (`jc3_patch_finish`) |
| `terrain_gen.write_textures`, `duplex_from_memberships`, `cell_keys`, `count_cell_keys`, `limit_cell_keys`, `proj_slots.slots`, `quantise` | `jc3_patch::textures` | `parity/test_patch_wiring.py`, the corpus (`corpus_patch.py`) | Ported and wired, RS-9 (`patch_textures`) |
| `Coast._window`, `_kind_window`, `_water`, `earth_vec.distance_to` (with the filter) | `kern::coastwin` | `parity/test_patch_wiring.py`, the corpus | Ported and wired, RS-9 (`coast_windows`) |
| `terrain_edit.save` / `load`, `avadf` `Encoder`, `AdfFile.to_bytes` for `TerrainPatch`, the physics block and the file | `jc3_patch::{adf, terrain}` | `crates/patch/tests/roundtrip.rs` (104 goldens, the whole file), the corpus | Ported and wired, RS-9 (`patch_adf`) |
| `write_patch_ladder`, `_write_patch`, `build_patch_adaptive`'s texel-miss check | `kern::whole` | `parity/test_patch_wiring.py`, `corpus_patch.py` | Ported and wired, RS-9 (`patch_whole`) |
| `landmark._closest`, `landmark.source_lookup` | `jc3_landmark::source_lookup` | `parity/prove_landmark.py`, `parity/test_landmark_native.py` | Ported and wired, 2026-11-06 (`landmark_lookup`) |
| `terrain_gen_maps._horizon_rect`, `IslandGrid.sample`, `bc4_encode_block` | `jc3_raster::island_horizon` | `parity/prove_island_horizon.py`, `parity/test_island_horizon.py` | Ported and wired, 2026-11-06 (`raster_island_horizon`) |
