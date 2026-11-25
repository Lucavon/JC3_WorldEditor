"""Music previews for the editor's option picker (UI round 3, R3-r1 / R3-h): the game's music is Vorbis in FSB5 inside FMOD Studio
banks (sound/fmod_banks/music_*.bank in the archives). This turns one bank sample into a plain .ogg the editor can play.

    python tools/editor/audio_previews.py list  <bank name>             # the samples of a bank: name, seconds, channels, rate
    python tools/editor/audio_previews.py ogg   <bank name> <sample> <out.ogg>   # one sample as Ogg Vorbis
    python tools/editor/audio_previews.py banks                          # the music banks: archive, size, samples, codec
    python tools/editor/audio_previews.py track <track> <out.ogg>        # a music track's preview (R3-h: the option picker's player)
    python tools/editor/audio_previews.py tracks                         # the track -> sample mapping of every music option

<bank name> = music_exploration, music_combat, ... (the file sound/fmod_banks/<name>.bank, read straight from the game's archives,
never written). The FSB5 parsing and the Vorbis setup headers FMOD strips are python-fsb5's (tools/third_party/python-fsb5, MIT);
the Ogg pages are written here in pure Python (no libogg / libvorbis): the identification header is rebuilt (block sizes 256 / 2048,
as python-fsb5 does), the setup header comes from the lookup by the sample's CRC32, and each audio packet's granule position follows
from its block size, read from the setup header's mode list (parsed from its end, like ffmpeg's vorbis_parser).
"""
import glob
import os
import re
import struct
import sys
import zlib  # noqa: F401  (crc32 of Ogg is not zlib's: see _crc below)

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "third_party", "python-fsb5"))
sys.path.insert(0, os.path.join(HERE, "..", "re"))
import fsb5  # noqa: E402
from fsb5.vorbis_headers import lookup as SETUP_HEADERS  # noqa: E402

GAME = os.path.normpath(os.path.join(HERE, "..", "..", ".."))
MUSIC_BANKS = ("music_exploration", "music_combat", "music_settlement", "music_mission", "music_challenge", "music_stingers",
               "music_ui", "music_mograph", "music_easter_egg", "diegetic_music")
BLOCK_SHORT, BLOCK_LONG = 0x100, 0x800


# --- reading a bank from the archives ------------------------------------------------------------------------------------------------

def _tables():
    out = []
    for t in sorted(glob.glob(os.path.join(GAME, "*_win64", "*.tab")) + glob.glob(os.path.join(GAME, "dlc_win64", "*", "*.tab"))):
        out.append(t)
    return out


def find_file(path):
    """(archive path, offset, size) of a game file, or None. The archives are read only."""
    from asset_catalog import hashlittle
    h = struct.pack("<I", hashlittle(path.encode()))
    for t in _tables():
        d = open(t, "rb").read()
        i = 12
        while True:
            j = d.find(h, i)
            if j < 0:
                break
            if (j - 12) % 12 == 0:
                _, o, s = struct.unpack_from("<III", d, j)
                return t[:-4] + ".arc", o, s
            i = j + 1
    return None


def read_bank(name):
    """The FSB5 inside sound/fmod_banks/<name>.bank."""
    hit = find_file("sound/fmod_banks/%s.bank" % name)
    if hit is None:
        raise SystemExit("bank %s not found in the game archives" % name)
    arc, o, s = hit
    with open(arc, "rb") as f:
        f.seek(o)
        data = f.read(s)
    i = data.find(b"FSB5")
    if i < 0:
        raise SystemExit("bank %s holds no FSB5" % name)
    return fsb5.FSB5(data[i:])


# --- Vorbis setup header: the modes' block flags, read from the packet's end --------------------------------------------------------

def mode_blockflags(setup):
    """Block flag (0 short, 1 long) of every mode of a Vorbis setup header. The modes are the last field of the packet (each 41 bits:
    blockflag 1, windowtype 16 = 0, transformtype 16 = 0, mapping 8), followed by the framing bit; reading the bits backwards finds
    them without decoding the codebooks (ffmpeg libavcodec/vorbis_parser.c, parse_setup_header)."""
    bits = []
    for byte in reversed(setup):
        for k in range(7, -1, -1):
            bits.append((byte >> k) & 1)
    pos = 0
    while pos < len(bits) - 97 and not bits[pos]:  # skip the padding up to the framing bit
        pos += 1
    pos += 1
    start = pos

    def take(n):
        nonlocal pos
        v = 0
        for _ in range(n):
            v = (v << 1) | bits[pos]
            pos += 1
        return v

    count = 0
    found = 0
    while len(bits) - pos >= 97:
        if take(8) > 63 or take(16) or take(16):
            break
        take(1)
        count += 1
        if count > 64:
            break
        save = pos
        if take(6) + 1 == count:
            found = count
        pos = save
    if not found:
        raise ValueError("no mode list found at the end of the setup header")
    pos = start
    flags = [0] * found
    for i in range(found - 1, -1, -1):
        take(40)
        flags[i] = take(1)
    return flags


