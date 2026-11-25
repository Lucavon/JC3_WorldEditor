"""Command line: python -m avadf <command> ..."""
import argparse
import base64
import json
import os
import sys

from . import AdfFile, Kind, decode_instance, roundtrip
from .values import Array, NaN32, Ptr, Struct


def to_plain(v, lookup=None, max_items=None, _seen=None):
    """Values -> JSON-friendly data (bytes become base64, string hashes get their string if known)."""
    _seen = set() if _seen is None else _seen
    if isinstance(v, Struct):
        return {k: to_plain(x, lookup, max_items, _seen) for k, x in v.items()}
    if isinstance(v, Array) and v.data is not None:
        v = v.data
    if isinstance(v, (bytes, bytearray)):
        if max_items is not None and len(v) > max_items:
            return f"<{len(v)} bytes: {bytes(v[:max_items]).hex(' ')} ...>"
        return {"base64": base64.b64encode(v).decode()}
    if isinstance(v, list):
        items = v if max_items is None else v[:max_items]
        out = [to_plain(x, lookup, max_items, _seen) for x in items]
        if len(items) < len(v):
            out.append(f"... {len(v) - len(items)} more")
        return out
    if isinstance(v, Ptr):
        if id(v) in _seen:
            return "<cycle>"
        _seen.add(id(v))
        return {"ptr": to_plain(v.target, lookup, max_items, _seen)}
    if isinstance(v, NaN32):
        return {"nan_bits": v.bits}
    if isinstance(v, float):
        return v if v == v and abs(v) != float("inf") else repr(v)
    if isinstance(v, str):
        return str(v)
    return v


def cmd_info(args):
    for path in args.files:
        adf = AdfFile.load(path)
        lib = adf.type_library()
        print(f"{path}: {len(adf.instances)} instances, {len(adf.types)} types, "
              f"{len(adf.string_hashes)} string hashes" + (f", comment {adf.comment!r}" if adf.comment else ""))
        for inst in adf.instances:
            t = lib.get(inst.type_hash)
            print(f"  {inst.name!r}: {t.name if t else '%08x' % inst.type_hash} "
                  f"@ 0x{inst.offset:x}, {len(inst.data)} bytes")


def cmd_types(args):
    adf = AdfFile.load(args.file)
    lib = adf.type_library()
    for t in adf.types:
        extra = ""
        if t.kind in (Kind.ARRAY, Kind.POINTER, Kind.INLINE_ARRAY):
            et = lib.get(t.element_hash)
            extra = f" of {et.name if et else '%08x' % t.element_hash}"
            if t.kind == Kind.INLINE_ARRAY:
                extra += f" x{t.element_count}"
        print(f"{t.name}: {Kind(t.kind).name.lower()} size={t.size} align={t.align} "
              f"hash={t.type_hash:08x} flags={t.flags:#x}{extra}")
        for m in t.members:
            if t.kind == Kind.ENUM:
                print(f"    {m.name} = {m.value}")
                continue
            mt = lib.get(m.type_hash)
            bits = f".{m.bit_offset}" if m.bit_offset else ""
            default = f" default({m.default_type})={m.default_value:#x}" if m.default_type else ""
            print(f"    +0x{m.offset:x}{bits} {m.name}: {mt.name if mt else '%08x' % m.type_hash}{default}")


def cmd_dump(args):
    adf = AdfFile.load(args.file)
    lib = adf.type_library(*[AdfFile.load(p) for p in args.types])
    lookup = adf.string_lookup()
    out = {}
    for inst in adf.instances:
        if args.instance is not None and inst.name != args.instance:
            continue
        out[inst.name] = to_plain(decode_instance(adf, inst, lib, fit=False), lookup,
                                  None if args.full else args.max_items)
    json.dump(out, sys.stdout, indent=1, ensure_ascii=False)
    print()


def cmd_roundtrip(args):
    failed = 0
    for path in args.files:
        with open(path, "rb") as f:
            data = f.read()
        try:
            ok = roundtrip(data) == data
            msg = "ok" if ok else "MISMATCH"
        except Exception as e:  # report and keep going over a batch
            ok, msg = False, f"error: {e}"
        failed += not ok
        if not ok or args.verbose:
            print(f"{path}: {msg}")
    print(f"{len(args.files) - failed}/{len(args.files)} byte-identical")
    return 1 if failed else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="avadf", description="Avalanche Data Format (ADF v4) tool")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("info", help="list instances")
    p.add_argument("files", nargs="+")
    p.set_defaults(fn=cmd_info)
    p = sub.add_parser("types", help="print the type table")
    p.add_argument("file")
    p.set_defaults(fn=cmd_types)
    p = sub.add_parser("dump", help="decode instances to JSON")
    p.add_argument("file")
    p.add_argument("-i", "--instance", help="only this instance (by name)")
    p.add_argument("-n", "--max-items", type=int, default=16, help="truncate arrays (default 16)")
    p.add_argument("--full", action="store_true", help="don't truncate; bytes as base64")
    p.add_argument("-t", "--types", action="append", default=[], help="extra ADF file with type definitions")
    p.set_defaults(fn=cmd_dump)
    p = sub.add_parser("roundtrip", help="check decode+encode reproduces each file byte for byte")
    p.add_argument("files", nargs="+")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(fn=cmd_roundtrip)
    args = ap.parse_args(argv)
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
