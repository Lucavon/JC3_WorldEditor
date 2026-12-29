//! The H sampler: `terrain_gen.HeightmapIsland.__call__` with `_uv`, `_bilinear`, `seabed` and `smoothstep`, its sculpt layer (`terrain_sculpt.Deltas`), and the procedural
//! `Island`, point by point. The caller refuses the rest and leaves it to Python: `terrain_carve.CliffField` and the other wrappers.

use crate::crt::{atan2, cos, exp, hypot, pow, sin, tanh};
use crate::fold::FoldLayer;
use crate::solid::{Ground, Solid};
use crate::noise::Noise;
use crate::npmath::{clip_np, max_np, min_np, trunc_i64};

pub const HF_SIZE: usize = 512;

/// The heightmap, world Y. Row 0 of the sampler is the south edge (Z min) in both forms.
#[derive(Clone, Copy)]
pub enum Grid<'a> {
    /// `HeightmapIsland.hm` of a file small enough to load: float64, row 0 = south, SEA already added.
    F64 { data: &'a [f64], rows: usize, cols: usize },
    /// `hm_window.Flipped` of a mapped file: float32 in file order (file row 0 = north, the last row here), `sea` added on read in float64.
    F32Flipped { data: &'a [f32], rows: usize, cols: usize, sea: f64 },
    /// The procedural `Island`: no grid.
    Island(Island<'a>),
}

/// `terrain_gen.Island`: the extent and the seabed are the sampler's.
#[derive(Clone, Copy)]
pub struct Island<'a> {
    pub noise: Noise<'a>,
    pub cx: f64,
    pub cz: f64,
    pub radius: f64,
    pub peak: f64,
    pub sea: f64,
    /// `spike`, `spike_sigma`, `spike_at`: the test needle on the summit (`spike` 0: none).
    pub spike: f64,
    pub spike_sigma: f64,
    pub spike_x: f64,
    pub spike_z: f64,
}

impl Grid<'_> {
    #[inline(always)]
    pub fn shape(&self) -> (usize, usize) {
        match *self {
            Grid::F64 { rows, cols, .. } | Grid::F32Flipped { rows, cols, .. } => (rows, cols),
            Grid::Island(_) => (0, 0),
        }
    }

    #[inline(always)]
    fn at(&self, j: usize, i: usize) -> f64 {
        match *self {
            Grid::F64 { data, cols, .. } => data[j * cols + i],
            Grid::F32Flipped { data, rows, cols, sea } => data[(rows - 1 - j) * cols + i] as f64 + sea,
            Grid::Island(_) => unreachable!("the procedural island has no grid"),
        }
    }

    /// `HeightmapIsland._bilinear`. A NaN coordinate gives a negative index there (IndexError): here a panic, which the ABI turns into an error code.
    #[inline(always)]
    fn bilinear(&self, u: f64, v: f64) -> f64 {
        let (rows, cols) = self.shape();
        let i0 = min_np(trunc_i64(u.floor()), cols as i64 - 2);
        let j0 = min_np(trunc_i64(v.floor()), rows as i64 - 2);
        assert!(i0 >= 0 && j0 >= 0, "H: a NaN coordinate");
        let (fu, fv) = (u - i0 as f64, v - j0 as f64);
        let (i0, j0) = (i0 as usize, j0 as usize);
        (self.at(j0, i0) * (1.0 - fu) + self.at(j0, i0 + 1) * fu) * (1.0 - fv) + (self.at(j0 + 1, i0) * (1.0 - fu) + self.at(j0 + 1, i0 + 1) * fu) * fv
    }
}

/// `terrain_sculpt.Deltas` + `apply`: bilinear delta at the 2 m nodes of 256 x 256 float32 tiles, the result clamped to the world's height range.
#[derive(Clone, Copy)]
pub struct Sculpt<'a> {
    /// `n * 256 * 256` float32.
    pub stack: &'a [f32],
    /// `[tile row j, tile column i]` -> slice of `stack`, -1 none; `rows * cols` int32.
    pub index: &'a [i32],
    pub rows: i64,
    pub cols: i64,
    pub x0: f64,
    pub z0: f64,
    /// `sea + LIMITS[0]`, `sea + LIMITS[1]`.
    pub lo: f64,
    pub hi: f64,
}

