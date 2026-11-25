# avadf

Reader and writer for **ADF** (Avalanche Data Format, version 4), the typed binary format
Just Cause 3 uses for most of its data: tuning files (`*tunec`), effects (`.effc`), terrain
patches (`.streampatch`), vehicle models (`.vmodc`), graphs (`.gsc`/`.gdc`), and more.

- Pure Python 3.10+, standard library only.
- **Byte-identical round trip**: decoding a file to Python values and encoding it again reproduces
  the original bytes, padding and the writer's quirks included. Tested on 9,525 JC3 files across
  24 formats (base game, patches, Sea Heist DLC, terrain).
- Files are self-describing (they carry their own type table), so no per-format code is needed.

Status: decoding and encoding of existing types is complete. Not supported yet: big-endian
(console) files, creating *new* struct types (their type hashes aren't derived yet), and
JSON-to-ADF import.

## Use

```bash
python -m avadf info  file.streampatch            # instances and their types
python -m avadf types file.streampatch            # the type table
python -m avadf dump  file.streampatch -i 2 -n 8  # decode an instance to JSON (arrays truncated)
python -m avadf roundtrip files...                # check decode+encode reproduces each file
```

```python
import avadf
from avadf import decode_instance, encode_instances

adf = avadf.load("patch_09_32_32.streampatch")
lib = adf.type_library()
values = [decode_instance(adf, inst, lib) for inst in adf.instances]

patch = values[2]                                  # a TerrainPatch struct
patch["TerrainMesh"][0]["TerrainPrimitive"][0]["MinW"] = -1.0

encode_instances(adf, values, lib)                 # re-lays out all instance data
adf.save("out.streampatch")
```

Value types: structs are `Struct` (a dict with `.type`), arrays are `Array` (a list; 8-bit
element arrays keep their bytes in `.data`), strings are `Str`, pointers are `Ptr` (`.target`),
inline arrays are plain lists (or `bytes`), and scalars are `int`/`float`. Two references to
the same data decode to the same Python object, and stay shared when written.

Types that live in a separate file (a type library) can be added with
`adf.type_library(other_adf, ...)`.

## Format

Little-endian. All offsets in the header and tables are relative to the start of the header.

### Header (0x40 bytes) and layout

| Offset | Field |
| --- | --- |
| 0x00 | magic `" FDA"` (bytes `20 46 44 41`) |
| 0x04 | version = 4 |
| 0x08 / 0x0C | instance count / offset |
| 0x10 / 0x14 | type count / offset (0 if none) |
| 0x18 / 0x1C | string hash count / offset (0 if none) |
| 0x20 / 0x24 | name count / offset |
| 0x28 | total file size |
| 0x2C | 5 × u32, zero |
| 0x40 | comment, NUL-terminated (usually empty) |

Then, in this order: instance data (each instance aligned to 16), the instance table (aligned
to 16), the type table, the string hash table and the name table.

- **Instance entry** (0x18 bytes): `u32 name_hash, u32 type_hash, u32 offset, u32 size, u64 name_index`.
  `name_hash = hashlittle(name)`.
- **Type entry** (0x28 bytes + members): `u32 kind, u32 size, u32 align, u32 type_hash, u64 name_index,
  u16 flags, u16 scalar, u32 element_hash, u32 element_count, u32 member_count`.
  Struct members are 0x20 bytes: `u64 name_index, u32 type_hash, u32 align, u32 offset, u32 default_type, u64 default_value`;
  for bitfield members the top byte of `offset` is the bit offset. Enum members are 0xC bytes:
  `u64 name_index, u32 value`.
- **String hash entry**: the string, NUL, then `u64 hash`. Sorted by hash. Maps string-hash values
  in the data back to their strings.
- **Name table**: one `u8` length per name, then each name followed by NUL. Names are added in the
  order the writer meets them: instance names, then each type's name followed by its member names.

Kinds: 0 primitive, 1 struct, 2 pointer, 3 array, 4 inline array, 5 string, 7 bitfield, 8 enum,
9 string hash, 10 deferred pointer. Flag `0x2` marks plain-data types.

Built-in types are not stored in files. Their hash is `hashlittle(f"{name}{kind}{size}{align}")`
(lookup3, seed 0): `uint8 int8 uint16 int16 uint32 int32 uint64 int64 float double` (kind 0),
`String` (kind 5, size 8), and `void` (kind 10, size 16, fixed hash `0xDEFE88ED`).

### Instance data

Data is laid out like the native structs. References are **offsets from the start of the
instance**:

| Kind | Stored as |
| --- | --- |
| pointer | `u32 offset, u32 0` (0 = null) |
| array | `u32 offset, u32 0, u32 count, u32 0` (offset 0 when empty) |
| string | `u32 offset, u32 0` → NUL-terminated string |
| deferred pointer | `u32 offset, u32 0, u32 type_hash, u32 0` |

The writer serializes in two passes. Pass 0 writes a value in place; pass 1 writes what it
references, depth first, each block aligned to max(16, element alignment). An array's elements
are written together, then each element's references in order. After a block's pass 1 its pass 0
is written again, so references inside it point at the right place. Data reached twice through
the same pointer is written once.

Quirks a byte-exact writer has to copy:

- Plain-data inline arrays (e.g. a `float[3]` bounding box) are written again in pass 1, leaving
  an unused copy after the struct's earlier references.
- Plain-data structs are copied raw from memory, padding bytes included.
- Empty arrays store offset 0 but still cost alignment padding in pass 1 if the engine's source
  vector had its own allocation. The decoder infers this per array (`Array.own_storage`).
- A reference to offset 0 of the instance is stored as 1. A reference to data that hadn't been
  written yet is stored as `0xDEADBEAF`.
- Inline arrays of pointers or strings are stored as `n` 4-byte offsets followed by `4n` zero bytes.

## Tests

```bash
python -m unittest discover -s tests                         # synthetic files, no game data needed
AVADF_CORPUS=path/to/unpacked/files python -m unittest discover -s tests   # also round-trip real files
```

## Credits

Rick Gibbed's [Gibbed.JustCause3](https://github.com/gibbed/Gibbed.JustCause3) tools documented
the container layout first. The writer rules here were worked out from the game's own serializer.
