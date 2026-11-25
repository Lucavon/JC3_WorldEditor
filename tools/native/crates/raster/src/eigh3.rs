//! The dominant eigenvector of a symmetric 3 x 3, the way `np.linalg.eigh(cov)[1][:, :, -1]` gets it for BC1.
//!
//! numpy computes `eigh` of a float32 stack in FLOAT64 (its linalg works in double for single input and casts the result to float32; measured: float64 `eigh` rounded to float32
//! equals numpy's float32 `eigh` on every matrix tried). In LAPACK that is `dsyevd` with `UPLO = 'L'`, which for n = 3 runs `dsytd2` (Householder reduction to tridiagonal),
//! `dstedc` -> `dsteqr` (implicit QL / QR with Givens rotations, 2 x 2 blocks by `dlaev2`) and `dormtr` -> `dorm2r`. This is that path for n = 3 in the reference BLAS operation
//! order. OpenBLAS's BLAS kernels differ from the reference in the last bit of a float64, which the rounding to float32 hides; what has to match is the STRUCTURE (which
//! eigenvalue ends up last, and the vector it gets when eigenvalues coincide), and that is what a line-by-line port keeps. The sign of the vector is not used by BC1.

const EPS: f64 = f64::EPSILON * 0.5; // dlamch('E')
const SAFMIN: f64 = f64::MIN_POSITIVE; // dlamch('S')

#[inline]
fn sign(a: f64, b: f64) -> f64 {
    if b.is_sign_negative() {
        -a.abs()
    } else {
        a.abs()
    }
}

/// `dlapy2`.
fn lapy2(x: f64, y: f64) -> f64 {
    if x.is_nan() {
        return x;
    }
    if y.is_nan() {
        return y;
    }
    let (xa, ya) = (x.abs(), y.abs());
    let (w, z) = (xa.max(ya), xa.min(ya));
    if z == 0.0 || w > f64::MAX {
        w
    } else {
        w * (1.0 + (z / w) * (z / w)).sqrt()
    }
}

/// `dlartg` of LAPACK 3.10+: `(c, s, r)` with `[c s; -s c] [f; g] = [r; 0]`.
fn lartg(f: f64, g: f64) -> (f64, f64, f64) {
    let safmax = 1.0 / SAFMIN;
    let rtmin = SAFMIN.sqrt();
    let rtmax = (safmax / 2.0).sqrt();
    let (f1, g1) = (f.abs(), g.abs());
    if g == 0.0 {
        (1.0, 0.0, f)
    } else if f == 0.0 {
        (0.0, sign(1.0, g), g1)
    } else if f1 > rtmin && f1 < rtmax && g1 > rtmin && g1 < rtmax {
        let d = (f * f + g * g).sqrt();
        let c = f1 / d;
        let r = sign(d, f);
        (c, g / r, r)
    } else {
        let u = safmax.min(SAFMIN.max(f1).max(g1));
        let (fs, gs) = (f / u, g / u);
        let d = (fs * fs + gs * gs).sqrt();
        let c = fs.abs() / d;
        let r = sign(d, f);
        (c, gs / r, r * u)
    }
}

/// `dlaev2`: the eigensystem of [[a, b], [b, c]]: `(rt1, rt2, cs1, sn1)`, (cs1, sn1) the unit eigenvector of rt1.
fn laev2(a: f64, b: f64, c: f64) -> (f64, f64, f64, f64) {
    let sm = a + c;
    let df = a - c;
    let adf = df.abs();
    let tb = b + b;
    let ab = tb.abs();
    let (acmx, acmn) = if a.abs() > c.abs() { (a, c) } else { (c, a) };
    let rt = if adf > ab {
        adf * (1.0 + (ab / adf) * (ab / adf)).sqrt()
    } else if adf < ab {
        ab * (1.0 + (adf / ab) * (adf / ab)).sqrt()
    } else {
        ab * 2.0f64.sqrt()
    };
    let (rt1, rt2, sgn1);
    if sm < 0.0 {
        rt1 = 0.5 * (sm - rt);
        sgn1 = -1;
        rt2 = (acmx / rt1) * acmn - (b / rt1) * b;
    } else if sm > 0.0 {
        rt1 = 0.5 * (sm + rt);
        sgn1 = 1;
        rt2 = (acmx / rt1) * acmn - (b / rt1) * b;
    } else {
        rt1 = 0.5 * rt;
        rt2 = -0.5 * rt;
        sgn1 = 1;
    }
    let (cs, sgn2) = if df >= 0.0 { (df + rt, 1) } else { (df - rt, -1) };
    let acs = cs.abs();
    let (mut cs1, mut sn1);
    if acs > ab {
        let ct = -tb / cs;
        sn1 = 1.0 / (1.0 + ct * ct).sqrt();
        cs1 = ct * sn1;
    } else if ab == 0.0 {
        cs1 = 1.0;
        sn1 = 0.0;
    } else {
        let tn = -cs / tb;
        cs1 = 1.0 / (1.0 + tn * tn).sqrt();
        sn1 = tn * cs1;
    }
    if sgn1 == sgn2 {
        let tn = cs1;
        cs1 = -sn1;
        sn1 = tn;
    }
    (rt1, rt2, cs1, sn1)
}

