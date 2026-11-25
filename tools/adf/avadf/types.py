"""ADF type definitions: the on-disk type table plus the engine's built-in types."""
import struct
from dataclasses import dataclass, field
from enum import IntEnum

from .hashing import hashlittle


class Kind(IntEnum):
    PRIMITIVE = 0
    STRUCT = 1
    POINTER = 2
    ARRAY = 3        # {u32 offset, u32 0, u32 count, u32 0}
    INLINE_ARRAY = 4  # fixed-length array stored in place
    STRING = 5       # {u32 offset, u32 0} -> NUL-terminated string
    BITFIELD = 7
    ENUM = 8
    STRING_HASH = 9
    DEFERRED = 10    # {u32 offset, u32 0, u32 type hash, u32 0}: pointer whose type is stored in the data


# TypeDef.flags bits
FLAG_POD = 0x2  # plain data: written as a raw copy of the native struct


@dataclass
class Member:
    name: str
    type_hash: int
    align: int
    offset: int        # byte offset within the struct
    bit_offset: int    # for bitfield members, stored in the top byte of the on-disk offset
    default_type: int  # 0 = none, 1 = inline value, 2 = reference (meaning not decoded yet)
    default_value: int

    STRUCT = struct.Struct("<QIIIIQ")


@dataclass
class EnumMember:
    name: str
    value: int

    STRUCT = struct.Struct("<QI")


@dataclass
class TypeDef:
    kind: int
    size: int
    align: int
    type_hash: int
    name: str
    flags: int = 0
    scalar: int = 0        # 0 = signed/other, 1 = unsigned, 2 = float (built-ins); 1 on bitfields/string hashes
    element_hash: int = 0  # element type (arrays, pointers), or extra id for string hashes
    element_count: int = 0  # inline array length, or bit count for bitfields
    members: list = field(default_factory=list)  # Member, or EnumMember for enums
    builtin: bool = False

    HEADER = struct.Struct("<IIIIQHHIII")

    @property
    def is_pod(self):
        return bool(self.flags & FLAG_POD)

    def __repr__(self):
        return f"<TypeDef {self.name} {Kind(self.kind).name} {self.type_hash:08x}>"


# name, kind, size, scalar, flags (engine order; hash = hashlittle(f"{name}{kind}{size}{align}"))
_BUILTINS = [
    ("uint8", 0, 1, 1, 3), ("int8", 0, 1, 0, 3),
    ("uint16", 0, 2, 1, 3), ("int16", 0, 2, 0, 3),
    ("uint32", 0, 4, 1, 3), ("int32", 0, 4, 0, 3),
    ("uint64", 0, 8, 1, 3), ("int64", 0, 8, 0, 3),
    ("float", 0, 4, 2, 3), ("double", 0, 8, 2, 3),
    ("String", 5, 8, 0, 0),
]
VOID_HASH = 0xDEFE88ED  # 'void' (deferred pointer) gets a fixed hash instead of the formula

PRIMITIVE_FORMATS = {}  # type hash -> struct format char


def _make_builtins():
    out = {}
    for name, kind, size, scalar, flags in _BUILTINS:
        h = hashlittle(f"{name}{kind}{size}{size}")
        out[h] = TypeDef(kind, size, size, h, name, flags, scalar, builtin=True)
        if kind == Kind.PRIMITIVE:
            PRIMITIVE_FORMATS[h] = {"uint8": "B", "int8": "b", "uint16": "H", "int16": "h",
                                    "uint32": "I", "int32": "i", "uint64": "Q", "int64": "q",
                                    "float": "f", "double": "d"}[name]
    out[VOID_HASH] = TypeDef(Kind.DEFERRED, 16, 8, VOID_HASH, "void", 0, 0, builtin=True)
    return out


BUILTINS = _make_builtins()
UNSIGNED_FORMATS = {1: "B", 2: "H", 4: "I", 8: "Q"}


class TypeLibrary:
    """Type lookup by hash: built-ins, then types from one or more ADF files."""

    def __init__(self, types=()):
        self.types = dict(BUILTINS)
        self.add(types)

    def add(self, types):
        for t in types:
            self.types.setdefault(t.type_hash, t)

    def __getitem__(self, type_hash):
        try:
            return self.types[type_hash]
        except KeyError:
            raise KeyError(f"unknown ADF type {type_hash:08x} (missing type library?)") from None

    def get(self, type_hash):
        return self.types.get(type_hash)

    def by_name(self, name):
        return [t for t in self.types.values() if t.name == name]


def read_types(buf, pos, count, names):
    """Parse ``count`` type definitions at ``pos``. Returns (types, end position)."""
    types = []
    for _ in range(count):
        kind, size, align, h, ni, flags, scalar, eh, ec, mc = TypeDef.HEADER.unpack_from(buf, pos)
        pos += TypeDef.HEADER.size
        t = TypeDef(kind, size, align, h, names[ni], flags, scalar, eh, ec)
        for _ in range(mc):
            if kind == Kind.ENUM:
                ni, value = EnumMember.STRUCT.unpack_from(buf, pos)
                pos += EnumMember.STRUCT.size
                t.members.append(EnumMember(names[ni], value))
            else:
                ni, th, malign, off, dt, dv = Member.STRUCT.unpack_from(buf, pos)
                pos += Member.STRUCT.size
                t.members.append(Member(names[ni], th, malign, off & 0xFFFFFF, off >> 24, dt, dv))
        types.append(t)
    return types, pos


def write_type(out, t, name_index):
    out += TypeDef.HEADER.pack(t.kind, t.size, t.align, t.type_hash, name_index(t.name), t.flags,
                               t.scalar, t.element_hash, t.element_count, len(t.members))
    for m in t.members:
        if t.kind == Kind.ENUM:
            out += EnumMember.STRUCT.pack(name_index(m.name), m.value)
        else:
            out += Member.STRUCT.pack(name_index(m.name), m.type_hash, m.align,
                                      m.offset | (m.bit_offset << 24), m.default_type, m.default_value)
