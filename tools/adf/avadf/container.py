"""ADF v4 container: header, instance table, type table, string hashes, name table.

Layout written by the engine (all offsets relative to the header):

    0x00  header (0x40 bytes) + NUL-terminated comment
          instance data, each instance aligned to 16
          instance table (aligned to 16), 0x18 bytes per entry
          type table
          string hash table (string, NUL, u64 hash), sorted by hash
          name table (u8 length per name, then the names, each NUL-terminated)
"""
import struct
from dataclasses import dataclass, field

from .hashing import hashlittle
from .types import TypeLibrary, read_types, write_type

MAGIC = b" FDA"
HEADER = struct.Struct("<4s10I5I")  # magic, version, 4 x (count, offset), name count/offset, total, 5 x 0
INSTANCE = struct.Struct("<IIIIQ")  # name hash, type hash, offset, size, name index


class AdfError(Exception):
    pass


@dataclass
class Instance:
    name: str
    type_hash: int
    data: bytes             # the instance's raw bytes (offsets inside are relative to its start)
    name_hash: int = None   # None = hashlittle(name)
    offset: int = 0         # offset in the file it was read from (informational)

    def __post_init__(self):
        if self.name_hash is None:
            self.name_hash = hashlittle(self.name)


@dataclass
class AdfFile:
    instances: list = field(default_factory=list)
    types: list = field(default_factory=list)
    string_hashes: list = field(default_factory=list)  # [(hash, string)] in file order
    comment: str = ""
    names: list = None  # original name table; None = rebuild in engine order on write
    header_tail: tuple = (0, 0, 0, 0, 0)

    # -- reading ---------------------------------------------------------
    @classmethod
    def from_bytes(cls, buf, base=0):
        buf = memoryview(buf).cast("B") if not isinstance(buf, (bytes, bytearray)) else buf
        if len(buf) - base < HEADER.size:
            raise AdfError("file too small for an ADF header")
        (magic, version, ic, io, tc, to, sc, so, nc, no, total, *tail) = HEADER.unpack_from(buf, base)
        if magic != MAGIC:
            if magic == MAGIC[::-1]:
                raise AdfError("big-endian ADF files are not supported")
            raise AdfError(f"not an ADF file (magic {magic!r})")
        if version != 4:
            raise AdfError(f"unsupported ADF version {version}")
        if base + total > len(buf):
            raise AdfError(f"truncated: header says {total} bytes, have {len(buf) - base}")
        end = buf.index(b"\0", base + HEADER.size)
        comment = bytes(buf[base + HEADER.size:end]).decode("utf-8", "replace")

        names = []
        if nc:
            lengths = buf[base + no:base + no + nc]
            p = base + no + nc
            for n in lengths:
                names.append(bytes(buf[p:p + n]).decode("utf-8", "replace"))
                p += n + 1

        types, _ = read_types(buf, base + to, tc, names) if tc else ([], 0)

        instances = []
        for i in range(ic):
            nh, th, off, size, ni = INSTANCE.unpack_from(buf, base + io + i * INSTANCE.size)
            instances.append(Instance(names[ni], th, bytes(buf[base + off:base + off + size]), nh, off))

        hashes = []
        p = base + so
        for _ in range(sc):
            e = buf.index(b"\0", p)
            s = bytes(buf[p:e]).decode("utf-8", "replace")
            (h,) = struct.unpack_from("<Q", buf, e + 1)
            hashes.append((h, s))
            p = e + 9

        return cls(instances, types, hashes, comment, names, tuple(tail))

    @classmethod
    def load(cls, path):
        with open(path, "rb") as f:
            return cls.from_bytes(f.read())

    # -- convenience -----------------------------------------------------
    def type_library(self, *extra):
        """TypeLibrary with this file's types (and types of ``extra`` AdfFiles, e.g. shared libraries)."""
        lib = TypeLibrary(self.types)
        for other in extra:
            lib.add(other.types)
        return lib

    def string_lookup(self):
        return {h: s for h, s in self.string_hashes}

    def instance(self, name):
        for inst in self.instances:
            if inst.name == name:
                return inst
        raise KeyError(name)

    # -- writing ---------------------------------------------------------
    def engine_name_order(self):
        """Names in the order the engine's writer adds them: instances, then each type and its members."""
        seen = {}
        for inst in self.instances:
            seen.setdefault(inst.name, None)
        for t in self.types:
            seen.setdefault(t.name, None)
            for m in t.members:
                seen.setdefault(m.name, None)
        return list(seen)

    def to_bytes(self):
        out = bytearray(HEADER.size)
        out += self.comment.encode("utf-8") + b"\0"

        offsets = []
        for inst in self.instances:
            _pad(out, 16)
            offsets.append(len(out))
            out += inst.data

        names = list(self.names) if self.names is not None else self.engine_name_order()
        index = {n: i for i, n in reversed(list(enumerate(names)))}

        def name_index(n):
            if n not in index:
                index[n] = len(names)
                names.append(n)
            return index[n]

        _pad(out, 16)
        io = len(out)
        for inst, off in zip(self.instances, offsets):
            out += INSTANCE.pack(inst.name_hash, inst.type_hash, off, len(inst.data), name_index(inst.name))

        to = len(out) if self.types else 0
        for t in self.types:
            write_type(out, t, name_index)

        so = len(out) if self.string_hashes else 0
        for h, s in self.string_hashes:
            out += s.encode("utf-8") + b"\0" + struct.pack("<Q", h)

        no = len(out)
        encoded = [n.encode("utf-8") for n in names]
        if any(len(n) > 255 for n in encoded):
            raise AdfError("names longer than 255 bytes can't be stored")
        out += bytes(len(n) for n in encoded)
        for n in encoded:
            out += n + b"\0"

        HEADER.pack_into(out, 0, MAGIC, 4, len(self.instances), io, len(self.types), to,
                         len(self.string_hashes), so, len(names), no, len(out), *self.header_tail)
        return bytes(out)

    def save(self, path):
        with open(path, "wb") as f:
            f.write(self.to_bytes())


def _pad(out, align):
    out += b"\0" * (-len(out) % align)
