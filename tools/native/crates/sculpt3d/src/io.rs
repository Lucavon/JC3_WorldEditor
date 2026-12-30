//! Project data of a sculpt layer (`layers/<layer>/sculpt3d/`, `docs/editor-project-format.md`):
//!
//! - `strokes.jsonl`: the op log, one stroke per line (`stroke_json`), replayed in order. The editor owns it (undo = drop the
//!   last line, redo = put it back).
//! - `bricks.bin`: a snapshot of the volume after the log, a cache: valid only for the same voxel size, ground key and log hash.

use crate::brush::{Brush, Dab, Falloff, Shape, Tool, FALLOFF_NAMES};
use crate::hash::fnv1a;
use crate::volume::{Brick, Delta, OptRegion, Volume};
use crate::B3;
use jc3_core::KernelError;
use serde_json::{json, Value};
use std::io::Read;

pub const STROKE_VERSION: i64 = 1;

/// One stroke as its op-log line (no newline). Keys are sorted (serde_json's map), numbers print as the shortest text that reads
/// back to the same f64, so a replay sees exactly the numbers the game used.
pub fn stroke_json(vs: f64, b: &Brush, dabs: &[Dab]) -> String {
    let dl: Vec<Value> = dabs
        .iter()
        .map(|d| {
            if d.d == [0.0; 3] {
                json!([d.p[0], d.p[1], d.p[2], d.n[0], d.n[1], d.n[2]])
            } else {
                json!([d.p[0], d.p[1], d.p[2], d.n[0], d.n[1], d.n[2], d.d[0], d.d[1], d.d[2]])
            }
        })
        .collect();
    let mut o = json!({
        "v": STROKE_VERSION,
        "vs": vs,
        "tool": b.tool.name(),
        "shape": if b.shape == Shape::Capsule { "capsule" } else { "sphere" },
        "falloff": FALLOFF_NAMES[b.falloff as usize],
        "r": b.radius,
        "s": b.strength,
        "hard": b.hardness,
        "dabs": dl,
    });
    let m = o.as_object_mut().unwrap();
    if b.param != 0.0 {
        m.insert("param".into(), json!(b.param));
    }
    if b.seed != 0 {
        m.insert("seed".into(), json!(b.seed));
    }
    if b.plane != [0.0; 4] {
        m.insert("plane".into(), json!(b.plane));
    }
    if b.flags != 0 {
        m.insert("flags".into(), json!(b.flags));
    }
    serde_json::to_string(&o).unwrap()
}

fn bad(m: impl Into<String>) -> KernelError {
    KernelError::BadInput(m.into())
}

