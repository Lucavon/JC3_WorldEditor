"""T7a: terrain occluder boxes (terrain/jc3/terrain.occludersc, ADF TerrainOccludersType) for an island.

The game reads the file once at landscape init (restart) and uses its axis-aligned boxes only to cull what lies behind them; a
box that reaches the surface culls visible ground, so every box top stays `margin` below the ground it covers (vanilla: >= 9.7 m
below every 64 m heightfield cell, median 53 m). Research: docs/research/T7_occluders.md.

`auto` boxes (recipe T7_occluders.md §2): per 64 m cell of the island's extent the minimum of the baked ground over the cell
(4 m samples) minus the margin, floored to 64 m; greedy maximal 64 m-aligned rectangles of cells at least that high, bottom y = 0,
top = the level, overlaps free (lazy greedy on the volume a box adds). Hand boxes (`terrain_occluder` entities) are appended as
given. The file is vanilla's live list (whole file; DLC copy outranks dropzone: [dropzone] over_dlc=1) plus ours.

Usage (from workspace/):
  python tools/re/terrain_occluders.py build <out_root> --heightmap <baked.npy> --cell CX,CZ [--hm-range LO,HI] [--mode auto|off]
                                        [--margin M] [--boxes hand.json] [--report r.json] [--vanilla FILE]
      -> <out_root>/terrain/jc3/terrain.occludersc ; hand.json = [{"name", "centre": [x, y, z], "half": [x, y, z]}]
  python tools/re/terrain_occluders.py check <file> --heightmap <baked.npy> --cell CX,CZ [--margin M]
      -> every box that lies above the ground by more than allowed inside the island's extent (the T7a invariant)
  python tools/re/terrain_occluders.py selftest
"""
import heapq
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "adf"))
import avadf  # noqa: E402
from avadf import decode_instance  # noqa: E402
from avadf.values import Struct  # noqa: E402

WS = os.path.normpath(os.path.join(HERE, "..", ".."))
PATH = "terrain/jc3/terrain.occludersc"
SEA = 1024.0
CELL = 64.0                     # vanilla's box grid (centres / half extents are multiples of 64)
SAMPLE = 4.0                    # m between ground samples inside a cell
MARGIN = 16.0                   # box top below the lowest ground of its cells (vanilla's minimum 9.7 m)
MARGIN_MIN = 10.0               # below this a box risks reaching the surface (guard; vanilla 9.7 at the 64 m heightfield)
MARGIN_MAX = 256.0
MIN_TOP = 64.0                  # a box is worth having only when its top is this far above the sea (nothing hides under water)
MIN_CELLS = 2                   # smallest box side in cells (vanilla's smallest half extent is 64 m = 2 cells wide)
MIN_GAIN = 8                    # stop when the best box adds less than this many cell-levels of volume
HALF_MAX = (9280.0, 1920.0, 6912.0)     # vanilla's largest half extents x / y / z (listed, not enforced for hand boxes)
WORLD = 16384.0


class OccluderError(Exception):
    pass


def vanilla_bytes(path=None):
    """The live vanilla list (archives, patch over base; build/assets.db), or the file at `path` (or bytes passed as `path`)."""
    if isinstance(path, (bytes, bytearray)):
        return bytes(path)
    if path:
        return open(path, "rb").read()
    import terrain_gen_vanilla as tgv
    d = tgv.vanilla_read(PATH)
    if d is None:
        raise OccluderError("%s: not in the game's archives (build/assets.db?)" % PATH)
    return d


def check_margin(margin):
    if isinstance(margin, bool) or not isinstance(margin, (int, float)) or not MARGIN_MIN <= margin <= MARGIN_MAX:
        raise OccluderError("terrain.occluders_margin = %r: metres %g..%g (vanilla's boxes keep 9.7 m or more under the ground; "
                            "less risks a box reaching the surface, which culls visible terrain)" % (margin, MARGIN_MIN, MARGIN_MAX))
    return float(margin)