const SCULPT_TILE: i64 = 256;
const SCULPT_STEP: f64 = 2.0;

impl Sculpt<'_> {
    /// `Deltas.nodes`: the sample at global node (gi, gj); 0.0 where no tile.
    #[inline(always)]
    fn node(&self, gi: i64, gj: i64) -> f64 {
        let (ti, tj) = (gi.div_euclid(SCULPT_TILE), gj.div_euclid(SCULPT_TILE));
        if ti < 0 || tj < 0 || ti >= self.cols || tj >= self.rows {
            return 0.0;
        }
        let n = self.index[(tj * self.cols + ti) as usize];
        if n < 0 {
            return 0.0;
        }
        self.stack[(n as usize * 256 + (gj - tj * SCULPT_TILE) as usize) * 256 + (gi - ti * SCULPT_TILE) as usize] as f64
    }

    #[inline(always)]
    fn delta(&self, x: f64, z: f64) -> f64 {
        let (u, v) = ((x - self.x0) / SCULPT_STEP, (z - self.z0) / SCULPT_STEP);
        let (i0, j0) = (trunc_i64(u.floor()), trunc_i64(v.floor()));
        let (fu, fv) = (u - i0 as f64, v - j0 as f64);
        (self.node(i0, j0) * (1.0 - fu) + self.node(i0 + 1, j0) * fu) * (1.0 - fv) + (self.node(i0, j0 + 1) * (1.0 - fu) + self.node(i0 + 1, j0 + 1) * fu) * fv
    }
}

/// `base`: where `HeightmapIsland.seabed` reads the old ground.
#[derive(Clone, Copy)]
pub enum Base<'a> {
    /// The vanilla 64 m heightfield only.
    Seabed,
    /// The same old ground, under a heightmap with a sculpt layer (only the readers of a source have one; a baked `.npy` holds it).
    Sculpted(Sculpt<'a>),
    /// `base "vanilla"`: the decoded vanilla grid inside the extent (float64, row 0 = south, world Y).
    Vanilla { grid: &'a [f64], rows: usize, cols: usize },
}

#[derive(Clone, Copy)]
pub struct HeightSampler<'a> {
    pub grid: Grid<'a>,
    /// `Island.x0, z0, w, d`: the extent in world metres.
    pub x0: f64,
    pub z0: f64,
    pub w: f64,
    pub d: f64,
    pub fade: f64,
    pub lowers: bool,
    pub base: Base<'a>,
    /// `Island.hf`: the 512 x 512 vanilla heightfield, float32, row = Z with row 0 south.
    pub hf: &'a [f32],
    /// `worldlayout.VANILLA_MAPS[0], [1]`.
    pub maps_x: f64,
    pub maps_z: f64,
    /// The folds of a `terrain_carve.CliffField`: `height` is then the column top, `base_height` the ground under it.
    pub folds: Option<&'a FoldLayer<'a>>,
    /// S3D: a sculpted solid (`solid::Solid`): `height` is then its column top where it changed anything, `base_height` the ground under it.
    pub solid: Option<&'a dyn Solid>,
    /// Some(world, f): this sampler is `world` read 1 : f ([`HeightSampler::shrunk`]); every other field but `solid` is unused.
    pub view: Option<(&'a HeightSampler<'a>, f64)>,
}

impl Ground for HeightSampler<'_> {
    #[inline]
    fn ground(&self, x: f64, z: f64) -> f64 {
        self.base_height(x, z)
    }
}

/// `terrain_gen.smoothstep`.
#[inline(always)]
pub fn smoothstep(e0: f64, e1: f64, x: f64) -> f64 {
    let t = clip_np((x - e0) / (e1 - e0), 0.0, 1.0);
    t * t * (3.0 - 2.0 * t)
}