/// Parse a stroke line: (voxel size it was drawn at, brush, dabs).
pub fn parse_stroke(line: &str) -> Result<(f64, Brush, Vec<Dab>), KernelError> {
    let v: Value = serde_json::from_str(line).map_err(|e| bad(format!("stroke json: {e}")))?;
    let o = v.as_object().ok_or_else(|| bad("stroke: not an object"))?;
    let num = |k: &str, def: f64| -> Result<f64, KernelError> {
        match o.get(k) {
            None => Ok(def),
            Some(x) => x.as_f64().ok_or_else(|| bad(format!("stroke: {k} is not a number"))),
        }
    };
    let ver = o.get("v").and_then(|x| x.as_i64()).unwrap_or(1);
    if ver > STROKE_VERSION {
        return Err(KernelError::Refused(format!("stroke version {ver} is newer than this kernel ({STROKE_VERSION})")));
    }
    let tool_s = o.get("tool").and_then(|x| x.as_str()).ok_or_else(|| bad("stroke: no tool"))?;
    let tool = Tool::from_name(tool_s).ok_or_else(|| bad(format!("stroke: unknown tool {tool_s:?}")))?;
    let shape = match o.get("shape").and_then(|x| x.as_str()).unwrap_or("capsule") {
        "sphere" => Shape::Sphere,
        "capsule" => Shape::Capsule,
        s => return Err(bad(format!("stroke: unknown shape {s:?}"))),
    };
    let fo = o.get("falloff").and_then(|x| x.as_str()).unwrap_or("smooth");
    let falloff = match FALLOFF_NAMES.iter().position(|&n| n == fo) {
        Some(0) => Falloff::Smooth,
        Some(1) => Falloff::Linear,
        Some(2) => Falloff::Sharp,
        Some(3) => Falloff::Constant,
        _ => return Err(bad(format!("stroke: unknown falloff {fo:?}"))),
    };
    let mut plane = [0.0; 4];
    if let Some(p) = o.get("plane") {
        let a = p.as_array().filter(|a| a.len() == 4).ok_or_else(|| bad("stroke: plane is [nx, ny, nz, w]"))?;
        for (i, x) in a.iter().enumerate() {
            plane[i] = x.as_f64().ok_or_else(|| bad("stroke: plane"))?;
        }
    }
    let brush = Brush {
        tool,
        shape,
        falloff,
        radius: num("r", 4.0)?,
        strength: num("s", 0.25)?,
        hardness: num("hard", 0.0)?,
        param: num("param", 0.0)?,
        seed: o.get("seed").and_then(|x| x.as_u64()).unwrap_or(0) as u32,
        plane,
        flags: o.get("flags").and_then(|x| x.as_u64()).unwrap_or(0) as u32,
    };
    let mut dabs = Vec::new();
    for d in o.get("dabs").and_then(|x| x.as_array()).ok_or_else(|| bad("stroke: no dabs"))? {
        let a = d.as_array().ok_or_else(|| bad("stroke: a dab is an array"))?;
        let f: Vec<f64> = a.iter().map(|x| x.as_f64().ok_or_else(|| bad("stroke: dab numbers"))).collect::<Result<_, _>>()?;
        let g = |i: usize| f.get(i).copied().unwrap_or(0.0);
        if !matches!(f.len(), 3 | 6 | 9) {
            return Err(bad("stroke: a dab has 3, 6 or 9 numbers"));
        }
        dabs.push(Dab { p: [g(0), g(1), g(2)], n: [g(3), g(4), g(5)], d: [g(6), g(7), g(8)] });
    }
    Ok((num("vs", 0.0)?, brush, dabs))
}

/// Apply one op-log line as a stroke. It is one step on the undo stack, also when it changes nothing (over another ground, say): the log's owner counts its lines.
/// A stroke drawn at another voxel size is refused: its bricks would differ.
pub fn apply_stroke(vol: &mut Volume, line: &str) -> Result<usize, KernelError> {
    let was = vol.pushed;
    let n = apply(vol, line)?;
    if vol.pushed == was {
        vol.push(Delta::default());
    }
    Ok(n)
}

fn apply(vol: &mut Volume, line: &str) -> Result<usize, KernelError> {
    if let Some(r) = crate::stamp::try_apply(vol, line) {
        return r; // S3D-X: a mesh stamp (Blender import into the terrain) is a record of its own, tool "stamp"
    }
    let (vs, brush, dabs) = parse_stroke(line)?;
    if vs != 0.0 && vs != vol.vs {
        return Err(KernelError::Refused(format!("stroke drawn at voxel size {vs}, this volume has {}", vol.vs)));
    }
    brush.check().map_err(KernelError::Refused)?;
    vol.begin_stroke(brush);
    let n = dabs.len();
    // a refused dab is skipped, as it was live (a log written by the kernel never holds one)
    let _ = vol.dabs(&dabs);
    vol.end_stroke();
    Ok(n)
}

/// The op log's hash as `bricks.bin` records it: FNV-1a over the non-empty lines, each trimmed and ended by '\n'.
pub fn log_hash(text: &str) -> (u64, u32) {
    let mut buf = Vec::with_capacity(text.len() + 1);
    let mut n = 0;
    for l in text.lines() {
        let l = l.trim();
        if l.is_empty() {
            continue;
        }
        buf.extend_from_slice(l.as_bytes());
        buf.push(b'\n');
        n += 1;
    }
    (fnv1a(&buf), n)
}

