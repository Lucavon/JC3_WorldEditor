"""Vanilla view for the merger: the file the game would load for a path without dropzone, read from the live archives in VFS
order (asset_closure.Store over build/assets.db: lowest mount priority wins, so patch and DLC copies outrank base).

Only top-level archive entries count: a dropzone file overrides a VFS path, not a file embedded in a bundle.
"""
import collections
import hashlib
import os
import sqlite3
import sys

RE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "re")


class Vanilla:
    def __init__(self, db):
        if RE not in sys.path:
            sys.path.insert(0, RE)
        from asset_catalog import hashlittle  # noqa: E402  (tools/re)
        self._hash = hashlittle
        self.db = os.path.abspath(db)
        st = os.stat(self.db)
        self.stamp = "%s:%d:%d" % (os.path.basename(self.db), st.st_size, st.st_mtime_ns)
        self.con = sqlite3.connect("file:%s?mode=ro" % self.db.replace("\\", "/"), uri=True)
        self._store = None
        self._reads = collections.OrderedDict()     # small LRUs: core asks for the same path several times (hash, decide, older)
        self._olders = collections.OrderedDict()
        self._arcs = {}

    def _h(self, path):
        return self._hash(path.encode("latin-1", "replace"))

    def _lru(self, cache, key, make, size=8):
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
        v = make()
        if (len(v) if isinstance(v, bytes) else sum(len(d) for _, d in v or ())) > 16 << 20:
            return v                                    # big files are not kept
        cache[key] = v
        if len(cache) > size:
            cache.popitem(last=False)
        return v

    def _arc(self, arc, off, size):
        """Bytes of one archive entry (same handles Store would use, without building its 186k-row dict)."""
        f = self._arcs.get(arc)
        if f is None:
            if RE not in sys.path:
                sys.path.insert(0, RE)
            from asset_catalog import GAME  # noqa: E402  (tools/re)
            f = self._arcs[arc] = open(os.path.join(GAME, arc[:-4] + ".arc"), "rb")
        f.seek(off)
        return f.read(size)

    def close(self):
        for f in self._arcs.values():
            f.close()
        self._arcs = {}
        self._reads.clear()
        self._olders.clear()
        if self._store is not None:
            for f in self._store.handles.values():
                f.close()
            self._store.con.close()
            self._store = None
        self.con.close()

    def winner(self, path):
        """(archive, size) of the copy the game loads, or None."""
        r = self.con.execute("SELECT archive, size FROM entry WHERE hash = ? ORDER BY prio LIMIT 1", (self._h(path),)).fetchone()
        return r

    def exists(self, path):
        return self.winner(path) is not None

    def dlc_archives(self, path):
        """DLC archives that ship this path (each outranks dropzone unless [dropzone] over_dlc=1)."""
        return sorted({a for (a,) in self.con.execute(
            "SELECT archive FROM entry WHERE hash = ? AND archive LIKE 'dlc_win64/%'", (self._h(path),))})

    def has_dlc(self, name):
        """True when this vanilla (the player's install) has the DLC folder dlc_win64/<name>."""
        return self.con.execute("SELECT 1 FROM entry WHERE archive LIKE ? LIMIT 1", ("dlc_win64/%s/%%" % name,)).fetchone() is not None

    def archives(self, prefix):
        """The archive tables ('<folder>/gameN.tab') of this install whose path starts with prefix, sorted."""
        return sorted(a for (a,) in self.con.execute("SELECT DISTINCT archive FROM entry WHERE archive LIKE ?", (prefix + "%",)))

    def base_game(self, path):
        """(archive, bytes) of the copy a player without any DLC loads (the best non-DLC archive), or None. Same as read() when no DLC
        ships the path."""
        r = self.con.execute("SELECT archive, offset, size FROM entry WHERE hash = ? AND archive NOT LIKE 'dlc_win64/%' "
                             "ORDER BY prio LIMIT 1", (self._h(path),)).fetchone()
        return None if r is None else (r[0], self._arc(*r))

    def read(self, path):
        return self._lru(self._reads, path, lambda: self._read(path))

    def _read(self, path):
        rows = self.con.execute("SELECT archive, offset, size, prio FROM entry WHERE hash = ? ORDER BY prio LIMIT 2",
                                (self._h(path),)).fetchall()
        if not rows:
            return None
        if len(rows) > 1 and rows[1][3] == rows[0][3]:      # tie in mount priority: let Store pick, as it always did
            return self._store_read(path)
        return self._arc(*rows[0][:3])

    def _store_read(self, path):
        if self._store is None:
            from asset_closure import Store  # noqa: E402  (tools/re; builds a 186k-row dict, so only for priority ties)
            self._store = Store(self.db)
        where, _, data = self._store.read(path)
        return data if where == "top-level" else None

    def sha1(self, path):
        d = self.read(path)
        return None if d is None else hashlib.sha1(d).hexdigest()

    def older(self, path):
        """[(archive, bytes)]: copies of this path that the game does NOT load because a higher-priority archive (patch, DLC)
        has one, distinct from the loaded copy and from each other. Mods built against an older game version ship these."""
        return list(self._lru(self._olders, path, lambda: self._older(path)))

    def _older(self, path):
        rows = self.con.execute("SELECT archive, offset, size FROM entry WHERE hash = ? ORDER BY prio", (self._h(path),)).fetchall()
        if len(rows) < 2:
            return []
        loaded = self.read(path)
        if loaded is None:
            return []
        win, out, seen = hashlib.sha1(loaded).digest(), [], set()
        for arc, off, size in rows[1:]:
            d = self._arc(arc, off, size)
            h = hashlib.sha1(d).digest()
            if h != win and h not in seen:
                seen.add(h)
                out.append((arc, d))
        return out


