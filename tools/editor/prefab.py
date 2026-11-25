"""User prefabs (S3D-F; design docs/work-plans/ui-redesign.md R3.12, as built docs/editor-project-format.md "Prefabs").

A prefab is a file `<id>.prefab.json`: entities with LOCAL ids, positions relative to the prefab origin. An instance in a project is an
entity of kind `prefab` (props: prefab = id, uid, version, overrides, editing); its children are REAL entities (any kind) with the
entity-level key `prefab_local`, ids derived from the instance id + the local id (so builds, undo and live links stay stable). This module
is the only place that knows how to turn a prefab into children: the editor calls it (`sync`, `place`, ...), and `jc3proj.Project` runs
`materialise` on load so the builder always sees the children the prefab file + the overrides say.

    python tools/editor/prefab.py save --entities FILE --ids a,b --name N [--category C] [--author A] --to DIR [--id ID] --json
    python tools/editor/prefab.py capture --entities FILE --instance ID --to DIR --json          (Edit prefab: Done; version + 1)
    python tools/editor/prefab.py place --project DIR --prefab FILE --instance-id ID --name N --pos X Y Z [--yaw D] --parent P --json
    python tools/editor/prefab.py place-many --project DIR --prefab FILE --items FILE.json --json   (items [{id, name, pos, yaw, parent}]: one call for a scatter)
    python tools/editor/prefab.py sync --project DIR --entities FILE [--only ID,...] [--base] --json
    python tools/editor/prefab.py install --project DIR --prefab FILE --json      (copy a library file into the project, keep the newer)
    python tools/editor/prefab.py diff --old FILE --new FILE --json                 (added / removed / changed locals)
    python tools/editor/prefab.py export --to OUT (--prefab FILE)+ [--name N --pack-version V --author A --notes T] --json
                                                                                    (.prefab.json for one without files; a pack .jc3prefabs / .zip otherwise)
    python tools/editor/prefab.py import --from FILE --to DIR --json                (.prefab.json, a pack or a plain .zip into a library folder)
    python tools/editor/prefab.py pack-info --from FILE --json                      (what a pack holds, nothing is installed)
    python tools/editor/prefab.py remove --prefab FILE --json                       (the file and its .assets folder)
    python tools/editor/prefab.py check --project DIR [--entities FILE] --json      (rules prefab.*)
    python tools/editor/prefab.py unpack --entities FILE --instance ID --json       (ids to strip prefab_local from; the editor turns the instance into a group)

`--entities FILE` = {"<layer id>": [entity records in entities.json form]} (the editor's unsaved state). Exit 1 on an error result.

FILES OF A PREFAB (shareable libraries, 2026-11-16). A prefab may use things that are not the game's own: a model imported from Blender
(`asset: "project:<name>"`, the project's `models/<name>/` folder: model.json + mesh.glb with its textures inside) or a stored mesh with
its own textures (a static's `mesh` .npz and `mesh_opts.materials[*].dds`, paths relative to the layer folder). They travel WITH the
prefab, in the folder `<id>.assets/` next to `<id>.prefab.json` (`models/<name>/...`, `files/<file>`). Inside the prefab file they are
written `project:@this/<name>` and `@this/files/<file>`; a copy in a project reads them as `project:@<id>/<name>` (import_mesh.model_dir
knows that form) and `../../prefabs/<id>.assets/files/<file>` (a layer folder is <project>/layers/<x>/), so two prefabs never share or
clash over a file, and the version rule of the prefab is the version rule of its files. A pack (`.jc3prefabs`, a zip) = pack.json
(format, id, name, version, author, per-file sha1) + prefabs/<id>.prefab.json + prefabs/<id>.assets/**; import checks every hash.
"""
import argparse
import base64
import copy
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jc3proj as jp  # noqa: E402

FORMAT = 1
EXT = ".prefab.json"
PACK_EXT = ".jc3prefabs"
PACK_KIND = "jc3-prefab-pack"
PACK_FILE = "pack.json"
PACKS_RECORD = "packs.json"                               # in a library folder: which packs were imported (id -> name, version, prefabs)
MAX_PACK_BYTES = 1 << 30                                  # a pack that unpacks to more than this is refused (a zip bomb, a wrong file)
ASSETS = ".assets"
THIS = "@this"                                            # the prefab's own folder in a prefab FILE
PROJECT_PREFIX = "project:"
COMMON = ("name", "pos", "yaw", "tilt", "roll")          # entity-level keys the editor flattens into props
ALLOWED = ("building", "prop", "light", "static", "plant", "decal", "ao_volume", "effect", "speaker", "occluder", "cover_point",
           "group", "prefab", "parked_vehicle", "people_spot")       # kinds that stand by a position (no curves, no records with a global name)
UNIQUE_NAME_KINDS = ("building",)                         # the name makes game files: unique per instance
UNSET = {"__unset": True}                                 # an override value: the key is absent in the child
ABSOLUTE_HEIGHT_NOTE = "has a fixed height above sea level (ground off)"


class PrefabError(Exception):
    pass


# ---------------------------------------------------------------- ids and names
def new_uid():
    return secrets.token_hex(6)


def derive_id(instance_id, path):
    """Stable id of the child `path` (full local id, "inner/leaf" for a nested prefab) of an instance."""
    return "ent_" + hashlib.sha1(("%s/%s" % (instance_id, path)).encode("utf-8")).hexdigest()[:12]


def slug(s, default="x"):
    s = re.sub(r"[^a-z0-9_]+", "_", str(s).lower()).strip("_")
    return s or default


def unique(base, taken):
    n, i = base, 2
    while n in taken:
        n = "%s_%d" % (base, i)
        i += 1
    taken.add(n)
    return n


# ---------------------------------------------------------------- the file
def validate_prefab(pf):
    """Error strings of a prefab dict (empty = good)."""
    err = []
    if not isinstance(pf, dict) or pf.get("format") != FORMAT:
        return ["not a prefab file (format %s expected)" % FORMAT]
    if not re.fullmatch(r"[a-z0-9_]+", str(pf.get("id", ""))):
        err.append("id %r: lower-case letters, digits and _ only" % pf.get("id"))
    if not pf.get("uid"):
        err.append("uid missing")
    if not isinstance(pf.get("version"), int) or pf["version"] < 1:
        err.append("version must be a whole number from 1")
    ents = pf.get("entities")
    if not isinstance(ents, list):
        return err + ["entities must be a list"]
    locals_ = {}
    for e in ents:
        loc = e.get("local") if isinstance(e, dict) else None
        if not isinstance(loc, str) or not loc or "/" in loc:
            err.append("entity %r: a local id without / is needed" % (loc,))
            continue
        if loc in locals_:
            err.append("local id %r used twice" % loc)
        locals_[loc] = e
        if e.get("kind") not in ALLOWED:
            err.append("%s: kind %r cannot be part of a prefab" % (loc, e.get("kind")))
        if e.get("kind") == "prefab" and not (e.get("props") or {}).get("prefab"):
            err.append("%s: a nested prefab needs props.prefab" % loc)
    for loc, e in locals_.items():
        seen, p = {loc}, e.get("parent")
        while p:
            if p not in locals_:
                err.append("%s: parent %r is not in the prefab" % (loc, p))
                break
            if p in seen:
                err.append("%s: parent chain loops" % loc)
                break
            seen.add(p)
            p = locals_[p].get("parent")
    return err


