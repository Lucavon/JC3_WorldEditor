//! The guards of the two writers. A `raise SystemExit` in `write_mesh` / `build_patch` becomes a `Guard` with a stable numeric code; the wiring (RS-6) turns
//! any error into "Python builds this patch", and Python raises the real message, so the ladder (`MESH_GUARDS`) and the failure text stay Python's.

use jc3_core::KernelError;
use std::fmt;

/// One variant per way the writers refuse a patch. The numbers are the error codes of the C ABI and never change.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
#[repr(u8)]
pub enum Guard {
    /// `{nq} quads > 8192` (a MESH_GUARDS string).
    TooManyQuads = 1,
    /// `tile N (LOD 9 tiles are 3, 5, 9, 17)`.
    BadTile = 2,
    /// `a group mixes tile sizes`.
    MixedGroup = 3,
    /// `atlas WxH exceeds the vanilla limits` (write_mesh); in build_patch the atlas and the bucket count share one message, this guard too.
    AtlasLimit = 4,
    /// `texel spacing X m < 1.33 m`.
    TexelSpacing = 5,
    /// `needs sphere code N (> 15, the 4-bit maximum)`.
    SphereCodeMax = 6,
    /// `needs sphere code N (> top, vanilla's largest for that tile)`.
    SphereCodeVanilla = 7,
    /// `N buckets exceed the vanilla limit`.
    Buckets = 8,
    /// `assert 0 <= bx < 256 and 0 <= bz < 256 and 0 <= c[1] < 4096`: an AssertionError in Python.
    SphereCentre = 9,
    /// `assert len(vbuf) // 8 <= 65535 and len(cm.verts) + len(ext) <= 65535`.
    VertexLimit = 10,
    /// `X % of the sculpt texels more than 1 m off their surface`: the checker's rule (`jc3_core::solid::FAR_SHARE`), no guard of the Python writer.
    SolidShare = 11,
}

impl Guard {
    pub fn code(self) -> i32 {
        self as i32
    }

    /// The beginning of the Python message this guard stands for.
    pub fn python_text(self) -> &'static str {
        match self {
            Guard::TooManyQuads => "quads >",
            Guard::BadTile => "(LOD 9 tiles are 3, 5, 9, 17)",
            Guard::MixedGroup => "a group mixes tile sizes",
            Guard::AtlasLimit => "vanilla limits",
            Guard::TexelSpacing => "texel spacing",
            Guard::SphereCodeMax => "the 4-bit maximum",
            Guard::SphereCodeVanilla => "vanilla's largest",
            Guard::Buckets => "buckets exceed the vanilla limit",
            Guard::SphereCentre => "AssertionError: sphere centre",
            Guard::VertexLimit => "AssertionError: vertex count",
            Guard::SolidShare => "off their surface",
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub enum SurfaceError {
    /// A guard of the Python writer: it refuses this patch too.
    Guard(Guard, String),
    /// Something this kernel does not reproduce (a surface other than the height field, ...). Python builds the patch.
    Unsupported(String),
}

impl SurfaceError {
    pub fn guard(&self) -> Option<Guard> {
        match self {
            SurfaceError::Guard(g, _) => Some(*g),
            SurfaceError::Unsupported(_) => None,
        }
    }
}

impl fmt::Display for SurfaceError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            SurfaceError::Guard(g, m) => write!(f, "surface guard {} ({:?}): {m}", g.code(), g),
            SurfaceError::Unsupported(m) => write!(f, "surface: unsupported: {m}"),
        }
    }
}

impl std::error::Error for SurfaceError {}

impl From<SurfaceError> for KernelError {
    fn from(e: SurfaceError) -> KernelError {
        KernelError::Refused(e.to_string())
    }
}

pub(crate) fn guard<T>(g: Guard, msg: impl Into<String>) -> Result<T, SurfaceError> {
    Err(SurfaceError::Guard(g, msg.into()))
}