class FakeVanilla:
    """In-memory vanilla for tests: {path: bytes}, plus {path: [dlc archive, ...]}."""

    def __init__(self, files=None, dlc=None, older=None, base=None):
        self.older_files = dict(older or {})        # {path: [(archive, bytes)]}
        self.files = dict(files or {})
        self.dlc = dict(dlc or {})
        self.base_files = dict(base or {})          # {path: (archive, bytes)}: the no-DLC copy of a DLC-shipped path
        self.stamp = "fake:" + hashlib.sha1(repr(sorted((k, hashlib.sha1(v).hexdigest()) for k, v in self.files.items()))
                                            .encode()).hexdigest()[:12]
        self.reads = 0

    def exists(self, path):
        return path in self.files

    def dlc_archives(self, path):
        return list(self.dlc.get(path, ()))

    def has_dlc(self, name):
        return any(a.startswith("dlc_win64/%s/" % name) for arcs in self.dlc.values() for a in arcs)

    def archives(self, prefix):
        return sorted({a for arcs in self.dlc.values() for a in arcs if a.startswith(prefix)})

    def base_game(self, path):
        if path in self.base_files:
            return self.base_files[path]
        return None if self.dlc.get(path) or path not in self.files else ("archives_win64/game0.tab", self.files[path])

    def read(self, path):
        self.reads += 1
        return self.files.get(path)

    def sha1(self, path):
        d = self.read(path)
        return None if d is None else hashlib.sha1(d).hexdigest()

    def older(self, path):
        return list(self.older_files.get(path, ()))


class NoVanilla:
    """--vanilla-db none: nothing is known about vanilla (no DLC warnings, no 'equals vanilla' resolution)."""
    stamp = "none"

    def exists(self, path):
        return False

    def dlc_archives(self, path):
        return []

    def has_dlc(self, name):
        return False

    def archives(self, prefix):
        return []

    def base_game(self, path):
        return None

    def read(self, path):
        return None

    def sha1(self, path):
        return None

    def older(self, path):
        return []
