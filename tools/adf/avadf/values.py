"""Decode ADF instance data into Python values, and encode it back.

Value model (by type kind):

    primitive, enum, string hash, bitfield   int / float (NaNs keep their bits, see NaN32)
    struct                                   Struct  (dict of member name -> value)
    inline array                             list, or bytes for uint8/int8 elements
    array                                    Array   (list subclass, or Array.data bytes for 8-bit elements)
    string                                   Str     (str subclass)
    pointer / deferred pointer               Ptr, or None for null

Array, Str and Ptr objects carry identity: two references in the file that point at the same
data decode to the same object, and the encoder writes such shared data once, as the engine does.

The encoder reproduces the engine's writer, including its quirks, so that unmodified files
round-trip byte for byte:

  * every value is written in two passes. Pass 0 writes the value in place; pass 1 writes what
    it references, depth first. Referenced blocks are aligned to max(16, element alignment).
    After a block's pass 1, its pass 0 is written again so references inside it resolve.
  * an array's elements are written together (pass 0 for all), then each element's references.
  * plain-data (POD) inline arrays are written again during pass 1, which leaves an unused copy
    after the enclosing struct.
  * POD structs are written as a raw copy of their native bytes, padding included; the decoder
    keeps those bytes (Struct.raw) and the encoder patches member values over them.
  * references are offsets relative to the start of the instance; a reference to offset 0
    is stored as 1, and a reference to data not written yet is stored as 0xDEADBEAF.
"""
import math
import struct

from .types import Kind, PRIMITIVE_FORMATS, UNSIGNED_FORMATS

UNRESOLVED = 0xDEADBEAF


class Struct(dict):
    """A struct value. ``raw`` holds the original bytes of POD structs (and bitfield units)."""

    __slots__ = ("type", "raw")

    def __init__(self, type_, values=(), raw=None):
        super().__init__(values)
        self.type = type_
        self.raw = raw

    def __repr__(self):
        return f"{self.type.name}({dict.__repr__(self)})"

    __hash__ = object.__hash__
    __eq__ = object.__eq__


class Array(list):
    """Contents of an ADF array. For 8-bit element types, ``data`` holds the bytes instead.

    ``own_storage`` only matters for empty arrays: False means the engine's source data had a
    null pointer (shared by all such arrays), True means it had its own allocation. The two
    differ only in alignment padding; the decoder infers it when it can (see fit_layout).
    """

    __slots__ = ("type", "data", "own_storage")

    def __init__(self, type_, items=(), data=None, own_storage=False):
        super().__init__(items)
        self.type = type_
        self.data = data
        self.own_storage = own_storage

    def __len__(self):
        return len(self.data) if self.data is not None else list.__len__(self)

    def __iter__(self):
        return iter(self.data) if self.data is not None else list.__iter__(self)

    def __repr__(self):
        return f"{self.type.name}(len={len(self)})"

    __hash__ = object.__hash__
    __eq__ = object.__eq__


class Str(str):
    """A string with identity (shared strings are written once)."""

    __hash__ = object.__hash__
    __eq__ = object.__eq__


class Ptr:
    """A pointer. ``type_hash`` is set for deferred pointers (the target type is stored in the data)."""

    __slots__ = ("target", "type_hash")

    def __init__(self, target, type_hash=None):
        self.target = target
        self.type_hash = type_hash

    def __repr__(self):
        return f"Ptr({self.target!r})"


class NaN32(float):
    """A float NaN that remembers its exact bit pattern."""

    __slots__ = ("bits",)

    def __new__(cls, bits):
        self = super().__new__(cls, math.nan)
        self.bits = bits
        return self


_NULL = object()  # identity of empty arrays without own storage (the engine's null pointer)


def _prim_format(t):
    return PRIMITIVE_FORMATS.get(t.type_hash) or UNSIGNED_FORMATS[t.size]


# ---------------------------------------------------------------------------------------------
# Decoding