# ---------------------------------------------------------------- auto boxes
def cell_tops(H, margin=MARGIN):
    """(T, x0, z0): T[j, i] = box top level (top y = 64 * T) of the 64 m cell (i east, j north of the extent's south-west corner
    x0, z0), 0 where no box fits (ground below the sea + MIN_TOP + margin). `H` is the generator's callable terrain_gen.heightfield."""
    nx, nz = int(round(H.w / CELL)), int(round(H.d / CELL))
    k = int(CELL / SAMPLE)
    T = np.zeros((nz, nx), np.int32)
    xs = H.x0 + np.arange(nx * k + 1) * SAMPLE
    for j0 in range(0, nz, 16):                                  # rows of cells in chunks (memory)
        j1 = min(nz, j0 + 16)
        zs = H.z0 + np.arange(j0 * k, j1 * k + 1) * SAMPLE
        S = np.asarray(H(*np.broadcast_arrays(xs[None, :], zs[:, None])), float)
        g = np.full((j1 - j0, nx), np.inf)
        for dz in range(k + 1):
            for dx in range(k + 1):
                g = np.minimum(g, S[dz:dz + (j1 - j0) * k:k, dx:dx + nx * k:k][:j1 - j0, :nx])
        T[j0:j1] = np.maximum(0, np.floor((g - margin) / CELL)).astype(np.int32)
    T[T * CELL < SEA + MIN_TOP] = 0
    return T, float(H.x0), float(H.z0)


def _best_rect(mask, G, S, min_cells):
    """(gain, i0, j0, i1, j1) of the maximal rectangle of `mask` with the largest gain (sum of G), sides >= min_cells; S = the
    integral image of G ((nz+1, nx+1)). Every maximal rectangle is a histogram-stack result of its bottom row."""
    nz, nx = mask.shape
    best = (0, 0, 0, 0, 0)
    hist = np.zeros(nx, np.int32)
    for j in range(nz):
        hist = np.where(mask[j], hist + 1, 0)
        if not mask[j].any():
            continue
        stack = []                                  # (start, height)
        for i in range(nx + 1):
            h = int(hist[i]) if i < nx else 0
            start = i
            while stack and stack[-1][1] >= h:
                s, sh = stack.pop()
                if sh >= min_cells and i - s >= min_cells:
                    v = S[j + 1, i] - S[j + 1 - sh, i] - S[j + 1, s] + S[j + 1 - sh, s]
                    if v > best[0]:
                        best = (int(v), s, j + 1 - sh, i, j + 1)
                start = s
            stack.append((start, h))
    return best


def greedy(T, min_cells=MIN_CELLS, min_gain=MIN_GAIN):
    """[(i0, j0, i1, j1, level)] (cells i0..i1-1, j0..j1-1, top level = 64 m units, bottom 0) covering T: lazy greedy on the volume a
    box adds over what earlier boxes cover. Deterministic."""
    nz, nx = T.shape
    cover = np.zeros_like(T)
    levels = sorted({int(v) for v in np.unique(T) if v > 0}, reverse=True)

    def score(h):
        G = np.maximum(0, h - cover) * (T >= h)
        S = np.zeros((nz + 1, nx + 1), np.int64)
        S[1:, 1:] = G.cumsum(0).cumsum(1)
        return _best_rect(T >= h, G, S, min_cells)
    heap = [(-score(h)[0], -h) for h in levels]
    heapq.heapify(heap)
    out = []
    while heap:
        _, nh = heapq.heappop(heap)
        h = -nh
        s = score(h)
        if s[0] < min_gain:
            continue
        if heap and s[0] < -heap[0][0]:
            heapq.heappush(heap, (-s[0], nh))
            continue
        _, i0, j0, i1, j1 = s
        out.append((i0, j0, i1, j1, h))
        cover[j0:j1, i0:i1] = np.maximum(cover[j0:j1, i0:i1], h)
        heapq.heappush(heap, (-score(h)[0], nh))
    return out


def auto_boxes(H, margin=MARGIN):
    """[{"centre": [x, y, z], "half": [x, y, z]}] of the island's auto boxes (world metres, axis-aligned, bottom y = 0)."""
    T, x0, z0 = cell_tops(H, margin)
    out = []
    for i0, j0, i1, j1, h in greedy(T):
        top = h * CELL
        out.append({"centre": [x0 + CELL * (i0 + i1) / 2, top / 2, z0 + CELL * (j0 + j1) / 2],
                    "half": [CELL * (i1 - i0) / 2, top / 2, CELL * (j1 - j0) / 2]})
    return out


