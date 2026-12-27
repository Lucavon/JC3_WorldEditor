"""jc3proj: the editor's project format (docs/editor-project-format.md): load, validate, save, flatten to world space.

A project is a directory `<name>.jc3proj/` with `project.json` and one folder per layer (`layers/<dir>/layer.json` +
`entities.json` + the layer's data files). Every entity has a parent (another entity of the same layer, or the layer
itself) and a transform relative to it; the layer is the top node at its `origin`. Only this module (and the builder
that uses it) turns that tree into world coordinates.

Usage (from workspace/):
  python tools/editor/jc3proj.py check <project.jc3proj>              validate (exit 1 on errors)
  python tools/editor/jc3proj.py flat <project.jc3proj> [--origin X,Z]   print every entity in world space (JSON)
  python tools/editor/jc3proj.py schema                                print the merged property schema (JSON)
"""
import copy
import json
import math
import os
import secrets
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import project_paths  # noqa: E402

FORMAT, SCHEMA = "jc3proj", 1
CELL12, WORLD_MIN = 4096, -16384
VANILLA_WORLD = {"size": 32768, "origin": [-16384, -16384], "pda_size": 32768, "maps": [-16384, -16384, 32768]}
SCHEMA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schema")


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_schema(root=SCHEMA_DIR):
    """The property schemas: schema/common.json + kinds/<kind>.json + layers/<layer kind>.json merged into
    {schema, about, common, layer_kinds, kinds} (kinds in file name order); `options_from` lists resolved from options/."""
    out = _load(os.path.join(root, "common.json"))
    for key, sub in (("layer_kinds", "layers"), ("kinds", "kinds")):
        d = os.path.join(root, sub)
        out[key] = {f[:-5]: _load(os.path.join(d, f))
                    for f in sorted(os.listdir(d)) if f.endswith(".json")}
    lists = {}                                   # R3-d: a prop's `options_from: <name>` = the shared list options/<name>.json
    for group in ("layer_kinds", "kinds"):
        for kd in out[group].values():
            for p in kd.get("props", []):
                if "options_from" in p:
                    n = p["options_from"]
                    if n not in lists:
                        lists[n] = _load(os.path.join(root, "options", n + ".json"))
                    p["options"] = lists[n]["options"]
                    if "preview" in lists[n]:
                        p.setdefault("preview", lists[n]["preview"])
    return out


_schema = load_schema()
ENTITY_KINDS = tuple(_schema["kinds"])
LAYER_KINDS = tuple(_schema["layer_kinds"])


def new_id(prefix="ent"):
    """Stable random id (never an index or a name): prefix_ + 12 hex digits."""
    return "%s_%s" % (prefix, secrets.token_hex(6))


def num(v):
    """World coordinates as written to tool specs: 1e-6 m rounding (kills float noise from the parent chain), integral
    values as int so the specs read like hand-written ones."""
    v = round(float(v), 6)
    return int(v) if v == int(v) else v


# ---------------------------------------------------------------- loading / saving
def read_files(path):
    """(project.json, [layer.json + "_dir" + "_entities"]) as they are on disk. A project can come from anyone: one that names a place outside
    its own folder or the build folder raises project_paths.ProjectRefused before anything uses the name."""
    path = os.path.abspath(path)
    meta, layers = project_paths.read(os.path.join(path, "project.json"), "project", path), []
    for d in meta.get("layers", []):
        ld = os.path.join(path, "layers", d)
        layer = project_paths.read(os.path.join(ld, "layer.json"), "layer", path)
        layer["_dir"] = ld
        ef = os.path.join(ld, layer.get("entities", "entities.json"))
        layer["_entities"] = project_paths.read(ef, "entity", path)["entities"] if os.path.exists(ef) else []
        layers.append(layer)
    return meta, layers


