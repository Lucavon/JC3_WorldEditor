"""Map adapter: block-compressed AVTX maps (horizon maps BC4, water_mod BC1 with mips, PDA tiles BC3) and raw `.rawc` maps.

Unit = one 4x4 compressed block (AVTX) or one texel (`.rawc`: 4-byte float for the global heightfield, 1 byte for the water
maps, 1 bit for the water cull mask), per mip level. A mod "changed" a unit when its bytes differ from vanilla's. Per unit:
one mod changed it -> its bytes (verbatim, no re-encode); several mods changed it identically -> those bytes; differently ->
conflict, later mod wins (or the profile's pick for unit `mip<k>` / `*`, which wins wherever it changed the unit). On a
mip level above 0 of a BC1/BC4 texture such a block is **re-encoded from the merged finer level** instead (2x2 merged finer
blocks -> box filter -> one block), so a coarse level never shows one mod's pixels over another mod's fine pixels.
Header (first 0x80 bytes) and any bytes after the last mip must be equal in every input, else CannotMerge.

**Max rule** (M5, from T2: `MAX_RULE` paths = the 32 horizon maps and the global heightfield): a mip-0 unit several mods changed
differently is not a conflict there but merged **per texel**: the mods whose texel differs from vanilla's compete and the highest
value wins (decoded BC4 texels / float heights, re-encoded). A horizon value is the max over a ray of (ground - drop - bias), so
the horizon of max(ground A, ground B) is exactly the per-texel max of A's and B's maps: two islands in adjacent cells both keep
their shadows over the shared border. Coarser mips then follow the merged finer level as above. A profile pick for the unit
(`mip0` / `*`) still wins over the rule.
"""
import math
import os
import struct
import sys

import numpy as np

from .adapters import Adapter, CannotMerge, Merged, register
from .ad_common import Resolver, stale_notes

RE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "re")
if RE not in sys.path:
    sys.path.insert(0, RE)
import avtx  # noqa: E402
import terrain_gen_maps as tgm  # noqa: E402
import terrain_gen_maps_world as tgw  # noqa: E402  (the block encoder)

MAX_BYTES = 256 << 20
BLOCK_BYTES = {70: 8, 71: 8, 72: 8, 73: 16, 74: 16, 75: 16, 76: 16, 77: 16, 78: 16, 79: 8, 80: 8, 81: 8, 82: 8, 83: 16, 84: 16,
               94: 16, 95: 16, 96: 16, 97: 16, 98: 16, 99: 16}      # DXGI format -> bytes per 4x4 block (BC1..BC7)
BC1, BC4 = (71, 72), (80,)
RAW_TEXEL = {"global_heightfield.rawc": 4, "water_nvwaveworks_mod.rawc": 1, "water_gerstner_mod.rawc": 1,
             "nv_water_cull_mask.rawc": "bit"}


# ---------------------------------------------------------------- block decoders (encoders: terrain_gen_maps)

def bc1_block_decode(b):
    c0, c1, bits = struct.unpack("<HHI", bytes(b))
    p0, p1 = tgm.from565(c0), tgm.from565(c1)
    pal = np.stack([p0, p1, (2 * p0 + p1) / 3, (p0 + 2 * p1) / 3]) if c0 > c1 else np.stack([p0, p1, (p0 + p1) / 2, np.zeros(3, np.float32)])
    return pal[[(bits >> (2 * k)) & 3 for k in range(16)]].reshape(4, 4, 3)


def bc4_block_decode(b):
    b = bytes(b)
    r0, r1 = b[0], b[1]
    if r0 > r1:
        pal = [r0, r1] + [((8 - i) * r0 + (i - 1) * r1) / 7 for i in range(2, 8)]
    else:
        pal = [r0, r1] + [((6 - i) * r0 + (i - 1) * r1) / 5 for i in range(2, 6)] + [0, 255]
    bits = int.from_bytes(b[2:8], "little")
    return np.array([pal[(bits >> (3 * k)) & 7] for k in range(16)], np.float32).reshape(4, 4)


