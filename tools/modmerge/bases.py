"""World bases (B1d, docs/modmerge.md "World bases"): files a mod built on another mod's copy.

A project with `terrain.base: "world"` (a bridge's banks on other projects' islands) rewrites terrain patches and navmesh tiles
that another mod of the profile ships: its copy = that mod's copy + its own edit. Such files are whole-file decisions (no
adapter can merge two patch meshes), so the merger cannot combine them; instead the mod declares what it was built on:

    mod.json  "base": {"<path>": "<mod>@<sha1 of that mod's file>", ...}      (written by build.py install from out/world_base.json)

annotate() runs at the end of core.merge (merge, install, view, report) and checks every declared base against the profile as it is now:
  current  the base mod still ships exactly that file. If the declaring mod wins the path, the clash with its base is not a
           conflict (the copy contains the base's): the conflict is dropped and the path noted "built on <mod>".
  stale    the base mod ships a different file now (it was rebuilt): the declaring mod must be rebuilt; until then its copy
           (with the old base inside) wins by order and hides the base mod's change there, or loses and drops its own edit.
  gone     the base mod is not in the profile or no longer ships the path.
A declaring mod that loses the path to its base (earlier in the profile) loses its edit there: warned ("lost").
Mods' files are untrusted: `base` entries are validated (string path -> "<mod>@<40 hex>") and bad ones only warned.
"""
import re

from . import core

FORMAT = "jc3-world-base"
VALUE_RX = re.compile(r"^([A-Za-z0-9_.\-]{1,200})@([0-9a-f]{40})$")
MAX_ENTRIES = 100000


def declared(mod, problems=None):
    """{normalised path: (base mod, sha1)} from a Mod's mod.json `base` (core keeps the raw dict in meta)."""
    raw = mod.meta.get("base") or {}
    out = {}
    if not isinstance(raw, dict) or len(raw) > MAX_ENTRIES:
        if problems is not None:
            problems.append("mod %s: mod.json base must be an object of at most %d entries" % (mod.name, MAX_ENTRIES))
        return out
    for path, val in raw.items():
        m = VALUE_RX.match(val) if isinstance(path, str) and isinstance(val, str) else None
        if not m or not path or len(path) > 400:
            if problems is not None:
                problems.append("mod %s: mod.json base entry %r: %r ignored (want \"<path>\": \"<mod>@<sha1>\")"
                                % (mod.name, str(path)[:80], str(val)[:80]))
            continue
        out[core.norm(path)] = (m.group(1), m.group(2))
    return out


def annotate(report, mods):
    """Check the declared bases of the report's mods (mods = {name: core.Mod}, e.g. core.scan(layout)[0]) against the merged
    profile. Edits the report in place (conflicts dropped for current bases, warnings, report["bases"]); returns report["bases"]."""
    sel = [m["name"] for m in report.get("mods", [])]
    by = {core.norm(e["path"]): e for e in report.get("paths", [])}
    problems, recs = [], []
    decl = {}
    for n in sel:
        if n in mods:
            decl[n] = declared(mods[n], problems)
    if not any(decl.values()) and not problems:
        return None
    sha_cache = {}

    def now_sha(bm, k):
        if bm not in sel or bm not in mods:
            return None
        f = mods[bm].files().get(k)
        if f is None:
            return None
        if f[1] not in sha_cache:
            sha_cache[f[1]] = core.sha1_file(f[1])
        return sha_cache[f[1]]
    dropped = 0
    for n in sel:
        for k, (bm, bsha) in sorted(decl.get(n, {}).items()):
            e = by.get(k)
            if e is None or n not in e.get("mods", []):
                continue                                 # the mod does not ship the path (any more): nothing rests on it
            now = now_sha(bm, k)
            status = "current" if now == bsha else ("gone" if now is None else "stale")
            rec = {"mod": n, "path": e["path"], "base": bm, "built_on": bsha, "now": now, "status": status, "winner": e["winner"]}
            if status == "current" and e["winner"] != n:
                rec["status"] = status = "lost"
            recs.append(rec)
            if status == "current" and e.get("conflicts"):
                if set(e["mods"]) - {n} <= {bm}:         # only the base competes (a third mod's copy stays a conflict)
                    dropped += len(e["conflicts"])
                    e["conflicts"] = []
                    e["notes"].append("built on %s's copy (mod.json base of %s): no conflict" % (bm, n))
                    e["based_on"] = bm
    if dropped and "conflicts" in report.get("stats", {}):
        report["stats"]["conflicts"] -= dropped
    report["warnings"] = [w for w in report.get("warnings", []) if not (
        "mod.json: 'base' is ignored" in w and any(w.startswith("mod %s:" % n) for n in decl if decl[n]))]
    texts = {
        "stale": lambda n, bm, k, ps: "mod %s is STALE: %d file(s) were built on %s's copies, which changed since (rebuild %s; until "
                                      "then its copies win by order and hide %s's changes there): %s" % (n, k, bm, n, bm, ps),
        "gone": lambda n, bm, k, ps: "mod %s declares %d base file(s) of %s that the profile no longer ships (%s not selected or "
                                     "the file is gone; rebuild %s): %s" % (n, k, bm, bm, n, ps),
        "lost": lambda n, bm, k, ps: "mod %s loses %d file(s) it built on %s to %s's own copies (%s is later in the profile: the "
                                     "edit there is not installed; put %s after %s): %s" % (n, k, bm, bm, bm, n, bm, ps)}
    for kind, text in texts.items():
        groups = {}
        for r in recs:
            if r["status"] == kind:
                groups.setdefault((r["mod"], r["base"]), []).append(r["path"])
        for (n, bm), paths in sorted(groups.items()):
            report["warnings"].append(text(n, bm, len(paths), core._short(paths)))
    report["warnings"] += problems
    out = {"current": sum(r["status"] == "current" for r in recs), "stale": [r for r in recs if r["status"] == "stale"],
           "gone": [r for r in recs if r["status"] == "gone"], "lost": [r for r in recs if r["status"] == "lost"],
           "conflicts_dropped": dropped, "problems": problems}
    report["bases"] = out
    return out


def stale_mods(report):
    """Names of the mods a merge report says must be rebuilt (stale or gone bases)."""
    b = report.get("bases") or {}
    return sorted({r["mod"] for r in b.get("stale", []) + b.get("gone", [])})


def save(report, json_path):
    """Write an annotated report back next to its text rendering (core's report pair)."""
    import os
    core.wj(json_path, report)
    txt = os.path.splitext(json_path)[0] + ".txt"
    with open(txt, "w", encoding="utf-8") as f:
        f.write(core.render(report, full=True))