def read_prefab(path):
    with open(path, encoding="utf-8") as f:
        pf = json.load(f)
    err = validate_prefab(pf)
    if err:
        raise PrefabError("%s: %s" % (os.path.basename(path), "; ".join(err)))
    return pf


def write_prefab(path, pf):
    jp.dump(path, pf)


def project_dir(proj_path):
    return os.path.join(proj_path, "prefabs")


def project_file(proj_path, pid):
    return os.path.join(project_dir(proj_path), pid + EXT)


def project_lookup(proj_path):
    """lookup(pid) -> prefab dict of the project's own copy, or None."""
    cache = {}

    def lookup(pid):
        if pid not in cache:
            p = project_file(proj_path, pid)
            try:
                cache[pid] = read_prefab(p) if os.path.exists(p) else None
            except (PrefabError, ValueError):
                cache[pid] = None
        return cache[pid]
    return lookup


def flat(rec):
    """A child record as the editor's Entity.props (name/pos/yaw/tilt/roll + props flattened)."""
    out = {k: copy.deepcopy(rec[k]) for k in COMMON if k in rec}
    out.update(copy.deepcopy(rec.get("props", {})))
    return out


# ---------------------------------------------------------------- a prefab's own files (models, meshes, textures)
def assets_dir(lib_dir, pid):
    return os.path.join(lib_dir, pid + ASSETS)


def _visit_assets(props, fn):
    """Calls fn(kind, value) -> new value for every file reference of an entity's props, kind "model" (the name after `project:`) or
    "file" (a mesh / texture path), and stores the answer. Props are changed in place."""
    a = props.get("asset")
    if isinstance(a, str) and a.startswith(PROJECT_PREFIX):
        props["asset"] = PROJECT_PREFIX + fn("model", a[len(PROJECT_PREFIX):])
    m = props.get("mesh")
    if isinstance(m, str) and m:
        props["mesh"] = fn("file", m)
    opts = props.get("mesh_opts")
    if isinstance(opts, dict) and isinstance(opts.get("materials"), list):
        for mt in opts["materials"]:
            dds = mt.get("dds") if isinstance(mt, dict) else None
            if isinstance(dds, dict):
                for role, fn_ in list(dds.items()):
                    if isinstance(fn_, str) and fn_:
                        dds[role] = fn("file", fn_)


def _assets_out(props, pid):
    """The file's tokens -> what a copy in a project reads (see the module doc)."""
    def fn(kind, v):
        if not v.startswith(THIS + "/"):
            return v
        rest = v[len(THIS) + 1:]
        return "@%s/%s" % (pid, rest) if kind == "model" else "../../prefabs/%s%s/%s" % (pid, ASSETS, rest)
    _visit_assets(props, fn)


def _assets_in(props, pid):
    """The inverse of _assets_out (Edit prefab: Finish writes the parts back into the file)."""
    def fn(kind, v):
        if kind == "model":
            return THIS + "/" + v[len(pid) + 2:] if v.startswith("@%s/" % pid) else v
        pre = "../../prefabs/%s%s/" % (pid, ASSETS)
        return THIS + "/" + v[len(pre):] if v.startswith(pre) else v
    _visit_assets(props, fn)


def _layer_dirs(proj_path):
    """{layer id: layer folder} of a project folder ({} without one)."""
    out = {}
    if not proj_path or not os.path.exists(os.path.join(proj_path, "project.json")):
        return out
    for d in jp._load(os.path.join(proj_path, "project.json")).get("layers", []):
        ld = os.path.join(proj_path, "layers", d)
        try:
            out[jp._load(os.path.join(ld, "layer.json"))["id"]] = ld
        except (OSError, ValueError, KeyError):
            continue
    return out