class Decoder:
    def __init__(self, lib, data, strings=None):
        self.lib = lib
        self.data = data
        self.strings = strings or {}
        self.cache = {}
        self.offsets = {}  # id(Array/Str/Ptr) -> offset it was read from

    def decode_root(self, type_hash):
        return self.value(self.lib[type_hash], 0)

    def _scalar(self, t, pos):
        fmt = _prim_format(t)
        (v,) = struct.unpack_from("<" + fmt, self.data, pos)
        if fmt in "fd" and v != v:
            (bits,) = struct.unpack_from("<I" if fmt == "f" else "<Q", self.data, pos)
            return NaN32(bits)
        return v

    def _scalars(self, t, pos, n):
        fmt = _prim_format(t)
        if fmt in "bB":
            return bytes(self.data[pos:pos + n])
        vals = list(struct.unpack_from(f"<{n}{fmt}", self.data, pos))
        if fmt in "fd":
            for i, v in enumerate(vals):
                if v != v:
                    vals[i] = self._scalar(t, pos + i * t.size)
        return vals

    def _u32(self, pos):
        return struct.unpack_from("<I", self.data, pos)[0]

    def value(self, t, pos):
        k = t.kind
        if k in (Kind.PRIMITIVE, Kind.ENUM, Kind.STRING_HASH, Kind.BITFIELD):
            return self._scalar(t, pos)
        if k == Kind.STRUCT:
            return self.struct(t, pos)
        if k == Kind.INLINE_ARRAY:
            et = self.lib[t.element_hash]
            if et.kind in (Kind.POINTER, Kind.STRING):  # stored as n u32 offsets, then n*4 zero bytes
                return [self.ref(et, pos + 4 * i) for i in range(t.element_count)]
            if et.kind in (Kind.PRIMITIVE, Kind.ENUM, Kind.STRING_HASH):
                return self._scalars(et, pos, t.element_count)
            return [self.value(et, pos + i * et.size) for i in range(t.element_count)]
        if k == Kind.ARRAY:
            off = self._u32(pos)
            count = self._u32(pos + 8)
            et = self.lib[t.element_hash]
            if count == 0:
                return Array(t)
            key = ("a", off, count, t.element_hash)
            arr = self.cache.get(key)
            if arr is None:
                arr = self.cache[key] = Array(t)
                self.offsets[id(arr)] = off
                if et.kind in (Kind.PRIMITIVE, Kind.ENUM, Kind.STRING_HASH):
                    v = self._scalars(et, off, count)
                    if isinstance(v, bytes):
                        arr.data = v
                    else:
                        arr.extend(v)
                else:
                    arr.extend(self.value(et, off + i * et.size) for i in range(count))
            return arr
        if k in (Kind.POINTER, Kind.STRING, Kind.DEFERRED):
            return self.ref(t, pos)
        raise NotImplementedError(f"type kind {k} ({t.name})")

    def ref(self, t, pos):
        off = self._u32(pos)
        if t.kind == Kind.STRING:
            key = ("s", off)
            s = self.cache.get(key)
            if s is None:
                end = self.data.index(b"\0", off)
                s = self.cache[key] = Str(bytes(self.data[off:end]).decode("utf-8", "surrogateescape"))
                self.offsets[id(s)] = off
            return s
        if off == 0:
            return None
        type_hash = self._u32(pos + 8) if t.kind == Kind.DEFERRED else None
        et = self.lib[type_hash if type_hash is not None else t.element_hash]
        key = ("p", off, et.type_hash)
        p = self.cache.get(key)
        if p is None:
            p = self.cache[key] = Ptr(None, type_hash)
            self.offsets[id(p)] = off
            p.target = self.value(et, off)
        return p

    def struct(self, t, pos):
        s = Struct(t)
        if t.is_pod:
            s.raw = bytes(self.data[pos:pos + t.size])
        units = {}
        for m in t.members:
            mt = self.lib[m.type_hash]
            mpos = pos + m.offset
            if mt.kind == Kind.BITFIELD:
                if mpos not in units:
                    units[mpos] = int.from_bytes(self.data[mpos:mpos + mt.size], "little")
                s[m.name] = (units[mpos] >> m.bit_offset) & ((1 << mt.element_count) - 1)
            else:
                s[m.name] = self.value(mt, mpos)
        if units and not t.is_pod:
            s.raw = {p - pos: v for p, v in units.items()}  # bitfield units by member offset
        return s


