"""Tests. Run: python -m unittest discover -s tests   (from the tools/adf directory)

Synthetic tests build ADF files from scratch. To also round-trip real game files, set
AVADF_CORPUS to a directory (searched recursively for files starting with the ADF magic).
"""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import avadf  # noqa: E402
from avadf import AdfFile, Array, Instance, Kind, Ptr, Str, Struct, TypeDef  # noqa: E402
from avadf.types import BUILTINS, FLAG_POD, Member  # noqa: E402
from avadf.values import Encoder, decode_instance, encode_instances  # noqa: E402

H = {t.name: t.type_hash for t in BUILTINS.values()}


def member(name, type_hash, align, offset, bit=0):
    return Member(name, type_hash, align, offset, bit, 0, 0)


def make_types():
    vec3 = TypeDef(Kind.INLINE_ARRAY, 12, 4, 0x1001, "IA[float]", FLAG_POD, 0, H["float"], 3)
    bits = TypeDef(Kind.BITFIELD, 4, 4, 0x1002, "uint32: 5", 0x1, 1, 0, 5)
    point = TypeDef(Kind.STRUCT, 16, 4, 0x1003, "Point", 0x8003, members=[
        member("Pos", vec3.type_hash, 4, 0),
        member("Id", H["uint16"], 2, 12),
    ])
    a_u8 = TypeDef(Kind.ARRAY, 16, 8, 0x1004, "A[uint8]", 0, 0, H["uint8"])
    a_point = TypeDef(Kind.ARRAY, 16, 8, 0x1005, "A[Point]", 0, 0, point.type_hash)
    p_point = TypeDef(Kind.POINTER, 8, 8, 0x1006, "P[Point]", 0, 0, point.type_hash)
    shash = TypeDef(Kind.STRING_HASH, 4, 4, 0x1007, "StringHash", 0x1, 1, 0x48C5294D)
    a_str = TypeDef(Kind.ARRAY, 16, 8, 0x1008, "A[String]", 0, 0, H["String"])
    root = TypeDef(Kind.STRUCT, 120, 8, 0x1000, "Root", 0x8000, members=[
        member("Count", H["uint32"], 4, 0),
        member("Scale", H["float"], 4, 4),
        member("Name", H["String"], 8, 8),
        member("Blob", a_u8.type_hash, 8, 16),
        member("Points", a_point.type_hash, 8, 32),
        member("Origin", vec3.type_hash, 4, 48),
        member("Low", bits.type_hash, 4, 60, 0),
        member("High", bits.type_hash, 4, 60, 5),
        member("Tag", shash.type_hash, 4, 64),
        member("Best", p_point.type_hash, 8, 72),
        member("Labels", a_str.type_hash, 8, 80),
        member("Empty", a_point.type_hash, 8, 96),
        member("Alias", H["String"], 8, 112),
    ])
    return [root, a_u8, a_point, point, vec3, bits, shash, p_point, a_str]


def make_values(types):
    t = {x.name: x for x in types}

    def point(x, i):
        return Struct(t["Point"], {"Pos": [x, x + 1, x + 2], "Id": i}, raw=bytes(16))

    pts = Array(t["A[Point]"], [point(1.0, 1), point(4.0, 2)])
    name = Str("hello")
    return Struct(t["Root"], {
        "Count": 2, "Scale": 0.5, "Name": name,
        "Blob": Array(t["A[uint8]"], data=b"\x01\x02\x03"),
        "Points": pts,
        "Origin": [7.5, 8.5, 9.5],
        "Low": 7, "High": 20,
        "Tag": avadf.hashlittle("tag"),
        "Best": Ptr(pts[1]),
        "Labels": Array(t["A[String]"], [Str("a"), Str("bc")]),
        "Empty": Array(t["A[Point]"]),
        "Alias": name,  # shared with Name: written once
    })


def build_file():
    types = make_types()
    adf = AdfFile(types=types, string_hashes=[(avadf.hashlittle("tag"), "tag")])
    adf.instances.append(Instance("root", 0x1000, b""))
    encode_instances(adf, [make_values(types)])
    return adf