class Project:
    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.meta, self.layers = read_files(self.path)
        import prefab                                   # S3D-F: the children of prefab instances come from the project's prefab files
        prefab.materialise(self)                         # (no-op without instances); problems in self.prefab_issues

    @property
    def name(self):
        return self.meta["name"]

    @property
    def world(self):
        """W0a: the world layout the project builds for, project.json `world` {size, origin}: the side of the world in metres and the world
        position of patch index (0, 0) (the DLL feature world_size's [world_size] size / origin_x / origin_z). Absent = vanilla (32,768 m,
        -16384 / -16384). Returns {"size": int, "origin": [x, z]}; world_errors() says what is wrong with it."""
        w = self.meta.get("world")
        w = w if isinstance(w, dict) else {}
        o = w.get("origin", VANILLA_WORLD["origin"])
        mp = w.get("maps", VANILLA_WORLD["maps"])
        return {"size": w.get("size", VANILLA_WORLD["size"]), "origin": list(o) if isinstance(o, (list, tuple)) else o,
                "pda_size": w.get("pda_size", VANILLA_WORLD["pda_size"]), "maps": list(mp) if isinstance(mp, (list, tuple)) else mp}

    def layer_file(self, layer, rel):
        return os.path.join(layer["_dir"], rel)

    def save(self):
        """Write project.json, every layer.json and entities.json back (stable key order, one entity per line block)."""
        dump(os.path.join(self.path, "project.json"), self.meta)
        for layer in self.layers:
            meta = {k: v for k, v in layer.items() if not k.startswith("_")}
            dump(os.path.join(layer["_dir"], "layer.json"), meta)
            dump(os.path.join(layer["_dir"], layer.get("entities", "entities.json")), {"entities": layer["_entities"]})


