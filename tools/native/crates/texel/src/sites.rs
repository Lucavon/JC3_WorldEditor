//! `terrain_sites.Sites`: building rectangles and shapes (`outside`, `clear`, `floor`, `surface`) and the road / rail corridors (`corridor_dist`, `edge`,
//! `road`). Pure per texel except `corridor_dist`, which tests only the segments near the call's box (so a texel's `d` beyond a corridor's reach depends on
//! the call); this port keeps that rule per block, exactly as Python does below 4,096 points. Above it Python bins the points into 128 m cells and the
//! results of `clear`, `floor` and `road` still agree because they saturate inside the reach (terrain_sites.py says so; `Sites::check` refuses a table
//! where they would not).

use crate::npx::{py_max, py_min};
use jc3_core::crt;
use jc3_core::npmath::{clip_np, max_np, min_np};
use jc3_core::sampler::smoothstep;
use jc3_core::KernelError;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Shape {
    Rect,
    Rounded,
    Ellipse,
    Hexagon,
}

#[derive(Clone, Debug)]
pub struct Site {
    pub x: f64,
    pub z: f64,
    /// `s.get("yaw", 0.0)`, degrees.
    pub yaw: f64,
    pub length: f64,
    pub width: f64,
    /// `s.get("clear", 20.0)`.
    pub clear: f64,
    pub shape: Shape,
    /// `s.get("corner", 0.25)` (rounded pads).
    pub corner: f64,
    /// `s.get("surface") == "asphalt"` / `"gravel"`.
    pub asphalt: bool,
    pub gravel: bool,
}

#[derive(Clone, Debug)]
pub struct Corridor {
    /// The closed centre line, `[x, z]` per point.
    pub points: Vec<[f64; 2]>,
    pub clear: f64,
    pub half: Option<f64>,
    pub road_half: Option<f64>,
    pub ramp: Option<f64>,
    /// `k.get("pad", True)`.
    pub pad: bool,
    /// `k.get("yard", True)`.
    pub yard: bool,
    /// `k.get("flat", ())`: ends of the line that nothing reaches past, `[x, z, dx, dz]` (the direction out of it).
    pub flat: Vec<[f64; 4]>,
}

/// `terrain_sites.FLAT_FALL`: metres of distance per metre past a flat end.
const FLAT_FALL: f64 = 4.0;

#[derive(Clone, Debug, Default)]
pub struct Sites {
    pub sites: Vec<Site>,
    pub corridors: Vec<Corridor>,
}

/// Which of `Sites.clear`'s two loops run: `part=None` (both), `"sites"`, `"yard_corridors"`.
#[derive(Clone, Copy, PartialEq)]
pub enum Part {
    Both,
    Sites,
    YardCorridors,
}

impl Sites {
    /// What the kernel can take. A corridor without `half` that wants a pad would raise a KeyError in Python: refused, and Python raises it.
    pub fn check(&self) -> Result<(), KernelError> {
        for (n, k) in self.corridors.iter().enumerate() {
            if k.points.is_empty() {
                return Err(KernelError::Refused(format!("corridor {n}: no points")));
            }
            if k.pad && k.half.is_none() {
                return Err(KernelError::Refused(format!("corridor {n}: a pad corridor without \"half\"")));
            }
        }
        Ok(())
    }

    /// True when every consumer of `corridor_dist` has saturated before `clear + 1`, the reach of its segment test: then the binned path Python takes above
    /// 4,096 points gives the same `clear`, `floor` and `road` as the per-block one. A table where it does not hold is refused for such blocks.
    pub fn saturates(&self) -> bool {
        self.corridors.iter().all(|k| {
            let reach = k.clear + 1.0 - 0.01;
            let ramp = k.ramp.map(|r| 0.5 * r);
            let floor_sat = k.half.map(|h| h + 0.5 + ramp.unwrap_or(0.5));
            let road_sat = k.road_half.map(|h| h + 0.25 + ramp.unwrap_or(0.25));
            floor_sat.is_none_or(|s| !k.pad || s <= reach) && road_sat.is_none_or(|s| s <= reach)
        })
    }

