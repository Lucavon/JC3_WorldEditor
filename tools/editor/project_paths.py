"""What a project may name as a file or a folder (docs/editor-project-format.md "Names and paths").

A project can come from anyone, and its strings become paths: the build folder, layer folders, the location files a build writes. The rules
are data, schema/paths.json, shared with the editor's godot/editor/core/project_paths.gd:

  project, layer, entity   checked when a project is read (jc3proj.Project): a bad one is refused before anything is used
  built                    entity settings a user types and that name files of a build: jc3proj.validate lists them, steps/context.Build
                           refuses them (every step gets its paths from a Build)
"""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
with open(os.path.join(HERE, "schema", "paths.json"), encoding="utf-8") as _f:
    RULES = json.load(_f)
_SEG, _END = RULES["segment"], r"(?![\s\S])"            # (not $: that also matches before a last line feed)
_RX = {"name": re.compile("(?i)^%s%s" % (_SEG, _END)), "relative": re.compile("(?i)^%s(?:/%s)*/?%s" % (_SEG, _SEG, _END))}
# Raw JSON text without any of these holds no string `outside` could find: the walk over every string is skipped (big projects)
_HINT = re.compile(r'\.\.(?:/|\\|")|"(?:/|\\/|\\\\)|\\u00[2-7]')
_SERVER = re.compile(r"//[^/\s]+/")


class ProjectRefused(ValueError):
    """The project names a file or folder where it may not."""


def fits(value, rule):
    if rule.endswith("?"):
        return value in (None, "") or fits(value, rule[:-1])
    if rule == "names":
        return isinstance(value, list) and all(fits(v, "name") for v in value)
    if not isinstance(value, str):
        return False
    if rule == "json":
        return value.lower().endswith(".json") and fits(value, "name")
    if rule == "build":                                  # relative to workspace/, or absolute when that is the same place
        v, ws = value.replace("\\", "/"), WS.replace("\\", "/") + "/"
        if v.lower().startswith(ws.lower()):
            v = v[len(ws):]
        return v.lower().startswith("build/") and fits(v[6:], "relative")
    return bool(_RX[rule].match(value))


def _settings(kind, data):
    """[(dotted key, value, rule)] of the settings of `data` that the rules of `kind` name."""
    table, out = RULES[kind], []
    for key, rule in table.items():
        head, _, last = key.rpartition(".")
        d = data
        for part in head.split(".") if head else []:
            d = d.get(part) if isinstance(d, dict) else None
        if not isinstance(d, dict):
            continue
        for k in [k for k in d if "%s.%s" % (head, k) not in table] if last == "*" else [last]:
            if k in d:
                out.append((("%s.%s" % (head, k)) if head else k, d[k], rule))
    return out


def problems(kind, data):
    """['build.out "../x" must be a folder inside build/', ...] of a project.json / layer.json / entity record."""
    return ["%s %s %s" % (key, json.dumps(v, ensure_ascii=False)[:120], RULES["rules"][rule.rstrip("?")])
            for key, v, rule in _settings(kind, data) if not fits(v, rule)]


def built_problems(entity):
    """problems() of what an entity names in the build: its name (the kinds that write files of that name) and its location."""
    out = problems("built", entity)
    if entity.get("kind") in RULES["built_names"] and not fits(entity.get("name"), "name"):
        out.insert(0, "name %s %s" % (json.dumps(entity.get("name"), ensure_ascii=False)[:120], RULES["rules"]["name"]))
    return out


def outside(text, doc, base, root):
    """The first string of a project file (its raw `text`, parsed: `doc`) that is a path out of the project: a ".." that leaves `root` when
    read from the folder `base`, or a network share. None = there is none."""
    if not _HINT.search(text):
        return None
    root = os.path.normcase(os.path.abspath(root)) + os.sep
    todo = [doc]
    while todo:
        v = todo.pop()
        if isinstance(v, dict):
            todo += v.values()
        elif isinstance(v, list):
            todo += v
        elif isinstance(v, str):
            s = v.replace("\\", "/")
            if _SERVER.match(s):
                return v
            if ".." in s.split("/") and not (os.path.normcase(os.path.abspath(os.path.join(base, s))) + os.sep).startswith(root):
                return v
    return None


def read(path, kind, root):
    """The JSON of a project's file, checked: raises ProjectRefused with the reason. `kind`: "project", "layer" or "entity" (a file of
    {"entities": [...]}); root = the project's folder."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    doc = json.loads(text)
    where = os.path.relpath(path, root).replace("\\", "/")
    for rec in doc["entities"] if kind == "entity" else [doc]:
        bad = problems(kind, rec)
        if bad:
            raise ProjectRefused("%s: %s" % (where, bad[0]))
    s = outside(text, doc, os.path.dirname(path), root)
    if s is not None:
        raise ProjectRefused("%s: %s names a place outside the project" % (where, json.dumps(s, ensure_ascii=False)[:160]))
    return doc
