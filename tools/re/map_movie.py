"""The PDA map movie's fixed pools (ui/comm_map.gfx, 2026-11-06).

  python -E -P tools/re/map_movie.py pools [MOVIE.gfx]          the pool sizes (vanilla's movie from the archives when no file is given)
  python -E -P tools/re/map_movie.py widen OUT.gfx PROVINCES REGIONS
                                                                 the vanilla movie with the province / region pools raised to fit

comm_map's class initialiser (`comm_map.<cinit>`, AS3) sets MAX_PROVINCE_BORDER_ICONS = 35 and MAX_REGION_BORDER_ICONS = 6; InitIconPools
creates that many label + border clips, and `CreateProvinceBorders(index, ...)` / `InitRegion` silently skip an index past the pool.
Vanilla has 29 provinces and 3 regions (+3 DLC). Europe's 57 provinces left France, Germany, Poland, Switzerland ... (index >= 35 in the
map's order) without a name label or a selection highlight; clicking one kept the previous province's highlight on screen.

The value is a `pushbyte N` (0x24 N) between `findproperty NAME` (0x5E u30) and `initproperty NAME` (0x68 u30): widen() rewrites N in place
(no byte moves, so no offsets change), recompresses the CFX (zlib) body and checks the result by parsing it again (tools/re/abc_dump.py).
pushbyte is a signed byte: more than 127 would need a longer opcode and is refused.
"""
import os
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import abc_dump  # noqa: E402

MOVIE = "ui/comm_map.gfx"
POOLS = {"provinces": "MAX_PROVINCE_BORDER_ICONS", "regions": "MAX_REGION_BORDER_ICONS"}
VANILLA = {"provinces": 35, "regions": 6}


def u30(v):
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        out.append(b | (0x80 if v else 0))
        if not v:
            return bytes(out)


def _sites(body):
    """{pool: (offset of the pushbyte operand in body, value)}; refuses unless each pattern is there exactly once."""
    blocks = abc_dump.abc_blocks(body)
    assert len(blocks) == 1, "expected one DoABC block, found %d" % len(blocks)
    abc = abc_dump.Abc(blocks[0])
    out = {}
    for pool, name in POOLS.items():
        found = []
        for i in range(1, len(abc.mn)):
            if abc.mname(i) != name:
                continue
            idx = u30(i)
            pat = b"\x5e" + idx + b"\x24"
            p = body.find(pat)
            while p >= 0:
                q = p + len(pat)
                if body[q + 1:q + 2 + len(idx)] == b"\x68" + idx:
                    found.append((q, body[q]))
                p = body.find(pat, p + 1)
        assert len(found) == 1, "%s: %d matches of findproperty / pushbyte / initproperty" % (name, len(found))
        out[pool] = found[0]
    return out


def unpack(gfx):
    assert gfx[:3] in (b"CFX", b"GFX"), gfx[:3]
    return gfx[:8], (zlib.decompress(gfx[8:]) if gfx[:3] == b"CFX" else gfx[8:])


def pools(gfx):
    _, body = unpack(gfx)
    return {k: v for k, (_, v) in _sites(body).items()}


def widen(gfx, provinces=0, regions=0):
    """The movie with the pools raised to at least `provinces` / `regions` (never lowered); None when vanilla's already fit."""
    head, body = unpack(gfx)
    sites = _sites(body)
    want = {"provinces": provinces, "regions": regions}
    b = bytearray(body)
    changed = False
    for pool, (off, cur) in sites.items():
        n = max(cur, int(want[pool]))
        if n > 127:
            raise ValueError("%s: %d does not fit a pushbyte (max 127)" % (POOLS[pool], n))
        if n != cur:
            b[off] = n
            changed = True
    if not changed:
        return None
    out = head + (zlib.compress(bytes(b), 9) if head[:3] == b"CFX" else bytes(b))
    got = pools(out)
    for pool in POOLS:
        assert got[pool] == max(sites[pool][1], int(want[pool])), (pool, got)
    assert len(unpack(out)[1]) == len(body) and struct.unpack_from("<I", out, 4) == struct.unpack_from("<I", gfx, 4)
    return out


def vanilla_movie():
    from asset_closure import Store
    from location_clone import DB
    _, _, data = Store(DB).read(MOVIE)
    assert data, MOVIE
    return data


def main(argv):
    if argv[:1] == ["pools"]:
        gfx = open(argv[1], "rb").read() if len(argv) > 1 else vanilla_movie()
        print(pools(gfx))
    elif argv[:1] == ["widen"] and len(argv) == 4:
        out = widen(vanilla_movie(), int(argv[2]), int(argv[3]))
        if out is None:
            print("vanilla's pools already fit: nothing written")
            return
        os.makedirs(os.path.dirname(os.path.abspath(argv[1])), exist_ok=True)
        open(argv[1], "wb").write(out)
        print("%s: %s" % (argv[1], pools(out)))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