    /// `Sites.outside`: metres from the site's flat shape, 0 inside. `dx`, `dz` are from the site's centre.
    #[inline]
    pub fn outside(&self, s: &Site, x: f64, z: f64) -> f64 {
        let a = s.yaw * (std::f64::consts::PI / 180.0);
        let (ca, sa) = (crt::cos(a), crt::sin(a));
        let (dx, dz) = (x - s.x, z - s.z);
        let pu = dx * ca + dz * sa;
        let pv = -dx * sa + dz * ca;
        shape_outside_or_rect(s, pu, pv)
    }

    /// `Sites.outside` with the site's angle already turned into cos / sin (the same values, once per block).
    #[inline]
    pub fn outside_cs(&self, s: &Site, ca: f64, sa: f64, x: f64, z: f64) -> f64 {
        let (dx, dz) = (x - s.x, z - s.z);
        let pu = dx * ca + dz * sa;
        let pv = -dx * sa + dz * ca;
        shape_outside_or_rect(s, pu, pv)
    }
}

#[inline]
fn shape_outside_or_rect(s: &Site, pu: f64, pv: f64) -> f64 {
    match s.shape {
        Shape::Rect => {
            let u = pu.abs() - s.length / 2.0;
            let v = pv.abs() - s.width / 2.0;
            crt::hypot(max_np(u, 0.0), max_np(v, 0.0))
        }
        _ => shape_outside(s, pu, pv),
    }
}

/// `terrain_sites.shape_outside` (ST-6): "rounded", "ellipse", "hexagon".
fn shape_outside(s: &Site, pu: f64, pv: f64) -> f64 {
    let (hl, hw) = (s.length / 2.0, s.width / 2.0);
    let d = match s.shape {
        Shape::Rounded => {
            let r = py_min(py_max(s.corner, 0.0), 1.0) * py_min(hl, hw);
            let qx = pu.abs() - hl + r;
            let qy = pv.abs() - hw + r;
            crt::hypot(max_np(qx, 0.0), max_np(qy, 0.0)) + min_np(max_np(qx, qy), 0.0) - r
        }
        Shape::Ellipse => {
            let k0 = crt::hypot(pu / hl, pv / hw);
            let k1 = crt::hypot(pu / (hl * hl), pv / (hw * hw));
            if k1 < 1e-9 {
                -py_min(hl, hw)
            } else {
                k0 * (k0 - 1.0) / max_np(k1, 1e-9)
            }
        }
        Shape::Hexagon => {
            let an = std::f64::consts::PI / 6.0;
            let ang = crate::npx::mod_pos(crt::atan2(pv / hw, pu / hl) + an, 2.0 * an) - an;
            (crt::hypot(pu / hl, pv / hw) * crt::cos(ang) - crt::cos(an)) * py_min(hl, hw)
        }
        Shape::Rect => unreachable!(),
    };
    max_np(d, 0.0)
}

/// `terrain_sites.edge`: 1 inside, 0 outside a corridor edge at `centre` m. A corridor with a "ramp" gets a linear one, else the soft smoothstep.
#[inline]
pub fn edge(ramp: Option<f64>, centre: f64, soft: f64, d: f64) -> f64 {
    match ramp {
        Some(r) => clip_np(0.5 - (d - centre) / r, 0.0, 1.0),
        None => 1.0 - smoothstep(centre - soft, centre + soft, d),
    }
}

/// The box of segment `i` of a corridor (to the next point of the closed line), widened by `clear + 1`: `[lo x, lo z, hi x, hi z]`.
#[inline]
fn segment_box(k: &Corridor, i: usize) -> [f64; 4] {
    let r = k.clear + 1.0 + 0.0;
    let n = k.points.len();
    let (a, b) = (k.points[i], k.points[(i + 1) % n]);
    [min_np(a[0], b[0]) - r, min_np(a[1], b[1]) - r, max_np(a[0], b[0]) + r, max_np(a[1], b[1]) + r]
}

/// `Sites.corridor_dist`'s `near` test for one segment (`margin` 0): its widened box meets the box `[xmin, xmax] x [zmin, zmax]` of the call.
#[inline]
fn segment_near(k: &Corridor, i: usize, xmin: f64, xmax: f64, zmin: f64, zmax: f64) -> bool {
    let b = segment_box(k, i);
    b[2] >= xmin && b[0] <= xmax && b[3] >= zmin && b[1] <= zmax
}