def dump(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(dumps(obj) + "\n")


def dumps(obj, ind=0):
    """JSON with short lists/dicts on one line (diff-friendly: one entity property per line, points one per line)."""
    flat = json.dumps(obj, ensure_ascii=False)
    if len(flat) + ind <= 118 or not isinstance(obj, (dict, list)) or not obj:
        return flat
    pad = " " * (ind + 2)
    if isinstance(obj, dict):
        items = ["%s%s: %s" % (pad, json.dumps(k), dumps(v, ind + 2)) for k, v in obj.items()]
        return "{\n" + ",\n".join(items) + "\n" + " " * ind + "}"
    return "[\n" + ",\n".join(pad + dumps(v, ind + 2) for v in obj) + "\n" + " " * ind + "]"


# ---------------------------------------------------------------- validation
def world_errors(proj):
    """Errors of project.json `world` (W0a): size a multiple of 4096 up to 65,536, origin whole multiples of 512 m."""
    w = proj.meta.get("world")
    if w is None:
        return []
    if not isinstance(w, dict):
        return ["project.json: world must be {size, origin}"]
    cur = proj.world
    s, o = cur["size"], cur["origin"]
    if isinstance(s, bool) or not isinstance(s, int) or s < CELL12 or s % CELL12 or s > 65536:
        return ["project.json: world.size %r must be a multiple of %d m, at most 65536 (16-bit stream extent)" % (s, CELL12)]
    if not (isinstance(o, list) and len(o) == 2 and all(isinstance(v, (int, float)) and not isinstance(v, bool) and v == int(v)
                                                     and int(v) % 512 == 0 for v in o)):
        return ["project.json: world.origin %r must be [x, z], whole multiples of 512 m (a LOD 9 patch)" % (o,)]
    mp = cur["maps"]
    if not (isinstance(mp, list) and len(mp) == 3 and all(isinstance(v, int) and not isinstance(v, bool) for v in mp)
            and mp[0] % 512 == 0 and mp[1] % 512 == 0 and mp[2] >= VANILLA_WORLD["maps"][2] and mp[2] % 4096 == 0):
        return ["project.json: world.maps %r must be [x, z, size]: the square the global maps / navmesh cover (multiples of 512, size a "
                "multiple of 4096, at least 32768; absent = the old square [-16384, -16384, 32768])" % (mp,)]
    p = cur["pda_size"]
    if isinstance(p, bool) or not isinstance(p, int) or p < VANILLA_WORLD["pda_size"] or p % 8192:
        return ["project.json: world.pda_size %r must be a multiple of 8192 m, at least 32768 (the PDA map's square, centred on world 0; "
                "absent = vanilla's 32768; worldlayout.default_pda_size() for a bigger world: Europe 81920)" % (p,)]
    return []


def validate(proj):
    """List of error strings (empty = valid)."""
    err = world_errors(proj)
    if err:
        return err
    wo = proj.world["origin"]
    m = proj.meta
    if m.get("format") != FORMAT:
        err.append('project.json: "format" must be "%s"' % FORMAT)
    if m.get("schema") != SCHEMA:
        err.append("project.json: schema %r, this builder reads %d" % (m.get("schema"), SCHEMA))
    ids = {}
    for layer in proj.layers:
        lid = layer.get("id", "?")
        where = "layer %s" % lid
        if layer.get("kind") not in LAYER_KINDS:
            err.append("%s: unknown kind %r" % (where, layer.get("kind")))
        if lid in ids:
            err.append("%s: duplicate id" % where)
        ids[lid] = "layer"
        o = layer.get("origin")
        if not (isinstance(o, list) and len(o) == 2 and all(isinstance(v, (int, float)) for v in o)):
            err.append("%s: origin must be [x, z]" % where)
        elif layer.get("kind") == "island" and any((v - w0) % CELL12 for v, w0 in zip(o, wo)):
            if wo == VANILLA_WORLD["origin"]:
                err.append("%s: island origin %s is not a LOD 12 cell corner (x, z = -16384 + k * 4096)" % (where, o))
            else:
                err.append("%s: island origin %s is not a LOD 12 cell corner of this world (x = %g + k * 4096, z = %g + k * 4096)" % (
                    where, o, wo[0], wo[1]))
        t = layer.get("terrain")
        if layer.get("kind") == "island":
            if t and t.get("heightmap"):
                if not os.path.exists(proj.layer_file(layer, t["heightmap"])):
                    err.append("%s: terrain.heightmap %s missing" % (where, t["heightmap"]))
            elif t and t.get("shape") is not None:
                err += ["%s: %s" % (where, e) for e in shape_errors(t["shape"])]
            else:
                err.append("%s: terrain needs a heightmap file or a shape (terrain.shape)" % where)
            err += ["%s: %s" % (where, e) for e in sculpt_errors(proj, layer)]
        names = {}
        with_provinces = {q.get("parent") for q in layer["_entities"] if q.get("kind") == "province"}
        for e in layer["_entities"]:
            eid = e.get("id", "?")
            w = "%s entity %s" % (where, eid)
            if eid in ids:
                err.append("%s: duplicate id" % w)
            ids[eid] = "entity"
            if e.get("kind") not in ENTITY_KINDS:
                err.append("%s: unknown kind %r" % (w, e.get("kind")))
            elif (e.get("kind") == "edit") != (layer.get("kind") == "base_edit"):
                err.append("%s (%s): edit entities belong in base_edit layers, and base_edit layers hold only edits"
                           % (w, e.get("kind")))
            if not isinstance(e.get("name"), str) or not e["name"]:
                err.append("%s: needs a name" % w)
            err += ["%s: %s" % (w, m) for m in project_paths.built_problems(e)]
            key = (e.get("kind") in ("building", "rail", "road", "sea_lane", "region", "traffic_rule", "bridge") and "loc") or eid
            if key == "loc":
                if e["name"] in names:
                    err.append("%s: name %r used twice (it names game files)" % (w, e["name"]))
                names[e["name"]] = eid
            p = e.get("pos", [0, 0, 0])
            if not (isinstance(p, list) and len(p) == 3):
                err.append("%s: pos must be [x, y, z]" % w)
            for k in ("yaw", "tilt", "roll"):
                if not isinstance(e.get(k, 0), (int, float)) or isinstance(e.get(k, 0), bool):
                    err.append("%s: %s must be a number (degrees)" % (w, k))
            if (e.get("tilt") or e.get("roll")) and e.get("kind") not in TILT_KINDS:
                err.append("%s (%s): tilt/roll only on %s" % (w, e.get("kind"), ", ".join(TILT_KINDS)))
            pr = e.get("props", {})
            need = {"building": ("source", "boxes", "match", "src_axis", "ground_y"), "prop": ("asset",),
                    "static": ("asset",), "rail": ("points", "segments", "half_width", "shoulder"),
                    "road": ("points", "segments", "shoulder"), "sea_lane": ("points", "segments"), "patrol_path": ("points",), "air_spline": ("points",), "landmark": ("of",),
                    "region": ("label", "province", "province_label"), "traffic_rule": ("vehicle_tags",),
                    "edit": ("target",), "bridge": ("from",)}.get(e.get("kind"), ())
            if e.get("kind") == "region" and eid in with_provinces:
                need = ("label",)  # its own province's name and label are ignored once it has province children (schema region.json)
            if e.get("kind") == "static" and pr.get("mesh"):
                need = ()  # S3D-M: a model written from a stored mesh (steps/statics.py new_meshes) carries no asset path
            if e.get("kind") == "building" and pr.get("unit"):
                need = ()  # HL-4: a house from the library carries everything (steps/buildings.py unit_source)
            if "scale" in pr:
                err += ["%s (%s): props.%s" % (w, e.get("kind"), m) for m in scale_errors(e.get("kind"), pr)]
            for k in need:
                if k not in pr:
                    err.append("%s (%s): props.%s missing" % (w, e.get("kind"), k))
        byid = {e["id"]: e for e in layer["_entities"] if "id" in e}
        for e in layer["_entities"]:
            par = e.get("parent")
            if par != lid and par not in byid:
                err.append("%s entity %s: parent %r is neither the layer nor an entity of it" % (where, e.get("id"), par))
                continue
            seen, cur = set(), e
            while cur.get("parent") in byid:
                if cur["id"] in seen:
                    err.append("%s entity %s: parent cycle" % (where, e["id"]))
                    break
                seen.add(cur["id"])
                cur = byid[cur["parent"]]
            if e.get("kind") == "paint_layer" and (par != lid or layer.get("kind") != "island"):
                err.append("%s entity %s: a paint_layer is a direct child of an island layer (its tiles are the layer's)"
                           % (where, e.get("id")))
            if e.get("kind") == "bridge":
                err += ["%s entity %s: %s" % (where, e.get("id"), m) for m in bridge_errors(e, layer["_entities"])]
            if e.get("kind") == "landmark":
                of = byid.get(e.get("props", {}).get("of"))
                if not of or of.get("kind") != "building":
                    err.append("%s entity %s: landmark props.of must name a building entity" % (where, e["id"]))
    return err


# ---------------------------------------------------------------- schema rules (R3-a)
RULE_KEYS = ("required", "min_items", "max_spacing", "item_pattern", "no_self_cross")
TRANSFORM_PARTS = ("pos", "yaw", "tilt", "roll")   # R3-c: a kind's `transform` lists the ones it shows
COMMON_TOP = ("name", "pos", "yaw", "tilt", "roll")


def kind_defs(kind):
    """The prop defs of a kind as the editor shows them (Godot Schemas.props_of): the common defs (a kind's own def of the same name
    replaces one), then the kind's own, with the kind's `common` overrides merged in."""
    own = _schema["kinds"].get(kind, {}).get("props", [])
    by = {d["name"]: d for d in own}
    tr = _schema["kinds"].get(kind, {}).get("transform", TRANSFORM_PARTS)
    out = [by.pop(d["name"], d) for d in _schema["common"] if d["name"] not in TRANSFORM_PARTS or d["name"] in tr]
    out += [d for d in own if d["name"] in by]
    over = _schema["kinds"].get(kind, {}).get("common") or {}
    return [dict(d, **over[d["name"]]) if isinstance(over.get(d["name"]), dict) else d for d in out]


def _value(e, name):
    if name == "parent":
        return e.get("parent")
    return e.get(name) if name in COMMON_TOP else e.get("props", {}).get(name)


def _empty(v):
    return v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, list) and not v)


