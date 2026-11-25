//! What a kernel can answer besides a result. The C ABI turns these into a code plus a message, and Python builds the unit instead.

use std::fmt;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum KernelError {
    /// The kernel declines this input (a feature it has no port of, a mesher guard). Not a bug: Python builds this unit.
    Refused(String),
    /// Bad shapes or pointers across the ABI. A bug in the wrapper.
    BadInput(String),
    /// Reading an input failed.
    Io(String),
}

impl KernelError {
    /// The return code of the C ABI (0 is success, 1 a caught panic).
    pub fn code(&self) -> i32 {
        match self {
            KernelError::Refused(_) => 2,
            KernelError::BadInput(_) => 3,
            KernelError::Io(_) => 4,
        }
    }
}

impl fmt::Display for KernelError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            KernelError::Refused(m) => write!(f, "refused: {m}"),
            KernelError::BadInput(m) => write!(f, "bad input: {m}"),
            KernelError::Io(m) => write!(f, "io: {m}"),
        }
    }
}

impl std::error::Error for KernelError {}