// ---------------------------------------------------------------------------------------------------------------- which sites and segments a call can meet
//
// A call is one quad's texels (a few metres to a few hundred across); a run's table holds every building and every road of the world (Europe: 280 sites, 509 roads
// of 405,002 points). Testing each of them for each call made a LOD 9 patch of Europe cost 1.0 s where the same patch without the table costs 0.14 s. `SitePrep`
// sorts the sites and the segments into a grid of cells once per run, and a call only looks at the cells its box touches.
//
// Nothing a texel gets changes:
// * the segments of a corridor that are "near" a call are found by the same test as before (`segment_near`), on the candidates of the call's cells: a segment the test
//   accepts shares a point with the call's box, so it is in one of those cells;
// * a corridor with no near segment has the distance inf at every texel, and each of its uses then gives exactly +0.0, which `max_np` leaves out of a running maximum
//   that is never -0.0 (`1 - smoothstep`, `edge`). Such a corridor is left out of the loops, unless one of its numbers is one for which that is not proved (`cor_all`);
// * a site whose shape lies further from every texel of the call than its clearing (and than 1 m, the reach of `floor` and `surface`) gives exactly +0.0 in all three
//   as well. `site_reach` is a radius round the site's centre beyond which that holds, with 1 m to spare; a site with numbers it is not proved for is always kept.

/// Metres per cell at least (Python's own bin of `corridor_dist` above 4,096 points).
const CELL: f64 = 128.0;
/// Cells per axis at most: a world wider than `CELL * MAX_CELLS` gets larger cells.
const MAX_CELLS: f64 = 1024.0;
/// Numbers beyond this are not reasoned about (the item is then looked at by every call, as before).
const SANE: f64 = 1e9;
/// Cells one segment / one site is listed in at most; a wider one is looked at by every call instead (a clearing of kilometres must not cost a list entry per cell).
const SEG_CELLS: usize = 64;
const SITE_CELLS: usize = 4096;

fn span(r: (usize, usize, usize, usize)) -> usize {
    (r.1 - r.0 + 1) * (r.3 - r.2 + 1)
}

fn sane(v: f64) -> bool {
    v.is_finite() && v.abs() < SANE
}

/// The radius round a site's centre beyond which `outside` is at least `max(clear, 1) + 1` m, so `clear`, `floor` and `surface` are exactly 0 there; None when
/// the site's numbers are outside what the bounds below are proved for.
fn site_reach(s: &Site) -> Option<f64> {
    if ![s.x, s.z, s.yaw, s.length, s.width, s.clear, s.corner].into_iter().all(sane) {
        return None;
    }
    let need = py_max(s.clear, 1.0) + 1.0;
    let (hl, hw) = (s.length / 2.0, s.width / 2.0);
    let (lo, hi) = (py_min(hl, hw), py_max(hl, hw));
    let r = match s.shape {
        // d >= |p| - |(hl, hw)|: the nearest point of the rectangle is no further from the centre than its corner
        Shape::Rect => (hl * hl + hw * hw).sqrt() + need,
        _ if !(lo >= 1e-3 && hi <= 1e4) => return None,
        // the rectangle's bound, less the corner radius (at most the short half side)
        Shape::Rounded => (hl * hl + hw * hw).sqrt() + lo + need,
        // d = (k0 - 1) (k0 / k1) with k0 >= |p| / hi and k0 / k1 >= lo
        Shape::Ellipse => hi * (need / lo + 1.0),
        // d = (k0 cos(ang) - cos 30) lo with cos(ang) >= cos 30 > 0.8 and k0 >= |p| / hi
        Shape::Hexagon => hi * (need / (0.8 * lo) + 1.1),
    };
    Some(r + 1.0)
}

/// Whether a corridor with no near segment may be left out of a call: every use of an infinite distance must give exactly +0.0.
fn corridor_cullable(k: &Corridor) -> bool {
    let opt = |v: Option<f64>| v.is_none_or(sane);
    sane(k.clear) && opt(k.half) && opt(k.road_half) && k.ramp.is_none_or(|r| sane(r) && r > 0.0)
}

#[derive(Clone, Debug, Default)]
struct Cells {
    x0: f64,
    z0: f64,
    cell: f64,
    nx: usize,
    nz: usize,
}