def first_gap(pts, m, loop):
    """Index of the first point more than m from the one before it (-1 = none); a loop checks last -> first first (index 0).
    Same order as the editor's SchemaRules.first_gap."""
    if not isinstance(pts, list) or len(pts) < 2:
        return -1
    for i in range(0 if loop else 1, len(pts)):
        a, b = pts[i - 1], pts[i]
        az, bz = (a[2] if len(a) > 2 else a[1]), (b[2] if len(b) > 2 else b[1])
        if math.hypot(b[0] - a[0], bz - az) > m + 1e-6:
            return i
    return -1


def _layer_value(layer, path):
    """A dotted layer property (terrain.audio), else the island layer def's default."""
    cur = layer
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return next((d.get("default") for d in _schema["layer_kinds"]["island"]["props"] if d["name"] == path), None)
        cur = cur[part]
    return cur


def crosses_itself(pts):
    """A closed outline whose edges cross (or with almost no area) -- the editor's SchemaRules.crosses_itself, same order of tests.
    Up to BRUTE_MAX corners every pair of edges is tested; longer outlines (Europe's borders: 4,700 corners) only edges that share a grid cell: the same answer
    (two edges cross only where their boxes overlap), about linear time instead of n^2."""
    p = [(q[0], q[2] if len(q) > 2 else q[1]) for q in pts]
    n = len(p)
    if n < 3:
        return False
    area = sum(p[i][0] * p[(i + 1) % n][1] - p[(i + 1) % n][0] * p[i][1] for i in range(n))
    if abs(area) < 2.0:
        return True
    return _edges_cross_brute(p) if n <= BRUTE_MAX else _edges_cross_grid(p)