def _file_sha(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _bundle_assets(entries, proj_path, layer_of, dst_assets, warn):
    """Brings the project-side files the `entries` use into `dst_assets` (<lib>/<id>.assets) and rewrites the references to the file tokens;
    entries changed in place. `layer_of` = {local: layer folder the entry's relative paths start from}. Tokens already there stay; files of the
    folder nothing uses any more are removed. Returns the file lists for `requires`: ({models}, {files})."""
    used_models, used_files = set(), set()

    def handler(local):
        def fn(kind, v):
            if v.startswith(THIS + "/"):
                (used_models if kind == "model" else used_files).add(v[len(THIS) + 1:])
                return v
            if kind == "model":
                if v.startswith("@"):
                    return v                                    # another prefab's model (a part of a nested copy): not ours to copy
                if not proj_path:
                    warn.append("%s: model %s is not copied (no project folder)" % (local, v))
                    return v
                src = os.path.join(proj_path, "models", v)
                if not os.path.isfile(os.path.join(src, "model.json")):
                    warn.append("%s: the project has no model %r: the prefab will not show it" % (local, v))
                    return v
                dst = os.path.join(dst_assets, "models", v)
                if os.path.exists(dst):
                    shutil.rmtree(dst)
                shutil.copytree(src, dst)
                used_models.add(v)
                return THIS + "/" + v
            p = v if os.path.isabs(v) else os.path.join(layer_of.get(local) or "", v)
            if not os.path.isfile(p):
                warn.append("%s: file %s is not found: it is not part of the prefab" % (local, v))
                return v
            base = re.sub(r"[^A-Za-z0-9_.-]+", "_", os.path.basename(p))
            sha = _file_sha(p)
            dst = os.path.join(dst_assets, "files", base)
            if os.path.exists(dst) and _file_sha(dst) != sha:
                base = "%s_%s" % (sha[:8], base)
                dst = os.path.join(dst_assets, "files", base)
            if not os.path.exists(dst):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(p, dst)
            used_files.add("files/" + base)
            return THIS + "/files/" + base
        return fn
    for e in entries:
        if isinstance(e.get("props"), dict):
            _visit_assets(e["props"], handler(e["local"]))
    if os.path.isdir(dst_assets):                              # drop what nothing uses
        for root, _, names in os.walk(dst_assets, topdown=False):
            for n in names:
                rel = os.path.relpath(os.path.join(root, n), dst_assets).replace(os.sep, "/")
                if (rel.startswith("files/") and rel not in used_files) or (rel.startswith("models/") and rel.split("/")[1] not in used_models):
                    os.remove(os.path.join(root, n))
            if not os.listdir(root):
                os.rmdir(root)
    return sorted(used_models), sorted(used_files)


def _asset_files(src_file):
    """[(path inside the prefab's .assets folder, absolute file)] of a library prefab file (empty without files)."""
    root = assets_dir(os.path.dirname(os.path.abspath(src_file)), os.path.basename(src_file)[:-len(EXT)])
    out = []
    for r, _, names in os.walk(root):
        for n in sorted(names):
            p = os.path.join(r, n)
            out.append((os.path.relpath(p, root).replace(os.sep, "/"), p))
    return sorted(out)


def _copy_assets(src_dir, src_id, dst_dir, dst_id, replace):
    """The files of library prefab src_id -> the library folder dst_dir (as dst_id). `replace` false = only when the destination has none."""
    s, d = assets_dir(src_dir, src_id), assets_dir(dst_dir, dst_id)
    if not os.path.isdir(s) or os.path.abspath(s) == os.path.abspath(d):
        return 0
    if os.path.isdir(d):
        if not replace:
            return 0
        shutil.rmtree(d)
    shutil.copytree(s, d)
    return sum(len(n) for _, _, n in os.walk(d))


# ---------------------------------------------------------------- expansion
def _remap_refs(kind, props, ids):
    """entity_ref props written as "@local" -> the derived id (ids: full local -> id)."""
    try:
        defs = jp.kind_defs(kind)
    except Exception:
        return
    for d in defs:
        v = props.get(d["name"])
        if d.get("type") == "entity_ref" and isinstance(v, str) and v.startswith("@"):
            props[d["name"]] = ids.get(v[1:], "")
        elif d.get("type") == "list" and d.get("item_type") == "entity_ref" and isinstance(v, list):
            props[d["name"]] = [ids.get(x[1:], "") if isinstance(x, str) and x.startswith("@") else x for x in v]


def _apply_override(rec, ov):
    for k, v in ov.items():
        if k in ("parent", "removed"):
            continue
        tgt = rec if k in COMMON else rec["props"]
        if v == UNSET:
            tgt.pop(k, None)
        else:
            tgt[k] = copy.deepcopy(v)


def _expand(root, rec_parent, pf, lookup, prefix, overrides, stack, out, issues, path_ids, existing):
    """Append the child records of prefab `pf` below entity `rec_parent` (id) to `out`. root = the top instance record."""
    if pf["id"] in stack:
        issues.append({"rule": "prefab.cycle", "severity": "error", "entity": root["id"],
                       "text": "prefab %s contains itself (%s)" % (pf["id"], " > ".join(stack + (pf["id"],)))})
        return
    stack = stack + (pf["id"],)
    ents = pf["entities"]
    ids = {prefix + e["local"]: existing.get(prefix + e["local"]) or derive_id(root["id"], prefix + e["local"]) for e in ents}
    path_ids.update(ids)
    gone = set()
    root_name = str(root.get("name", ""))
    for e in ents:
        full = prefix + e["local"]
        par = e.get("parent")
        ov = overrides.get(full) or {}
        if (par and prefix + par in gone) or ov.get("removed"):
            gone.add(full)
            continue
        kind = e["kind"]
        name = e.get("name") or e["local"]
        if kind in UNIQUE_NAME_KINDS:
            name = slug("%s__%s" % (root_name, full.replace("/", "_")))
        rec = {"id": ids[full], "kind": kind, "name": name, "parent": ids[prefix + par] if par else rec_parent}
        for k in ("pos", "yaw", "tilt", "roll"):
            if k in e:
                rec[k] = copy.deepcopy(e[k])
        rec["prefab_local"] = full
        rec["props"] = copy.deepcopy(e.get("props", {}))
        _remap_refs(kind, rec["props"], ids)
        _assets_out(rec["props"], pf["id"])
        _apply_override(rec, ov)
        out.append(rec)
        if kind == "prefab":
            inner = lookup(rec["props"].get("prefab"))
            if inner is None:
                issues.append({"rule": "prefab.missing", "severity": "error", "entity": rec["id"],
                               "text": "prefab %r (used inside %s) is not in the project" % (rec["props"].get("prefab"), pf["id"])})
                continue
            rec["props"]["version"] = inner["version"]
            rec["props"]["uid"] = inner["uid"]
            _expand(root, rec["id"], inner, lookup, full + "/", overrides, stack, out, issues, path_ids, existing)


def expand(inst, lookup, with_overrides=True, existing=None):
    """(children records, issues) of a top instance (entities.json form). Nested prefabs expand below their entry. `existing` = {full local: id}
    of parts the instance already has: they keep their ids (a pasted copy's parts have the clipboard's); a new part gets the derived id."""
    pr = inst.get("props", {})
    pf = lookup(pr.get("prefab"))
    if pf is None:
        return None, [{"rule": "prefab.missing", "severity": "error", "entity": inst["id"],
                       "text": "prefab %r is not in the project's prefabs folder: Unpack the instance or import the prefab" % pr.get("prefab")}]
    out, issues = [], []
    ov = pr.get("overrides") or {} if with_overrides else {}
    _expand(inst, inst["id"], pf, lookup, "", ov, (), out, issues, {}, existing or {})
    return out, issues


def _canon(rec):
    return json.dumps(rec, sort_keys=True, ensure_ascii=False)


def _descendants(children, iid):
    out, todo = [], [iid]
    while todo:
        for c in children.get(todo.pop(), []):
            out.append(c)
            todo.append(c["id"])
    return out


def sync_entities(ents, lookup, only=None, want_base=False):
    """(new entity list, report, issues): every top instance (kind prefab without prefab_local) gets exactly the children its prefab + overrides
    say, right after it. Children the user added under an instance (no prefab_local) stay. A missing prefab / cycle leaves the old
    children and reports an error. report[instance id] = {added: [records], removed: [ids], changed: [records], version, base}."""
    by_parent = {}
    for e in ents:
        by_parent.setdefault(e.get("parent"), []).append(e)
    byid = {e["id"]: e for e in ents}
    drop, after, report, issues = set(), {}, {}, []
    for inst in ents:
        if inst.get("kind") != "prefab" or inst.get("prefab_local") or (only is not None and inst["id"] not in only):
            continue
        old = {d["id"]: d for d in _descendants(by_parent, inst["id"]) if d.get("prefab_local")}
        kids, iss = expand(inst, lookup, existing={d["prefab_local"]: i for i, d in old.items()})
        issues += iss
        if kids is None or any(i["rule"] == "prefab.cycle" for i in iss):
            continue
        new = {k["id"]: k for k in kids}
        rep = {"added": [k for k in kids if k["id"] not in old], "removed": [i for i in old if i not in new],
               "changed": [k for k in kids if k["id"] in old and _canon(k) != _canon(old[k["id"]])]}
        pf = lookup(inst["props"].get("prefab"))
        rep["version"], rep["uid"] = pf["version"], pf["uid"]
        if want_base:
            base, _ = expand(inst, lookup, with_overrides=False, existing={d["prefab_local"]: i for i, d in old.items()})
            rep["base"] = {k["id"]: flat(k) for k in base}
            rep["locals"] = {k["id"]: k["prefab_local"] for k in base}
        report[inst["id"]] = rep
        drop |= set(old)
        after[inst["id"]] = kids
        pr = inst.setdefault("props", {})
        pr["version"], pr["uid"] = pf["version"], pf["uid"]
    if not report:
        return ents, report, issues
    out = []
    for e in ents:
        if e["id"] in drop:
            continue
        out.append(e)
        if e["id"] in after:
            out.extend(after[e["id"]])
    fresh = {k["id"] for kids in after.values() for k in kids}
    for e in out:                                     # a user-added child of an entry that is gone goes to the instance
        if e["id"] not in fresh and e.get("parent") in drop and e["parent"] not in fresh:
            e["parent"] = _top_instance(e["parent"], byid)
    return out, report, issues


def _top_instance(eid, byid):
    cur = byid.get(eid)
    while cur is not None and cur.get("prefab_local"):
        cur = byid.get(cur.get("parent"))
    return cur["id"] if cur else eid


def materialise(proj):
    """jc3proj.Project hook: every layer's instances get their children. Issues land in proj.prefab_issues."""
    proj.prefab_issues = []
    lookup = None
    for layer in proj.layers:
        ents = layer["_entities"]
        if not any(e.get("kind") == "prefab" for e in ents):
            continue
        lookup = lookup or project_lookup(proj.path)
        layer["_entities"], _, iss = sync_entities(ents, lookup)
        proj.prefab_issues += iss


# ---------------------------------------------------------------- saving
def _frame_of(byid, eid, memo):
    if eid in memo:
        return memo[eid]
    e = byid[eid]
    p = e.get("parent")
    par = _frame_of(byid, p, memo) if p in byid else jp.Frame()
    memo[eid] = par.child(e.get("pos", [0, 0, 0]), e.get("yaw", 0.0), e.get("tilt", 0.0), e.get("roll", 0.0))
    return memo[eid]


def _all(ents_by_layer):
    out = {}
    for lst in ents_by_layer.values():
        for e in lst:
            out[e["id"]] = e
    return out


def _models(entries):
    seen = []
    for e in entries:
        a = (e.get("props") or {}).get("asset")
        if isinstance(a, str) and a.startswith("models/") and a not in seen:
            seen.append(a)
    return sorted(seen)


def _requires(dlc, entries, project_models, files):
    """The `requires` block: DLC names, the game's models the parts use, and (only when there are some) the prefab's own models and files."""
    req = {"dlc": dlc, "models": _models(entries)}
    if project_models:
        req["project_models"] = list(project_models)
    if files:
        req["files"] = list(files)
    return req


def _layout(entries):
    """[[kind, x, z, yaw], ...] of the entries in the prefab frame (what the editor draws as the preview and the placement ghost)."""
    byloc = {e["local"]: e for e in entries}
    memo = {}

    def fr(loc):
        if loc in memo:
            return memo[loc]
        e = byloc[loc]
        par = fr(e["parent"]) if e.get("parent") in byloc else jp.Frame()
        memo[loc] = par.child(e.get("pos", [0, 0, 0]), e.get("yaw", 0.0), e.get("tilt", 0.0), e.get("roll", 0.0))
        return memo[loc]
    return [[e["kind"], round(fr(e["local"]).pos[0], 1), round(fr(e["local"]).pos[2], 1), round(fr(e["local"]).yaw, 1)] for e in entries]


def _extent(entries):
    """size_m [w, d]: twice the largest |x| / |z| of the entries' positions in the prefab frame."""
    lay = _layout(entries)
    xs = [abs(p[1]) for p in lay] or [0]
    zs = [abs(p[2]) for p in lay] or [0]
    return [round(max(2.0, 2 * max(xs)), 1), round(max(2.0, 2 * max(zs)), 1)]


def _entry(rec, local, parent_local):
    ent = {"local": local}
    if parent_local:
        ent["parent"] = parent_local
    ent["kind"] = rec["kind"]
    ent["name"] = rec.get("name", local)
    for k in ("pos", "yaw", "tilt", "roll"):
        if k in rec:
            ent[k] = copy.deepcopy(rec[k])
    ent["props"] = copy.deepcopy(rec.get("props", {}))
    return ent


def _ref_to_local(kind, props, local_of, dropped):
    try:
        defs = jp.kind_defs(kind)
    except Exception:
        return

    def one(x):
        if x in local_of:
            return "@" + local_of[x]
        dropped.append(x)
        return ""
    for d in defs:
        v = props.get(d["name"])
        if d["name"] == "parent":
            continue
        if d.get("type") == "entity_ref" and isinstance(v, str) and v:
            props[d["name"]] = one(v)
        elif d.get("type") == "list" and d.get("item_type") == "entity_ref" and isinstance(v, list):
            props[d["name"]] = [one(x) for x in v]


def save_selection(ents_by_layer, ids, name, out_dir, category="My prefabs", author="", pid=None, proj_path=None):
    """Prefab file from the selected entities (+ everything below them). Origin = the centre of the roots (x, z), heading 0. Returns the report.
    With `proj_path` the project's own models and mesh / texture files the entities use are copied into <id>.assets (see the module doc)."""
    byid = _all(ents_by_layer)
    layer_of_ent = {e["id"]: lid for lid, lst in ents_by_layer.items() for e in lst}
    chosen = []
    for i in ids:
        if i not in byid:
            raise PrefabError("entity %s is not in the project" % i)
        chosen.append(i)
    kids = {}
    for e in byid.values():
        kids.setdefault(e.get("parent"), []).append(e)
    refused, members = [], []

    def collect(eid, top):
        e = byid[eid]
        if e.get("prefab_local") and top:
            raise PrefabError("%s is a part of a prefab: select the whole prefab (its instance), or Unpack it first" % e.get("name"))
        members.append(eid)
        if e["kind"] == "prefab":
            return                                       # a nested instance: its children come from its own prefab
        for c in kids.get(eid, []):
            collect(c["id"], False)
    sel = set(chosen)
    roots = [i for i in chosen if byid[i].get("parent") not in sel]
    for r in roots:
        collect(r, True)
    for i in members:
        if byid[i]["kind"] not in ALLOWED:
            refused.append("%s (%s)" % (byid[i].get("name"), byid[i]["kind"]))
    if refused:
        raise PrefabError("these cannot be part of a prefab: " + ", ".join(refused) +
                          ". A prefab holds things that stand at a position (buildings, props, lights, statics, decals, groups ...), not roads, rails, regions or other drawn shapes")
    if not roots:
        raise PrefabError("nothing selected")
    memo = {}
    frames = {r: _frame_of(byid, r, memo) for r in roots}
    cx = sum(f.pos[0] for f in frames.values()) / len(frames)
    cz = sum(f.pos[2] for f in frames.values()) / len(frames)
    cx, cz = round(cx, 2), round(cz, 2)
    taken, local_of = set(), {}
    for i in members:
        local_of[i] = unique(slug(byid[i].get("name") or byid[i]["kind"], byid[i]["kind"]), taken)
    entries, dropped, absolute = [], [], 0
    for i in members:
        rec = copy.deepcopy(byid[i])
        par = rec.get("parent")
        if i in roots:
            f = frames[i]
            rec["pos"] = [jp.num(round(f.pos[0] - cx, 2)), jp.num(round(f.pos[1], 2)), jp.num(round(f.pos[2] - cz, 2))]
            rec["yaw"] = jp.num(round(f.yaw, 3))
            if f.tilted:
                rec["tilt"], rec["roll"] = jp.num(round(f.pitch, 3)), jp.num(round(f.roll, 3))
            else:
                rec.pop("tilt", None)
                rec.pop("roll", None)
            if not rec["yaw"]:
                rec.pop("yaw", None)
            par = None
        else:
            par = local_of[par]
        if rec["kind"] == "building":
            rec["name"] = local_of[i]
        _ref_to_local(rec["kind"], rec.get("props", {}), local_of, dropped)
        if (rec.get("props") or {}).get("ground") is False:
            absolute += 1
        entries.append(_entry(rec, local_of[i], par))
    pid = slug(pid or name, "prefab")
    version, uid = 1, new_uid()
    os.makedirs(out_dir, exist_ok=True)
    final = pid
    n = 2
    while os.path.exists(os.path.join(out_dir, final + EXT)):
        final = "%s_%d" % (pid, n)
        n += 1
    warn = []
    dirs = _layer_dirs(proj_path)
    layer_of = {local_of[i]: dirs.get(layer_of_ent.get(i)) for i in members}
    pmodels, pfiles = _bundle_assets(entries, proj_path, layer_of, assets_dir(out_dir, final), warn)
    pf = {"format": FORMAT, "id": final, "uid": uid, "name": name, "category": category, "author": author, "version": version,
          "created_with": "jc3 world editor", "size_m": _extent(entries), "layout": _layout(entries),
          "requires": _requires([], entries, pmodels, pfiles), "entities": entries}
    err = validate_prefab(pf)
    if err:
        raise PrefabError("; ".join(err))
    path = os.path.join(out_dir, final + EXT)
    write_prefab(path, pf)
    if absolute:
        warn.append("%d entries %s: they stay at that height wherever the prefab stands" % (absolute, ABSOLUTE_HEIGHT_NOTE))
    if dropped:
        warn.append("%d links to things outside the selection were dropped" % len(dropped))
    return {"ok": True, "path": path, "id": final, "uid": uid, "version": version, "entries": len(entries), "size_m": pf["size_m"],
            "origin": [cx, cz], "locals": {i: local_of[i] for i in members}, "warnings": warn}


def capture_instance(ents_by_layer, inst_id, lookup_old, out_dir, proj_path=None):
    """Edit prefab, Done: the instance's children (the edited state) become version + 1 of the prefab. Returns the report.
    A project model or file a part uses now (the user placed one while editing) is copied into the prefab's .assets folder."""
    byid = _all(ents_by_layer)
    inst_layer = next((lid for lid, lst in ents_by_layer.items() if any(e["id"] == inst_id for e in lst)), None)
    inst = byid.get(inst_id)
    if inst is None or inst.get("kind") != "prefab":
        raise PrefabError("%s is not a prefab instance" % inst_id)
    old = lookup_old(inst["props"].get("prefab"))
    if old is None:
        raise PrefabError("the project has no copy of prefab %r" % inst["props"].get("prefab"))
    kids = {}
    for e in byid.values():
        kids.setdefault(e.get("parent"), []).append(e)
    taken, local_of, order = set(), {}, []

    def walk(eid):
        for c in kids.get(eid, []):
            loc = c.get("prefab_local")
            if loc and "/" in loc:
                continue                                  # generated by a nested prefab
            order.append(c["id"])
            local_of[c["id"]] = loc if loc else unique(slug(c.get("name") or c["kind"], c["kind"]), taken)
            if c["kind"] != "prefab":
                walk(c["id"])
    for e in kids.get(inst_id, []):                       # keep the prefab's own locals first so they stay stable
        if e.get("prefab_local") and "/" not in e["prefab_local"]:
            taken.add(e["prefab_local"])
    walk(inst_id)
    entries, dropped = [], []
    for eid in order:
        rec = copy.deepcopy(byid[eid])
        par = rec.get("parent")
        parent_local = None if par == inst_id else local_of.get(par)
        if rec["kind"] == "building":
            rec["name"] = local_of[eid]
        if rec["kind"] not in ALLOWED:
            raise PrefabError("%s (%s) cannot be part of a prefab" % (rec.get("name"), rec["kind"]))
        if rec["kind"] == "prefab":
            rec["props"] = {"prefab": rec["props"].get("prefab"), "uid": rec["props"].get("uid"), "version": rec["props"].get("version", 1)}
        _ref_to_local(rec["kind"], rec.get("props", {}), local_of, dropped)
        rec.pop("prefab_local", None)
        if isinstance(rec.get("props"), dict) and rec["kind"] != "prefab":
            _assets_in(rec["props"], old["id"])
        entries.append(_entry(rec, local_of[eid], parent_local))
    layer_dir = _layer_dirs(proj_path).get(inst_layer)
    warn = []
    pmodels, pfiles = _bundle_assets(entries, proj_path, {e["local"]: layer_dir for e in entries}, assets_dir(out_dir, old["id"]), warn)
    pf = dict(old)
    pf["version"] = old["version"] + 1
    pf["entities"] = entries
    pf["size_m"] = _extent(entries)
    pf["layout"] = _layout(entries)
    pf.pop("preview_b64", None)                       # the editor draws a new one
    pf["requires"] = _requires((old.get("requires") or {}).get("dlc", []), entries, pmodels, pfiles)
    err = validate_prefab(pf)
    if err:
        raise PrefabError("; ".join(err))
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, pf["id"] + EXT)
    write_prefab(path, pf)
    return {"ok": True, "path": path, "id": pf["id"], "uid": pf["uid"], "version": pf["version"], "entries": len(entries), "diff": diff(old, pf),
            "warnings": warn}


