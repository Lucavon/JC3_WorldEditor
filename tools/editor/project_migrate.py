"""Project format conversions (docs/editor-project-format.md section 2 `schema`, rule 11; updater plan UP-5).

  python tools/editor/project_migrate.py status  <project.jc3proj> [--json]   which schema, and what this editor can do with it
  python tools/editor/project_migrate.py migrate <project.jc3proj> [--json]   convert an older project to this editor's schema
  python tools/editor/project_migrate.py restore <project.jc3proj> [--json]   put back the copies a newer editor kept when it converted

A new project format is jc3proj.SCHEMA bumped to n plus MIGRATIONS[n] here: a function that turns a schema n-1 project into a schema n one
through a Files view (read and write JSON or bytes, remove; paths relative to the project folder, "/" separators). It may return
sentences for the player ("Roads keep their width in a new field"). migrate() runs every step from the project's schema up to SCHEMA.

Nothing is lost on the way:
  - Before a step writes, every file it changes or removes is kept as `<file>.before-schema-<n>`, and the step's record
    `before-schema-<n>.json` (in the project folder) lists them: changed, created, removed. project.json is written last, so a step
    that is cut short leaves the old schema; the next run first puts back what the cut-short run wrote, then runs it again.
  - restore() is what an OLDER editor runs on a project a newer one converted: the editor offers it when it opens a project of a higher
    schema that holds the records down to its own. The newer files are kept beside the old ones as `<file>.schema-<n>` (created files
    too), the copies go back into place, and the record is renamed `restored-schema-<n>-<time>.json`. Nothing is deleted, and running it
    again after a cut finishes the job.
  - restore() reads only the records, so the editor of today can undo a conversion that any later editor writes. Keep RECORD_FORMAT 1
    readable: a later editor may add fields, never change these.

Exit code: 0 = done (or nothing to do), 1 = refused (the reason is printed), 2 = usage.
"""
import json
import os
import shutil
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jc3proj  # noqa: E402

SCHEMA = jc3proj.SCHEMA
RECORD_FORMAT = 1
MIGRATIONS = {}        # n: fn(files) -> [sentences]: schema n-1 -> n. None yet: the format is still schema 1


class Refused(Exception):
    pass


def record_name(n):
    return "before-schema-%d.json" % n


def copy_name(rel, n):
    return "%s.before-schema-%d" % (rel, n)


class Files:
    """What a migration step sees: the project's files by relative path. Writes are held until the step returns (commit)."""

    def __init__(self, root):
        self.root = root
        self.writes = {}             # rel -> bytes, or None = remove

    def path(self, rel):
        if os.path.isabs(rel) or ".." in rel.replace("\\", "/").split("/"):
            raise ValueError("a project path, relative and inside the project: %r" % rel)
        return os.path.join(self.root, *rel.replace("\\", "/").split("/"))

    def exists(self, rel):
        if rel in self.writes:
            return self.writes[rel] is not None
        return os.path.isfile(self.path(rel))

    def read_bytes(self, rel):
        if rel in self.writes:
            if self.writes[rel] is None:
                raise FileNotFoundError(rel)
            return self.writes[rel]
        with open(self.path(rel), "rb") as f:
            return f.read()

    def read(self, rel):
        return json.loads(self.read_bytes(rel).decode("utf-8"))

    def write_bytes(self, rel, data):
        self.path(rel)
        self.writes[rel.replace("\\", "/")] = bytes(data)

    def write(self, rel, obj):
        self.write_bytes(rel, (jc3proj.dumps(obj) + "\n").encode("utf-8"))

    def remove(self, rel):
        self.path(rel)
        self.writes[rel.replace("\\", "/")] = None

    def list(self, folder=""):
        """Relative paths of the files on disk under `folder` (not the kept copies, not the records)."""
        base = self.path(folder) if folder else self.root
        out = []
        for dp, _, fs in os.walk(base):
            for f in fs:
                rel = os.path.relpath(os.path.join(dp, f), self.root).replace("\\", "/")
                if ".before-schema-" not in rel and ".schema-" not in rel and not rel.startswith(("before-schema-", "restored-schema-")):
                    out.append(rel)
        return sorted(out)