BRUTE_MAX = 64


def _cross(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _hit(a, b, c, d):
    d1, d2, d3, d4 = _cross(c, d, a), _cross(c, d, b), _cross(a, b, c), _cross(a, b, d)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and d1 != 0 and d2 != 0 and d3 != 0 and d4 != 0


def _edges_cross_brute(p):
    n = len(p)
    for i in range(n):
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue
            if _hit(p[i], p[(i + 1) % n], p[j], p[(j + 1) % n]):
                return True
    return False


def _edges_cross_grid(p):
    """Edges bucketed in cells of twice the mean edge length; only edges that share a cell are tested."""
    import math
    n = len(p)
    total = sum(math.hypot(p[(i + 1) % n][0] - p[i][0], p[(i + 1) % n][1] - p[i][1]) for i in range(n))
    cs = max(2.0 * total / n, 1.0)
    cells = {}
    for i in range(n):
        a, b = p[i], p[(i + 1) % n]
        for cz in range(math.floor(min(a[1], b[1]) / cs), math.floor(max(a[1], b[1]) / cs) + 1):
            for cx in range(math.floor(min(a[0], b[0]) / cs), math.floor(max(a[0], b[0]) / cs) + 1):
                cells.setdefault((cx, cz), []).append(i)
    for es in cells.values():
        for u in range(len(es)):
            for v in range(u + 1, len(es)):
                lo, hi = min(es[u], es[v]), max(es[u], es[v])
                if hi == lo + 1 or (lo == 0 and hi == n - 1):
                    continue
                if _hit(p[lo], p[(lo + 1) % n], p[hi], p[(hi + 1) % n]):
                    return True
    return False


def _holds(e, byid, when, layer=None):
    for k, want in when.items():
        if k == "parent_kind_is_not":
            par = byid.get(e.get("parent"))
            if par is not None and par.get("kind") == want:
                return False
        elif k == "prop_empty":
            if not all(_empty(_value(e, n)) for n in (want if isinstance(want, list) else [want])):
                return False
        elif k == "ref_not_kind":
            for n, kind in want.items():
                r = byid.get(_value(e, n)) if isinstance(_value(e, n), str) else None
                if r is not None and r.get("kind") == kind:
                    return False
        elif k == "layer_prop_is_not":
            if any(_layer_value(layer, path) == v for path, v in want.items()):
                return False
        else:
            raise ValueError("schema rule: unknown condition %r" % k)
    return True


def rule_issues(layers):
    """The schema's declarative rules (the editor's SchemaRules: same keys, same rule ids) over layers with `_entities`:
    [{rule, severity, entity, field, point, text}]. Every one is an error (the builder refuses it)."""
    import re
    out = []
    for layer in layers:
        ents = layer["_entities"]
        byid = {e.get("id"): e for e in ents}
        for e in ents:
            kind = e.get("kind")
            if kind not in _schema["kinds"]:
                continue
            for d in kind_defs(kind):
                for key in RULE_KEYS:
                    if key not in d:
                        continue
                    spec = d[key] if isinstance(d[key], dict) else {"value": d[key]}
                    v, name, point = _value(e, d["name"]), d["name"], -1
                    if key == "required":
                        hit = _empty(d.get("default") if v is None else v)
                    elif key == "min_items":
                        hit = isinstance(v, list) and 0 < len(v) < int(spec["value"])
                    elif key == "max_spacing":
                        point = first_gap(v, float(spec["value"]), bool(d.get("loop")))
                        hit = point >= 0
                    elif key == "no_self_cross":
                        hit = bool(spec["value"]) and isinstance(v, list) and len(v) >= 3 and crosses_itself(v)
                    else:
                        rx = re.compile(spec["value"])
                        point = next((i for i, x in enumerate(v or []) if not rx.search(str(x))), -1) if isinstance(v, list) else -1
                        hit = point >= 0
                    if hit:
                        out.append({"rule": "%s.%s.%s" % (kind, name, key), "severity": "error", "entity": e.get("id"), "field": name,
                                    "point": point, "text": spec.get("text") or "%s: %s" % (name, key)})
            kd = _schema["kinds"][kind]
            if "transform" in kd:                       # R3-c: stored values of transform parts the kind does not show
                tr, num_of = kd["transform"], (lambda v: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0)
                if "yaw" not in tr and abs(num_of(e.get("yaw", 0))) > 1e-6:
                    applied = kd.get("stored_yaw", "ignored") == "applied"
                    out.append({"rule": "transform.heading_applied" if applied else "transform.heading_ignored", "severity": "info",
                                "entity": e.get("id"), "field": "", "point": -1, "text": "stored heading %s" % e.get("yaw")})
                if "tilt" not in tr and any(abs(num_of(e.get(k, 0))) > 1e-6 for k in ("tilt", "roll")):
                    out.append({"rule": "transform.tilt_refused", "severity": "error", "entity": e.get("id"), "field": "", "point": -1,
                                "text": "tilted frame"})
            for r in _schema["kinds"][kind].get("rules", []):
                if _holds(e, byid, r.get("when", {}), layer):
                    out.append({"rule": r["id"], "severity": r.get("severity", "error"), "entity": e.get("id"),
                                "field": r.get("field", ""), "point": -1, "text": r.get("text", r["id"])})
    return out


SCALE_KINDS = ("prop", "static")          # kinds whose model the build can scale (a scaled copy of it + its collision)
SCALE_RANGE = (0.01, 100.0)


def scale_errors(kind, pr):
    """gz-scale-build: props.scale is one number or [x, y, z], each in SCALE_RANGE, on a prop or static only. A prop that
    comes with other parts (a prefab: street light) is refused by the tool at build time."""
    sc = pr["scale"]
    if kind not in SCALE_KINDS:
        return ["scale is only for %s (the build scales a model and its collision)" % " and ".join(SCALE_KINDS)]
    vals = sc if isinstance(sc, list) else [sc]
    if not (len(vals) in (1, 3) and (isinstance(sc, list) == (len(vals) == 3)) and
            all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals)):
        return ["scale must be a number or [x, y, z]"]
    if not all(SCALE_RANGE[0] <= v <= SCALE_RANGE[1] for v in vals):
        return ["scale %s: each factor in %g..%g (no mirroring)" % (sc, *SCALE_RANGE)]
    return []