class SyntheticTests(unittest.TestCase):
    def test_hashlittle(self):
        self.assertEqual(avadf.hashlittle(""), 0xDEADBEEF)
        self.assertEqual(BUILTINS[0x7515A207].name, "float")
        self.assertEqual(BUILTINS[0x8955583E].name, "String")

    def test_build_and_decode(self):
        data = build_file().to_bytes()
        adf = avadf.load(data)
        v = decode_instance(adf, adf.instances[0])
        self.assertEqual(v["Count"], 2)
        self.assertEqual(v["Name"], "hello")
        self.assertIs(v["Name"], v["Alias"])
        self.assertEqual(v["Blob"].data, b"\x01\x02\x03")
        self.assertEqual([p["Id"] for p in v["Points"]], [1, 2])
        self.assertEqual(v["Points"][1]["Pos"], [4.0, 5.0, 6.0])
        self.assertEqual((v["Low"], v["High"]), (7, 20))
        self.assertEqual(adf.string_lookup()[v["Tag"]], "tag")
        self.assertEqual(v["Best"].target["Id"], 2)
        self.assertEqual(list(v["Labels"]), ["a", "bc"])
        self.assertEqual(len(v["Empty"]), 0)

    def test_roundtrip_is_identical(self):
        data = build_file().to_bytes()
        self.assertEqual(avadf.roundtrip(data), data)

    def test_container_roundtrip(self):
        data = build_file().to_bytes()
        self.assertEqual(avadf.load(data).to_bytes(), data)

    def test_layout_quirks(self):
        data = build_file().to_bytes()
        adf = avadf.load(data)
        inst = adf.instances[0].data
        # the shared string is stored once
        self.assertEqual(inst.count(b"hello\0"), 1)
        # the POD inline array Origin is written again in pass 1, leaving a second copy
        self.assertEqual(inst.count(struct.pack("<3f", 7.5, 8.5, 9.5)), 2)
        # array references are offsets from the instance start, aligned to 16
        off, count = struct.unpack_from("<I4xI", inst, 32)
        self.assertEqual((off % 16, count), (0, 2))

    def test_edit(self):
        data = build_file().to_bytes()
        adf = avadf.load(data)
        v = decode_instance(adf, adf.instances[0])
        v["Blob"].data = bytes(range(100))
        v["Points"].append(Struct(v["Points"][0].type, {"Pos": [9.0, 9.0, 9.0], "Id": 3}))
        v["Name"] = Str("renamed")
        encode_instances(adf, [v])
        again = avadf.load(adf.to_bytes())
        w = decode_instance(again, again.instances[0])
        self.assertEqual(w["Blob"].data, bytes(range(100)))
        self.assertEqual([p["Id"] for p in w["Points"]], [1, 2, 3])
        self.assertEqual((w["Name"], w["Alias"]), ("renamed", "hello"))
        self.assertEqual(w["Best"].target["Id"], 2)

    def test_bitfield_overflow_raises(self):
        adf = build_file()
        v = decode_instance(adf, adf.instances[0])
        v["High"] = 32
        with self.assertRaises(ValueError):
            encode_instances(adf, [v])

    def test_nan_bits_survive(self):
        enc = Encoder(avadf.TypeLibrary())
        t = BUILTINS[H["float"]]
        enc.scalar(t, avadf.NaN32(0x7FC01234))
        self.assertEqual(bytes(enc.buf), struct.pack("<I", 0x7FC01234))


@unittest.skipUnless(os.environ.get("AVADF_CORPUS"), "set AVADF_CORPUS to a directory of game files")
class CorpusTests(unittest.TestCase):
    def test_corpus_roundtrip(self):
        root = os.path.abspath(os.environ["AVADF_CORPUS"])
        if os.name == "nt":
            root = "\\\\?\\" + root  # long paths
        failures, total = [], 0
        for dirpath, _, files in os.walk(root):
            for f in files:
                path = os.path.join(dirpath, f)
                with open(path, "rb") as fh:
                    data = fh.read()
                if data[:4] != b" FDA":
                    continue
                total += 1
                try:
                    if avadf.roundtrip(data) != data:
                        failures.append(path)
                except Exception as e:
                    failures.append(f"{path}: {e}")
        self.assertGreater(total, 0)
        self.assertEqual(failures, [], f"{len(failures)}/{total} files differ")


if __name__ == "__main__":
    unittest.main()