def bc4_decode_blocks(b):
    """(N, 8) uint8 BC4 blocks -> (N, 16) float32 texels (row-major in the block), vectorised bc4_block_decode."""
    b = np.asarray(b, np.uint8).reshape(-1, 8)
    r0, r1 = b[:, 0].astype(np.float32), b[:, 1].astype(np.float32)
    i = np.arange(8, dtype=np.float32)
    p8 = ((8 - i) * r0[:, None] + (i - 1) * r1[:, None]) / 7
    p6 = ((6 - i) * r0[:, None] + (i - 1) * r1[:, None]) / 5
    p6[:, 6], p6[:, 7] = 0, 255
    pal = np.where((b[:, 0] > b[:, 1])[:, None], p8, p6)
    pal[:, 0], pal[:, 1] = r0, r1
    bits = np.zeros(len(b), np.uint64)
    for j in range(6):
        bits |= b[:, 2 + j].astype(np.uint64) << np.uint64(8 * j)
    idx = ((bits[:, None] >> (np.uint64(3) * np.arange(16, dtype=np.uint64))[None, :]) & np.uint64(7)).astype(np.int64)
    return np.take_along_axis(pal, idx, 1).astype(np.float32)


def bc4_encode_blocks(v):
    """(N, 16) texels 0..255 -> (N, 8) uint8, the same blocks terrain_gen_maps.bc4_encode_block writes one by one."""
    return tgw.bc4_encode_blocks(np.asarray(v, np.float32).reshape(-1, 16))


def max_units(path, kind, vrows, mods_rows, idx):
    """The max rule on units idx: per texel, the highest value among the mods that changed that texel (vanilla's where none
    did). Returns the new rows for idx, or None when the map kind has no texel decoder."""
    if path.endswith(".rawc") and vrows.shape[1] == 4:
        dec = lambda r: np.ascontiguousarray(r).view("<f4").reshape(len(r), 1)     # noqa: E731
        enc = lambda x: np.ascontiguousarray(x.astype("<f4")).view(np.uint8).reshape(len(x), 4)     # noqa: E731
    elif kind == "bc4":
        dec, enc = bc4_decode_blocks, bc4_encode_blocks
    else:
        return None
    vv = dec(vrows[idx])
    best, any_ch = vv.copy(), np.zeros(vv.shape, bool)
    for _, rows in mods_rows:
        mv = dec(rows[idx])
        ch = mv != vv
        best = np.where(ch & (~any_ch | (mv > best)), mv, best)
        any_ch |= ch
    return enc(best)


def downsample_block(kind, blocks2x2):
    """blocks2x2: [[b00, b01], [b10, b11]] (row, col) of 8-byte blocks -> the 8-byte block one mip up."""
    dec = bc1_block_decode if kind == "bc1" else bc4_block_decode
    rows = [np.concatenate([dec(b) for b in r], axis=1) for r in blocks2x2]
    img = np.concatenate(rows, axis=0)                       # 8x8(xC)
    small = img.reshape(4, 2, 4, 2, *img.shape[2:]).mean((1, 3))
    return tgm.bc1_encode_block(small) if kind == "bc1" else tgm.bc4_encode_block(small)


# ---------------------------------------------------------------- layouts

class Level:
    def __init__(self, k, off, n, rb, bw, bh, pw, ph):
        self.k, self.off, self.n, self.rb, self.bw, self.bh, self.pw, self.ph = k, off, n, rb, bw, bh, pw, ph


class MapFile:
    """A map decoded to per-level row arrays [(n, rowbytes) uint8]; `head` / `tail` are bytes kept as is."""

    def __init__(self, head, levels, rows, tail, kind, bits=False):
        self.head, self.levels, self.rows, self.tail, self.kind, self.bits = head, levels, rows, tail, kind, bits

    def encode(self):
        body = b"".join((np.packbits(r.reshape(-1)).tobytes() if self.bits else r.tobytes()) for r in self.rows)
        return self.head + body + self.tail


def decode_map(path, d):
    if len(d) > MAX_BYTES:
        raise CannotMerge("file too large")
    try:
        if d[:4] == b"AVTX":
            return _decode_avtx(d)
        if path.endswith(".rawc"):
            return _decode_raw(path, d)
    except CannotMerge:
        raise
    except Exception as e:      # noqa: BLE001  (untrusted bytes)
        raise CannotMerge("not a readable map (%s: %s)" % (type(e).__name__, e))
    raise CannotMerge("unknown map format")


