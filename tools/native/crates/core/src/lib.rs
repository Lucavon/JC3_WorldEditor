//! What every kernel shares. See tools/native/README.md for the list and how parity works.
//!
//! Exactness is the point of this crate (docs/work-plans/optimization-plan.md section 5): every function here gives the bits of the numpy
//! expression it mirrors, so a kernel built on it can replace the Python reference with no cache rebuild. Don't "simplify" an expression
//! here: the order of the operations is the contract. Rust never contracts to FMA without `mul_add`, and there is no fast-math.

pub mod crt;
pub mod envelope;
pub mod error;
pub mod fold;
pub mod hash;
pub mod matwords;
pub mod memo;
pub mod noise;
pub mod npmath;
pub mod npy;
pub mod sampler;
pub mod seam;
pub mod solid;
pub mod trisurf;
pub mod types;
#[cfg(feature = "zlib")]
pub mod zlib;

/// The C ABI version of jc3kern.dll. tools/re/native.py refuses a DLL with another one. Raise it when an export changes its signature.
pub const ABI: u32 = 6;

pub use error::KernelError;
pub use noise::Noise;
pub use npmath::{clip_np, max_np, min_np, np_sum, trunc_i64};
pub use sampler::{Base, Grid, HeightSampler};
pub use types::{ControlMesh, ControlQuad, ControlVertex, PatchContext, PatchId, QuadInfoRaw, QuadRecord, TerrainPrimitive, VertexRaw, VertexRef};