def decode_instance(adf, inst, lib=None, fit=True):
    """Decode one instance of an AdfFile into Python values.

    With ``fit``, also infers Array.own_storage for empty arrays so that encoding the unmodified
    values reproduces the original bytes (see fit_layout).
    """
    lib = lib or adf.type_library()
    dec = Decoder(lib, inst.data, adf.string_lookup())
    root = dec.decode_root(inst.type_hash)
    if fit:
        fit_layout(lib, inst.type_hash, root, inst.data, dec.offsets)
    return root


def fit_layout(lib, type_hash, root, original, offsets, max_tries=100000):
    """Choose Array.own_storage for empty arrays so the encoder reproduces ``original``.

    Whether an empty array had its own allocation in the engine only shows as alignment padding
    before the next block, so this encodes, finds the first block that landed before its
    original offset, and gives the closest preceding empty array its own storage. Returns True
    if the result is byte-identical.
    """
    tried = set()
    for _ in range(max_tries):
        log = []
        enc = Encoder(lib, log)
        start, end = enc.instance(lib[type_hash], root)
        if enc.buf[start:end] == original:
            return True
        bad = next((i for i, (kind, obj, rel) in enumerate(log)
                    if kind == "mark" and offsets.get(id(obj), rel) != rel), len(log))
        cand = next((obj for kind, obj, rel in reversed(log[:bad])
                     if kind == "skip" and id(obj) not in tried), None)
        if cand is None:
            return False
        cand.own_storage = True
        tried.add(id(cand))
    return False


# ---------------------------------------------------------------------------------------------
# Encoding