impl<'a> HeightSampler<'a> {
    /// The same world 1 : `f` (a power of two, so no value is rounded): the height at (x, z) is the world's at (x f, z f) over `f`. The folds' column top is part
    /// of its ground (what the far LODs' grids draw of a cliff). `solid`: the world's, shrunk by the same (`solid::Shrunk`).
    pub fn shrunk<'b>(&'b self, f: f64, solid: Option<&'b dyn Solid>) -> HeightSampler<'b>
    where
        'a: 'b,
    {
        HeightSampler { folds: None, solid, view: Some((self, f)), ..*self }
    }
}

impl HeightSampler<'_> {
    /// `HeightmapIsland._uv`.
    #[inline(always)]
    fn uv(&self, rows: usize, cols: usize, x: f64, z: f64) -> (f64, f64) {
        let (c1, r1) = ((cols - 1) as f64, (rows - 1) as f64);
        (clip_np((x - self.x0) / self.w * c1, 0.0, c1), clip_np((z - self.z0) / self.d * r1, 0.0, r1))
    }

    /// `Island.seabed`: the vanilla heightfield, whatever the world.
    #[inline(always)]
    fn vanilla_bed(&self, x: f64, z: f64) -> f64 {
        let u = clip_np((x - self.maps_x) / 64.0 - 0.5, 0.0, 511.0);
        let v = clip_np((z - self.maps_z) / 64.0 - 0.5, 0.0, 511.0);
        let i0 = min_np(trunc_i64(u.floor()), 510);
        let j0 = min_np(trunc_i64(v.floor()), 510);
        assert!(i0 >= 0 && j0 >= 0, "H: a NaN coordinate");
        let (fu, fv) = (u - i0 as f64, v - j0 as f64);
        let (i0, j0) = (i0 as usize, j0 as usize);
        let h = |j: usize, i: usize| self.hf[j * HF_SIZE + i] as f64;
        (h(j0, i0) * (1.0 - fu) + h(j0, i0 + 1) * fu) * (1.0 - fv) + (h(j0 + 1, i0) * (1.0 - fu) + h(j0 + 1, i0 + 1) * fu) * fv
    }

    /// `HeightmapIsland.seabed`.
    #[inline(always)]
    pub fn seabed(&self, x: f64, z: f64) -> f64 {
        if let Some((h, f)) = self.view {
            return h.seabed_far(x * f, z * f) / f;
        }
        match self.base {
            Base::Seabed | Base::Sculpted(_) => self.vanilla_bed(x, z),
            Base::Vanilla { grid, rows, cols } => {
                if x >= self.x0 && x <= self.x0 + self.w && z >= self.z0 && z <= self.z0 + self.d {
                    let (u, v) = self.uv(rows, cols, x, z);
                    Grid::F64 { data: grid, rows, cols }.bilinear(u, v)
                } else {
                    self.vanilla_bed(x, z)
                }
            }
        }
    }

    /// What a shrunk view asks its world (out of line: the views are the rare case).
    #[inline(never)]
    fn seabed_far(&self, x: f64, z: f64) -> f64 {
        self.seabed(x, z)
    }

    #[inline(never)]
    fn sheet_far(&self, x: f64, z: f64) -> f64 {
        self.sheet_height(x, z)
    }

    /// `Island.__call__`.
    fn island_height(&self, p: &Island<'_>, x: f64, z: f64) -> f64 {
        let n = &p.noise;
        let (dx, dz) = (x - p.cx, z - p.cz);
        let r = hypot(dx, dz);
        let ang = atan2(dz, dx);
        let coast = p.radius * (1.0 + 0.28 * n.fbm(2.0 + 1.3 * cos(ang), 5.0 + 1.3 * sin(ang), 4, 2.0, 0.5) + 0.10 * n.fbm(dx / 500.0 + 40.0, dz / 500.0 + 40.0, 3, 2.0, 0.5));
        let d = coast - r;
        let beach = 3.0 * tanh(d / 50.0);
        let massif = 0.65 + 0.7 * (n.fbm(dx / 900.0 + 10.0, dz / 900.0 + 3.0, 4, 2.0, 0.5) * 0.5 + 0.5);
        let mountain = p.peak * massif * pow(smoothstep(0.0, coast * 0.85, d), 1.4);
        let ridges = 1.0 - n.fbm(dx / 420.0 + 7.0, dz / 420.0 - 9.0, 5, 2.0, 0.5).abs();
        let detail = 55.0 * (ridges - 0.6) * smoothstep(150.0, 700.0, d) + 6.0 * n.fbm(dx / 90.0, dz / 90.0, 4, 2.0, 0.5) * smoothstep(20.0, 200.0, d) + 0.6 * n.fbm(dx / 25.0, dz / 25.0, 3, 2.0, 0.5);
        let dropoff = -0.4 * max_np(0.0, -d - 80.0) - 0.04 * min_np(max_np(0.0, -d), 80.0);
        let y = p.sea + beach + mountain + detail + dropoff;
        let bed = self.vanilla_bed(x, z);
        let y = max_np(y, bed);
        let edge = min_np(min_np(min_np(x - self.x0, self.x0 + self.w - x), z - self.z0), self.z0 + self.w - z);
        let w = smoothstep(0.0, 250.0, edge);
        let y = bed + (y - bed) * w;
        if p.spike != 0.0 {
            let (a, b) = (x - p.spike_x, z - p.spike_z);
            return y + p.spike * exp(-(a * a + b * b) / (2.0 * (p.spike_sigma * p.spike_sigma)));
        }
        y
    }

    /// The generator's H: `CliffField.__call__` where the layer has folds, else the ground.
    #[inline(always)]
    pub fn height(&self, x: f64, z: f64) -> f64 {
        let y = self.sheet_height(x, z);
        match self.solid {
            Some(s) => crate::solid::column_top(s, self, y, x, z),
            None => y,
        }
    }

    /// H without a 3D sculpt: the folds' column top over the ground (the navmesh's ground: it meets the sculpt itself, `jc3_nav::floors`).
    #[inline(always)]
    pub fn sheet_height(&self, x: f64, z: f64) -> f64 {
        let y = self.base_height(x, z);
        match self.folds {
            Some(f) => f.column_top(y, x, z),
            None => y,
        }
    }

    /// `HeightmapIsland.__call__` (`Island.__call__` for the procedural island): the ground without the folds.
    #[inline(always)]
    pub fn base_height(&self, x: f64, z: f64) -> f64 {
        if let Some((h, f)) = self.view {
            return h.sheet_far(x * f, z * f) / f;
        }
        if let Grid::Island(ref p) = self.grid {
            return self.island_height(p, x, z);
        }
        let (rows, cols) = self.grid.shape();
        let (u, v) = self.uv(rows, cols, x, z);
        let mut y = self.grid.bilinear(u, v);
        if matches!(self.base, Base::Vanilla { .. }) {
            return y;
        }
        if let Base::Sculpted(ref s) = self.base {
            y = clip_np(y + s.delta(x, z), s.lo, s.hi);
        }
        if self.lowers && self.fade == 0.0 {
            return y;
        }
        let bed = self.seabed(x, z);
        let y = if self.lowers { y } else { max_np(y, bed) };
        if self.fade == 0.0 {
            return y;
        }
        let edge = min_np(min_np(min_np(x - self.x0, self.x0 + self.w - x), z - self.z0), self.z0 + self.d - z);
        bed + (y - bed) * smoothstep(0.0, self.fade, edge)
    }

    /// Many points. The result of each point depends on that point alone, so batches of any size agree.
    pub fn heights(&self, x: &[f64], z: &[f64], out: &mut [f64]) {
        assert!(x.len() == z.len() && x.len() == out.len(), "H: arrays of different lengths");
        for ((o, &x), &z) in out.iter_mut().zip(x).zip(z) {
            *o = self.height(x, z);
        }
    }
}