def _decode_avtx(d):
    h = avtx.parse(d)
    bs = BLOCK_BYTES.get(h["fmt"])
    if bs is None:
        raise CannotMerge("AVTX format %d is not block-compressed BC1-BC7" % h["fmt"])
    if h["mips"] < 1 or h["inline_mips"] != h["mips"] or h["depth"] != 1:
        raise CannotMerge("AVTX layout not supported (mips %d inline %d)" % (h["mips"], h["inline_mips"]))
    el = h["elements"][0]
    if el[0] != avtx.HEADER or any(e[1] for e in h["elements"][1:]):
        raise CannotMerge("AVTX with several elements")
    levels, off = [], avtx.HEADER
    for k in range(h["mips"]):
        pw, ph = max(1, h["width"] >> k), max(1, h["height"] >> k)
        bw, bh = (pw + 3) // 4, (ph + 3) // 4
        levels.append(Level(k, off, bw * bh, bs, bw, bh, pw, ph))
        off += bw * bh * bs
    if off > len(d):
        raise CannotMerge("AVTX data shorter than its mip chain")
    rows = [np.frombuffer(d, np.uint8, count=lv.n * bs, offset=lv.off).reshape(lv.n, bs) for lv in levels]
    kind = "bc1" if h["fmt"] in BC1 else ("bc4" if h["fmt"] in BC4 else None)
    return MapFile(d[:avtx.HEADER], levels, rows, d[off:], kind)


def _decode_raw(path, d):
    tx = RAW_TEXEL.get(path.rsplit("/", 1)[-1], 1)
    if tx == "bit":
        bits = np.unpackbits(np.frombuffer(d, np.uint8)).reshape(-1, 1)
        side = int(math.isqrt(len(bits)))
        return MapFile(b"", [Level(0, 0, len(bits), 1, side, side, side, side)], [bits], b"", None, bits=True)
    if len(d) % tx:
        raise CannotMerge("raw map size is not a multiple of the texel size")
    n = len(d) // tx
    rows = np.frombuffer(d, np.uint8).reshape(n, tx)
    side = int(math.isqrt(n))
    return MapFile(b"", [Level(0, 0, n, tx, side, side, side, side)], [rows], b"", None)


# ---------------------------------------------------------------- merge

def row_ne(a, b):
    """bool (n,): which rows of a differ from the same rows of b. Compares 8/4/2 bytes per element instead of one byte."""
    n, rb = a.shape
    for w, dt in ((8, "<u8"), (4, "<u4"), (2, "<u2")):
        if rb % w == 0:
            a, b = np.ascontiguousarray(a).view(dt), np.ascontiguousarray(b).view(dt)
            break
    d = a != b
    return d.any(1) if d.shape[1] > 1 else d.reshape(-1)


def merge_level(vrows, mods_rows, pick):
    """mods_rows [(mod, rows)] -> (merged rows, conflict mask, {mod: n units it changed in conflict}, owners of conflicts)."""
    merged = vrows.copy()
    n = len(vrows)
    conflict = np.zeros(n, bool)
    owner = np.full(n, -1)
    involved = {}
    order = list(range(len(mods_rows)))
    if pick is not None:
        pi = [i for i, (m, _) in enumerate(mods_rows) if m == pick]
        if pi:
            order.remove(pi[0])
            order.append(pi[0])
    for i in order:
        m, rows = mods_rows[i]
        ch = row_ne(rows, vrows)
        both = ch & (owner >= 0)
        clash = both & row_ne(rows, merged) if both.any() else both
        if clash.any():
            conflict |= clash
            for j in set(owner[clash].tolist()):
                involved.setdefault(mods_rows[j][0], np.zeros(n, bool))[clash & (owner == j)] = True
            involved.setdefault(m, np.zeros(n, bool))[clash] = True
        merged[ch] = rows[ch]
        owner[ch] = i
    return merged, conflict, involved


MAX_RULE = ("textures/landscape/horizon_", "terrain/global_heightfield.rawc")