def diff(old, new):
    """Locals added / removed / changed between two versions of a prefab."""
    o = {e["local"]: e for e in old["entities"]}
    n = {e["local"]: e for e in new["entities"]}
    return {"added": sorted(set(n) - set(o)), "removed": sorted(set(o) - set(n)),
            "changed": sorted(l for l in set(o) & set(n) if _canon(o[l]) != _canon(n[l]))}


# ---------------------------------------------------------------- place / install / share
def install(proj_path, src):
    """Copy a library file (and its .assets folder) into the project's prefabs folder: _install_to(project_dir(proj_path), src)."""
    return _install_to(project_dir(proj_path), src)


def _install_to(dst_dir, src):
    """Copy the library file `src` (+ `<id>.assets` next to it) into the library folder `dst_dir`. Same uid: the newer version wins (equal:
    nothing; its files are only filled in when the folder has none). Different uid under the same id: the incoming one gets a new id
    (<id>_2 ...). Returns {id, path, action: copied|same|kept_newer|replaced|renamed, version[, from_version]}."""
    pf = read_prefab(src)
    src_dir, src_id = os.path.dirname(os.path.abspath(src)), pf["id"]
    os.makedirs(dst_dir, exist_ok=True)
    dst = os.path.join(dst_dir, pf["id"] + EXT)
    if os.path.exists(dst):
        cur = read_prefab(dst)
        if cur["uid"] == pf["uid"]:
            if pf["version"] > cur["version"]:
                write_prefab(dst, pf)
                _copy_assets(src_dir, src_id, dst_dir, pf["id"], True)
                return {"id": pf["id"], "path": dst, "action": "replaced", "version": pf["version"], "from_version": cur["version"]}
            _copy_assets(src_dir, src_id, dst_dir, pf["id"], False)
            return {"id": pf["id"], "path": dst, "action": "same" if pf["version"] == cur["version"] else "kept_newer",
                    "version": cur["version"]}
        taken = {f[:-len(EXT)] for f in os.listdir(dst_dir) if f.endswith(EXT)}
        pf = dict(pf, id=unique(pf["id"], taken))
        dst = os.path.join(dst_dir, pf["id"] + EXT)
        write_prefab(dst, pf)
        _copy_assets(src_dir, src_id, dst_dir, pf["id"], True)
        return {"id": pf["id"], "path": dst, "action": "renamed", "version": pf["version"]}
    write_prefab(dst, pf)
    _copy_assets(src_dir, src_id, dst_dir, pf["id"], True)
    return {"id": pf["id"], "path": dst, "action": "copied", "version": pf["version"]}


