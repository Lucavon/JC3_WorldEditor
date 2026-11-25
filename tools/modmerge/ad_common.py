"""Shared pieces of the M2 adapters: the per-unit decision (three-way on one value) and conflict bookkeeping.

A unit is one leaf the adapter can name (RTPC property, ADF field, map block row). `Resolver.decide(unit, base, versions)`
takes vanilla's value and every mod's value (in profile order, ABSENT when the mod lacks the unit) and returns the value that
goes into the output. Mods whose value equals vanilla changed nothing and don't compete; identical changes are not conflicts;
different changes are a conflict resolved by the profile's pick (`picks[unit]`, else `picks["*"]`, a mod that shipped the
file), otherwise by order (later mod wins).
"""
import collections

from .adapters import Conflict

ABSENT = type("Absent", (), {"__repr__": lambda s: "<absent>", "__bool__": lambda s: False})()
MAX_CONFLICTS = 5000        # keep the report readable; further conflicts are counted in `overflow`


class Decoded:
    """Decoded files of one adapter merge, keyed by their bytes: a mod that ships vanilla's (or the older copy's) bytes shares
    that decode instead of repeating it. A small process-wide LRU also keeps the last decodes of *vanilla* (the same vanilla
    file is merged again for the next mod set, and the tests do it constantly). Decoded values are never mutated by the merge;
    `drop` evicts an entry whose container gets rewritten (ADF encode)."""
    _lru = collections.OrderedDict()            # (kind, bytes) -> decoded; vanilla only
    LRU_SIZE = 2

    def __init__(self, kind, decode):
        self.kind, self.decode, self.local = kind, decode, {}

    def __call__(self, data, vanilla=False):
        hit = self.local.get(data)
        if hit is not None:
            return hit
        key = (self.kind, data)
        if vanilla and key in Decoded._lru:
            Decoded._lru.move_to_end(key)
            hit = Decoded._lru[key]
        else:
            hit = self.decode(data)
            if vanilla:
                Decoded._lru[key] = hit
                while len(Decoded._lru) > self.LRU_SIZE:
                    Decoded._lru.popitem(last=False)
        self.local[data] = hit
        return hit

    def drop(self, data):
        self.local.pop(data, None)
        Decoded._lru.pop((self.kind, data), None)

    @staticmethod
    def clear():
        Decoded._lru.clear()


def short(v, n=60):
    r = v.hex() if isinstance(v, (bytes, bytearray)) else repr(v)
    return r if len(r) <= n else r[:n - 3] + "..."


class Resolver:
    def __init__(self, mods, picks, deep=False):
        self.deep = deep                    # True: no "identical subtree" shortcuts, so every changed leaf reaches decide()
        self.rec = {}                       # unit -> {mod: value} for every unit a mod changed (filled by decide / adapters)
        self.mods = list(mods)              # profile order
        self.picks = dict(picks or {})
        self.conflicts = []
        self.overflow = 0
        self.notes = []

    def _winner(self, unit, changed_mods):
        p = self.picks.get(unit, self.picks.get("*"))
        if p is not None and p in self.mods:
            return p, "pick"
        return changed_mods[-1], "order"

    def decide(self, unit, base, versions, eq=lambda a, b: a == b, show=short):
        """versions = [(mod, value)] in order. Returns the winning value (base when nobody changed it)."""
        changed = [(m, v) for m, v in versions if not eq(v, base)]
        if not changed:
            return base
        if self.deep:
            self.rec.setdefault(unit, {}).update(changed)
        groups = []                          # distinct changed values
        for m, v in changed:
            for g in groups:
                if eq(g[1], v):
                    g[0].append(m)
                    break
            else:
                groups.append(([m], v))
        if len(groups) == 1:
            return groups[0][1]
        changed_mods = [m for m, _ in changed]
        win, how = self._winner(unit, changed_mods)
        val = dict(versions)[win]
        self.conflict(unit, {**({"(vanilla)": show(base)} if base is not ABSENT else {}),
                             **{m: show(v) for m, v in changed}}, win, how)
        # a pick for a mod that kept vanilla's value means "vanilla wins"
        return val

    def conflict(self, unit, values, winner, how):
        if len(self.conflicts) >= MAX_CONFLICTS:
            self.overflow += 1
        else:
            self.conflicts.append(Conflict(unit, values, winner, how))

    def finish_notes(self):
        if self.overflow:
            self.notes.append("%d further conflicts not listed" % self.overflow)
        return self.notes


def focus_of(rec):
    """Every '/'-prefix of the unit names in rec (an '(elem)' suffix stands for the element's own path): the paths a second deep
    pass has to visit to see the same values for these units."""
    out = {""}
    for u in rec:
        if u.endswith("(elem)"):
            u = u[:-6]
        while u not in out:
            out.add(u)
            if "/" not in u:
                break
            u = u.rsplit("/", 1)[0]
    return out


def stale_notes(older_label, found, limit=3):
    """found {mod: [unit, ...]} -> report notes."""
    out = []
    for m, units in found.items():
        if units:
            out.append("stale: mod %s has %d unit(s) equal to the older vanilla copy %s (and not to the loaded one), e.g. %s"
                       % (m, len(units), older_label, ", ".join(units[:limit])))
    return out


def stale_from_rec(rec_older, rec_mods, eq):
    """Units the older copy changed vs the loaded vanilla (rec_older) where a mod's value equals the older copy's."""
    found = {}
    for unit, d in rec_older.items():
        ov = d.get("older", None)
        for m, v in rec_mods.get(unit, {}).items():
            if eq(v, ov):
                found.setdefault(m, []).append(unit)
    return found
