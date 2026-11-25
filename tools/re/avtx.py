"""AVTX (.ddsc) texture header: parse, rebuild byte-identically, and make new fully inline textures (asset-pipeline T7).

Usage (from workspace/):
  python tools/re/avtx.py info <file.ddsc> [...]
  python tools/re/avtx.py check <db>       every top-level vanilla .ddsc: parse -> write header == original 128 bytes?

Header (0x80 bytes, layout from RBM-Importer's AVTeX port + vanilla files):
  0x00 'AVTX', u16 version (1), u8 type (meaning open: 0-18 in vanilla; UI map 4, 2048 diffuse atlas 6, horizon map 10),
       u8 (2; 3 in 8 files), u32 DXGI format (71 BC1, 77 BC3, 80 BC4, 87 BGRA8, ...)
  0x0C u16 width, u16 height, u16 depth, u16 flags (0x40 = cubemap, 0x8 = sRGB: every vanilla _dif / _met has it, no _nrm /
       _glo / mask does; without it an sRGB-valued texture draws washed out, R3 atlas in-game 2026-10-19; 0x1 open), 0x14 u8 mip count, u8 mips stored in the .ddsc,
  0x16 10 bytes (0 in the samples), 0x20 8 stream elements x 12 B: u32 offset, u32 size, u16 alignment, u8, u8 external
  (1 = the element lives in the sibling .hmddsc, offset relative to it). Data starts at 0x80.
A new texture made by `make()` keeps every mip inline in one element (like textures/ui/world_map.ddsc: 1 element at 0x80),
so it needs no .hmddsc; the type byte (and byte 7) are copied from a vanilla texture of the same role (`like=`).
Checked: all 1,597 top-level vanilla .ddsc headers rebuild byte-identically (`check`).
"""
import os
import struct
import sys

HEADER = 0x80


def parse(d):
    assert d[:4] == b"AVTX", d[:4]
    h = {}
    h["version"], h["dim"], h["b7"], h["fmt"] = struct.unpack_from("<HBBI", d, 4)
    h["width"], h["height"], h["depth"], h["flags"] = struct.unpack_from("<4H", d, 12)
    h["mips"], h["inline_mips"] = d[20], d[21]
    h["pad"] = d[22:32]
    h["elements"] = [struct.unpack_from("<IIHBB", d, 32 + 12 * i) for i in range(8)]
    h["tail"] = d[32 + 96:HEADER]
    return h


def write_header(h):
    out = bytearray(b"AVTX" + struct.pack("<HBBI", h["version"], h["dim"], h["b7"], h["fmt"]))
    out += struct.pack("<4H", h["width"], h["height"], h["depth"], h["flags"]) + bytes((h["mips"], h["inline_mips"]))
    out += h["pad"]
    for e in h["elements"]:
        out += struct.pack("<IIHBB", *e)
    out += h["tail"]
    assert len(out) == HEADER
    return bytes(out)


def make(width, height, fmt, mip_data, like, flags=0):
    """New inline texture: mip_data = [bytes of mip 0 (largest), mip 1, ...] already block-compressed in `fmt`; `like` =
    the bytes (or header) of a vanilla .ddsc of the same role, whose type byte and byte 7 are copied. flags: 0x8 for
    colour data stored as sRGB (diffuse), 0 for linear data.
    One element holding all mips, alignment 16, as the vanilla single-element files."""
    data = b"".join(mip_data)
    ref = parse(like)
    h = {"version": 1, "dim": ref["dim"], "b7": ref["b7"], "fmt": fmt, "width": width, "height": height, "depth": 1, "flags": flags,
         "mips": len(mip_data), "inline_mips": len(mip_data), "pad": bytes(10),
         "elements": [(HEADER, len(data), 16, 0, 0)] + [(0, 0, 0, 0, 0)] * 7, "tail": b""}
    return write_header(h) + data


def main(argv):
    if argv[:1] == ["info"]:
        for f in argv[1:]:
            d = open(f, "rb").read()
            h = parse(d)
            print(os.path.basename(f), f"fmt {h['fmt']} {h['width']}x{h['height']}x{h['depth']} flags {h['flags']:#x} "
                  f"mips {h['mips']} inline {h['inline_mips']} dim {h['dim']} b7 {h['b7']} size {len(d)}")
            for e in h["elements"]:
                if e[1]:
                    print("   element offset %#x size %d align %d %d external %d" % e)
            print("   header rebuild identical:", write_header(h) == d[:HEADER])
        return
    if argv[:1] == ["check"]:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import sqlite3
        from asset_catalog import GAME
        con = sqlite3.connect(argv[1])
        rows = con.execute("""SELECT e.archive, e.offset FROM entry e JOIN name n ON n.hash = e.hash
                              JOIN (SELECT hash, MIN(prio) p FROM entry GROUP BY hash) w ON e.hash = w.hash AND e.prio = w.p
                              WHERE n.name LIKE '%.ddsc'""").fetchall()
        ok = bad = 0
        fmts, dims, b7s, tails = {}, {}, {}, 0
        handles = {}
        for arc, off in rows:
            f = handles.get(arc) or handles.setdefault(arc, open(os.path.join(GAME, arc[:-4] + ".arc"), "rb"))
            f.seek(off)
            d = f.read(HEADER)
            if d[:4] != b"AVTX":
                continue
            h = parse(d)
            ok += write_header(h) == d
            bad += write_header(h) != d
            fmts[h["fmt"]] = fmts.get(h["fmt"], 0) + 1
            dims[h["dim"]] = dims.get(h["dim"], 0) + 1
            b7s[h["b7"]] = b7s.get(h["b7"], 0) + 1
            tails += any(h["pad"]) or any(h["tail"])
        print(f"{ok + bad} top-level .ddsc: header rebuild identical {ok}, different {bad}; non-zero pad/tail {tails}")
        print("formats", dict(sorted(fmts.items())), "dim byte", dims, "byte 7", b7s)
        return
    sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
