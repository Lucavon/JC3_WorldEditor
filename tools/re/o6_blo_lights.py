"""O6: match the CDynamicLightObject nodes of vanilla .blo files to the distant-light list (lightinfo.npz).

Usage: python tools\\re\\o6_blo_lights.py <file.blo|dir> [...]
Prints per light: world pos (parent chain composed, row vectors), diffuse, multiplier, radius, has_distant_lod, CFFF8405,
and the nearest light-info entry; then fits colour/radius/id rules over all matches.
Needs build/o6/lightinfo.npz (o6_lightinfo.py npy).
"""
import os
import struct
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import rtpc  # noqa: E402
from asset_catalog import hashlittle  # noqa: E402


def H(s):
    return hashlittle(s.encode())


P = {k: H(k) for k in ("_class", "world", "diffuse", "multiplier", "radius", "has_distant_lod", "cull_distance",
                       "name", "is_spot_light", "on_during_daytime", "enabled")}
OID = 0xCFFF8405
EOID = 0x73D4D940


def f32(raw):
    return struct.unpack("<f", raw)[0]


def i32(raw):
    return struct.unpack("<i", raw)[0]


def lights(root):
    out = []

    def rec(n, parent_w):
        w = n.get(P["world"])
        W = None
        if w is not None:
            W = np.array(struct.unpack("<16f", w), np.float64).reshape(4, 4)
            if parent_w is not None:
                W = W @ parent_w
        cls = n.get(P["_class"])
        if cls == b"CDynamicLightObject":
            g = lambda k, f=f32: f(n.get(P[k])) if n.get(P[k]) is not None else None  # noqa: E731
            oid = n.get(OID)
            out.append({
                "pos": W[3, :3] if W is not None else None,
                "diffuse": struct.unpack("<3f", n.get(P["diffuse"])) if n.get(P["diffuse"]) else None,
                "mult": g("multiplier"), "radius": g("radius"), "cull": g("cull_distance"),
                "lod": g("has_distant_lod", i32), "spot": g("is_spot_light", i32),
                "day": g("on_during_daytime", i32), "enabled": g("enabled", i32),
                "oid": struct.unpack("<II", oid) if oid else None,
                "eoid": struct.unpack("<II", n.get(EOID)) if n.get(EOID) else None,
                "name": (n.get(P["name"]) or b"").decode("latin-1"),
            })
        for c in n.children:
            rec(c, W if W is not None else parent_w)
    rec(root, None)
    return out


def main(argv):
    files = []
    for p in argv:
        if os.path.isdir(p):
            files += [os.path.join(p, f) for f in sorted(os.listdir(p)) if f.endswith(".blo")]
        else:
            files.append(p)
    a = np.load(os.path.join(WS, "build", "o6", "lightinfo.npz"))
    pos = a["pos"].astype(np.float64)
    rows = []
    for f in files:
        L = lights(rtpc.parse(open(f, "rb").read()))
        print(f"== {os.path.basename(f)}: {len(L)} lights, has_distant_lod=1: {sum(1 for x in L if x['lod'] == 1)}")
        for x in L:
            if x["pos"] is None:
                continue
            d = np.linalg.norm(pos - x["pos"], axis=1)
            i = int(np.argmin(d))
            hit = d[i] < 0.05
            oid = x["oid"]
            print(f"  {x['name'][:28]:28s} lod {x['lod']} spot {x['spot']} r {x['radius']} m {x['mult']} "
                  f"diff {tuple(round(v, 2) for v in x['diffuse'])} oid {oid[0]:08x}:{oid[1]:08x} | "
                  + (f"info #{i} rgb {a['rgb'][i].tolist()} r {a['radius'][i]} id {int(a['id'][i]):016x}" if hit
                     else f"no entry (nearest {d[i]:.2f} m)"))
            rows.append((x, i if hit else None))
    # fits
    hits = [(x, i) for x, i in rows if i is not None]
    miss_lod1 = sum(1 for x, i in rows if i is None and x["lod"] == 1)
    hit_lod0 = sum(1 for x, i in hits if x["lod"] == 0)
    print(f"\nlights {len(rows)}; in list {len(hits)}; lod=1 but not in list {miss_lod1}; lod=0 but in list {hit_lod0}")
    if not hits:
        return
    rad_ok = sum(1 for x, i in hits if int(a["radius"][i]) == min(255, int(round(x["radius"]))))
    rad_tr = sum(1 for x, i in hits if int(a["radius"][i]) == min(255, int(x["radius"])))
    print(f"radius u8 == round(radius): {rad_ok}/{len(hits)}; == int(radius): {rad_tr}/{len(hits)}")
    # colour = diffuse * multiplier * k ?
    ks = []
    for x, i in hits:
        dm = np.array(x["diffuse"]) * x["mult"]
        c = a["rgb"][i].astype(np.float64)
        m = dm > 0.05
        if m.any():
            ks.append((c[m] / dm[m]).mean())
    ks = np.array(ks)
    print(f"rgb / (diffuse*multiplier): mean {ks.mean():.2f} std {ks.std():.2f} min {ks.min():.2f} max {ks.max():.2f}")
    for k in (255 / 8.0, 255 / 8.5, 255 / 9.0, 30.0, 32.0, 25.5):
        err = []
        for x, i in hits:
            dm = np.array(x["diffuse"]) * x["mult"]
            err.append(np.abs(np.minimum(255, np.floor(dm * k + 0.5)) - a["rgb"][i]).max())
            pass
        err = np.array(err)
        print(f"  k={k:.3f}: exact(round) {int((err == 0).sum())}/{len(err)}, max err {err.max()}")
    # id relation
    idm = 0
    for x, i in hits:
        o0, o1 = x["oid"]
        lid = int(a["id"][i])
        cands = {"(o1<<32|o0)<<16": ((o1 << 32 | o0) << 16) & (2**64 - 1),
                 "(o0<<32|o1)<<16": ((o0 << 32 | o1) << 16) & (2**64 - 1),
                 "o1<<32|o0": o1 << 32 | o0, "o0<<32|o1": o0 << 32 | o1}
        for k, v in cands.items():
            if v == lid:
                idm += 1
                if idm <= 3:
                    print(f"  id rule {k}: {o0:08x}:{o1:08x} -> {lid:016x}")
                break
        else:
            if idm == 0:
                print(f"  id ? oid {o0:08x}:{o1:08x} eoid {x['eoid']} info {lid:016x}")
    print(f"id matched by a simple rule: {idm}/{len(hits)}")


if __name__ == "__main__":
    main(sys.argv[1:])