/// `dlasr('R', 'V', direct, 3, mm, c, s, Z(:, col0..))`: rotations applied to the columns of `z` from the right.
fn lasr_rv(forward: bool, z: &mut [[f64; 3]; 3], col0: usize, mm: usize, c: &[f64], s: &[f64]) {
    let mut rot = |j: usize| {
        let (ct, st) = (c[j], s[j]);
        if ct != 1.0 || st != 0.0 {
            for row in z.iter_mut() {
                let temp = row[col0 + j + 1];
                row[col0 + j + 1] = ct * temp - st * row[col0 + j];
                row[col0 + j] = st * temp + ct * row[col0 + j];
            }
        }
    };
    if forward {
        for j in 0..mm - 1 {
            rot(j);
        }
    } else {
        for j in (0..mm - 1).rev() {
            rot(j);
        }
    }
}

/// `dsteqr('I', 3, d, e, z)`: eigenvalues ascending in `d`, eigenvectors in the columns of `z`. `None` for a matrix `dsteqr` would rescale or fail to converge.
fn steqr(d: &mut [f64; 3], e: &mut [f64; 2], z: &mut [[f64; 3]; 3]) -> Option<()> {
    const N: usize = 3;
    let eps2 = EPS * EPS;
    let safmax = 1.0 / SAFMIN;
    let ssfmax = safmax.sqrt() / 3.0;
    let ssfmin = SAFMIN.sqrt() / eps2;
    *z = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]];
    let nmaxit = N * 30;
    let mut jtot = 0usize;
    // 0-based: blocks are l..=m over d[l..=m]; the Fortran code is 1-based, the comments say where
    let mut l1 = 0usize;
    let mut work_c = [0.0f64; N];
    let mut work_s = [0.0f64; N];
    'outer: while l1 < N {
        if l1 > 0 {
            e[l1 - 1] = 0.0;
        }
        let mut m = N - 1;
        if l1 < N - 1 {
            for mm in l1..N - 1 {
                let tst = e[mm].abs();
                if tst == 0.0 {
                    m = mm;
                    break;
                }
                if tst <= (d[mm].abs().sqrt() * d[mm + 1].abs().sqrt()) * EPS {
                    e[mm] = 0.0;
                    m = mm;
                    break;
                }
            }
        }
        let mut l = l1;
        let lsv = l;
        let mut lend = m;
        let lendsv = lend;
        l1 = m + 1;
        if lend == l {
            continue;
        }
        // scale: dlanst('M') of the block
        let mut anorm = 0.0f64;
        for i in l..=lend {
            anorm = anorm.max(d[i].abs());
            if i < lend {
                anorm = anorm.max(e[i].abs());
            }
        }
        if anorm == 0.0 {
            continue;
        }
        if anorm > ssfmax || anorm < ssfmin {
            return None;
        }
        if d[lend].abs() < d[l].abs() {
            lend = lsv;
            l = lendsv;
        }
        if lend > l {
            // QL iteration
            loop {
                let mut m = lend;
                if l != lend {
                    for mm in l..lend {
                        let tst = e[mm].abs() * e[mm].abs();
                        if tst <= (eps2 * d[mm].abs()) * d[mm + 1].abs() + SAFMIN {
                            m = mm;
                            break;
                        }
                    }
                }
                if m < lend {
                    e[m] = 0.0;
                }
                let mut p = d[l];
                if m == l {
                    // eigenvalue found
                    d[l] = p;
                    l += 1;
                    if l <= lend {
                        continue;
                    }
                    break;
                }
                if m == l + 1 {
                    let (rt1, rt2, c, s) = laev2(d[l], e[l], d[l + 1]);
                    work_c[l] = c;
                    work_s[l] = s;
                    lasr_rv(false, z, l, 2, &work_c[l..], &work_s[l..]);
                    d[l] = rt1;
                    d[l + 1] = rt2;
                    e[l] = 0.0;
                    l += 2;
                    if l <= lend {
                        continue;
                    }
                    break;
                }
                if jtot == nmaxit {
                    break;
                }
                jtot += 1;
                // form the shift
                let mut g = (d[l + 1] - p) / (2.0 * e[l]);
                let mut r = lapy2(g, 1.0);
                g = d[m] - p + (e[l] / (g + sign(r, g)));
                let (mut s, mut c) = (1.0f64, 1.0f64);
                p = 0.0;
                for i in (l..m).rev() {
                    let f = s * e[i];
                    let b = c * e[i];
                    let (c2, s2, r2) = lartg(g, f);
                    c = c2;
                    s = s2;
                    r = r2;
                    if i != m - 1 {
                        e[i + 1] = r;
                    }
                    g = d[i + 1] - p;
                    r = (d[i] - g) * s + 2.0 * c * b;
                    p = s * r;
                    d[i + 1] = g + p;
                    g = c * r - b;
                    work_c[i] = c;
                    work_s[i] = -s;
                }
                lasr_rv(false, z, l, m - l + 1, &work_c[l..], &work_s[l..]);
                d[l] -= p;
                e[l] = g;
            }
        } else {
            // QR iteration
            loop {
                let mut m = lend;
                if l != lend {
                    for mm in (lend + 1..=l).rev() {
                        let tst = e[mm - 1].abs() * e[mm - 1].abs();
                        if tst <= (eps2 * d[mm].abs()) * d[mm - 1].abs() + SAFMIN {
                            m = mm;
                            break;
                        }
                    }
                }
                if m > lend {
                    e[m - 1] = 0.0;
                }
                let mut p = d[l];
                if m == l {
                    d[l] = p;
                    if l == 0 || l - 1 < lend {
                        break;
                    }
                    l -= 1;
                    continue;
                }
                if m + 1 == l {
                    let (rt1, rt2, c, s) = laev2(d[l - 1], e[l - 1], d[l]);
                    work_c[m] = c;
                    work_s[m] = s;
                    lasr_rv(true, z, l - 1, 2, &work_c[m..], &work_s[m..]);
                    d[l - 1] = rt1;
                    d[l] = rt2;
                    e[l - 1] = 0.0;
                    if l < 2 || l - 2 < lend {
                        break;
                    }
                    l -= 2;
                    continue;
                }
                if jtot == nmaxit {
                    break;
                }
                jtot += 1;
                let mut g = (d[l - 1] - p) / (2.0 * e[l - 1]);
                let mut r = lapy2(g, 1.0);
                g = d[m] - p + (e[l - 1] / (g + sign(r, g)));
                let (mut s, mut c) = (1.0f64, 1.0f64);
                p = 0.0;
                for i in m..l {
                    let f = s * e[i];
                    let b = c * e[i];
                    let (c2, s2, r2) = lartg(g, f);
                    c = c2;
                    s = s2;
                    r = r2;
                    if i != m {
                        e[i - 1] = r;
                    }
                    g = d[i] - p;
                    r = (d[i + 1] - g) * s + 2.0 * c * b;
                    p = s * r;
                    d[i] = g + p;
                    g = c * r - b;
                    work_c[i] = c;
                    work_s[i] = s;
                }
                lasr_rv(true, z, m, l - m + 1, &work_c[m..], &work_s[m..]);
                d[l] -= p;
                e[l - 1] = g;
            }
        }
        if jtot >= nmaxit {
            return None; // no convergence: dsteqr reports an error, numpy would raise
        }
        continue 'outer;
    }
    // selection sort of the eigenvalues, ascending, swapping the eigenvector columns
    for ii in 1..N {
        let i = ii - 1;
        let mut k = i;
        let mut p = d[i];
        for j in ii..N {
            if d[j] < p {
                k = j;
                p = d[j];
            }
        }
        if k != i {
            d[k] = d[i];
            d[i] = p;
            for row in z.iter_mut() {
                row.swap(i, k);
            }
        }
    }
    Some(())
}