def _placed(pf, lookup, inst_res, inst_id, name, pos, yaw, parent, tilt=0.0, roll=0.0):
    """One instance of the installed prefab `pf` + its children records (the answer of place)."""
    inst = {"id": inst_id, "kind": "prefab", "name": name, "parent": parent, "pos": [jp.num(v) for v in pos]}
    if yaw:
        inst["yaw"] = jp.num(yaw)
    if tilt:
        inst["tilt"] = jp.num(tilt)
    if roll:
        inst["roll"] = jp.num(roll)
    inst["props"] = {"prefab": pf["id"], "uid": pf["uid"], "version": pf["version"]}
    kids, issues = expand(inst, lookup)
    if kids is None or any(i["severity"] == "error" for i in issues):
        raise PrefabError("; ".join(i["text"] for i in issues))
    return {"ok": True, "install": inst_res, "instance": inst, "children": kids, "prefab": pf["id"], "size_m": pf.get("size_m"),
            "base": {k["id"]: flat(k) for k in kids}, "locals": {k["id"]: k["prefab_local"] for k in kids}}


def place(proj_path, src, inst_id, name, pos, yaw, parent, tilt=0.0, roll=0.0):
    """Install `src` into the project and return the new instance + children records."""
    inst_res = install(proj_path, src)
    return _placed(read_prefab(inst_res["path"]), project_lookup(proj_path), inst_res, inst_id, name, pos, yaw, parent, tilt, roll)


