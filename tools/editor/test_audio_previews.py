"""R3-r1: tools/editor/audio_previews.py (FSB5 Vorbis -> Ogg in pure Python). Run: python tools/editor/test_audio_previews.py
Reads the game's archives (never writes them); without the game files only the header checks run."""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import audio_previews as ap  # noqa: E402


def pages(data):
    """(header type, granule, body length, crc ok) of every Ogg page."""
    out, pos = [], 0
    while pos < len(data):
        assert data[pos:pos + 4] == b"OggS", "page %d starts at %d" % (len(out), pos)
        htype, gran, n = data[pos + 5], struct.unpack_from("<q", data, pos + 6)[0], data[pos + 26]
        lac = data[pos + 27:pos + 27 + n]
        end = pos + 27 + n + sum(lac)
        page = bytearray(data[pos:end])
        crc = struct.unpack_from("<I", page, 22)[0]
        struct.pack_into("<I", page, 22, 0)
        out.append((htype, gran, sum(lac), ap._crc(bytes(page)) == crc))
        pos = end
    return out


class Headers(unittest.TestCase):
    def test_every_known_setup_header_has_modes(self):
        bad = [crc for crc, h in ap.SETUP_HEADERS.items() if not ap.mode_blockflags(h)]
        self.assertEqual(bad, [])

    def test_ogg_crc_is_the_ogg_polynomial(self):
        self.assertEqual(ap._crc(b"OggS"), 0x5FB0A94F)  # libogg's table (poly 0x04C11DB7, no reflection, init 0)


@unittest.skipUnless(ap.find_file("sound/fmod_banks/music_stingers.bank"), "no game archives")
class Rebuild(unittest.TestCase):
    def test_a_stinger_becomes_valid_ogg(self):
        f = ap.read_bank("music_stingers")
        s = min(f.samples, key=lambda x: x.samples)
        data = ap.to_ogg(s)
        ps = pages(data)
        self.assertTrue(all(p[3] for p in ps), "every page's CRC")
        self.assertTrue(ps[0][0] & 2 and ps[-1][0] & 4, "first page BOS, last page EOS")
        last = ps[-1][1]
        self.assertLessEqual(abs(last - s.samples), ap.BLOCK_LONG, "the final granule is the sample count (%d vs %d)" % (last, s.samples))


if __name__ == "__main__":
    unittest.main()