class MapAdapter(Adapter):
    name = "map"
    version = 3                     # 3: max rule (horizon maps, global heightfield)
    wants_older = True

    def claims(self, path):
        if path.endswith(".rawc"):
            return path.startswith("terrain/")
        return path.endswith(".ddsc") and (path.startswith("textures/landscape/horizon_") or path.startswith("textures/water/")
                                           or path.startswith("textures/ui/"))

    def merge(self, path, vanilla, inputs, picks, older=()):
        if vanilla is None:
            raise CannotMerge("vanilla has no such file; no base to merge against")
        v = decode_map(path, vanilla)
        ins = [(m, decode_map(path, d)) for m, d in inputs]
        for m, f in ins:
            if f.head != v.head or f.tail != v.tail or len(f.levels) != len(v.levels) or \
                    any(a.n != b.n or a.rb != b.rb for a, b in zip(f.levels, v.levels)):
                raise CannotMerge("mod %s: header or layout differs from vanilla" % m)
        res = Resolver([m for m, _ in inputs], picks)
        out_rows, notes = [], []
        changed_ins = [(m, f) for (m, d), (_, f) in zip(inputs, ins) if d != vanilla]      # the others change no unit
        for k, lv in enumerate(v.levels):
            unit = "mip%d" % k
            pick = res.picks.get(unit, res.picks.get("*"))
            merged, conflict, involved = merge_level(v.rows[k], [(m, f.rows[k]) for m, f in changed_ins], pick)
            if conflict.any() and k == 0 and pick is None and path.startswith(MAX_RULE):
                idx = np.nonzero(conflict)[0]
                rows = max_units(path, v.kind, v.rows[k], [(m, f.rows[k]) for m, f in changed_ins], idx)
                if rows is not None:
                    merged[idx] = rows
                    notes.append("mip0: %d unit(s) changed by several mods merged by per-texel max (%s)"
                                 % (len(idx), ", ".join(involved)))
                    conflict[:] = False
            if conflict.any():
                idx = np.nonzero(conflict)[0]
                redo = k > 0 and v.kind is not None and lv.n and v.levels[k - 1].pw % 8 == 0 and v.levels[k - 1].ph % 8 == 0 \
                    and v.levels[k - 1].bw == 2 * lv.bw and v.levels[k - 1].bh == 2 * lv.bh
                if redo:
                    fine, fl = out_rows[k - 1], v.levels[k - 1]
                    for i in idx:
                        by, bx = divmod(int(i), lv.bw)
                        sub = [[fine[(2 * by + dy) * fl.bw + 2 * bx + dx] for dx in (0, 1)] for dy in (0, 1)]
                        merged[i] = np.frombuffer(downsample_block(v.kind, sub), np.uint8)
                    notes.append("mip%d: %d block(s) changed by several mods re-encoded from the merged finer level" % (k, len(idx)))
                else:
                    win, how = res._winner(unit, list(involved))
                    ex = int(idx[0])
                    res.conflict(unit, {m: "%d of %d unit(s) in conflict; first at (%d,%d)" % (int(a.sum()), len(idx), ex % lv.bw, ex // lv.bw)
                                        for m, a in involved.items()}, win, how)
            out_rows.append(merged)
        notes = notes + res.finish_notes() + self._stale(path, v, changed_ins, older)
        same = [m for m, f in ins if all(np.array_equal(a, b) for a, b in zip(f.rows, out_rows))]
        if same:
            return Merged(source=same[-1], conflicts=res.conflicts, notes=notes)
        out = MapFile(v.head, v.levels, out_rows, v.tail, v.kind, v.bits)
        return Merged(data=out.encode(), conflicts=res.conflicts, notes=notes)

    def _stale(self, path, v, ins, older):
        """Units (blocks / texels) where a mod equals a superseded vanilla copy and not the loaded one."""
        notes = []
        if not ins:
            return notes
        for arc, od in older:
            try:
                o = decode_map(path, od)
            except CannotMerge:
                continue
            if o.head != v.head or len(o.levels) != len(v.levels) or any(a.n != b.n or a.rb != b.rb for a, b in zip(o.levels, v.levels)):
                continue
            found = {}
            for k in range(len(v.levels)):
                d = row_ne(o.rows[k], v.rows[k])
                if not d.any():
                    continue
                idx = np.nonzero(d)[0]
                for m, f in ins:
                    n = int((~row_ne(f.rows[k][idx], o.rows[k][idx])).sum())
                    if n:
                        found.setdefault(m, []).append("mip%d x%d" % (k, n))
            notes += stale_notes(arc, found)
        return notes


def install():
    register(MapAdapter())
