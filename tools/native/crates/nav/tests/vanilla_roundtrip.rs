//! The tile writer rebuilds the vanilla tiles byte for byte (navmesh.py `selftest`, from Rust): `parse` then `build` of every file in
//! `extracted/navmesh_all` (1,366 tiles). Skips when the vanilla data is absent (a PC that did not run setup_vanilla.py).

use jc3_nav::tile::{build, parse, tile_uid};
use std::path::Path;

#[test]
fn the_writer_rebuilds_every_vanilla_tile() {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../../extracted/navmesh_all");
    let Ok(rd) = std::fs::read_dir(&dir) else {
        eprintln!("no vanilla tiles in {}: nothing compared", dir.display());
        return;
    };
    let mut files: Vec<_> = rd.filter_map(|e| Some(e.ok()?.path())).filter(|p| p.extension().is_some_and(|x| x == "navmeshc")).collect();
    files.sort();
    let (mut ok, mut bytes, mut uid_other) = (0usize, 0usize, Vec::new());
    for f in &files {
        let data = std::fs::read(f).unwrap();
        let t = parse(&data).unwrap_or_else(|e| panic!("{}: {e}", f.display()));
        let out = build(&t);
        if out != data {
            let first = out.iter().zip(&data).position(|(a, b)| a != b).unwrap_or(out.len().min(data.len()));
            panic!("{}: DIFFERS (len {} vs {}, first diff at {first:#x})", f.display(), out.len(), data.len());
        }
        let name = f.file_stem().unwrap().to_string_lossy().into_owned();
        let (x, z) = name.split_once('_').map(|(a, b)| (a.parse::<i32>().unwrap(), b.parse::<i32>().unwrap())).unwrap();
        if t.mesh.user_data != tile_uid(x, z) as u64 {
            uid_other.push(name);
        }
        ok += 1;
        bytes += data.len();
    }
    eprintln!("byte-identical: {ok} of {} tiles ({:.1} MB); uid is not the hash of the name: {uid_other:?}", files.len(), bytes as f64 / 1e6);
    assert_eq!(ok, files.len());
    assert!(uid_other.len() <= 11, "more than the 11 vanilla ship copies have another uid: {uid_other:?}");
}