def place_many(proj_path, src, items):
    """Many copies in one call (the in-game scatter brush: one process instead of one per copy). The prefab is installed once.
    items = [{id, name, pos, yaw, parent, tilt?, roll?}]; returns {ok, install, results: [place()'s answer without `install`]}."""
    inst_res = install(proj_path, src)
    pf = read_prefab(inst_res["path"])
    lookup = project_lookup(proj_path)
    out = []
    for it in items:
        r = _placed(pf, lookup, inst_res, it["id"], it["name"], it["pos"], it.get("yaw", 0.0), it["parent"], it.get("tilt", 0.0), it.get("roll", 0.0))
        r.pop("install")
        out.append(r)
    return {"ok": True, "install": inst_res, "results": out}


def _pack_files(pfs):
    """[(path in the pack, absolute file)] of the prefab files (path, dict) given: the .prefab.json and everything in its .assets folder."""
    out = []
    for p, pf in pfs:
        out.append(("prefabs/" + pf["id"] + EXT, p))
        for rel, ap in _asset_files(p):
            out.append(("prefabs/%s%s/%s" % (pf["id"], ASSETS, rel), ap))
    return out


def export_files(srcs, dst, pack=None):
    """The library files `srcs` as one file for someone else. A single prefab without files of its own and a name that is not a pack
    -> a plain .prefab.json; everything else -> a pack (zip with pack.json: id, name, version, author, a sha1 per file) whose extension is
    .jc3prefabs (a name that is neither .zip nor .jc3prefabs gets .jc3prefabs). `pack` = {name, version, author, notes, id} (all optional).
    Returns {ok, path, count, files, bytes[, pack]}."""
    pfs = [(p, read_prefab(p)) for p in srcs]
    if not pfs:
        raise PrefabError("nothing to export")
    low = dst.lower()
    files = _pack_files(pfs)
    if len(pfs) == 1 and not low.endswith((".zip", PACK_EXT)) and not _asset_files(srcs[0]) and not pack:
        write_prefab(dst, pfs[0][1])
        return {"ok": True, "path": dst, "count": 1, "files": 1, "bytes": os.path.getsize(dst)}
    if not low.endswith((".zip", PACK_EXT)):
        dst = (dst[:-len(EXT)] if low.endswith(EXT) else dst) + PACK_EXT
    pack = dict(pack or {})
    name = str(pack.get("name") or (pfs[0][1]["name"] if len(pfs) == 1 else "Prefab library"))
    ver = pack.get("version", 1)
    if not isinstance(ver, int) or isinstance(ver, bool) or ver < 1:
        raise PrefabError("the pack version must be a whole number from 1")
    manifest = {"format": FORMAT, "kind": PACK_KIND, "id": slug(pack.get("id") or name, "pack"), "name": name, "version": ver,
                "author": str(pack.get("author") or ""), "notes": str(pack.get("notes") or ""), "created_with": "jc3 world editor",
                "created": time.strftime("%Y-%m-%d"),
                "prefabs": [{"id": pf["id"], "uid": pf["uid"], "version": pf["version"], "name": pf.get("name", pf["id"]),
                             "category": pf.get("category", ""), "files": len(_asset_files(p))} for p, pf in pfs],
                "files": {arc: _file_sha(ap) for arc, ap in files}}
    total = sum(os.path.getsize(ap) for _, ap in files)
    tmp = dst + ".part"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(PACK_FILE, jp.dumps(manifest) + "\n")
        for arc, ap in files:
            z.write(ap, arc)
    os.replace(tmp, dst)
    return {"ok": True, "path": dst, "count": len(pfs), "files": len(files), "bytes": total, "pack": {k: manifest[k] for k in ("id", "name", "version")}}


def _safe_member(name):
    """The member name of a zip as a relative path inside a folder, or None when it could leave it."""
    if "\\" in name or name.startswith("/") or ":" in name:
        return None
    if any(p in ("", ".", "..") for p in name.split("/")):
        return None
    return name


