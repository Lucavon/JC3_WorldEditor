//! Navmesh pipeline and tile writer (RS-8): a port of tools/re/navmesh_gen.py and tools/re/navmesh.py that gives the same bytes.
//!
//! Layers, bottom up: `pyfloat` (CPython's `sum`, `math.dist`, `math.hypot`), `tile` (the model, `parse` and `build` of a Havok tile),
//! `facetree` and `maketile` (mesh to tile), then the generator proper.

pub mod facetree;
pub mod floors;
pub mod maketile;
pub mod polys;
pub mod pyfloat;
pub mod tile;
pub mod world;