# ---------------------------------------------------------------- checks
def ground_min(H, box, step=2.0):
    """Lowest ground of the island under the box footprint (None when the footprint leaves the extent: not ours to judge)."""
    (cx, _, cz), (hx, _, hz) = box["centre"], box["half"]
    x0, x1, z0, z1 = cx - hx, cx + hx, cz - hz, cz + hz
    if x0 < H.x0 or z0 < H.z0 or x1 > H.x0 + H.w or z1 > H.z0 + H.d:
        return None
    xs = np.unique(np.append(np.arange(x0, x1, step), x1))
    zs = np.unique(np.append(np.arange(z0, z1, step), z1))
    return float(np.asarray(H(*np.broadcast_arrays(xs[None, :], zs[:, None])), float).min())


def clearance(H, box):
    """Ground minimum under the footprint minus the box top (m), or None outside the extent."""
    g = ground_min(H, box)
    return None if g is None else g - (box["centre"][1] + box["half"][1])


def hand_problems(H, boxes, margin=MARGIN):
    """Problems [{"severity", "name", "pos", "msg"}] of hand boxes: outside the world (error); not axis-aligned sizes (error); top within
    MARGIN_MIN of the island's ground (warning: the box would cull visible terrain)."""
    out = []
    for b in boxes:
        name = b.get("name", "?")
        c, h = b["centre"], b["half"]
        pos = [float(c[0]), float(c[2])]
        if not all(v > 0 for v in h):
            out.append({"severity": "error", "name": name, "pos": pos, "msg": "terrain_occluder %s: half extents %r: three values > 0" % (name, h)})
            continue
        if abs(c[0]) + h[0] > WORLD or abs(c[2]) + h[2] > WORLD:
            out.append({"severity": "error", "name": name, "pos": pos,
                        "msg": "terrain_occluder %s reaches outside the world (+-16,384 m)" % name})
            continue
        cl = clearance(H, b) if H is not None else None
        if cl is not None and cl < MARGIN_MIN:
            out.append({"severity": "warning", "name": name, "pos": pos,
                        "msg": "terrain_occluder %s: its top is %.1f m %s the island's ground under it (vanilla keeps 9.7 m or more "
                               "below): a box that reaches the surface culls visible terrain and objects behind it"
                               % (name, abs(cl), "above" if cl < 0 else "below")})
    return out


# ---------------------------------------------------------------- the file
def box_value(box):
    """TerrainOccluderBox value of a {"centre", "half"} dict: Extents = half sizes, Transform = identity rotation, row 3 = centre."""
    x, y, z = (float(np.float32(v)) for v in box["centre"])
    return {"Extents": [float(np.float32(v)) for v in box["half"]],
            "Transform": [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, x, y, z, 0.0]}


def read(data):
    """[{"centre", "half", "rotated"}] of an occluder file (bytes)."""
    a = avadf.load(bytes(data))
    v = decode_instance(a, a.instances[0], a.type_library())
    out = []
    for b in v["TerrainOccluderBoxes"]:
        t = [float(x) for x in b["Transform"]]
        out.append({"centre": t[12:15], "half": [float(x) for x in b["Extents"]],
                    "rotated": t[:3] != [1.0, 0.0, 0.0] or t[4:7] != [0.0, 1.0, 0.0] or t[8:11] != [0.0, 0.0, 1.0]})
    return out


def write(out, boxes, vanilla=None):
    """Write vanilla's list + `boxes` ({"centre", "half"}) to `out`; returns the number of vanilla boxes. Verified by decoding."""
    adf = avadf.load(vanilla_bytes(vanilla))
    lib = adf.type_library()
    v = decode_instance(adf, adf.instances[0], lib)
    base = len(v["TerrainOccluderBoxes"])
    proto = v["TerrainOccluderBoxes"][0]
    for b in boxes:
        v["TerrainOccluderBoxes"].append(Struct(proto.type, box_value(b), proto.raw))
    avadf.encode_instances(adf, [v], lib)
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    adf.save(out)
    back = read(open(out, "rb").read())
    assert len(back) == base + len(boxes), (len(back), base, len(boxes))
    for b, g in zip(boxes, back[base:]):
        e = box_value(b)
        assert g["centre"] == e["Transform"][12:15] and g["half"] == e["Extents"] and not g["rotated"], "decode after encode differs: %r" % (b,)
    return base