class Encoder:
    def __init__(self, lib, log=None):
        self.lib = lib
        self.log = log  # optional list of ("mark", obj, rel) / ("skip", array, rel) events
        self.buf = bytearray()
        self.pos = 0
        self.base = 0
        self.marks = {}
        self.keep = []  # keep marked objects alive so their ids stay unique
        self.string_hashes = []

    # stream primitives (mirror the engine's data stream)
    def write(self, b):
        end = self.pos + len(b)
        if end > len(self.buf):
            self.buf.extend(b"\0" * (end - len(self.buf)))
        self.buf[self.pos:end] = b
        self.pos = end

    def zeros(self, n):
        self.write(b"\0" * n)

    def align(self, n):
        if n:
            pad = -self.pos % n
            if pad:
                self.zeros(pad)

    def u32(self, v):
        self.write(struct.pack("<I", v))

    def mark(self, obj):
        rel = self.pos - self.base
        self.marks[id(obj)] = rel if rel else 1
        self.keep.append(obj)
        if self.log is not None:
            self.log.append(("mark", obj, rel))

    def marked(self, obj):
        return id(obj) in self.marks

    def ref(self, obj):
        return self.marks.get(id(obj), UNRESOLVED)

    # values
    def scalar(self, t, v):
        fmt = _prim_format(t)
        if isinstance(v, NaN32):
            self.write(v.bits.to_bytes(t.size, "little"))
        else:
            self.write(struct.pack("<" + fmt, v))

    def scalars(self, t, vals):
        fmt = _prim_format(t)
        if isinstance(vals, (bytes, bytearray)):
            self.write(vals)
        elif fmt in "fd" and any(isinstance(v, NaN32) for v in vals):
            for v in vals:
                self.scalar(t, v)
        else:
            self.write(struct.pack(f"<{len(vals)}{fmt}", *vals))

    def instance(self, t, root):
        self.align(16)
        start = self.pos
        self.base = start
        self.marks.clear()
        self.keep.clear()
        self.mark(root)
        self.value(t, 0, root)
        self.value(t, 1, root)
        end = self.pos
        self.pos = start
        self.value(t, 0, root)
        self.pos = end
        return start, end

    def value(self, t, p, v):
        self.align(t.align)
        k = t.kind
        if k in (Kind.PRIMITIVE, Kind.ENUM, Kind.BITFIELD):
            if p == 0:
                self.scalar(t, v)
        elif k == Kind.STRING_HASH:
            if p == 0:
                self.scalar(t, v)
            else:
                self.string_hashes.append(v)
        elif k == Kind.STRUCT:
            self.struct(t, p, v)
        elif k in (Kind.POINTER, Kind.DEFERRED):
            self.pointer(t, p, v)
        elif k == Kind.ARRAY:
            self.array(t, p, v)
        elif k == Kind.INLINE_ARRAY:
            self.inline_array(t, p, v)
        elif k == Kind.STRING:
            self.string(t, p, v)
        else:
            raise NotImplementedError(f"type kind {k} ({t.name})")

    def block(self, et, v):
        """Pass 0, pass 1, then pass 0 again so the block's own references resolve."""
        start = self.pos
        self.value(et, 0, v)
        self.value(et, 1, v)
        end = self.pos
        self.pos = start
        self.value(et, 0, v)
        self.pos = end

    def pointer(self, t, p, v):
        if p == 0:
            self.u32(self.ref(v) if v is not None else 0)
            if t.size == 8:
                self.zeros(4)
            elif t.kind == Kind.DEFERRED:
                self.zeros(4)
                self.u32(v.type_hash if v is not None else 0)
                self.zeros(4)
            return
        if v is None:
            return
        et = self.lib[v.type_hash if t.kind == Kind.DEFERRED else t.element_hash]
        self.align(max(et.align, 16))
        if self.marked(v):
            return
        self.mark(v)
        if et.kind in (Kind.PRIMITIVE, Kind.ENUM, Kind.STRING_HASH):
            if et.kind == Kind.STRING_HASH:
                self.string_hashes.append(v.target)
            self.scalar(et, v.target)
        else:
            self.block(et, v.target)

    def array(self, t, p, v):
        n = len(v)
        ident = v if n or v.own_storage else _NULL
        if p == 0:
            off = self.ref(ident)
            self.u32(off if n else 0)
            self.u32(0)
            self.u32(n)
            self.u32(0)
            return
        et = self.lib[t.element_hash]
        if self.marked(ident):
            if self.log is not None and self.pos % max(et.align, 16):
                self.log.append(("skip", v, self.pos - self.base))  # own_storage would add padding here
            return
        self.align(max(et.align, 16))
        self.mark(ident)
        items = v.data if v.data is not None else v
        if et.kind == Kind.STRING_HASH:
            self.string_hashes.extend(items)
        if et.is_pod and et.kind == Kind.STRUCT:
            for it in items:
                self.write(self.pod_bytes(et, it))
        elif et.kind in (Kind.PRIMITIVE, Kind.ENUM, Kind.STRING_HASH):
            self.scalars(et, items)
        else:
            start = self.pos
            for it in items:
                self.value(et, 0, it)
            for it in items:
                self.value(et, 1, it)
            end = self.pos
            self.pos = start
            for it in items:
                self.value(et, 0, it)
            self.pos = end

    def inline_array(self, t, p, v):
        et = self.lib[t.element_hash]
        if et.is_pod:  # the engine writes these in both passes
            if et.kind == Kind.STRUCT:
                for it in v:
                    self.write(self.pod_bytes(et, it))
            else:
                self.scalars(et, v)
        elif et.kind in (Kind.PRIMITIVE, Kind.ENUM):
            if p == 0:
                self.scalars(et, v)
        elif et.kind in (Kind.POINTER, Kind.STRING):
            narrow = type(et)(**{**et.__dict__, "size": 4, "align": 4})
            for it in v:
                self.value(narrow, p, it)
            self.zeros(4 * len(v))
        elif et.kind == Kind.STRING_HASH:
            if p == 0:
                self.string_hashes.extend(v)
                self.scalars(et, v)
        else:
            for it in v:
                self.value(et, p, it)

    def string(self, t, p, v):
        if p == 0:
            self.u32(self.ref(v))
            if t.size == 8:
                self.zeros(4)
            return
        if self.marked(v):
            return
        self.align(4)
        self.mark(v)
        self.write(str(v).encode("utf-8", "surrogateescape") + b"\0")

    def struct(self, t, p, v):
        if t.is_pod and p == 0:
            self.align(t.align)
            self.write(self.pod_bytes(t, v))
            self.align(t.align)
            return
        unit = None  # (stream position, size, value) of the bitfield unit being filled
        for m in t.members:
            if p == 0:
                self.align(m.align)
            mt = self.lib[m.type_hash]
            if mt.kind == Kind.BITFIELD and p == 0:
                if m.bit_offset == 0:
                    self._flush(unit)
                    base_bits = (v.raw or {}).get(m.offset, 0) if isinstance(v.raw, dict) else 0
                    unit = [self.pos, mt.size, base_bits]
                    self.pos += mt.size
                self.align(mt.align)
                if unit is not None:
                    mask = ((1 << mt.element_count) - 1) << m.bit_offset
                    unit[2] = (unit[2] & ~mask) | _bits(v[m.name], m, mt)
                continue
            self.value(mt, p, v[m.name])
        if p == 0:
            self._flush(unit)
            self.align(t.align)

    def _flush(self, unit):
        if unit:
            pos, size, val = unit
            here = self.pos
            self.pos = pos
            self.write(val.to_bytes(size, "little"))
            self.pos = max(here, self.pos)

    def pod_bytes(self, t, v):
        """Native bytes of a POD value: the original bytes with member values patched in."""
        if t.kind != Kind.STRUCT:
            enc = Encoder(self.lib)
            enc.scalar(t, v)
            return bytes(enc.buf)
        raw = bytearray(v.raw if isinstance(v.raw, (bytes, bytearray)) else bytes(t.size))
        for m in t.members:
            mt = self.lib[m.type_hash]
            val = v[m.name]
            if mt.kind == Kind.BITFIELD:
                unit = int.from_bytes(raw[m.offset:m.offset + mt.size], "little")
                mask = ((1 << mt.element_count) - 1) << m.bit_offset
                unit = (unit & ~mask) | _bits(val, m, mt)
                raw[m.offset:m.offset + mt.size] = unit.to_bytes(mt.size, "little")
                continue
            if mt.kind == Kind.STRUCT:
                b = self.pod_bytes(mt, val)
            elif mt.kind == Kind.INLINE_ARRAY:
                et = self.lib[mt.element_hash]
                if et.kind == Kind.STRUCT:
                    b = b"".join(self.pod_bytes(et, x) for x in val)
                else:
                    enc = Encoder(self.lib)
                    enc.scalars(et, val)
                    b = bytes(enc.buf)
            else:
                enc = Encoder(self.lib)
                enc.scalar(mt, val)
                b = bytes(enc.buf)
            raw[m.offset:m.offset + len(b)] = b
        return bytes(raw)


def _bits(value, m, mt):
    if not 0 <= value < (1 << mt.element_count):
        raise ValueError(f"{m.name} = {value} doesn't fit in {mt.element_count} bits")
    return value << m.bit_offset


def encode_instances(adf, values, lib=None):
    """Re-encode instance values (one per adf.instances entry, same order) into the AdfFile.

    Updates each Instance.data and rebuilds the string hash table from the hashes actually
    referenced (sorted, as the engine writes it). Returns the AdfFile.
    """
    lib = lib or adf.type_library()
    known = dict(adf.string_lookup())
    enc = Encoder(lib)
    spans = [enc.instance(lib[inst.type_hash], v) for inst, v in zip(adf.instances, values)]
    for inst, (s, e) in zip(adf.instances, spans):
        inst.data = bytes(enc.buf[s:e])
    used = sorted(set(enc.string_hashes))
    adf.string_hashes = [(h, known[h]) for h in used if h in known]
    return adf