def ilog(v):
    n = 0
    while v:
        n += 1
        v >>= 1
    return n


# --- Ogg pages ---------------------------------------------------------------------------------------------------------------------

def _crc_table():
    t = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            r = ((r << 1) ^ 0x04C11DB7) if r & 0x80000000 else (r << 1)
        t.append(r & 0xFFFFFFFF)
    return t


_CRC = _crc_table()


def _crc(data):
    c = 0
    for b in data:
        c = ((c << 8) & 0xFFFFFFFF) ^ _CRC[((c >> 24) & 0xFF) ^ b]
    return c


class OggWriter:
    """Packets in, Ogg pages out: one logical stream, pages of at most ~4 KB (a page ends after a packet or at 255 segments)."""

    def __init__(self, serial=0x4A433300):
        self.serial = serial
        self.seq = 0
        self.out = bytearray()
        self._segs = []
        self._body = bytearray()
        self._granule = -1
        self._first = True
        self._cont = False

    def packet(self, data, granule, flush=False, eos=False):
        n = len(data)
        lac = [255] * (n // 255) + [n % 255]
        pos = 0
        for i, v in enumerate(lac):
            if len(self._segs) == 255:  # a page is full in the middle of a packet: it continues on the next page
                self._page(eos=False, granule=-1 if i < len(lac) else self._granule)
                self._cont = True
            self._segs.append(v)
            self._body += data[pos:pos + v]
            pos += v
        self._granule = granule
        if flush or eos or len(self._body) >= 4096:
            self._page(eos=eos, granule=self._granule)

    def _page(self, eos, granule):
        if not self._segs:
            return
        htype = (1 if self._cont else 0) | (2 if self._first else 0) | (4 if eos else 0)
        head = struct.pack("<4sBBqIIIB", b"OggS", 0, htype, granule, self.serial, self.seq, 0, len(self._segs)) + bytes(self._segs)
        page = bytearray(head + self._body)
        struct.pack_into("<I", page, 22, _crc(page))
        self.out += page
        self.seq += 1
        self._segs, self._body, self._first, self._cont = [], bytearray(), False, False

    def finish(self):
        self._page(eos=True, granule=self._granule)
        return bytes(self.out)


def id_header(channels, rate):
    return (b"\x01vorbis" + struct.pack("<IBIiii", 0, channels, rate, 0, 0, 0) +
            bytes([(ilog(BLOCK_LONG) - 1) << 4 | (ilog(BLOCK_SHORT) - 1), 1]))


def comment_header(vendor=b"jc3 editor audio preview"):
    return b"\x03vorbis" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", 0) + b"\x01"


def to_ogg(sample):
    """A python-fsb5 Vorbis sample as Ogg Vorbis bytes."""
    vd = sample.metadata.get(fsb5.MetadataChunkType.VORBISDATA)
    if vd is None:
        raise ValueError("sample %s has no Vorbis data chunk" % sample.name)
    setup = SETUP_HEADERS.get(vd.crc32)
    if setup is None:
        raise ValueError("no setup header known for crc32 %d (sample %s)" % (vd.crc32, sample.name))
    flags = mode_blockflags(setup)
    mbits = ilog(len(flags) - 1)
    w = OggWriter()
    w.packet(id_header(sample.channels, sample.frequency), 0, flush=True)
    w.packet(comment_header(), 0)
    w.packet(setup, 0, flush=True)
    data = sample.data
    pos = 0
    granule = 0
    prev = 0
    packets = []
    while pos + 2 <= len(data):
        n = struct.unpack_from("<H", data, pos)[0]
        if n == 0:
            break
        packets.append(data[pos + 2:pos + 2 + n])
        pos += 2 + n
    for k, p in enumerate(packets):
        mode = (p[0] >> 1) & ((1 << mbits) - 1) if mbits else 0
        size = BLOCK_LONG if flags[mode] else BLOCK_SHORT
        granule = granule + (size + prev) // 4 if prev else 0
        prev = size
        w.packet(p, granule, eos=k == len(packets) - 1)
    return w.finish()


# --- music tracks -> a preview sample -----------------------------------------------------------------------------------------------
# A CMusicTrack names an FMOD event; events reach samples through the bank metadata (not parsed). The preview picks a sample by name
# (the picker shows which: "preview: C1R3_v2_body_01"), so a guess is visible. None = no preview (silence).

def _names(bank, _cache={}):
    if bank not in _cache:
        _cache[bank] = [x.name for x in read_bank(bank).samples]
    return _cache[bank]


def _first(bank, pattern):
    rx = re.compile(pattern, re.I)
    hits = sorted(n for n in _names(bank) if rx.search(n))
    return (bank, hits[0]) if hits else None


def preview_of(track):
    """(bank, sample) of a music option value, or None (silence / no match)."""
    m = re.match(r"MusicTrack_threat_c(\d)r(\d)$", track)
    if m:
        return _first("music_combat", r"^C%sR%s_(v2_body|body_v2)_01$" % (m[1], m[2]))
    m = re.match(r"Region_(\d)_Music_(Exp|Threat|Heat)$", track)
    if m:
        return {"Exp": lambda: _first("music_exploration", r"^jc3_mus_exp_section_0%s$" % m[1]),
                "Threat": lambda: _first("music_combat", r"^C%sR1_(v2_body|body_v2)_01$" % m[1]),
                "Heat": lambda: _first("music_combat", r"^jc3_mus_action_a_body_01$")}[m[2]]()
    fixed = {"MusicTrack_region_exploration": ("music_exploration", r"^jc3_mus_exp_section_01$"),
             "Music_Heat_Action_A": ("music_combat", r"^jc3_mus_action_a_body_01$"),
             "Music_Heat_Action_B": ("music_combat", r"^jc3_mus_action_b_145_body_01$"),
             "Music_Heat_Horde": ("music_combat", r"^jc3_mus_horde_battle_155_body_01$"),
             "jc3_mus_air_exploration": ("music_exploration", r"^jc3_mus_exp_air_01$"),
             "wingsuit_intro_music": ("music_challenge", r"^jc3_mus_challenge_wingsuit_intro")}
    if track in fixed:
        return _first(*fixed[track])
    m = re.match(r"jc3_mus_cutscene_(m[mf])(\d+)(?:cs([a-e]))?(?:_(\w+))?$", track)
    if m:
        mm, num, cs, extra = m[1], m[2], m[3] or "", m[4] or ""
        for pat in (r"^%s$" % re.escape(track), r"^jc3_mus_cutscene_%s%scs%s" % (mm, num, cs) if cs else None,
                    r"^jc3_mus_%s%s_?cs%s" % (mm, num, cs) if cs else None, r"^jc3_mus_%s%s$" % (mm, num), r"^jc3_mus_%s%s" % (mm, num)):
            if pat:
                hit = _first("music_mission", pat)
                if hit:
                    return hit
    return None


def main(argv):
    if argv[:1] == ["track"] and len(argv) == 3:
        hit = preview_of(argv[1])
        if hit is None:
            raise SystemExit("no preview for %s" % argv[1])
        f = read_bank(hit[0])
        s = next(x for x in f.samples if x.name == hit[1])
        data = to_ogg(s)
        os.makedirs(os.path.dirname(os.path.abspath(argv[2])), exist_ok=True)
        tmp = argv[2] + ".part"
        with open(tmp, "wb") as o:
            o.write(data)
        import json
        with open(argv[2] + ".json", "w", encoding="utf-8") as o:   # which sample the preview plays (the picker names it)
            json.dump({"track": argv[1], "bank": hit[0], "sample": hit[1], "seconds": round(s.samples / float(s.frequency), 2)}, o)
        os.replace(tmp, argv[2])              # the editor sees the file only when it is complete
        print("%s <- %s / %s (%.1f s)" % (argv[2], hit[0], hit[1], s.samples / float(s.frequency)))
        return
    if argv[:1] == ["tracks"]:
        import json
        opts = json.load(open(os.path.join(HERE, "schema", "options", "music_tracks.json"), encoding="utf-8"))["options"]
        for o in opts:
            print("%-40s %s" % (o["value"], preview_of(o["value"]) if o["value"] != "none" else "-"))
        return
    if not argv or argv[0] not in ("list", "ogg", "banks"):
        raise SystemExit(__doc__)
    if argv[0] == "banks":
        for b in MUSIC_BANKS:
            hit = find_file("sound/fmod_banks/%s.bank" % b)
            if hit is None:
                print("%-20s not found" % b)
                continue
            f = read_bank(b)
            print("%-20s %-28s %7.1f MB %3d samples %s" % (b, os.path.relpath(hit[0], GAME), hit[2] / 1e6, len(f.samples), f.header.mode.name))
        return
    f = read_bank(argv[1])
    if argv[0] == "list":
        for s in f.samples:
            print("%-56s %7.1f s %d ch %d Hz" % (s.name, s.samples / float(s.frequency), s.channels, s.frequency))
        return
    s = next((x for x in f.samples if x.name == argv[2]), None)
    if s is None:
        raise SystemExit("no sample %r in %s" % (argv[2], argv[1]))
    data = to_ogg(s)
    os.makedirs(os.path.dirname(os.path.abspath(argv[3])), exist_ok=True)
    with open(argv[3], "wb") as o:
        o.write(data)
    print("%s: %.1f s, %d bytes" % (argv[3], s.samples / float(s.frequency), len(data)))


if __name__ == "__main__":
    main(sys.argv[1:])
