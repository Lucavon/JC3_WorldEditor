"""patchdiff: what differs between two terrain .streampatch files (or two folders of them), block by block, buffer by buffer, field by field.

Byte diffs alone tell nothing about a port. This decodes both files (tools/adf avadf), inflates every zlib buffer, types it (vertices, quad
infos, atlas textures, floats ...) and compares the typed arrays: for each differing field it prints how many elements differ, the first one
(texel x/y, vertex or quad index), the largest delta and, for floats, the largest ULP distance. A buffer whose bytes differ only in the
compressed form (same content, other zlib stream) is reported as "encoding only".

    python tools/bench/patchdiff.py A B [--detail N] [--json OUT] [--quiet]

A and B are files or folders (files are paired by name). Exit status 0 = all identical, 1 = something differs. From Python:
    r = patchdiff.compare(path_a, path_b)        # r["equal"], r["fields"] (list of dicts), r["only_a"], r["only_b"]
    print(patchdiff.render(r))

Fields are tagged: "data" (content), "size" (Size / MemorySize / Uncompressed* / DynamicMemoryRequirements: they follow the content or
the compressed length), "encoding" (same content, other compressed bytes). A file that differs in "size" or "encoding" only has the
same decoded content."""
import json
import os
import sys
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
from avadf import AdfFile, decode_instance  # noqa: E402
from avadf.values import Array, Struct  # noqa: E402

# TerrainMesh buffers: field -> (numpy dtype, element name). IndexTypeSize 4 changes Indices to u4 (read from the mesh).
MESH_DTYPES = {
    "Indices": (np.dtype("<u2"), "index"),
    "Vertices": (np.dtype([("vid", "<u4"), ("u", "<u2"), ("v", "<u2")]), "vertex"),
    "Vertices2": (np.dtype([("x", "<u2"), ("y", "<u2"), ("z", "<u2"), ("w", "<u2"), ("dx", "i1"), ("dy", "i1"), ("dz", "i1"), ("dw", "i1")]), "position"),
    "QuadInfos": (np.dtype([("start", "<u4"), ("count", "<u4"), ("s0", "<u2"), ("t0", "<u2"), ("s1", "<u2"), ("t1", "<u2"),
                            ("sphere", "<u4"), ("metric", "<f4")]), "quad"),
    "TriangleIndices": (np.dtype("<u4"), "triangle"),
    "GroupTriIndices": (np.dtype("u1"), "triangle"),
}
# atlas textures of TerrainPatch: name -> (data field, channel dtype by bytes per texel)
TEXTURES = {
    "TerrainDisplacementTexture": "Displacement",
    "TerrainNormalTexture": "NormalTexture",
}
TEXTURE_DTYPE = {  # bytes per texel -> dtype (a texel = one element; 4 bytes = RGBA u8 unless named in U32)
    1: np.dtype("u1"), 2: np.dtype("<u2"), 4: np.dtype([("r", "u1"), ("g", "u1"), ("b", "u1"), ("a", "u1")]),
}
U32_TEXTURES = {"TerrainMaterialDuplexTexture"}
SIZE_NAMES = {"Size", "MemorySize", "DynamicMemoryRequirements", "ResourceContainerSizeUnpacked"}


def _tag(path):
    leaf = path.rsplit(".", 1)[-1]
    return "size" if leaf in SIZE_NAMES or leaf.startswith("Uncompressed") else "data"


def _inflate(data):
    try:
        return zlib.decompress(bytes(data))
    except zlib.error:
        return bytes(data)


def _typed(raw, dtype, extra_shape=None):
    n = len(raw) // dtype.itemsize
    if n * dtype.itemsize != len(raw):
        return np.frombuffer(raw, np.uint8), "byte"       # does not fit the layout (a new buffer format): compare as bytes
    a = np.frombuffer(raw, dtype, n)
    if extra_shape is not None:
        a = a.reshape(extra_shape)
    return a, None


class Leaf:
    __slots__ = ("path", "kind", "value", "raw", "dims", "elem", "packed")

    def __init__(self, path, kind, value, raw=None, dims=None, elem="element", packed=None):
        self.path, self.kind, self.value, self.raw, self.dims, self.elem, self.packed = path, kind, value, raw, dims, elem, packed