impl Cells {
    /// The cell range `[i0, i1] x [j0, j1]` of a finite box, cut to the grid; None when it lies outside.
    fn range(&self, lo_x: f64, lo_z: f64, hi_x: f64, hi_z: f64) -> Option<(usize, usize, usize, usize)> {
        if self.nx == 0 || self.nz == 0 {
            return None;
        }
        let f = |v: f64, o: f64| ((v - o) / self.cell).floor();
        let (i0, i1, j0, j1) = (f(lo_x, self.x0), f(hi_x, self.x0), f(lo_z, self.z0), f(hi_z, self.z0));
        if i1 < 0.0 || j1 < 0.0 || i0 >= self.nx as f64 || j0 >= self.nz as f64 {
            return None;
        }
        let cut = |v: f64, n: usize| if v < 0.0 { 0 } else { (v as usize).min(n - 1) };
        Some((cut(i0, self.nx), cut(i1, self.nx), cut(j0, self.nz), cut(j1, self.nz)))
    }
}

/// What is computed once for the sites of a run (`Tables::prepare`, or the worker's tables): see the note above.
#[derive(Clone, Debug, Default)]
pub struct SitePrep {
    /// cos and sin of each site's yaw.
    pub cs: Vec<(f64, f64)>,
    /// `Sites::saturates()`.
    pub saturates: bool,
    cells: Cells,
    /// Per cell (row-major), the `(corridor << 32) | segment` keys whose widened box touches it, ascending.
    seg_ptr: Vec<u32>,
    seg: Vec<u64>,
    /// Segments with an infinite box: candidates of every call.
    seg_all: Vec<u64>,
    /// Per cell, the sites whose reach touches it, ascending; and each site's reach box `[x0, z0, x1, z1]`.
    site_ptr: Vec<u32>,
    site: Vec<u32>,
    site_box: Vec<[f64; 4]>,
    /// Sites that every call looks at, and corridors that stay in the loops with no near segment.
    site_all: Vec<u32>,
    cor_all: Vec<u32>,
    n_sites: usize,
    n_corridors: usize,
}