/// Replay a whole op log (text of `strokes.jsonl`). Returns the stroke count.
pub fn replay(vol: &mut Volume, text: &str) -> Result<u32, KernelError> {
    let lines = log_lines(text);
    for &(i, l) in &lines {
        apply_line(vol, i, l)?;
    }
    Ok(lines.len() as u32)
}

/// The strokes of an op log: (line number from 0, the trimmed line).
pub fn log_lines(text: &str) -> Vec<(usize, &str)> {
    let mut lines: Vec<(usize, &str)> = text.lines().map(str::trim).enumerate().filter(|(_, l)| !l.is_empty()).collect();
    // a last line without its newline that is not even JSON is a write cut off by a crash or power cut: ignored (the stroke in
    // flight is lost, nothing else). Any other bad line is an error, with the strokes before it applied.
    if !text.ends_with('\n') && lines.last().is_some_and(|&(i, l)| i + 1 == text.lines().count() && serde_json::from_str::<serde_json::Value>(l).is_err()) {
        lines.pop();
    }
    lines
}

/// `apply_stroke` for line `i` (from 0) of a log: an error names the line.
pub fn apply_line(vol: &mut Volume, i: usize, line: &str) -> Result<(), KernelError> {
    apply_stroke(vol, line).map(drop).map_err(|e| match e {
        KernelError::BadInput(m) => KernelError::BadInput(format!("line {}: {m}", i + 1)),
        KernelError::Refused(m) => KernelError::Refused(format!("line {}: {m}", i + 1)),
        o => o,
    })
}

const MAGIC: &[u8; 4] = b"S3DB";
const VERSION: u32 = 1;

/// `bricks.bin`: header (little endian) "S3DB", u32 version, f64 voxel size, u64 ground key, u64 log hash, u32 log lines,
/// u32 bricks, u32 regions, u32 payload bytes; then the zlib payload: per brick (sorted by key) i32 bx, by, bz, u8 kind
/// (0 uniform + one i16, 1 dense + 512 i16, x fastest), then per optimize region 5 f64 (cx, cy, cz, r, tol).
pub fn snapshot(vol: &Volume, log: (u64, u32)) -> Vec<u8> {
    // (the log's own bricks: the roads' beds are not in it)
    let mut keys: Vec<&[i32; 3]> = vol.bricks.keys().filter(|k| vol.own(k).is_some()).collect();
    keys.sort();
    let mut p = Vec::with_capacity(keys.len() * 1040);
    for k in &keys {
        for c in k.iter() {
            p.extend_from_slice(&c.to_le_bytes());
        }
        match vol.own(k).expect("a stored brick") {
            Brick::Uniform(v) => {
                p.push(0);
                p.extend_from_slice(&v.to_le_bytes());
            }
            Brick::Dense(a) => {
                p.push(1);
                for v in a.iter() {
                    p.extend_from_slice(&v.to_le_bytes());
                }
            }
        }
    }
    for r in &vol.opt {
        for v in [r.c[0], r.c[1], r.c[2], r.r, r.tol] {
            p.extend_from_slice(&v.to_le_bytes());
        }
    }
    let mut z = Vec::new();
    jc3_core::zlib::compress(&p, 6, &mut z);
    let mut out = Vec::with_capacity(z.len() + 48);
    out.extend_from_slice(MAGIC);
    out.extend_from_slice(&VERSION.to_le_bytes());
    out.extend_from_slice(&vol.vs.to_le_bytes());
    out.extend_from_slice(&vol.ground_key.to_le_bytes());
    out.extend_from_slice(&log.0.to_le_bytes());
    out.extend_from_slice(&log.1.to_le_bytes());
    out.extend_from_slice(&(keys.len() as u32).to_le_bytes());
    out.extend_from_slice(&(vol.opt.len() as u32).to_le_bytes());
    out.extend_from_slice(&(z.len() as u32).to_le_bytes());
    out.extend_from_slice(&z);
    out
}

