"""Build files a reader may hold while a build replaces them (decision #4, build/reports/rl8-settle.md §11).

The live worker (lt_live.py) keeps the installed build's ground mapped while a newer build runs: a settle's build that an edit cancels must
leave the worker answering from what the game holds. On Windows a memory-mapped file cannot be replaced or deleted (os.replace / remove:
WinError 5), but it can be RENAMED away when every handle on it allows delete sharing (measured, §11). So:

  load(path)       a read-only memory map of an .npy file (np.load(path, mmap_mode="r") semantics) opened with delete sharing: another
                   process may rename the file away; the map keeps showing the old bytes.
  make_room(path)  free `path` for a new file: remove it, or, when a reader holds it (mapped through load()), rename it to
                   `<path>.held-<ns>` (the reader keeps its view; the name is free). Older `.held-` siblings nobody holds any more are removed.

One rule for writers: a file a reader may map is never deleted or overwritten in place: make_room() first (a renamed file is a new name,
never written either, so hard links of it stay what they were: OP-5's rule).
"""
import glob
import os
import time

import numpy as np

HELD = ".held-"


def _open_shared(path):
    """A read-only binary file object of `path` that lets other processes rename or delete the file (Windows: FILE_SHARE_DELETE; elsewhere a plain
    open already does)."""
    if os.name != "nt":
        return open(path, "rb")
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    generic_read, share_all, open_existing, normal = 0x80000000, 0x7, 3, 0x80
    h = k.CreateFileW(os.path.abspath(path), generic_read, share_all, None, open_existing, normal, None)
    if h is None or h == wintypes.HANDLE(-1).value:
        raise OSError(ctypes.get_last_error(), "cannot open %s" % path, path)
    return os.fdopen(msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY), "rb")


def load(path):
    """np.load(path, mmap_mode="r") of an .npy file, opened with delete sharing (module docstring). The map holds its own handle: the file object
    is closed here."""
    with _open_shared(path) as f:
        version = np.lib.format.read_magic(f)
        read = np.lib.format.read_array_header_1_0 if version == (1, 0) else np.lib.format.read_array_header_2_0
        shape, fortran, dtype = read(f)
        offset = f.tell()
        if dtype.hasobject:
            raise ValueError("%s: an object array cannot be mapped" % path)
        return np.memmap(f, dtype=dtype, mode="r", shape=shape, order="F" if fortran else "C", offset=offset)


def make_room(path):
    """Free `path` for a new file (module docstring). Returns the name the old file was moved to, or None (it was removed, or there was none)."""
    for old in glob.glob(glob.escape(path) + HELD + "*"):
        try:
            os.remove(old)
        except OSError:
            pass                                  # still held: the next make_room tries again
    if not os.path.lexists(path):
        return None
    try:
        os.remove(path)
        return None
    except PermissionError:
        held = "%s%s%d" % (path, HELD, time.time_ns())
        os.rename(path, held)                     # mapped by a reader that shares delete: the name moves, its view stays
        return held