def _read_manifest(z):
    """The pack.json of an open zip as a dict, None for a plain zip of .prefab.json files; PrefabError for a damaged one."""
    if PACK_FILE not in z.namelist():
        return None
    try:
        m = json.loads(z.read(PACK_FILE).decode("utf-8"))
    except ValueError:
        raise PrefabError("pack.json is not readable: this is not a prefab pack, or it is damaged")
    if not isinstance(m, dict) or m.get("kind") != PACK_KIND:
        raise PrefabError("pack.json is not a prefab pack")
    if m.get("format") != FORMAT:
        raise PrefabError("this pack is format %s; this editor reads format %s: update the editor" % (m.get("format"), FORMAT))
    if not isinstance(m.get("files"), dict) or not isinstance(m.get("version"), int) or not re.fullmatch(r"[a-z0-9_]+", str(m.get("id", ""))):
        raise PrefabError("pack.json is incomplete (id, version and the file list are needed)")
    return m


def _extract(src, tmp):
    """Puts the prefabs of `src` into the folder `tmp` the way a library holds them (<id>.prefab.json + <id>.assets/**). Returns
    (manifest or None, [prefab file names]). A pack is checked against its hashes first; nothing outside `tmp` is ever written."""
    if not src.lower().endswith(".zip") and not src.lower().endswith(PACK_EXT):
        with open(src, "rb") as f:
            data = f.read()
        name = os.path.basename(src)
        with open(os.path.join(tmp, name), "wb") as f:
            f.write(data)
        side = assets_dir(os.path.dirname(os.path.abspath(src)), name[:-len(EXT)] if name.endswith(EXT) else name)
        if os.path.isdir(side):                                  # a library file imported from where it lives: its files come along
            shutil.copytree(side, assets_dir(tmp, name[:-len(EXT)] if name.endswith(EXT) else name))
        return None, [name]
    try:
        z = zipfile.ZipFile(src)
    except zipfile.BadZipFile:
        raise PrefabError("%s is not a pack: it is not a zip file" % os.path.basename(src))
    with z:
        man = _read_manifest(z)
        infos = {i.filename: i for i in z.infolist() if not i.is_dir()}
        if sum(i.file_size for i in infos.values()) > MAX_PACK_BYTES:
            raise PrefabError("the pack unpacks to more than %d MB: refused" % (MAX_PACK_BYTES >> 20))
        wanted = {}
        if man:
            for arc, sha in man["files"].items():
                if _safe_member(arc) is None or not arc.startswith("prefabs/"):
                    raise PrefabError("the pack lists a file it may not hold: %s" % arc)
                if arc not in infos:
                    raise PrefabError("the pack is damaged: %s is missing" % arc)
                wanted[arc] = sha
        else:
            for arc in infos:
                if _safe_member(arc) is not None and "/" not in arc and arc.endswith(EXT):
                    wanted[arc] = None
        names = []
        for arc, sha in wanted.items():
            data = z.read(arc)
            if sha is not None and hashlib.sha1(data).hexdigest() != sha:
                raise PrefabError("the pack is damaged: %s does not match its checksum" % arc)
            rel = arc[len("prefabs/"):] if man else arc
            out = os.path.join(tmp, *rel.split("/"))
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, "wb") as f:
                f.write(data)
            if "/" not in rel and rel.endswith(EXT):
                names.append(rel)
    if not names:
        raise PrefabError("no .prefab.json in %s" % os.path.basename(src))
    return man, sorted(names)


def pack_info(src):
    """What a pack (or a prefab file) holds, without installing it: {pack: manifest fields or None, prefabs: [{id, uid, version, name, files}]}."""
    tmp = tempfile.mkdtemp(prefix="jc3pack_")
    try:
        man, names = _extract(src, tmp)
        rows = []
        for n in names:
            try:
                pf = read_prefab(os.path.join(tmp, n))
                rows.append({"id": pf["id"], "uid": pf["uid"], "version": pf["version"], "name": pf.get("name", pf["id"]),
                             "files": len(_asset_files(os.path.join(tmp, n)))})
            except (PrefabError, ValueError) as e:
                rows.append({"file": n, "error": str(e)})
        return {"ok": True, "pack": {k: man[k] for k in ("id", "name", "version", "author", "notes", "created") if k in man} if man else None,
                "prefabs": rows}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def import_pack(src, dst_dir):
    """A .prefab.json, a pack (.jc3prefabs / .zip with pack.json) or a plain .zip of .prefab.json into the library folder `dst_dir`.
    Returns {results: [{file, ok, id, name, action, version, ...}], pack: None | {id, name, version, action: new|updated|same|older, from_version}}.
    Each prefab follows _install_to's rules (uid + version); the pack's own version is recorded in the folder's packs.json."""
    tmp = tempfile.mkdtemp(prefix="jc3pack_")
    try:
        man, names = _extract(src, tmp)
        os.makedirs(dst_dir, exist_ok=True)
        out = []
        for n in names:
            try:
                pf = read_prefab(os.path.join(tmp, n))
            except (PrefabError, ValueError) as e:
                out.append({"file": n, "ok": False, "error": str(e)})
                continue
            r = _install_to(dst_dir, os.path.join(tmp, n))
            out.append(dict(r, file=n, ok=True, name=pf.get("name", pf["id"]), files=len(_asset_files(os.path.join(tmp, n)))))
        rec = None
        if man:
            recs = _read_packs(dst_dir)
            prior = recs.get(man["id"])
            action = "new" if prior is None else ("updated" if man["version"] > prior["version"] else "same" if man["version"] == prior["version"] else "older")
            rec = {"id": man["id"], "name": man.get("name", man["id"]), "version": man["version"], "action": action,
                   "from_version": prior["version"] if prior else None}
            if prior is None or man["version"] >= prior["version"]:
                recs[man["id"]] = {"name": rec["name"], "version": man["version"], "author": man.get("author", ""),
                                   "imported": time.strftime("%Y-%m-%d"), "prefabs": [r["id"] for r in out if r.get("ok")]}
                jp.dump(os.path.join(dst_dir, PACKS_RECORD), {"packs": recs})
        return {"results": out, "pack": rec}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def import_files(src, dst_dir):
    """import_pack()'s per-prefab results (the list the first version of this function returned)."""
    return import_pack(src, dst_dir)["results"]


def _read_packs(lib_dir):
    p = os.path.join(lib_dir, PACKS_RECORD)
    try:
        return dict(jp._load(p).get("packs", {})) if os.path.exists(p) else {}
    except (OSError, ValueError):
        return {}


def remove_prefab(path):
    """Delete a library file and its .assets folder."""
    d, base = os.path.dirname(os.path.abspath(path)), os.path.basename(path)
    if not base.endswith(EXT):
        raise PrefabError("%s is not a prefab file" % base)
    os.remove(path)
    a = assets_dir(d, base[:-len(EXT)])
    if os.path.isdir(a):
        shutil.rmtree(a)
    return {"ok": True}