def _read_schema(root):
    try:
        with open(os.path.join(root, "project.json"), encoding="utf-8") as f:
            pj = json.load(f)
    except (OSError, ValueError) as e:
        raise Refused("project.json cannot be read (%s)" % e)
    if not isinstance(pj, dict) or pj.get("format") != jc3proj.FORMAT or not isinstance(pj.get("schema"), int) or isinstance(pj.get("schema"), bool):
        raise Refused("not a jc3proj project (project.json has no format / schema)")
    return pj, pj["schema"]


def _replace(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".part", "wb") as f:
        f.write(data)
    os.replace(path + ".part", path)


def _write_json(path, obj):
    _replace(path, (json.dumps(obj, indent=1) + "\n").encode("utf-8"))


def _load_record(root, n):
    p = os.path.join(root, record_name(n))
    if not os.path.isfile(p):
        return None
    with open(p, encoding="utf-8") as f:
        rec = json.load(f)
    if rec.get("format") != RECORD_FORMAT or rec.get("to") != n:
        raise Refused("%s is not a record this editor can read" % record_name(n))
    return rec


def status(root, schema=None):
    """{schema, editor, state, ...}. state: ok | older (migrate converts it) | newer (made by a newer editor, nothing to go back to) |
    restorable (a newer editor converted it and kept the copies: restore puts them back) | bad (not a project; `why`)."""
    schema = SCHEMA if schema is None else schema
    try:
        _, cur = _read_schema(root)
    except Refused as e:
        return {"state": "bad", "why": str(e), "editor": schema}
    out = {"schema": cur, "editor": schema}
    if cur == schema:
        out["state"] = "ok"
    elif cur < schema:
        missing = [n for n in range(cur + 1, schema + 1) if n not in MIGRATIONS]
        out["state"] = "older" if not missing else "bad"
        if missing:
            out["why"] = "this editor has no conversion to schema %d" % missing[0]
    else:
        try:
            recs = [_load_record(root, n) for n in range(schema + 1, cur + 1)]
        except (Refused, OSError, ValueError):
            recs = [None]
        out["state"] = "restorable" if all(recs) else "newer"
        if all(recs):
            out["made"] = recs[-1].get("made", "")
            out["by"] = recs[-1].get("editor", "")
    return out


def _undo_cut(root, n, rec):
    """A step to schema n was cut short (project.json still says n-1): put back what it wrote, drop its record."""
    for rel in rec.get("changed", []) + rec.get("removed", []):
        p = os.path.join(root, *rel.split("/"))
        if os.path.isfile(copy_name(p, n)):
            os.replace(copy_name(p, n), p)
    for rel in rec.get("created", []):
        p = os.path.join(root, *rel.split("/"))
        if os.path.isfile(p):
            os.remove(p)
    os.remove(os.path.join(root, record_name(n)))


def migrate(root, editor=""):
    """Converts the project to SCHEMA. Returns [{"to": n, "notes": [...]}] (empty: it was current). Raises Refused."""
    root = os.path.abspath(root)
    pj, cur = _read_schema(root)
    if cur > SCHEMA:
        raise Refused("made by a newer editor (schema %d, this one reads %d)" % (cur, SCHEMA))
    missing = [n for n in range(cur + 1, SCHEMA + 1) if n not in MIGRATIONS]
    if missing:
        raise Refused("this editor has no conversion to schema %d" % missing[0])         # before anything is written
    done = []
    for n in range(cur + 1, SCHEMA + 1):
        old = _load_record(root, n)
        if old:
            _undo_cut(root, n, old)
        files = Files(root)
        notes = MIGRATIONS[n](files) or []
        meta = files.read("project.json")
        meta["schema"] = n
        files.write("project.json", meta)
        changed = sorted(r for r, d in files.writes.items() if d is not None and os.path.isfile(files.path(r)))
        created = sorted(r for r, d in files.writes.items() if d is not None and r not in changed)
        removed = sorted(r for r, d in files.writes.items() if d is None and os.path.isfile(files.path(r)))
        rec = {"format": RECORD_FORMAT, "from": n - 1, "to": n, "made": time.strftime("%Y-%m-%d %H:%M:%S"), "editor": editor,
               "changed": changed, "created": created, "removed": removed, "notes": list(notes)}
        for rel in changed:
            shutil.copy2(files.path(rel), copy_name(files.path(rel), n))
        _write_json(os.path.join(root, record_name(n)), rec)
        for rel in removed:
            os.replace(files.path(rel), copy_name(files.path(rel), n))
        for rel in sorted(r for r in changed + created if r != "project.json"):
            _replace(files.path(rel), files.writes[rel])
        _replace(files.path("project.json"), files.writes["project.json"])            # last: the step counts only now
        done.append({"to": n, "notes": list(notes)})
    return done


