# jc3-buffers (RS-5): patch buffers and collision

The Rust port of what `write_mesh` (adaptive LOD 9), `build_patch` (the grid, every LOD) and `build_collision` do before and after their per-quad loop: the quad order, the atlas places and groups, the six buffers of the mesh, the cull buckets, the bounding box, the Havok packfile of a LOD 9 patch, and zlib level 9 of all of it. Report with the numbers: `build/reports/opt-RS-5.md`. The rules: `tools/native/PORTING.md`.

## Calls, in the order a patch makes them

| Step | Call | Python it mirrors |
| --- | --- | --- |
| 1 | `plan_adaptive(&ControlMesh, &fan_polygons, &Params)` or `plan_grid(&GridMesh, &Params)` -> `Layout` | `write_mesh` up to its loop (metric, rank, groups, the 256-triangle budget, `_pack`, `place`, `local`, `gstart`, `TriangleIndices`, the vertex records, the fan centres); `build_patch` up to its loop |
| 2 | RS-3's per-quad loop reads `Layout` (`place`, `local`, `rank`, `tstart`, `ntri_q`, `polys`, `ext`, `tri_index(k, m)`) and leaves a `QuadOut` per quad (the sphere word, the floor/ceiling box) and `ylo`, `yhi` | the loop |
| 3 | `assemble(&Layout, &PatchOut, &Params)` -> `Buffers` | the end of the loop to the `put` calls: Vertices, Indices, Vertices2, QuadInfos, TriangleIndices, GroupTriIndices, `tri_ids`, the buckets, the bounding box |
| 4 | `Buffers::compressed()` | `terrain_edit.set_buffer` (zlib level 9, through `jc3_core::zlib`) |
| 5 | `collision::build_collision(&tri_boxes, margin, ids, &template)` | `terrain_gen.build_collision` with `terrain_physics.build_tree` and `build_packfile` (the packfile is not compressed here: `set_buffer` compresses it, `jc3_core::zlib::compress(&pack, 9, ..)`) |

Indexing: a quad's index `k` is its position in `ControlMesh.quads` (adaptive) or in `GridMesh.quads` (grid); `Layout::rank[k]` is its place in the order. Per-triangle lists (`prims`, `tri_boxes`, `tri_ids`) are in rank order: triangle `m` of quad `k` is `Layout::tri_index(k, m)`.

Every guard of the Python that depends on this code's inputs is a `KernelError::Refused` (code 2) whose text starts with `buffers:` or `collision:`: more than `max_quads` quads, a tile edge outside `SPHERE_CODES`, a group of two with different tiles, an atlas over the vanilla limits (LOD 9), more cull buckets than the vanilla limit (LOD 9), a vertex or record index over 16 bits, a collision leaf box that does not cover its triangle. The caller then builds that patch in Python, which raises the real message (so `write_patch_ladder` sees it).

`Params::reference(world_box)` holds the module constants (`ATLAS_W`, `PITCH`, `TILE`, `LIMIT_*`, `MAX_QUADS`, `SPHERE_CODES`, `XZ_PACK`, `YQ`); `reference.lock` tracks them, so a change in the Python switches the kernel off.

## Parity

```bash
python -E -P tools/native/parity/dump_buffers.py all        # the seam dumps in build/opt/oracle/seams/buffers/ (physics, layout, corpus: about 25 min at --jobs 4, 330 MB)
cd tools/native && CARGO_TARGET_DIR="$PWD/../../build/native/target-rs-buffers" cargo test -p jc3-buffers
python -E -P tools/native/parity/mutate_buffers.py          # each of 21 one-line mutations must fail the tests
```

With no dumps the parity tests say so and pass; `vanilla_packfiles` needs `extracted/ocean/unpacked` (the 64 LOD 9 ocean packfiles). `parity/bench_buffers.py` and `examples/bench_buffers.rs` are the CPU-second comparison with the Python.
