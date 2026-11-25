//! The texel kernel against the seam dumps of tools/native/parity/dump_texel.py (corpus patches of the 7 sets) and dump_texel_synth.py (every path the corpus rarely
//! takes), bit by bit: the class of every texel, and the width-of-MATS weights of every texel as float64 bit patterns. No Python and no DLL at test time.
//! A PC without the corpus has no dumps: the test says so and passes. `TEXEL_ONLY=europe_9` runs the cases whose file name holds the text.
//!
//! A case the kernel refuses (`KernelError::Refused`) is counted and named, not failed: Python builds that patch. The corpus and the synthetic cases hold none today.

use jc3_core::seam::assert_bits;
use jc3_core::KernelError;
use jc3_texel::kernel::Kernel;
use jc3_texel::seamio::{patch_cases, with_case, CaseRun, CtxCache};
use jc3_texel::CLASS_NAMES;
use std::collections::BTreeMap;

#[derive(Default)]
struct Report {
    patches: usize,
    texels: usize,
    refused: Vec<String>,
    kernel_s: f64,
    by_set: BTreeMap<String, (usize, usize)>,
}

fn dense_to_sparse(mem: &[f64], nm: usize) -> (Vec<u8>, Vec<u16>, Vec<f64>) {
    let (mut cnt, mut col, mut val) = (Vec::new(), Vec::new(), Vec::new());
    for row in mem.chunks(nm) {
        let mut c = 0u8;
        for (j, &v) in row.iter().enumerate() {
            if v.to_bits() != 0 {
                c += 1;
                col.push(j as u16);
                val.push(v);
            }
        }
        cnt.push(c);
    }
    (cnt, col, val)
}

/// Runs the kernel on a loaded case and compares it with the reference's answer. Returns the kernel's seconds.
fn compare(what: &str, r: &CaseRun) -> Result<f64, KernelError> {
    let (total, nm, soft) = (r.total, r.nm, r.soft);
    let mut k = Kernel::new();
    let mut cls = vec![0u8; total];
    let mut mem = vec![0.0f64; if soft { total * nm } else { 0 }];
    let t0 = std::time::Instant::now();
    k.texel_classes(r.tables, r.patch, r.blocks, &mut cls, &mut mem)?;
    let secs = t0.elapsed().as_secs_f64();
    let c = r.case;
    let want_cls = c.array::<u8>("cls").data;
    let block_of = |i: usize| r.blocks.iter().position(|b| b.off + b.x.len() > i).unwrap();
    if cls != want_cls {
        let i = cls.iter().zip(&want_cls).position(|(a, b)| a != b).unwrap();
        panic!(
            "{what}: {} of {total} classes differ, first texel {i} (block {}): got {}, want {}",
            cls.iter().zip(&want_cls).filter(|(a, b)| a != b).count(),
            block_of(i),
            CLASS_NAMES[cls[i] as usize],
            CLASS_NAMES[want_cls[i] as usize]
        );
    }
    if soft {
        let (wc, wcol, wv) = (c.array::<u8>("mem_cnt").data, c.array::<u16>("mem_col").data, c.array::<f64>("mem_val").data);
        let mats = c.array::<i64>("mats").data;
        let mut want = vec![0.0f64; total * nm];
        let mut p = 0;
        for (i, &cnt) in wc.iter().enumerate() {
            for _ in 0..cnt {
                want[i * nm + wcol[p] as usize] = wv[p];
                p += 1;
            }
        }
        if let Some(j) = mem.iter().zip(&want).position(|(a, b)| a.to_bits() != b.to_bits()) {
            let (i, col) = (j / nm, j % nm);
            let bad = mem.iter().zip(&want).filter(|(a, b)| a.to_bits() != b.to_bits()).count();
            panic!(
                "{what}: {bad} of {} weights differ, first texel {i} (block {}, class {}) material column {col} (id {}): got {:e} ({:#x}), want {:e} ({:#x})",
                mem.len(),
                block_of(i),
                CLASS_NAMES[cls[i] as usize],
                mats[col],
                mem[j],
                mem[j].to_bits(),
                want[j],
                want[j].to_bits()
            );
        }
        let (cnt, col, val) = dense_to_sparse(&mem, nm);
        assert_eq!(cnt, wc, "{what}: sparse counts");
        assert_eq!(col, wcol, "{what}: sparse columns");
        assert_bits(&format!("{what}: weights"), &val, &wv);
    }
    Ok(secs)
}

#[test]
fn texel_kernel_is_bit_equal() {
    let files = patch_cases();
    if files.is_empty() {
        eprintln!("no seam dumps: run tools/native/parity/dump_texel.py (nothing compared)");
        return;
    }
    let only = std::env::var("TEXEL_ONLY").ok();
    let mut cache = CtxCache::new();
    let mut rep = Report::default();
    for f in &files {
        if only.as_deref().is_some_and(|o| !f.to_string_lossy().contains(o)) {
            continue;
        }
        let what = f.file_name().unwrap().to_string_lossy().to_string();
        match with_case(f, &mut cache, |r| compare(&what, r).map(|s| (s, r.total))) {
            Ok(Ok((s, total))) => {
                rep.kernel_s += s;
                rep.patches += 1;
                rep.texels += total;
                let e = rep.by_set.entry(what.split('_').next().unwrap_or("").to_string()).or_default();
                e.0 += 1;
                e.1 += total;
            }
            Ok(Err(KernelError::Refused(m))) | Err(KernelError::Refused(m)) => rep.refused.push(format!("{what}: {m}")),
            Ok(Err(e)) | Err(e) => panic!("{what}: {e}"),
        }
    }
    eprintln!(
        "{} patch cases, {} texels bit-equal; kernel {:.3} s ({:.2} us per texel, one thread)",
        rep.patches,
        rep.texels,
        rep.kernel_s,
        rep.kernel_s / rep.texels.max(1) as f64 * 1e6
    );
    for (s, (p, t)) in &rep.by_set {
        eprintln!("  {s}: {p} cases, {t} texels");
    }
    for r in &rep.refused {
        eprintln!("  refused: {r}");
    }
}