def bridge_errors(e, entities):
    """B1: a bridge copies an offered vanilla bridge (kinds/bridge.json `from` options) and names a road / rail entity of its layer."""
    pr = e.get("props", {})
    opts = {o["value"] for p in _schema["kinds"]["bridge"]["props"] if p["name"] == "from" for o in p["options"]}
    err = []
    if "from" in pr and pr["from"] not in opts:
        err.append("bridge props.from %r is not an offered bridge (%s)" % (pr["from"], ", ".join(sorted(opts))))
    if pr.get("road") is not None and pr["road"] not in {x.get("name") for x in entities if x.get("kind") in ("road", "rail")}:
        err.append("bridge props.road %r is not a road or rail entity of the layer" % pr["road"])
    if pr.get("banks", "auto") not in ("auto", "off"):
        err.append("bridge props.banks %r: auto or off" % pr["banks"])
    if pr.get("deck_y") is not None and (isinstance(pr["deck_y"], bool) or not isinstance(pr["deck_y"], (int, float))):
        err.append("bridge props.deck_y must be a number (world height, m)")
    return err


def _re_path():
    re_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "re")
    if re_dir not in sys.path:
        sys.path.insert(0, re_dir)


def shape_errors(spec):
    """Errors of an island layer's terrain.shape (base shape generator, tools/re/terrain_shape.py)."""
    _re_path()
    import terrain_shape
    return terrain_shape.check(spec)


