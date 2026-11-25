//! Fixed-schema patch writer (RS-9): the ADF file of a terrain patch from a skeleton (`adf`), the `TerrainPatch` and collision instances (`terrain`), and the atlas
//! textures with their duplex keys (`textures`). Python keeps the templates, the trees and everything that is not a plain buffer; this crate writes bytes.
//!
//! Byte equality with `avadf` is the contract (plan section 5): `tests/roundtrip.rs` decodes the corpus' golden patches and writes them again.

pub mod adf;
pub mod terrain;
pub mod textures;

pub use adf::{assemble, Part, Skeleton};
pub use terrain::{encode_physics, encode_terrain_patch, Bucket, MeshFields, TerrainFields, Tex};