# ---------------------------------------------------------------- rules
def check_entities(ents_by_layer, lookup, library_lookup=None):
    """Issues [{rule, severity, entity, text}] of the instances: missing, cycle, stale, update_available, override_lost, model_missing."""
    issues = []
    for lid, ents in ents_by_layer.items():
        _, report, iss = sync_entities(copy.deepcopy(ents), lookup)
        issues += iss
        byid = {e["id"]: e for e in ents}
        for iid, rep in report.items():
            inst = byid[iid]
            if rep["added"] or rep["removed"] or rep["changed"]:
                issues.append({"rule": "prefab.stale", "severity": "info", "entity": iid,
                               "text": "%s: its parts differ from the prefab file (the editor re-syncs on open; a build uses the prefab)" % inst.get("name")})
            pf = lookup(inst["props"].get("prefab"))
            locals_ = set()

            def collect(p, prefix=""):
                for e in p["entities"]:
                    locals_.add(prefix + e["local"])
                    if e["kind"] == "prefab":
                        inner = lookup((e.get("props") or {}).get("prefab"))
                        if inner is not None and prefix.count("/") < 8:
                            collect(inner, prefix + e["local"] + "/")
            collect(pf)
            for loc in sorted(set((inst["props"].get("overrides") or {})) - locals_):
                issues.append({"rule": "prefab.override_lost", "severity": "warning", "entity": iid,
                               "text": "%s: the prefab no longer has %r, its override is not used" % (inst.get("name"), loc)})
            if library_lookup is not None:
                lib = library_lookup(inst["props"].get("prefab"), pf["uid"])
                if lib is not None and lib["version"] > pf["version"]:
                    issues.append({"rule": "prefab.update_available", "severity": "info", "entity": iid,
                                   "text": "%s: prefab %s v%d is available (this project has v%d)" % (inst.get("name"), pf["id"], lib["version"], pf["version"])})
            for m in (pf.get("requires") or {}).get("dlc", []):
                issues.append({"rule": "prefab.dlc", "severity": "warning", "entity": iid,
                               "text": "%s needs the DLC %s: players without it do not see these parts" % (pf["id"], m)})
    return issues


def check_project(proj_path, ents_by_layer=None):
    """Rules of a project folder (the layers on disk, or the editor's overlay)."""
    lookup = project_lookup(proj_path)
    if ents_by_layer is None:
        proj = jp.Project.__new__(jp.Project)
        proj.path = os.path.abspath(proj_path)
        proj.meta = jp._load(os.path.join(proj.path, "project.json"))
        ents_by_layer = {}
        for d in proj.meta.get("layers", []):
            ld = os.path.join(proj.path, "layers", d)
            layer = jp._load(os.path.join(ld, "layer.json"))
            ef = os.path.join(ld, layer.get("entities", "entities.json"))
            ents_by_layer[layer["id"]] = jp._load(ef)["entities"] if os.path.exists(ef) else []
    issues = check_entities(ents_by_layer, lookup)
    pdir = project_dir(proj_path)
    if os.path.isdir(pdir):
        known = set()
        for ents in ents_by_layer.values():
            known |= {(e.get("props") or {}).get("prefab") for e in ents if e.get("kind") == "prefab"}
        for f in sorted(os.listdir(pdir)):
            if f.endswith(EXT) and f[:-len(EXT)] in known:
                try:
                    pf = read_prefab(os.path.join(pdir, f))
                except PrefabError as e:
                    issues.append({"rule": "prefab.invalid", "severity": "error", "entity": None, "text": str(e)})
                    continue
                for e in pf["entities"]:
                    if e["kind"] not in ALLOWED:
                        issues.append({"rule": "prefab.kind_refused", "severity": "error", "entity": None,
                                       "text": "%s: %s (%s) cannot be part of a prefab" % (pf["id"], e["local"], e["kind"])})
    return issues


# ---------------------------------------------------------------- command line
def _load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _entities(path):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    return d if isinstance(d, dict) else {"": d}


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("save", "capture", "place", "place-many", "sync", "install", "diff", "export", "import", "pack-info", "remove", "check", "unpack"):
        p = sub.add_parser(name)
        p.add_argument("--project")
        p.add_argument("--entities")
        p.add_argument("--ids")
        p.add_argument("--name")
        p.add_argument("--category", default="My prefabs")
        p.add_argument("--author", default="")
        p.add_argument("--to")
        p.add_argument("--id")
        p.add_argument("--instance")
        p.add_argument("--instance-id")
        p.add_argument("--prefab", action="append")
        p.add_argument("--pos", nargs=3, type=float)
        p.add_argument("--yaw", type=float, default=0.0)
        p.add_argument("--parent", default="")
        p.add_argument("--only")
        p.add_argument("--base", action="store_true")
        p.add_argument("--old")
        p.add_argument("--new")
        p.add_argument("--from", dest="src")
        p.add_argument("--pack-version", type=int, default=1)
        p.add_argument("--notes", default="")
        p.add_argument("--items")
        p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "save":
            res = save_selection(_entities(a.entities), a.ids.split(","), a.name, a.to, a.category, a.author, a.id, a.project)
        elif a.cmd == "capture":
            res = capture_instance(_entities(a.entities), a.instance, project_lookup(a.project), a.to, a.project)
        elif a.cmd == "place":
            res = place(a.project, a.prefab[0], a.instance_id, a.name, a.pos, a.yaw, a.parent)
        elif a.cmd == "place-many":
            res = place_many(a.project, a.prefab[0], _load_json(a.items))
        elif a.cmd == "sync":
            res = {"ok": True, "instances": {}, "issues": []}
            lookup = project_lookup(a.project)
            for lid, ents in _entities(a.entities).items():
                _, rep, iss = sync_entities(copy.deepcopy(ents), lookup, set(a.only.split(",")) if a.only else None, a.base)
                res["instances"].update(rep)
                res["issues"] += iss
        elif a.cmd == "install":
            res = dict(install(a.project, a.prefab[0]), ok=True)
        elif a.cmd == "diff":
            res = dict(diff(read_prefab(a.old), read_prefab(a.new)), ok=True)
        elif a.cmd == "export":
            res = export_files(a.prefab, a.to, {"name": a.name, "version": a.pack_version, "author": a.author, "notes": a.notes} if (a.name or a.pack_version != 1 or a.notes) else None)
        elif a.cmd == "import":
            res = dict(import_pack(a.src, a.to), ok=True)
        elif a.cmd == "pack-info":
            res = pack_info(a.src)
        elif a.cmd == "remove":
            res = remove_prefab(a.prefab[0])
        elif a.cmd == "check":
            res = {"ok": True, "issues": check_project(a.project, _entities(a.entities) if a.entities else None)}
        elif a.cmd == "unpack":
            byid = _all(_entities(a.entities))
            ids = []
            todo = [a.instance]
            while todo:
                cur = todo.pop()
                for e in byid.values():
                    if e.get("parent") == cur and e.get("prefab_local"):
                        ids.append(e["id"])
                        todo.append(e["id"])
            res = {"ok": True, "strip": ids}
    except PrefabError as e:
        res = {"ok": False, "error": str(e)}
    print(json.dumps(res, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