def sculpt_errors(proj, layer):
    """Errors of an island layer's sculpt delta tiles (`sculpt/<i>_<j>.npy`, docs/brush-design.md §3.2; checked by
    tools/re/terrain_sculpt.py). Tiles outside the extent are not errors (the builder ignores them with a warning)."""
    d = proj.layer_file(layer, "sculpt")
    if not os.path.isdir(d):
        return []
    _re_path()
    import terrain_sculpt
    cells = (layer.get("terrain") or {}).get("cells", [1, 1])
    if not (isinstance(cells, list) and len(cells) == 2 and all(isinstance(v, int) and v >= 1 for v in cells)):
        cells = [1, 1]                       # the builder reports a bad terrain.cells itself
    return terrain_sculpt.check(d, cells)[0]


# ---------------------------------------------------------------- transforms
def rot(yaw_deg, x, z):
    """Project yaw convention (all kinds): degrees about +Y, +90 turns +X to -Z (counter-clockwise seen from above, world
    -Z = north), the convention of objects_place / location_clone. (x, z) -> rotated (x, z)."""
    a = math.radians(yaw_deg)
    c, s = math.cos(a), math.sin(a)
    return x * c + z * s, -x * s + z * c


def rot_matrix(yaw, pitch=0.0, roll=0.0):
    """3x3 row-vector rotation (rows = the local X, Y, Z axes in world; p_world = p_local @ R) of the project's Euler
    angles, degrees, all right-handed: yaw about +Y (+90 turns +X to -Z), then pitch about the local Z (+ raises the
    local +X end), then roll about the local X (+ turns local +Y towards +Z): R = Rx(roll) Rz(pitch) Ry(yaw)."""
    cy, sy = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    cp, sp = math.cos(math.radians(pitch)), math.sin(math.radians(pitch))
    cr, sr = math.cos(math.radians(roll)), math.sin(math.radians(roll))
    Ry = [[cy, 0.0, -sy], [0.0, 1.0, 0.0], [sy, 0.0, cy]]
    Rz = [[cp, sp, 0.0], [-sp, cp, 0.0], [0.0, 0.0, 1.0]]
    Rx = [[1.0, 0.0, 0.0], [0.0, cr, sr], [0.0, -sr, cr]]
    return mat_mul(mat_mul(Rx, Rz), Ry)


def mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def euler(R):
    """rot_matrix inverse: (yaw, pitch, roll) degrees, pitch in [-90, 90]; at pitch +-90 roll is folded into yaw."""
    pitch = math.degrees(math.asin(max(-1.0, min(1.0, R[0][1]))))
    if math.hypot(R[0][0], R[0][2]) > 1e-9:
        yaw = math.degrees(math.atan2(-R[0][2], R[0][0]))
        roll = math.degrees(math.atan2(-R[2][1], R[1][1]))
    else:
        yaw, roll = math.degrees(math.atan2(R[2][0], R[2][2])), 0.0
    return yaw, pitch, roll