def build(out, H, mode="auto", margin=MARGIN, hand=(), vanilla=None, report=None):
    """The T7a file: auto boxes (mode auto) + hand boxes after vanilla's. Returns the report {"mode", "vanilla", "auto", "hand",
    "total", "problems"}; no file is written without boxes."""
    margin = check_margin(margin)
    if mode not in ("auto", "off"):
        raise OccluderError("terrain.occluders = %r: off or auto" % (mode,))
    hand = [dict(b) for b in hand]
    problems = hand_problems(H, hand, margin)
    errs = [p["msg"] for p in problems if p["severity"] == "error"]
    if errs:
        raise OccluderError("; ".join(errs))
    auto = auto_boxes(H, margin) if mode == "auto" else []
    rep = {"mode": mode, "margin": margin, "auto": len(auto), "hand": len(hand), "problems": problems, "vanilla": None}
    if auto or hand:
        rep["vanilla"] = write(out, auto + hand, vanilla)
        rep["total"] = rep["vanilla"] + len(auto) + len(hand)
    if report:
        with open(report, "w", encoding="utf-8", newline="\n") as f:
            json.dump(rep, f, indent=1)
    return rep


def check(path, H, margin=MARGIN):
    """[(index, clearance m)] of boxes of the file that lie inside the island's extent with less than `margin` clearance."""
    bad = []
    for i, b in enumerate(read(open(path, "rb").read())):
        cl = clearance(H, b)
        if cl is not None and cl < margin - 1e-6:
            bad.append((i, cl))
    return bad


# ---------------------------------------------------------------- cli
def _heightfield(opts):
    import terrain_gen
    cx, cz = (int(v) for v in opts["--cell"].split(","))
    return terrain_gen.heightfield(cx, cz, 1, 0.0, opts["--heightmap"], opts["--hm-range"])


def selftest():
    """Greedy on a synthetic ramp: boxes stay under the tops, cover every cell with T >= the first level, are deterministic."""
    T = np.zeros((16, 16), np.int32)
    T[2:14, 2:14] = 20
    T[5:11, 5:11] = 24
    a = greedy(T)
    assert a == greedy(T), "greedy is not deterministic"
    cover = np.zeros_like(T)
    for i0, j0, i1, j1, h in a:
        assert (T[j0:j1, i0:i1] >= h).all(), (i0, j0, i1, j1, h)
        assert i1 - i0 >= MIN_CELLS and j1 - j0 >= MIN_CELLS
        cover[j0:j1, i0:i1] = np.maximum(cover[j0:j1, i0:i1], h)
    assert (cover == T).all(), "cover differs from the tops"
    print("OK: %d boxes cover a 2-level plateau exactly" % len(a))


def main(argv):
    if not argv or argv[0] not in ("build", "check", "selftest"):
        sys.exit(__doc__)
    if argv[0] == "selftest":
        return selftest()
    opts = {"--heightmap": "", "--cell": "", "--hm-range": "-200,800", "--mode": "auto", "--margin": str(MARGIN), "--boxes": "",
            "--report": "", "--vanilla": ""}
    pos, i = [], 1
    while i < len(argv):
        if argv[i] in opts:
            opts[argv[i]] = argv[i + 1]
            i += 2
        else:
            pos.append(argv[i])
            i += 1
    if len(pos) != 1 or not opts["--heightmap"] or not opts["--cell"]:
        sys.exit(__doc__)
    try:
        H = _heightfield(opts)
        margin = check_margin(float(opts["--margin"]))
        if argv[0] == "check":
            bad = check(pos[0], H, margin)
            for i, cl in bad:
                print("ERROR: box %d clearance %.1f m < margin %g m" % (i, cl, margin))
            print("CHECK OK" if not bad else "CHECK FAILED: %d box(es)" % len(bad))
            sys.exit(1 if bad else 0)
        hand = json.load(open(opts["--boxes"])) if opts["--boxes"] else []
        rep = build(os.path.join(pos[0], *PATH.split("/")), H, opts["--mode"], margin, hand, opts["--vanilla"] or None,
                    opts["--report"] or None)
    except OccluderError as e:
        sys.exit("ERROR: %s" % e)
    print("OCCLUDERS OK: %s auto + %s hand box(es) added to %s vanilla" % (rep["auto"], rep["hand"], rep["vanilla"]))


if __name__ == "__main__":
    main(sys.argv[1:])
