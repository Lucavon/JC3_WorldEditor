"""Windowed access to a big baked heightmap (W0a): `terrain_gen.HeightmapIsland` keeps the whole `.npy` as float64 in memory, which is
fine for one cell (2049^2 = 34 MB) and impossible for the Europe window (32,769^2 nodes: 4.3 GB as float32, 8.6 GB as float64, and
every pool worker has its own copy). `Flipped` is the drop-in for its `hm` array: it memory-maps the float32 file and converts only the
nodes a query touches (and sums `SEA` there), so a worker reads the window of its patch and its apron (the OS page cache is shared by
all workers), and the file stays on disk.

It reproduces `np.load(path).astype(np.float64)[::-1] + SEA` element for element: float32 -> float64 is exact and the sum is done in
float64 in both, so the result of every query is bit-identical to the in-memory array (tools/editor/test_w0a.py). Only the indexing
HeightmapIsland uses is supported: `shape`, `hm[j, i]` with integer arrays / scalars and `hm[j0:j1, i0:i1]` slices.

A memory map keeps the file open: on Windows it cannot be replaced or deleted while a process maps it. HeightmapIsland uses `Flipped` only
for files above `MMAP_BYTES`; the builder never rewrites such a file while a tool runs.
"""
import numpy as np

MMAP_BYTES = 256 << 20       # .npy files larger than this are mapped (an 8,192^2 float32 heightmap is 268 MB; a 2049^2 cell 17 MB)


class Flipped:
    """Row-flipped (row 0 = last file row) float64 view of a float32 .npy plus `sea`, read lazily."""

    def __init__(self, path, sea):
        mm = np.load(path, mmap_mode="r")
        if mm.ndim != 2:
            raise ValueError("%s: need a 2D heightmap, got shape %s" % (path, mm.shape))
        self.path, self.sea = path, float(sea)
        self.shape = mm.shape
        self._view = mm[::-1]                      # a view: no copy, no read

    def __getitem__(self, key):
        return np.asarray(self._view[key]).astype(np.float64) + self.sea

    def __array__(self, dtype=None, copy=None):    # whole-array users (tests): materialises it
        a = np.asarray(self._view).astype(np.float64) + self.sea
        return a if dtype is None else a.astype(dtype)
