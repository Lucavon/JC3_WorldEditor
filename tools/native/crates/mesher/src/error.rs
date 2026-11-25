//! What the mesher refuses. A guard is a stable code; the wiring (RS-6) lets Python build the patch, and Python raises the real message.

use jc3_core::KernelError;
use std::fmt;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Guard {
    /// `len(leaves) > MAX_QUADS` after the greedy phase: `SystemExit("patch 9_px_pz: N quads > 8192 (GPU upload slot)")`. The only one of `MESH_GUARDS` the mesher
    /// has: `write_patch_ladder` catches it and builds the patch with the next rung.
    TooManyQuads = 1,
    /// `fine=` was given (a cliff fold is near the patch): the carve is Python's. The caller (`supports()`) returns this code; nothing here gets a `fine`.
    Fold = 2,
    /// `lod != 9`: `ValueError("adaptive mesh: LOD 9 only")`.
    NotLod9 = 3,
    /// `directions` is none of `vertical`, `slope`, `rim`: `ValueError`.
    BadDirections = 4,
    /// `uniform_mesh` with a grid below 1 (Python divides by zero) or one the raw vertices cannot hold.
    BadGrid = 5,
}

impl Guard {
    pub const ALL: [Guard; 5] = [Guard::TooManyQuads, Guard::Fold, Guard::NotLod9, Guard::BadDirections, Guard::BadGrid];

    pub fn code(self) -> i32 {
        self as i32
    }

    pub fn name(self) -> &'static str {
        match self {
            Guard::TooManyQuads => "TooManyQuads",
            Guard::Fold => "Fold",
            Guard::NotLod9 => "NotLod9",
            Guard::BadDirections => "BadDirections",
            Guard::BadGrid => "BadGrid",
        }
    }

    /// Does `terrain_gen.MESH_GUARDS` match the Python message, so that `write_patch_ladder` goes on to the next rung? Only `TooManyQuads` does.
    pub fn is_ladder_guard(self) -> bool {
        matches!(self, Guard::TooManyQuads)
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MesherError {
    pub guard: Guard,
    pub text: String,
}

impl MesherError {
    pub fn new(guard: Guard, text: impl Into<String>) -> MesherError {
        MesherError { guard, text: text.into() }
    }
}

impl fmt::Display for MesherError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "{} (code {}): {}", self.guard.name(), self.guard.code(), self.text)
    }
}

impl std::error::Error for MesherError {}

impl From<MesherError> for KernelError {
    fn from(e: MesherError) -> KernelError {
        KernelError::Refused(format!("mesher: {}", e))
    }
}