impl SitePrep {
    pub fn new(st: &Sites) -> SitePrep {
        let cs = st
            .sites
            .iter()
            .map(|s| {
                let a = s.yaw * (std::f64::consts::PI / 180.0);
                (crt::cos(a), crt::sin(a))
            })
            .collect();
        let mut p = SitePrep { cs, saturates: st.saturates(), n_sites: st.sites.len(), n_corridors: st.corridors.len(), ..Default::default() };
        p.cor_all = st.corridors.iter().enumerate().filter(|(_, k)| !corridor_cullable(k)).map(|(i, _)| i as u32).collect();
        p.site_box = st.sites.iter().map(|s| site_reach(s).map_or([f64::NEG_INFINITY, f64::NEG_INFINITY, f64::INFINITY, f64::INFINITY], |r| [s.x - r, s.z - r, s.x + r, s.z + r])).collect();
        // the grid: over every finite box
        let finite = |b: &[f64; 4]| b.iter().all(|v| v.is_finite());
        let (mut x0, mut z0, mut x1, mut z1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        let mut grow = |b: &[f64; 4]| {
            x0 = x0.min(b[0]);
            z0 = z0.min(b[1]);
            x1 = x1.max(b[2]);
            z1 = z1.max(b[3]);
        };
        for b in p.site_box.iter().filter(|b| finite(b)) {
            grow(b);
        }
        for k in &st.corridors {
            for i in 0..k.points.len() {
                let b = segment_box(k, i);
                if finite(&b) {
                    grow(&b);
                }
            }
        }
        if x1 >= x0 && z1 >= z0 {
            let cell = CELL.max((x1 - x0).max(z1 - z0) / MAX_CELLS);
            let n = |a: f64, b: f64| ((b - a) / cell).floor() as usize + 1; // (at most MAX_CELLS + 1: the last cell holds the far edge)
            p.cells = Cells { x0, z0, cell, nx: n(x0, x1), nz: n(z0, z1) };
        }
        let ncell = p.cells.nx * p.cells.nz;
        // two passes each (count, fill); items go in ascending order, so every cell's list is ascending
        let mut count = vec![0u32; ncell + 1];
        let each_seg = |f: &mut dyn FnMut(u64, Option<(usize, usize, usize, usize)>, bool)| {
            for (ki, k) in st.corridors.iter().enumerate() {
                for i in 0..k.points.len() {
                    let b = segment_box(k, i);
                    if b.iter().any(|v| v.is_nan()) {
                        continue; // the test is false for every call
                    }
                    let key = (ki as u64) << 32 | i as u64;
                    match if finite(&b) { p.cells.range(b[0], b[1], b[2], b[3]) } else { None } {
                        Some(r) if span(r) <= SEG_CELLS => f(key, Some(r), false),
                        _ => f(key, None, true), // an infinite box, or one over too many cells to list it in each
                    }
                }
            }
        };
        each_seg(&mut |_, r, _| {
            if let Some((i0, i1, j0, j1)) = r {
                for j in j0..=j1 {
                    for i in i0..=i1 {
                        count[j * p.cells.nx + i + 1] += 1;
                    }
                }
            }
        });
        for c in 1..=ncell {
            count[c] += count[c - 1];
        }
        let mut seg = vec![0u64; count[ncell] as usize];
        let mut seg_all = Vec::new();
        let mut at = count.clone();
        each_seg(&mut |key, r, everywhere| {
            if everywhere {
                seg_all.push(key);
            } else if let Some((i0, i1, j0, j1)) = r {
                for j in j0..=j1 {
                    for i in i0..=i1 {
                        let c = j * p.cells.nx + i;
                        seg[at[c] as usize] = key;
                        at[c] += 1;
                    }
                }
            }
        });
        let mut scount = vec![0u32; ncell + 1];
        let mut site_all = Vec::new();
        let site_cells: Vec<Option<(usize, usize, usize, usize)>> =
            p.site_box.iter().map(|b| if finite(b) { p.cells.range(b[0], b[1], b[2], b[3]).filter(|&r| span(r) <= SITE_CELLS) } else { None }).collect();
        for (j, r) in site_cells.iter().enumerate() {
            match r {
                Some((i0, i1, j0, j1)) => {
                    for cj in *j0..=*j1 {
                        for ci in *i0..=*i1 {
                            scount[cj * p.cells.nx + ci + 1] += 1;
                        }
                    }
                }
                None => site_all.push(j as u32),
            }
        }
        for c in 1..=ncell {
            scount[c] += scount[c - 1];
        }
        let mut site = vec![0u32; scount[ncell] as usize];
        let mut sat = scount.clone();
        for (j, r) in site_cells.iter().enumerate() {
            if let Some((i0, i1, j0, j1)) = r {
                for cj in *j0..=*j1 {
                    for ci in *i0..=*i1 {
                        let c = cj * p.cells.nx + ci;
                        site[sat[c] as usize] = j as u32;
                        sat[c] += 1;
                    }
                }
            }
        }
        p.seg_ptr = count;
        p.seg = seg;
        p.seg_all = seg_all;
        p.site_ptr = scount;
        p.site = site;
        p.site_all = site_all;
        p
    }

    /// True when this was made for a table of these sizes (a `Tables` whose sites were replaced after `prepare` gets a new one).
    pub fn fits(&self, st: &Sites) -> bool {
        self.n_sites == st.sites.len() && self.n_corridors == st.corridors.len() && self.cs.len() == st.sites.len()
    }

    /// The sites a call with this box can meet, ascending.
    pub fn live_sites(&self, xmin: f64, xmax: f64, zmin: f64, zmax: f64, out: &mut Vec<u32>) {
        out.clear();
        if ![xmin, xmax, zmin, zmax].into_iter().all(f64::is_finite) {
            out.extend(0..self.n_sites as u32); // a box with NaN or inf: every site, as before
            return;
        }
        let meets = |s: u32| {
            let b = &self.site_box[s as usize];
            b[2] >= xmin && b[0] <= xmax && b[3] >= zmin && b[1] <= zmax
        };
        out.extend(self.site_all.iter().copied().filter(|&s| meets(s)));
        if let Some((i0, i1, j0, j1)) = self.cells.range(xmin, zmin, xmax, zmax) {
            for j in j0..=j1 {
                for i in i0..=i1 {
                    let c = j * self.cells.nx + i;
                    out.extend(self.site[self.site_ptr[c] as usize..self.site_ptr[c + 1] as usize].iter().copied().filter(|&s| meets(s)));
                }
            }
        }
        out.sort_unstable();
        out.dedup();
    }

    /// The corridors a call with this box keeps (`live`, ascending) and their near segments (`near[ptr[a]..ptr[a + 1]]` for the a-th of them, ascending: what
    /// `near_segments` gives for that corridor). `keys` is scratch.
    #[allow(clippy::too_many_arguments)]
    pub fn live_corridors(&self, st: &Sites, xmin: f64, xmax: f64, zmin: f64, zmax: f64, keys: &mut Vec<u64>, live: &mut Vec<u32>, ptr: &mut Vec<u32>, near: &mut Vec<u32>) {
        live.clear();
        ptr.clear();
        near.clear();
        keys.clear();
        let bx = [xmin, xmax, zmin, zmax];
        if bx.iter().any(|v| v.is_nan()) {
            // every comparison of the test is false: no segment is near, and only the corridors that are never left out remain
        } else if !bx.iter().all(|v| v.is_finite()) {
            for (ki, k) in st.corridors.iter().enumerate() {
                for i in 0..k.points.len() {
                    if segment_near(k, i, xmin, xmax, zmin, zmax) {
                        keys.push((ki as u64) << 32 | i as u64);
                    }
                }
            }
        } else {
            keys.extend_from_slice(&self.seg_all);
            if let Some((i0, i1, j0, j1)) = self.cells.range(xmin, zmin, xmax, zmax) {
                for j in j0..=j1 {
                    for i in i0..=i1 {
                        let c = j * self.cells.nx + i;
                        keys.extend_from_slice(&self.seg[self.seg_ptr[c] as usize..self.seg_ptr[c + 1] as usize]);
                    }
                }
            }
            keys.sort_unstable();
            keys.dedup();
            keys.retain(|&key| segment_near(&st.corridors[(key >> 32) as usize], (key & 0xffff_ffff) as usize, xmin, xmax, zmin, zmax));
        }
        // merge the corridors that have near segments with the ones that are never left out
        let (mut a, mut b) = (0usize, 0usize);
        ptr.push(0);
        while a < keys.len() || b < self.cor_all.len() {
            let ka = keys.get(a).map(|&k| (k >> 32) as u32);
            let kb = self.cor_all.get(b).copied();
            let k = match (ka, kb) {
                (Some(x), Some(y)) => x.min(y),
                (Some(x), None) => x,
                (None, Some(y)) => y,
                (None, None) => unreachable!(),
            };
            while a < keys.len() && (keys[a] >> 32) as u32 == k {
                near.push((keys[a] & 0xffff_ffff) as u32);
                a += 1;
            }
            if kb == Some(k) {
                b += 1;
            }
            live.push(k);
            ptr.push(near.len() as u32);
        }
    }
}

/// `Sites.corridor_dist` for one texel over the near segments (inf when none): the least distance to a segment of the closed centre line.
#[inline]
pub fn corridor_dist_at(k: &Corridor, near: &[u32], x: f64, z: f64) -> f64 {
    let n = k.points.len();
    let mut d = f64::INFINITY;
    for &i in near {
        let (a, b) = (k.points[i as usize], k.points[(i as usize + 1) % n]);
        let ab = [b[0] - a[0], b[1] - a[1]];
        let l2 = py_max(ab[0] * ab[0] + ab[1] * ab[1], 1e-9);
        let t = clip_np(((x - a[0]) * ab[0] + (z - a[1]) * ab[1]) / l2, 0.0, 1.0);
        d = min_np(d, crt::hypot(x - a[0] - t * ab[0], z - a[1] - t * ab[1]));
    }
    let line = d;
    for &[x0, z0, dx, dz] in &k.flat {
        let past = (x - x0) * dx + (z - z0) * dz;
        if past > 0.0 && crt::hypot(x - x0, z - z0) <= line + 1e-6 {
            d += FLAT_FALL * past;
        }
    }
    d
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The numbers of `test_follow_sculpt.test_flat_end` (terrain_sites.Sites.corridor_dist).
    #[test]
    fn flat_end() {
        let points = vec![[0.0, 0.0], [20.0, 0.0], [40.0, 0.0], [20.0, 0.0]];
        let k = Corridor { points, clear: 14.0, half: None, road_half: None, ramp: None, pad: false, yard: true, flat: vec![[40.0, 0.0, 1.0, 0.0]] };
        let d = |x, z| corridor_dist_at(&k, &[0, 1, 2, 3], x, z);
        assert_eq!([d(39.0, 6.0), d(43.0, 4.0), d(41.0, 0.0), d(-3.0, 4.0)], [6.0, 17.0, 5.0, 5.0]);
        assert_eq!(corridor_dist_at(&k, &[], 43.0, 4.0), f64::INFINITY);
    }
}
