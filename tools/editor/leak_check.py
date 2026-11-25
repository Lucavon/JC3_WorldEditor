"""Template-leak lint (editor-gap-plan F3): every property a writer emits must be exposed in the schema, derived from exposed
fields, or a listed constant (§1 rule 1). The writers copy a vanilla node and overwrite a few fields; this finds the fields that
still equal the template's value and are none of the three: values nobody chose.

Usage (from workspace/):
  python tools/editor/leak_check.py <build dir> [--strict] [--verbose] [--json FILE] [--class CRoadObject,...]
  build.py runs it after assemble() (warning); build.py build --strict-leaks makes a leak fail the build.

Per written object (props, lights, roads, rails + train route, region, province, restart points, landmarks) the node is compared
with the vanilla node the writer copied (the same lookup the writer does), property by property. A property whose value is equal
to the template's is classified by the class's file in schema/constants/<Class>.json:
  exposed    the schema property that sets it (checked to exist in the loaded schema)
  derived    set by the writer from exposed fields (ids, names, transforms, per-point arrays)
  constants  listed with the reason; plus every property that is `constant: true` in schema/vanilla/<Class>.json (one value in
             every vanilla node of the class)
  hardcoded  the writer sets it to a fixed value (the audits' "hard-coded" rows): informational, not a leak
Everything else equal to the template is a LEAK. Properties whose value differs from the template are not reported (the writer
chose them). Limits (docs/editor-wave0.md "Limits of the lint"): trees are paired in walk order and pairing stops at the first class
mismatch (children after a differently shaped copy are skipped); the landmark / restart-point / train-route templates mirror
what the writers do today; `exposed` only checks that the schema property exists, not that the writer uses it; arrays a writer
rebuilds from template values (road _layer2/3/4, _normal_intensity) differ from the template and are not reported; a leak is
value equality, so a coincidence reads as a leak and a differing writer-chosen value is invisible; the lint imports objects_place,
region_place and r6_build (a failure to run is printed, never fails a build).
Not covered: building clones (whole vanilla locations), statics (.pfs instances, no RTPC template), terrain.
"""
import collections
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
SCHEMA = os.path.join(HERE, "schema")
CONSTANTS = os.path.join(SCHEMA, "constants")
VANILLA = os.path.join(SCHEMA, "vanilla")

CLASS_H = 0x1473B179                     # hashlittle("_class")
TIERS = ("exposed", "derived", "constants", "hardcoded")      # + "prefab" (see Cfg.tier)


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def prop_names(wanted):
    """hash -> name of the property hashes in `wanted`."""
    import rtpc
    from asset_catalog import hashlittle
    names = rtpc.names_of(wanted)
    for s in ("no_large_vehicles", "fow_warning_text", "disable_fow_mission_name", "north_of_the_wall"):
        names[hashlittle(s.encode())] = s
    return names


_ap = os.path.join(CONSTANTS, "_all.json")
ALL = load_json(_ap) if os.path.exists(_ap) else {}


class Cfg:
    """schema/constants/<Class>.json + schema/vanilla/<Class>.json for one class."""
    def __init__(self, cls):
        self.cls = cls
        p = os.path.join(CONSTANTS, cls + ".json")
        self.c = load_json(p) if os.path.exists(p) else {}
        v = os.path.join(VANILLA, cls + ".json")
        self.v = load_json(v)["properties"] if os.path.exists(v) else {}

    def tier(self, name, hexh, group="", top=True):
        """(tier, reason) of a property equal to the template's, or (None, None) = leak. Entries may be qualified
        'name@group' (group = prop, light, road, rail, ...) and win over the unqualified ones; the class-wide 'prefab' key
        covers whole sub-object classes inside a copied prop prefab; _all.json 'children' covers node labels of sub-objects."""
        for key in (name + "@" + group, hexh + "@" + group, name, hexh):
            for t in TIERS:
                d = self.c.get(t, {})
                if key in d:
                    return t, d[key]
        if not top:
            if group == "prop" and self.c.get("prefab"):
                return "prefab", self.c["prefab"]
            for t in TIERS:
                d = ALL.get("children", {}).get(t, {})
                if name in d:
                    return t, d[name]
        e = self.v.get(name) or self.v.get(hexh)
        if e and e.get("constant"):
            return "constants", "one value in every vanilla %s (%d nodes)" % (self.cls, e["n"])
        return None, None

    def vanilla_note(self, name, hexh, value):
        """'modal share' text: how typical the template's value is in vanilla."""
        e = self.v.get(name) or self.v.get(hexh)
        if not e:
            return ""
        tot = sum(x["n"] for x in e.get("values", [])) + e.get("other", 0)
        share = next((x["n"] for x in e.get("values", []) if x["v"] == value), None)
        s = "%d distinct" % e["distinct"]
        if share is not None and tot:
            s += ", %.0f%% of vanilla have this value" % (100.0 * share / tot)
        return s