def _set_aside(path, n, stamp):
    dst = "%s.schema-%d" % (path, n)
    if os.path.exists(dst):
        dst = "%s.schema-%d-%s" % (path, n, stamp)
    os.replace(path, dst)
    return dst


def restore(root, to=None):
    """Puts back the files of schema `to` (default: this editor's) that a newer editor kept when it converted the project. Returns the
    schemas undone, newest first. Raises Refused (nothing touched) when a record is missing."""
    root = os.path.abspath(root)
    to = SCHEMA if to is None else to
    _, cur = _read_schema(root)
    if cur <= to:
        return []
    recs = {}
    for n in range(cur, to, -1):
        recs[n] = _load_record(root, n)
        if not recs[n]:
            raise Refused("no copy from before schema %d: the project was made with a newer editor, not converted by one" % n)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for n in range(cur, to, -1):
        rec = recs[n]
        for rel in rec.get("created", []):
            p = os.path.join(root, *rel.split("/"))
            if os.path.isfile(p):
                _set_aside(p, n, stamp)
        for rel in sorted(rec.get("changed", []) + rec.get("removed", []), key=lambda r: r == "project.json"):    # project.json last
            p = os.path.join(root, *rel.split("/"))
            if not os.path.isfile(copy_name(p, n)):
                continue                                          # put back by a cut-short run already
            if os.path.isfile(p):
                _set_aside(p, n, stamp)
            os.replace(copy_name(p, n), p)
        os.replace(os.path.join(root, record_name(n)), os.path.join(root, "restored-schema-%d-%s.json" % (n, stamp)))
    return list(range(cur, to, -1))


def main(argv):
    if len(argv) < 2 or argv[0] not in ("status", "migrate", "restore"):
        print(__doc__)
        return 2
    cmd, root, as_json = argv[0], argv[1], "--json" in argv
    try:
        if cmd == "status":
            out = status(root)
        elif cmd == "migrate":
            out = {"ok": True, "steps": migrate(root, editor=_editor_version())}
        else:
            out = {"ok": True, "undone": restore(root)}
    except Refused as e:
        out = {"ok": False, "error": str(e)}
    print(json.dumps(out, indent=1) if as_json else _say(cmd, out))
    return 0 if out.get("ok", out.get("state") != "bad") else 1


def _editor_version():
    try:
        with open(os.path.join(HERE, "..", "release", "version.json"), encoding="utf-8") as f:
            return json.load(f).get("version", "")
    except (OSError, ValueError):
        return ""


def _say(cmd, out):
    if not out.get("ok", True):
        return "refused: " + out["error"]
    if cmd == "status":
        return "schema %s, this editor %s: %s%s" % (out.get("schema", "?"), out["editor"], out["state"], " (%s)" % out["why"] if out.get("why") else "")
    if cmd == "migrate":
        return "\n".join(["converted to schema %d%s" % (s["to"], "".join("\n  " + n for n in s["notes"])) for s in out["steps"]]) or "already current"
    return "put back the copies from before schema %s" % ", ".join(map(str, out["undone"])) if out["undone"] else "nothing to put back"


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