def _table(arr):
    """A list of Structs of numbers / lists of numbers -> numpy structured array (floats as float64), or None."""
    if not len(arr) or not all(isinstance(x, Struct) for x in arr):
        return None
    keys = list(arr[0].keys())
    cols = []
    for k in keys:
        vals = [x[k] for x in arr]
        if all(isinstance(v, (bool, int, np.integer)) for v in vals):
            cols.append((k, np.asarray(vals, dtype=np.int64 if min(vals) < 0 or max(vals) < 2 ** 63 else np.uint64)))
        elif all(isinstance(v, (int, float, np.integer, np.floating)) for v in vals):
            cols.append((k, np.asarray(vals, dtype=np.float64)))
        elif all(isinstance(v, (list, tuple, Array)) and not isinstance(v, Struct) and all(isinstance(e, (int, float)) for e in v) for v in vals):
            if len({len(v) for v in vals}) != 1:       # lists of unequal length (the points of the audio zones): no table, the caller walks the records
                return None
            cols.append((k, np.asarray([list(v) for v in vals], dtype=np.float64)))
        else:
            return None
    return cols


def collect(path):
    """{leaf path: Leaf} of one patch file."""
    adf = AdfFile.load(path)
    lib = adf.type_library()
    leaves = {}
    count = {}

    def add(l):
        leaves[l.path] = l

    def walk(v, p, owner, field):
        if isinstance(v, Struct):
            tname = v.type.name if hasattr(v.type, "name") else ""
            for k, x in v.items():
                walk(x, p + "." + str(k), tname, str(k))
            return
        if isinstance(v, Array):
            if v.data is not None:                      # a byte buffer (almost always zlib)
                buffer_leaf(v, p, owner, field)
                return
            tab = _table(v)
            if tab is not None:
                add(Leaf(p, "table", tab, dims=(len(v),), elem="element"))
                return
            if all(isinstance(e, (int, float)) for e in v):
                add(Leaf(p, "array", np.asarray(list(v), dtype=np.float64 if any(isinstance(e, float) for e in v) else np.int64), dims=(len(v),)))
                return
            for i, e in enumerate(v):
                walk(e, "%s[%d]" % (p, i), owner, field)
            return
        if isinstance(v, (list, tuple)):
            if all(isinstance(e, (int, float)) for e in v):
                add(Leaf(p, "array", np.asarray(list(v), dtype=np.float64 if any(isinstance(e, float) for e in v) else np.int64), dims=(len(v),)))
            else:
                for i, e in enumerate(v):
                    walk(e, "%s[%d]" % (p, i), owner, field)
            return
        if isinstance(v, (bytes, bytearray)):
            add(Leaf(p, "bytes", np.frombuffer(bytes(v), np.uint8), dims=(len(v),), elem="byte"))
            return
        add(Leaf(p, "scalar", v))

    ctx = {}

    def buffer_leaf(arr, p, owner, field):
        packed = bytes(arr.data)
        raw = _inflate(packed)
        dtype, elem, dims = None, "byte", None
        mesh = ctx.get("mesh")
        if owner == "TerrainMesh" and field in MESH_DTYPES:
            dtype, elem = MESH_DTYPES[field]
            if field == "Indices" and mesh is not None and mesh.get("IndexTypeSize") == 4:
                dtype = np.dtype("<u4")
        elif ctx.get("tex") and field in ("Displacement", "NormalTexture", "Data"):
            t = ctx["tex"]
            w, h = t["Width"], t["Height"]
            bpp = (len(raw) // (w * h)) if w * h and len(raw) % (w * h) == 0 else 0
            name = ctx["texname"]
            dtype = np.dtype("<u4") if (name in U32_TEXTURES and bpp == 4) else TEXTURE_DTYPE.get(bpp)
            if dtype is not None:
                a, bad = _typed(raw, dtype, (h, w))
                add(Leaf(p, "texture", a, raw=raw, dims=(h, w), elem="texel", packed=packed))
                return
        if dtype is not None:
            a, bad = _typed(raw, dtype)
            if bad is None:
                add(Leaf(p, "buffer", a, raw=raw, dims=(len(a),), elem=elem, packed=packed))
                return
        add(Leaf(p, "bytes", np.frombuffer(raw, np.uint8), raw=raw, dims=(len(raw),), elem="byte", packed=packed))

    for inst in adf.instances:
        name = lib[inst.type_hash].name
        n = count.get(name, 0)
        count[name] = n + 1
        v = decode_instance(adf, inst, lib, fit=False)
        base = "%s[%d]" % (name, n) if name in ("StreamPatchBlockHeader", "InstanceDataPatch") or n else name
        if name == "TerrainPatch":
            for k, x in v.items():
                if k == "TerrainMesh":
                    for mi, mesh in enumerate(x):
                        ctx["mesh"] = mesh
                        walk(mesh, "%s.TerrainMesh[%d]" % (base, mi), "", "")
                    ctx["mesh"] = None
                elif isinstance(x, Struct) and k in ("TerrainDisplacementTexture", "TerrainNormalTexture", "TerrainTriangleMapTexture", "TerrainMaterialDuplexTexture",
                                                    "TerrainColorTexture", "TerrainQualityTexture", "TerrainIndirectionTexture", "TerrainSSDFAtlas",
                                                    "BakedDetailedDisplacementTexture"):
                    ctx["tex"], ctx["texname"] = x, k
                    walk(x, "%s.%s" % (base, k), k, "")
                    ctx["tex"] = None
                else:
                    walk(x, "%s.%s" % (base, k), "TerrainPatch", k)
        else:
            walk(v, base, name, "")
    return leaves, os.path.getsize(path)


# ------------------------------------------------------------------ comparison

def _ulp(a, b):
    """Largest ULP distance between two float arrays (float32 when both round-trip through float32, else float64)."""
    a, b = np.asarray(a, np.float64), np.asarray(b, np.float64)
    f32 = np.array_equal(a.astype(np.float32).astype(np.float64), a) and np.array_equal(b.astype(np.float32).astype(np.float64), b)
    dt, it = (np.float32, np.int32) if f32 else (np.float64, np.int64)
    ia, ib = a.astype(dt).view(it).astype(np.int64), b.astype(dt).view(it).astype(np.int64)
    ia = np.where(ia < 0, -(2 ** (31 if f32 else 63)) - ia, ia)      # monotone order of the bit patterns
    ib = np.where(ib < 0, -(2 ** (31 if f32 else 63)) - ib, ib)
    return int(np.abs(ia - ib).max()) if len(ia) else 0


def _scalar_pair(a, b):
    if isinstance(a, float) and isinstance(b, float) and a != a and b != b:
        return True
    return a == b


def _structured_diff(a, b):
    """Differences of two same-shape (possibly structured) arrays: (mask of differing elements, per-column info)."""
    if a.dtype.names:
        mask = np.zeros(a.shape, bool)
        cols = {}
        for n in a.dtype.names:
            x, y = a[n], b[n]
            if x.dtype.kind == "f":
                d = (x.view("u%d" % x.dtype.itemsize) != y.view("u%d" % y.dtype.itemsize))
            else:
                d = x != y
            if d.any():
                cols[n] = (x, y, d)
            mask |= d
        return mask, cols
    if a.dtype.kind == "f":
        d = a.view("u%d" % a.dtype.itemsize) != b.view("u%d" % b.dtype.itemsize)
    else:
        d = a != b
    return d, {None: (a, b, d)}


def _fmt(v):
    if isinstance(v, (np.floating, float)):
        return "%.9g" % v
    if isinstance(v, (np.integer, int)):
        iv = int(v)
        return "%d (0x%x)" % (iv, iv & 0xFFFFFFFF) if abs(iv) > 255 else str(iv)
    return str(v)


def _where(idx, dims, elem):
    if dims is not None and len(dims) == 2 and elem == "texel":
        return "texel x=%d y=%d" % (idx[1], idx[0])
    return "%s %d" % (elem, idx[0] if len(idx) == 1 else int(np.ravel_multi_index(idx, dims)))


def compare_leaf(la, lb):
    """None when equal, else a dict describing the difference of two leaves of the same path."""
    path = la.path
    if la.kind in ("scalar",) or lb.kind in ("scalar",):
        if la.kind == lb.kind and _scalar_pair(la.value, lb.value):
            return None
        return {"path": path, "tag": _tag(path), "what": "value", "a": str(la.value), "b": str(lb.value)}
    if la.kind == "table":
        ca, cb = dict(la.value), dict(lb.value)
        if list(ca) != list(cb) or any(ca[k].shape != cb[k].shape for k in ca if k in cb):
            na, nb = la.dims[0], lb.dims[0]
            return {"path": path, "tag": "data", "what": "layout", "a": "%d records" % na, "b": "%d records" % nb}
        parts, any_rows = [], np.zeros(la.dims[0], bool)
        for k in ca:
            x, y = ca[k], cb[k]
            d = (x.view("u8") != y.view("u8")) if x.dtype.kind == "f" else (x != y)
            rows = d.any(axis=1) if d.ndim > 1 else d
            if not rows.any():
                continue
            any_rows |= rows
            i = int(np.argmax(rows))
            xv, yv = x[i], y[i]
            line = "%s: %d of %d records differ, first record %d (%s -> %s)" % (
                k, int(rows.sum()), la.dims[0], i, _fmt(xv) if np.ndim(xv) == 0 else list(np.round(np.asarray(xv, float), 6)),
                _fmt(yv) if np.ndim(yv) == 0 else list(np.round(np.asarray(yv, float), 6)))
            if x.dtype.kind == "f":
                line += ", max |delta| %.6g, max ULP %d" % (float(np.abs(x[rows] - y[rows]).max()), _ulp(x[rows].ravel(), y[rows].ravel()))
            else:
                line += ", max |delta| %d" % int(np.abs(x[rows].astype(np.int64) - y[rows].astype(np.int64)).max())
            parts.append(line)
        if not parts:
            return None
        return {"path": path, "tag": "data", "what": "records", "count": int(any_rows.sum()), "total": la.dims[0],
                "first": "record %d" % int(np.argmax(any_rows)), "detail": parts}
    # arrays / buffers / textures / bytes
    a, b = la.value, lb.value
    out = {"path": path, "tag": "data", "what": "content"}
    if a.shape != b.shape:
        if a.ndim == 2 and la.kind == "texture" and b.ndim == 2:
            out.update(what="shape", a="%dx%d" % (a.shape[1], a.shape[0]), b="%dx%d" % (b.shape[1], b.shape[0]))
            return out
        n = min(len(a), len(b))
        out.update(what="length", a="%d %ss" % (len(a), la.elem), b="%d %ss" % (len(b), lb.elem))
        a, b = a[:n], b[:n]
        out["prefix"] = n
        if n == 0:
            return out
        mask, cols = _structured_diff(a, b)
        out["prefix_equal"] = not bool(mask.any())
        if not mask.any():
            return out
        # fall through to describe the common prefix too
    mask, cols = _structured_diff(a, b)
    if not mask.any():
        if la.packed is not None and lb.packed is not None and la.packed != lb.packed and out["what"] == "content":
            return {"path": path, "tag": "encoding", "what": "encoding", "a": "%d B compressed" % len(la.packed), "b": "%d B compressed" % len(lb.packed)}
        return None if out["what"] == "content" else out
    n = int(mask.sum())
    idx = np.unravel_index(int(np.argmax(mask)), mask.shape)
    out.update(count=n, total=int(mask.size), first=_where(idx, la.dims if len(mask.shape) == len(la.dims or ()) else None, la.elem))
    det = []
    for name, (x, y, d) in cols.items():
        xs, ys = x[d], y[d]
        i = tuple(int(v) for v in np.unravel_index(int(np.argmax(d)), d.shape))
        line = "%s%d %s differ, first %s -> %s" % ((name + ": ") if name else "", int(d.sum()), la.elem + "s", _fmt(x[i]), _fmt(y[i]))
        if x.dtype.kind == "f":
            line += ", max |delta| %.6g, max ULP %d" % (float(np.abs(xs.astype(np.float64) - ys.astype(np.float64)).max()), _ulp(xs, ys))
        elif x.dtype.kind in "iu":
            delta = np.abs(xs.astype(np.int64) - ys.astype(np.int64))
            line += ", max |delta| %d" % int(delta.max())
        det.append(line)
    out["detail"] = det
    if la.raw is not None and lb.raw is not None and a.dtype.kind in "iu" and not a.dtype.names:
        out["bytes_differ"] = int((np.frombuffer(la.raw[:min(len(la.raw), len(lb.raw))], np.uint8) != np.frombuffer(lb.raw[:min(len(la.raw), len(lb.raw))], np.uint8)).sum())
    elif la.raw is not None and lb.raw is not None:
        m = min(len(la.raw), len(lb.raw))
        out["bytes_differ"] = int((np.frombuffer(la.raw[:m], np.uint8) != np.frombuffer(lb.raw[:m], np.uint8)).sum()) + abs(len(la.raw) - len(lb.raw))
    return out


def compare(path_a, path_b):
    """Compare two patch files. {"a", "b", "equal", "bytes_equal", "size": [a, b], "fields": [...], "only_a": [...], "only_b": [...]}"""
    with open(path_a, "rb") as f:
        da = f.read()
    with open(path_b, "rb") as f:
        db = f.read()
    res = {"a": path_a, "b": path_b, "bytes_equal": da == db, "size": [len(da), len(db)], "fields": [], "only_a": [], "only_b": []}
    if da == db:
        res["equal"] = True
        return res
    la, _ = collect(path_a)
    lb, _ = collect(path_b)
    res["only_a"] = sorted(set(la) - set(lb))
    res["only_b"] = sorted(set(lb) - set(la))
    for p in la:
        if p in lb:
            d = compare_leaf(la[p], lb[p])
            if d is not None:
                res["fields"].append(d)
    res["equal"] = False
    if not res["fields"] and not res["only_a"] and not res["only_b"]:
        res["note"] = "decoded content equal; the file bytes differ (container layout or padding)"
    return res


def render(r, detail=True):
    name = os.path.basename(r["a"])
    if r.get("equal"):
        return "%s: IDENTICAL (%d bytes)" % (name, r["size"][0])
    lines = ["%s: DIFFERENT, %d vs %d bytes (%+d)" % (name, r["size"][0], r["size"][1], r["size"][1] - r["size"][0])]
    data = [f for f in r["fields"] if f["tag"] == "data"]
    sizes = [f for f in r["fields"] if f["tag"] == "size"]
    enc = [f for f in r["fields"] if f["tag"] == "encoding"]
    if r.get("note"):
        lines.append("  " + r["note"])
    for f in data + enc:
        head = "  [%s] %s" % (f["tag"], f["path"])
        if f["what"] == "value":
            lines.append("%s: %s -> %s" % (head, f["a"], f["b"]))
        elif f["what"] in ("length", "shape", "layout", "encoding"):
            lines.append("%s: %s %s -> %s" % (head, f["what"], f["a"], f["b"]) + ("; common prefix %s" % ("equal" if f.get("prefix_equal") else "differs") if "prefix" in f else ""))
        else:
            lines.append("%s: %d of %d differ, first %s%s" % (head, f["count"], f["total"], f["first"],
                                                              (", %d byte(s) of the inflated buffer" % f["bytes_differ"]) if "bytes_differ" in f else ""))
        if detail:
            for d in f.get("detail", []):
                lines.append("      " + d)
    if sizes:
        lines.append("  [size] " + "; ".join("%s %s -> %s" % (f["path"], f.get("a"), f.get("b")) for f in sizes))
    for p in r["only_a"]:
        lines.append("  only in A: " + p)
    for p in r["only_b"]:
        lines.append("  only in B: " + p)
    return "\n".join(lines)


def compare_dirs(da, db, names=None):
    names_a = {n for n in os.listdir(da) if n.endswith(".streampatch")}
    names_b = {n for n in os.listdir(db) if n.endswith(".streampatch")}
    both = sorted(names_a & names_b if names is None else set(names) & names_a & names_b)
    return {"results": [compare(os.path.join(da, n), os.path.join(db, n)) for n in both],
            "only_a": sorted(names_a - names_b), "only_b": sorted(names_b - names_a)}


def tally(results):
    """{field path (index-free): files that differ} over a list of compare() results, 'data' and 'size' tags apart."""
    t = {}
    for r in results:
        seen = set()
        for f in r["fields"]:
            key = "[%s] %s" % (f["tag"], f["path"])
            if key not in seen:
                seen.add(key)
                t[key] = t.get(key, 0) + 1
    return t


def main(argv):
    if len(argv) < 2 or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    detail = 3
    out = None
    quiet = False
    pos = []
    it = iter(argv)
    for a in it:
        if a == "--detail":
            detail = int(next(it))
        elif a == "--json":
            out = next(it)
        elif a == "--quiet":
            quiet = True
        else:
            pos.append(a)
    a, b = pos
    results = []
    if os.path.isdir(a) and os.path.isdir(b):
        d = compare_dirs(a, b)
        results = d["results"]
        differ = [r for r in results if not r["equal"]]
        for r in differ[:detail] if not quiet else []:
            print(render(r))
        print("%d files compared: %d identical, %d different; only in A: %d, only in B: %d" % (
            len(results), len(results) - len(differ), len(differ), len(d["only_a"]), len(d["only_b"])))
        if differ:
            print("fields that differ (number of files):")
            for k, v in sorted(tally(differ).items(), key=lambda kv: -kv[1]):
                print("  %5d  %s" % (v, k))
        bad = bool(differ or d["only_a"] or d["only_b"])
    else:
        r = compare(a, b)
        results = [r]
        print(render(r))
        bad = not r["equal"]
    if out:
        with open(out, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1, default=str)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