class Frame:
    """World transform of a node: translation (x, y, z) + rotation. Entities give it as yaw + `tilt` (= the pitch of
    rot_matrix; named tilt because light props already have a beam `pitch`) + `roll`. A chain without tilt/roll stays yaw-only (yaw summed
    along the chain, rot None: the numbers every schema-1 build wrote); a tilted node or one below it carries the full
    rotation `rot` (rot_matrix convention) and yaw/pitch/roll = euler(rot)."""

    def __init__(self, pos=(0.0, 0.0, 0.0), yaw=0.0, pitch=0.0, roll=0.0):
        self.pos, self.yaw = tuple(float(v) for v in pos), float(yaw)
        self.pitch, self.roll = float(pitch), float(roll)
        self.rot = rot_matrix(self.yaw, self.pitch, self.roll) if (self.pitch or self.roll) else None

    @property
    def tilted(self):
        return self.rot is not None

    def matrix(self):
        return self.rot or rot_matrix(self.yaw)

    def child(self, pos, yaw, pitch=0.0, roll=0.0):
        if not (self.tilted or pitch or roll):
            x, z = rot(self.yaw, float(pos[0]), float(pos[2]))
            return Frame((self.pos[0] + x, self.pos[1] + float(pos[1]), self.pos[2] + z), self.yaw + float(yaw))
        R = self.matrix()
        w = [self.pos[j] + sum(float(pos[k]) * R[k][j] for k in range(3)) for j in range(3)]
        f = Frame(w)
        f.rot = mat_mul(rot_matrix(float(yaw), float(pitch), float(roll)), R)
        f.yaw, f.pitch, f.roll = euler(f.rot)
        return f

    def point(self, p):
        """A point given in this frame -> world (used for curve control points)."""
        if self.tilted:
            R = self.rot
            return [self.pos[j] + sum(float(p[k]) * R[k][j] for k in range(3)) for j in range(3)]
        x, z = rot(self.yaw, float(p[0]), float(p[2]))
        return [self.pos[0] + x, self.pos[1] + float(p[1]), self.pos[2] + z]

    def spec(self, num):
        """{"yaw"[, "pitch", "roll"]} for a tool spec (yaw in the project convention); pitch/roll only when tilted."""
        if not self.tilted:
            return {"yaw": num(self.yaw)}
        return {"yaw": num(self.yaw), "pitch": num(self.pitch), "roll": num(self.roll)}


TILT_KINDS = ("group", "prefab", "prop", "static", "light", "decal", "ao_volume", "effect", "speaker")   # kinds whose world frame may be tilted (the others refuse it)


def layer_origin(layer, override=None):
    o = override if override is not None else layer["origin"]
    return float(o[0]), float(o[1])


def flatten(proj, origin_override=None):
    """Every enabled layer's entities in world space: list of dicts {layer, id, kind, name, parent, world: Frame, props,
    order} in file order. origin_override replaces the island layer's origin (acceptance builds at another place)."""
    out = []
    for layer in proj.layers:
        if not layer.get("enabled", True):
            continue
        ox, oz = layer_origin(layer, origin_override)
        base = Frame((ox, 0.0, oz), 0.0)
        byid = {e["id"]: e for e in layer["_entities"]}
        memo = {}

        def frame(eid):
            if eid in memo:
                return memo[eid]
            e = byid[eid]
            par = base if e["parent"] == layer["id"] else frame(e["parent"])
            memo[eid] = par.child(e.get("pos", [0, 0, 0]), e.get("yaw", 0.0), e.get("tilt", 0.0), e.get("roll", 0.0))
            return memo[eid]

        for i, e in enumerate(layer["_entities"]):
            out.append({"layer": layer, "id": e["id"], "kind": e["kind"], "name": e["name"], "parent": e["parent"],
                        "world": frame(e["id"]), "props": copy.deepcopy(e.get("props", {})), "order": i, "entity": e})
    return out


def main(argv):
    if argv[:1] == ["schema"]:
        print(json.dumps(load_schema(), indent=1, ensure_ascii=False))
        return
    if len(argv) < 2 or argv[0] not in ("check", "flat"):
        sys.exit(__doc__)
    proj = Project(argv[1])
    err = validate(proj)
    for e in err:
        print("ERROR", e)
    if argv[0] == "check":
        n = sum(len(l["_entities"]) for l in proj.layers)
        print("%s: %d layers, %d entities, %d errors" % (proj.name, len(proj.layers), n, len(err)))
        sys.exit(1 if err else 0)
    o = None
    if "--origin" in argv:
        o = [float(v) for v in argv[argv.index("--origin") + 1].split(",")]
    for f in flatten(proj, o):
        w = f["world"]
        print(json.dumps(dict({"id": f["id"], "kind": f["kind"], "name": f["name"], "pos": [num(v) for v in w.pos]},
                              **w.spec(num))))


if __name__ == "__main__":
    main(sys.argv[1:])
