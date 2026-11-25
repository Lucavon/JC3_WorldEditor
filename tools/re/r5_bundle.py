"""R5 helper: read single files out of AAF bundles without inflating the whole bundle.

AAF ('AAF\0', v1, 'AVALANCHEARCHIVEFORMATISCOOL', total, block size, count) = chain of independent deflate blocks, each
u32 compressed, u32 uncompressed, u32 next-block offset, 'EWAM', data. Block i covers decompressed bytes [i*bsize, ...),
so a file at decompressed offset o needs only the blocks that overlap it; the chain is walked with 16-byte reads."""
import os
import struct
import zlib

GAME = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")


class Bundle:
    def __init__(self, handles, tab, off, size):
        arc = tab[:-4] + ".arc"
        self.f = handles.get(arc) or handles.setdefault(arc, open(os.path.join(GAME, arc), "rb"))
        self.off, self.size = off, size
        self.f.seek(off)
        head = self.f.read(48)
        self.aaf = head[:4] == b"AAF\0"
        if self.aaf:
            self.total, self.bsize, self.count = struct.unpack_from("<3I", head, 36)
        else:
            self.total = size
        self.chain = None  # compressed offsets of blocks (relative to bundle start)
        self.cache = {}

    def _walk(self):
        if self.chain is None:
            p, ch = 48, []
            for _ in range(self.count):
                self.f.seek(self.off + p)
                cs, us, nxt = struct.unpack("<3I", self.f.read(12))
                ch.append((p, cs, us))
                p += nxt
            self.chain = ch
        return self.chain

    def read(self, start, length):
        if not self.aaf:
            self.f.seek(self.off + start)
            return self.f.read(length)
        ch = self._walk()
        i0, i1 = start // self.bsize, (start + length - 1) // self.bsize
        out = []
        for i in range(i0, i1 + 1):
            p, cs, us = ch[i]
            if i not in self.cache:
                self.f.seek(self.off + p + 16)
                d = self.f.read(cs)
                try:
                    b = zlib.decompress(d, -15)
                except zlib.error:
                    b = zlib.decompress(d)
                self.cache = {i: b}   # keep only the latest block (a bundle's side files are read in offset order or not at all)
            out.append(self.cache[i])
        buf = b"".join(out)
        s = start - i0 * self.bsize
        return buf[s:s + length]