/// The header of a snapshot: (voxel size, ground key, log hash, log lines).
pub fn snapshot_header(b: &[u8]) -> Result<(f64, u64, u64, u32), KernelError> {
    if b.len() < 48 || &b[0..4] != MAGIC {
        return Err(KernelError::Io("bricks.bin: not a snapshot".into()));
    }
    let u32_at = |o: usize| u32::from_le_bytes(b[o..o + 4].try_into().unwrap());
    let u64_at = |o: usize| u64::from_le_bytes(b[o..o + 8].try_into().unwrap());
    if u32_at(4) != VERSION {
        return Err(KernelError::Refused(format!("bricks.bin version {}", u32_at(4))));
    }
    Ok((f64::from_le_bytes(b[8..16].try_into().unwrap()), u64_at(16), u64_at(24), u32_at(32)))
}

/// Load a snapshot into an empty volume (bricks + regions; the undo history is cleared). Refused when the voxel size, the
/// ground key or (if `expect_log` is given) the log hash differs: then replay the log instead.
pub fn load_snapshot(vol: &mut Volume, b: &[u8], expect_log: Option<(u64, u32)>) -> Result<(), KernelError> {
    let (vs, gk, lh, ln) = snapshot_header(b)?;
    if vs != vol.vs {
        return Err(KernelError::Refused(format!("bricks.bin has voxel size {vs}, the volume {}", vol.vs)));
    }
    if gk != vol.ground_key {
        return Err(KernelError::Refused("bricks.bin was made over another ground".into()));
    }
    if let Some((h, n)) = expect_log {
        if h != lh || n != ln {
            return Err(KernelError::Refused("bricks.bin does not match strokes.jsonl".into()));
        }
    }
    let u32_at = |o: usize| u32::from_le_bytes(b[o..o + 4].try_into().unwrap());
    let (nb, nr, zl) = (u32_at(36) as usize, u32_at(40) as usize, u32_at(44) as usize);
    if b.len() < 48 + zl {
        return Err(KernelError::Io("bricks.bin: truncated".into()));
    }
    let mut p = Vec::new();
    flate2::read::ZlibDecoder::new(&b[48..48 + zl]).read_to_end(&mut p).map_err(|e| KernelError::Io(format!("bricks.bin: {e}")))?;
    let mut o = 0usize;
    let mut take = |n: usize| -> Result<&[u8], KernelError> {
        if o + n > p.len() {
            return Err(KernelError::Io("bricks.bin: payload truncated".into()));
        }
        o += n;
        Ok(&p[o - n..o])
    };
    vol.clear();
    let mut bricks = Vec::with_capacity(nb);
    for _ in 0..nb {
        let h = take(13)?;
        let k = [i32::from_le_bytes(h[0..4].try_into().unwrap()), i32::from_le_bytes(h[4..8].try_into().unwrap()), i32::from_le_bytes(h[8..12].try_into().unwrap())];
        let brick = match h[12] {
            0 => Brick::Uniform(i16::from_le_bytes(take(2)?.try_into().unwrap())),
            1 => {
                let d = take(2 * B3)?;
                let mut a = Box::new([0i16; B3]);
                for (i, v) in a.iter_mut().enumerate() {
                    *v = i16::from_le_bytes([d[2 * i], d[2 * i + 1]]);
                }
                Brick::Dense(a)
            }
            k => return Err(KernelError::Io(format!("bricks.bin: brick kind {k}"))),
        };
        bricks.push((k, Some(brick)));
    }
    vol.put_raw(bricks);
    for _ in 0..nr {
        let d = take(40)?;
        let f = |i: usize| f64::from_le_bytes(d[i * 8..i * 8 + 8].try_into().unwrap());
        vol.opt.push(OptRegion { c: [f(0), f(1), f(2)], r: f(3), tol: f(4) });
        let r = vol.opt.last().copied().unwrap();
        vol.dirty_box([r.c[0] - r.r, 0.0, r.c[2] - r.r], [r.c[0] + r.r, 0.0, r.c[2] + r.r]);
    }
    Ok(())
}