/// The unit eigenvector of the largest eigenvalue of the symmetric matrix whose lower triangle is in `a` (row-major `a[row][col]`, only `row >= col` is read), as `dsyevd('V', 'L')`
/// returns it (its last column). `None` when LAPACK would rescale (norm outside 1e-146 .. 1e146) or `dsteqr` would not converge: the caller refuses and Python encodes.
pub fn top_axis(a_in: &[[f64; 3]; 3]) -> Option<[f64; 3]> {
    let mut a = *a_in;
    let anrm = a[0][0].abs().max(a[1][0].abs()).max(a[1][1].abs()).max(a[2][0].abs()).max(a[2][1].abs()).max(a[2][2].abs());
    // f64::max skips a NaN, so look at every entry: a NaN or an infinity is numpy's LinAlgError or NaN result, Python's to produce
    if ![a[0][0], a[1][0], a[1][1], a[2][0], a[2][1], a[2][2]].iter().all(|v| v.is_finite()) {
        return None;
    }
    let smlnum = SAFMIN / EPS;
    let (rmin, rmax) = (smlnum.sqrt(), (1.0 / smlnum).sqrt());
    if anrm > 0.0 && (anrm < rmin || anrm > rmax) {
        return None;
    }
    // dsytd2, UPLO = 'L', n = 3
    let mut d = [0.0f64; 3];
    let mut e = [0.0f64; 2];
    let mut tau = 0.0f64;
    let mut v = [1.0f64, 0.0];
    {
        // i = 1 (1-based): dlarfg(2, A(2,1), A(3,1))
        let alpha = a[1][0];
        let x0 = a[2][0];
        let xnorm = x0.abs();
        let mut beta = alpha;
        if xnorm != 0.0 {
            beta = -sign(lapy2(alpha, xnorm), alpha);
            if beta.abs() < SAFMIN / EPS {
                return None; // dlarfg would rescale
            }
            tau = (beta - alpha) / beta;
            v[1] = x0 * (1.0 / (alpha - beta));
        }
        e[0] = beta;
        if tau != 0.0 {
            // x := tau * A22 * v  (dsymv, lower, beta = 0)
            let (a11, a21, a22) = (a[1][1], a[2][1], a[2][2]);
            let mut w = [0.0f64; 2];
            let t1 = tau * v[0];
            let mut t2 = 0.0f64;
            w[0] += t1 * a11;
            w[1] += t1 * a21;
            t2 += a21 * v[1];
            w[0] += tau * t2;
            let t1 = tau * v[1];
            w[1] += t1 * a22;
            // w := x - 1/2 tau (x'v) v   (ddot, daxpy)
            let dot = w[0] * v[0] + w[1] * v[1];
            let alpha2 = -0.5 * tau * dot;
            w[0] += alpha2 * v[0];
            w[1] += alpha2 * v[1];
            // A22 := A22 - v w' - w v'  (dsyr2, lower, alpha = -1)
            for j in 0..2 {
                if v[j] != 0.0 || w[j] != 0.0 {
                    let t1 = -1.0 * w[j];
                    let t2 = -1.0 * v[j];
                    for i in j..2 {
                        a[1 + i][1 + j] = a[1 + i][1 + j] + v[i] * t1 + w[i] * t2;
                    }
                }
            }
        }
        d[0] = a[0][0];
        // i = 2: dlarfg(1, ...) leaves tau = 0
        e[1] = a[2][1];
        d[1] = a[1][1];
        d[2] = a[2][2];
    }
    let mut z = [[0.0f64; 3]; 3];
    steqr(&mut d, &mut e, &mut z)?;
    // dormtr('L', 'L', 'N'): Z := H(1) Z on rows 2..3, with dlarf: w = C' v, C := C - tau v w'
    if tau != 0.0 {
        for j in 0..3 {
            let w = z[1][j] * v[0] + z[2][j] * v[1];
            if w != 0.0 {
                let temp = -tau * w;
                z[1][j] += v[0] * temp;
                z[2][j] += v[1] * temp;
            }
        }
    }
    Some([z[0][2], z[1][2], z[2][2]])
}

/// `top_axis` for a float32 matrix, the result rounded to float32 (what `np.linalg.eigh(cov)[1][:, :, -1]` gives). `None`: the matrix is one `top_axis` refuses.
pub fn top_axis_f32_opt(cov: &[[f32; 3]; 3]) -> Option<[f32; 3]> {
    top_axis(&cov.map(|r| r.map(|v| v as f64))).map(|v| v.map(|x| x as f32))
}

/// `top_axis_f32_opt` for callers that have checked the input (tests): panics on a refusal.
pub fn top_axis_f32(cov: &[[f32; 3]; 3]) -> [f32; 3] {
    top_axis_f32_opt(cov).expect("eigh3: matrix outside what the LAPACK path here covers")
}