class Subject:
    def __init__(self, group, label, written, template, tname):
        self.group, self.label, self.written, self.template, self.tname = group, label, written, template, tname


def fmt(t, v):
    if t == 1:
        return str(struct.unpack("<i", v)[0])
    if t == 2:
        return "%.6g" % struct.unpack("<f", v)[0]
    if t == 3:
        return v.decode("latin-1")
    if t in (4, 5, 6):
        return "(" + ",".join("%.4g" % x for x in struct.unpack("<%df" % (len(v) // 4), v)) + ")"
    if t == 13:
        return "%08X:%d" % struct.unpack("<II", v)
    if t in (9, 10, 11):
        return "list[%d]" % struct.unpack_from("<I", v)[0]
    if t == 14:
        return "events[%d]" % struct.unpack_from("<I", v)[0]
    return "t%d" % t


def compare(written, template):
    """[(hash, type, value)] of the written node's properties equal to the template's (events: only when non-empty)."""
    tp = {h: (t, v) for h, t, v in template.props}
    out = []
    for h, t, v in written.props:
        if h in tp and tp[h] == (t, v):
            if t == 14 and struct.unpack_from("<I", v)[0] == 0:
                continue
            out.append((h, t, v))
    return out


def pairs(written, template):
    """(written node, template node) for the two trees, matched by walk order while the classes agree."""
    import rtpc
    w = [n for n, _ in rtpc.walk(written)]
    t = [n for n, _ in rtpc.walk(template)]
    out = []
    for a, b in zip(w, t):
        if a.get(CLASS_H) != b.get(CLASS_H):
            break
        out.append((a, b))
    return out


# ---------------------------------------------------------------- collecting the subjects
def blo_of(path):
    import rtpc
    from asset_bundles import sarc_entries
    d = open(path, "rb").read()
    if d[:4] == b"RTPC":
        return rtpc.parse(d)
    for n, o, s in sarc_entries(d):
        if n.endswith(".blo"):
            return rtpc.parse(d[o:o + s])
    raise ValueError("no .blo in " + path)


def rule_templates(bdir, store):
    """name -> (template rule name, template node) for the traffic rules of a build: the spec the regions step wrote
    (work/regions/region.json) names the template, else the pool default (traffic_rule.py)."""
    import traffic_rule as tr
    tpls = tr.templates(store)
    defs = tr.vehicle_defs(store)
    specs = {}
    p = os.path.join(bdir, "work", "regions", "region.json")
    if os.path.exists(p):
        specs = {r["name"]: r for r in load_json(p).get("traffic_rules", [])}

    def look(name):
        sp = specs.get(name, {})
        tn = sp.get("template")
        if not tn:
            m, _ = tr.select(defs, sp.get("tags", ""))
            tn = tr.POOL_TEMPLATE[(tr.pools_of(m) or ["ground"])[0]]
        return tn, tpls[tn]
    return look


def collect(bdir, out_notes):
    """Subjects of one build. out_notes collects what could not be compared."""
    import objects_place as op
    import region_place as rp
    import r6_build as rb
    import rtpc
    from asset_closure import Store
    man = load_json(os.path.join(bdir, "manifest.json"))
    out = os.path.join(bdir, "out")
    files = man["files"]
    store = Store(op.DB)
    subs = []

    def vanilla_blo(path):
        return rtpc.parse(store.read(path)[2])

    # props + lights: *_props.nl of the props step
    for rel, v in sorted(files.items()):
        if v["step"] == "props" and rel.endswith(".nl"):
            root = blo_of(os.path.join(out, rel))
            lamp_t = None
            gen_t = None
            cache = {}
            for i, n in enumerate(root.children):
                cls = n.get(CLASS_H)
                lab = "%s #%d %s" % (rel.rsplit("/", 1)[-1], i, (n.get(op.NAME) or b"").decode("latin-1"))
                if cls == b"CRigidObject":
                    fn = struct.unpack("<I", n.get(op.FILENAME))[0]
                    lod = op.name_of(store, fn)
                    if lod not in cache:
                        twin = op.first_template(store, lod) if lod else None
                        cache[lod] = (twin[2], "vanilla twin of " + lod.rsplit("/", 1)[-1]) if twin else None
                        if twin:               # only the node is compared: let its parsed .blo go (2026-11-06: Europe's 4 capitals held 20 GB)
                            op.ROOTS.pop(id(twin[2]), None)
                    t = cache[lod]
                    if t is None:
                        if gen_t is None:
                            gen_t = op.generic_template(store)[2]
                        t = (gen_t, "GENERIC guard-rail template (no vanilla CRigidObject for the model)")
                    subs.append(Subject("prop", lab, n, t[0], t[1]))
                elif cls == b"CDynamicLightObject":
                    if lamp_t is None:
                        lamp = op.first_template(store, op.LIGHT_TEMPLATE[0])[2]
                        lamp_t = next(c for c in lamp.children if c.get(op.NAME) == op.LIGHT_TEMPLATE[1])
                    subs.append(Subject("light", lab, n, lamp_t, "streetlight_rural_a_lamp light_spot"))
                else:
                    out_notes["prefab members (copied with their prefab, not compared)"][cls.decode()] += 1
        # roads
        if v["step"] == "tracks" and (rel.endswith(".nl") or rel.endswith(".bl")):
            ai = {b"CAITrafficZone": ("ai_zone", "zone"), b"CAIRoadObstacle": ("ai_obstacle", "obstacle"),
                  b"CAIPathObject": ("ai_path", "path"), b"CContextActionPatrol": ("ai_patrol", "patrol"),
                  b"CAIAirTrafficSpline": ("ai_air", "air")}
            import ai_objects as ao                                          # R4: the writer's templates
            root0 = blo_of(os.path.join(out, rel))
            for n in root0.children:
                g = ai.get(n.get(CLASS_H))
                if g:
                    subs.append(Subject(g[0], "%s %s" % (rel.rsplit("/", 1)[-1], n.get(op.NAME).decode()), n,
                                        ao.template(g[1]), "vanilla " + ao.TEMPLATES[g[1]][0].rsplit("/", 1)[-1]))
        if v["step"] == "tracks" and rel.endswith(".nl"):
            root = blo_of(os.path.join(out, rel))
            tpl = next(c for c in rtpc.parse(open(rb.ROAD_TEMPLATE_BLO, "rb").read()).children if c.get(op.NAME) == b"roo.road1")
            wt = None
            for i, n in enumerate(root.children):
                if n.get(CLASS_H) != b"CRoadObject":                      # R4 AI objects: handled above
                    continue
                if n.get(rb.ROAD_TYPE) == struct.pack("<i", 1):          # a sea lane (R3): the water road template
                    if wt is None:
                        wt = next(c for c in rb.water_blo().children if c.get(op.NAME) == rb.SEA_TEMPLATE)
                    subs.append(Subject("sea_lane", "%s %s" % (rel.rsplit("/", 1)[-1], n.get(op.NAME).decode()), n, wt,
                                        rb.SEA_TEMPLATE.decode()))
                    continue
                subs.append(Subject("road", "%s %s" % (rel.rsplit("/", 1)[-1], n.get(op.NAME).decode()), n, tpl, "roo.road1"))
    # rails.blo (vanilla + ours)
    if "global/rails.blo" in files:
        root = blo_of(os.path.join(out, "global/rails.blo"))
        van = vanilla_blo("global/rails.blo")
        have = {c.name for c in van.children}
        t17 = next(c for c in van.children if c.get(op.NAME) == b"roo.road17")
        route = next(c for c in van.children if c.get(op.NAME) == b"Region3TrainRoute")
        for n in root.children:
            if n.name in have:
                continue
            cls = n.get(CLASS_H)
            if cls == b"CRoadObject":
                subs.append(Subject("rail", "rails.blo " + n.get(op.NAME).decode(), n, t17, "roo.road17"))
            elif cls == b"CTrainRoute":
                subs.append(Subject("train_route", "rails.blo " + n.get(op.NAME).decode(), n, route, "Region3TrainRoute"))
            else:
                out_notes["unmapped objects (no template known)"][cls.decode()] += 1
    # regions
    for rel, v in sorted(files.items()):
        if v["step"] == "regions" and rel.endswith(".bl"):
            root = blo_of(os.path.join(out, rel))
            src = vanilla_blo("global/region_1_global.blo")
            reg_t = next(c for c in src.children if c.get(op.NAME) == b"Region_1")
            prov_t = next(c for c in src.children if c.get(op.NAME) == b"Province_E")
            fe = vanilla_blo("global/frontend_global.blo")
            rp_t = next(c for c in fe.children if c.get(CLASS_H) == b"CRestartPoint" and c.get(rp.GAME_COMPLETED) == b"\0\0\0\0"
                        and c.get(rp.RESTART_TYPE) == struct.pack("<i", 6))
            rules = None
            for n in root.children:
                cls = n.get(CLASS_H)
                t = {b"CRegion": (reg_t, "Region_1"), b"CProvince": (prov_t, "Province_E"),
                     b"CRestartPoint": (rp_t, "first normal SAB restart point")}.get(cls)
                if t:
                    subs.append(Subject(cls.decode()[1:].lower(), "%s %s" % (rel.rsplit("/", 1)[-1], n.get(op.NAME).decode()),
                                        n, t[0], t[1]))
                elif cls == b"CAmbientTrafficRule":                    # G3: the template is the one the spec names
                    if rules is None:
                        rules = rule_templates(bdir, store)
                    nm = n.get(op.NAME).decode()
                    tn, tnode = rules(nm)
                    subs.append(Subject("traffic_rule", "%s %s" % (rel.rsplit("/", 1)[-1], nm), n, tnode, tn))
    # landmarks
    if "global/landmarks_gen.blo" in files:
        root = blo_of(os.path.join(out, "global/landmarks_gen.blo"))
        van = vanilla_blo("global/landmarks_gen.blo")
        have = {c.name for c in van.children}
        t = next(c for c in van.children if c.get(op.NAME) == b"51x49_house_landmark")
        for n in root.children:
            if n.name not in have:
                subs.append(Subject("landmark", "landmarks_gen " + n.get(op.NAME).decode(), n, t, "51x49_house_landmark"))
    return subs


# ---------------------------------------------------------------- the lint
def schema_props(proj_schema):
    """{"kind.prop"} of the loaded schema (exposed claims are checked against it)."""
    out = set()
    for k, d in proj_schema.get("kinds", {}).items():
        for p in d.get("props", []):
            out.add(k + "." + p["name"])
    for k, d in proj_schema.get("layer_kinds", {}).items():
        for p in d.get("props", []):
            out.add(k + "." + p["name"])
    return out


def lint(bdir):
    import jc3proj
    import vanilla_tables
    vanilla_tables.ensure()                       # schema/vanilla/ is generated, not in git (the "constant" test reads it)
    notes = {"prefab members (copied with their prefab, not compared)": collections.Counter(),
             "unmapped objects (no template known)": collections.Counter()}
    subs = collect(bdir, notes)
    known = schema_props(jc3proj.load_schema())
    cfgs = {}
    res = {"leaks": collections.OrderedDict(), "tiers": collections.defaultdict(lambda: collections.defaultdict(set)),
           "objects": collections.Counter(), "bad_exposed": []}
    compared = [(s, [(depth, w.get(CLASS_H).decode(), compare(w, t)) for depth, (w, t) in enumerate(pairs(s.written, s.template))]) for s in subs]
    names = prop_names({p[0] for _, rows in compared for _, _, same in rows for p in same})
    for s, rows in compared:
        res["objects"][s.group] += 1
        for depth, cls, same in rows:
            cfg = cfgs.get(cls) or cfgs.setdefault(cls, Cfg(cls))
            for h, ty, v in same:
                hx = "%08X" % h
                name = names.get(h) or hx
                tier, why = cfg.tier(name, hx, s.group, depth == 0)
                key = (cls, name)
                if tier is None:
                    e = res["leaks"].setdefault(key, {"hash": hx, "type": ty, "value": fmt(ty, v), "raw": v, "objects": [],
                                                      "template": s.tname, "note": cfg.vanilla_note(name, hx, _py(ty, v))})
                    e["objects"].append(s.label)
                else:
                    res["tiers"][tier][key].add(s.label)
                    if tier == "exposed" and why and why.split()[0] not in known and why.split()[0] != "-":
                        res["bad_exposed"].append((cls, name, why))
    res["notes"] = notes
    return res


def _py(t, v):
    if t == 1:
        return struct.unpack("<i", v)[0]
    if t == 2:
        return float("%.7g" % struct.unpack("<f", v)[0])
    if t == 3:
        return v.decode("latin-1")
    if t in (4, 5, 6):
        return [float("%.7g" % x) for x in struct.unpack("<%df" % (len(v) // 4), v)]
    return None


def report(res, verbose=False):
    lines = []
    lines.append("template-leak lint: %s" % ", ".join("%d %s" % (n, g) for g, n in sorted(res["objects"].items())))
    for what, c in res["notes"].items():
        if c:
            lines.append("  note: %s: %s" % (what, ", ".join("%s %d" % kv for kv in sorted(c.items()))))
    by = collections.OrderedDict()
    for (cls, name), e in res["leaks"].items():
        by.setdefault(cls, []).append((name, e))
    n = 0
    for cls, items in by.items():
        lines.append("  %s: %d leaked fields" % (cls, len(items)))
        for name, e in items:
            n += 1
            lines.append("    LEAK %-34s = %-24s (%d object%s, template %s%s)" % (
                name, e["value"][:24], len(e["objects"]), "" if len(e["objects"]) == 1 else "s", e["template"],
                "; " + e["note"] if e["note"] else ""))
    for cls, name, why in res["bad_exposed"]:
        lines.append("  BAD  %s.%s: exposed as '%s', which is not in the schema" % (cls, name, why))
    if verbose:
        for tier in TIERS + ("prefab",):
            for (cls, name), objs in sorted(res["tiers"].get(tier, {}).items()):
                lines.append("    %-9s %s.%s (%d)" % (tier, cls, name, len(objs)))
    lines.append("total: %d leaked fields in %d classes%s" % (n, len(by), "" if n == 0 else " (add the field to the schema, or list it in schema/constants/<Class>.json)"))
    return lines, n + len(res["bad_exposed"])


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    res = lint(os.path.abspath(args[0]))
    lines, n = report(res, "--verbose" in argv)
    print("\n".join(lines))
    if "--json" in argv:
        path = argv[argv.index("--json") + 1]
        json.dump({"leaks": [{"class": c, "property": p, **{k: v for k, v in e.items() if k != "raw"}}
                             for (c, p), e in res["leaks"].items()]}, open(path, "w"), indent=1)
    if "--strict" in argv and n:
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
