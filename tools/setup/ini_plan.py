"""jc3mod.ini as a model for the installer's overview, and the merge that installs it (docs/work-plans/installer.md step 5, IN-4).

  python tools/setup/ini_plan.py model [--ini FILE] [--template FILE] [--json]     what the player would see; changes nothing
  python tools/setup/ini_plan.py apply [--ini FILE] [--choices FILE] [--tag V] [--dry-run]
                                                                                  write the merged ini (a copy <ini>.before-<tag> first)

Fresh install (no ini yet): the shipped template, with the recommended changes the player left ticked and the switches the player flipped.
Update (an ini exists): the player's file stays as it is, except
  - sections and keys the template has and the file lacks are added, with the template's comments and values ("new"); a read-only
    section the file already has ([world_size], which the editor owns) is left exactly as it is ("absent" keys stay absent);
  - a recommended change (mod/jc3mod.meta.json "recommended") is made unless the player unticked it;
  - switches the player flipped on the overview.
A value the player has is never changed otherwise; unknown keys and sections stay; comments and line endings outside the touched
lines stay byte for byte (tools/setup/inifile.py).

choices (JSON): {"set": {"section.key": "value", ...}, "recommended": ["section.key", ...]}. "recommended" missing = all of them.
The template is mod/jc3mod.ini, its player-facing description mod/jc3mod.meta.json (a test keeps the two in step).
"""
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
GAME = os.path.dirname(WS)
TEMPLATE = os.path.join(WS, "mod", "jc3mod.ini")
META = os.path.join(WS, "mod", "jc3mod.meta.json")
INI = os.path.join(GAME, "jc3mod.ini")

sys.path.insert(0, HERE)
import inifile  # noqa: E402


def load_meta(path=META):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read_text(path):
    with open(path, "rb") as f:
        return inifile.decode(f.read())


def _on(value):
    """A switch value as the DLL's bool reader sees it (GetPrivateProfileInt != 0)."""
    try:
        return int(str(value).strip().split()[0]) != 0
    except (ValueError, IndexError):
        return False


def _recommended(meta, user, template):
    """The recommended changes that apply (`user` None = a fresh install), offered ticked; the player can untick each one.
    A plain one (a fix, e.g. over_dlc) applies whenever the player's file has the key with another value, on every update.
    An offer ("offer": true, a feature worth switching on) is made once: only where the value would come from the template, on a
    fresh install or when an update brings the key for the first time. A player who has the key has decided, and keeps it."""
    out = []
    for r in meta.get("recommended", []):
        have = inifile.get(user, r["section"], r["key"]) if user is not None else None
        if have is not None:
            if r.get("offer"):
                continue
            text = user
        elif user is None or r.get("offer"):
            text = template
        else:
            continue
        cur = inifile.get(text, r["section"], r["key"])
        if cur is not None and inifile.get_int(text, r["section"], r["key"]) != int(r["value"]):
            out.append({"id": "%s.%s" % (r["section"], r["key"]), "section": r["section"], "key": r["key"], "from": cur, "to": r["value"],
                        "why": r["why"], "title": r.get("title", "")})
    return out


def model(template, user=None, meta=None):
    """The overview: groups of sections, each with its switch, the other on/off keys, the values worth showing, and what an install
    would do to each key. `user` None = fresh install. Returns a dict (see the module text for the states)."""
    meta = meta or load_meta()
    tsecs = {s["name"].lower(): s for s in inifile.parse(template)}
    usecs = {s["name"].lower(): s for s in inifile.parse(user)} if user is not None else {}
    rec = _recommended(meta, user, template)
    rec_ids = {r["id"] for r in rec}
    counts = {"kept": 0, "new": 0, "recommended": len(rec), "unknown": 0}

    def key_row(sec, k, shown):
        name = k["key"]
        has = user is not None and inifile.get(user, sec, name) is not None
        value = inifile.get(user, sec, name) if has else k["value"]
        left = meta["sections"][sec].get("readonly") and sec.lower() in usecs       # a read-only section the file has is not touched at all
        state = "recommended" if "%s.%s" % (sec, name) in rec_ids else "shipped" if user is None else "kept" if has else "absent" if left else "new"
        if state in counts and state != "recommended":
            counts[state] += 1
        return {"key": name, "value": value, "template": k["value"], "state": state, "differs": has and value != k["value"],
                "comment": " ".join(k["comment"]), "shown": shown}

    groups = []
    for g in meta["groups"]:
        secs = []
        for name, m in meta["sections"].items():
            if m["group"] != g["id"] or name.lower() not in tsecs:
                continue
            t = tsecs[name.lower()]
            toggles, fields = m.get("toggles", []), m.get("fields", [])
            rows = [key_row(name, k, "switch" if k["key"] == m.get("switch") else "toggle" if k["key"] in toggles else "field" if k["key"] in fields else "")
                    for k in t["keys"]]
            sw = next((r for r in rows if r["shown"] == "switch"), None)
            states = {r["state"] for r in rows}
            secs.append({"name": name, "title": m["title"], "summary": m["summary"], "when": m["when"], "gate": bool(m.get("gate")),
                         "readonly": bool(m.get("readonly")), "switch": m.get("switch"), "on": _on(sw["value"]) if sw else None,
                         "state": "shipped" if user is None else "new" if name.lower() not in usecs else
                                  "recommended" if "recommended" in states else "changed" if "new" in states else "kept",
                         "keys": rows})
        groups.append({"id": g["id"], "title": g["title"], "summary": g["summary"], "sections": secs})

    unknown = []
    for lname, s in usecs.items():
        tkeys = {k["key"].lower() for k in tsecs[lname]["keys"]} if lname in tsecs else set()
        for k in s["keys"]:
            if k["key"].lower() not in tkeys:
                unknown.append({"section": s["name"], "key": k["key"], "value": k["value"]})
    counts["unknown"] = len(unknown)
    return {"mode": "fresh" if user is None else "update", "groups": groups, "recommended": rec, "unknown": unknown, "counts": counts}


def apply(template, user=None, choices=None, meta=None):
    """The ini text an install writes (see the module text). Pure: no file is touched."""
    meta = meta or load_meta()
    choices = choices or {}
    if user is None:
        text = template
    else:
        text = user
        for t in inifile.parse(template):
            if not inifile.has_section(text, t["name"]):
                text = inifile.append_block(text, inifile.section_block(template, t["name"]))
                continue
            if (meta["sections"].get(t["name"]) or {}).get("readonly"):
                continue                 # e.g. [world_size]: the editor owns its keys; a key it left out stays out
            for k in t["keys"]:
                if inifile.get(text, t["name"], k["key"]) is None:
                    text = inifile.set_value(text, t["name"], k["key"], k["value"], where="end", comment=k["comment"])
    ticked = choices.get("recommended")
    for r in _recommended(meta, user, template):
        if ticked is None or r["id"] in ticked:
            text = inifile.set_value(text, r["section"], r["key"], r["to"])
    for name, value in (choices.get("set") or {}).items():
        sec, _, key = name.partition(".")
        m = meta["sections"].get(sec)
        if m is None or not key:
            raise ValueError("choices.set: %r is not a section.key of the template" % name)
        if m.get("readonly"):
            raise ValueError("choices.set: [%s] is set by the editor, not here" % sec)
        text = inifile.set_value(text, sec, key, value, where="end")
    return text


def install(ini=INI, template=TEMPLATE, choices=None, tag="install", dry_run=False):
    """Writes the merged ini. Returns {mode, changed, backup, lines_changed}. The old file is copied to <ini>.before-<tag> first."""
    ttext, _ = read_text(template)
    user = codec = None
    if os.path.exists(ini):
        user, codec = read_text(ini)
    new = apply(ttext, user, choices)
    changed = new != user
    backup = None
    if changed and not dry_run:
        if user is not None:
            backup = "%s.before-%s" % (ini, tag)
            shutil.copy2(ini, backup)
        tmp = ini + ".tmp"
        with open(tmp, "wb") as f:
            f.write(new.encode(codec or "utf-8"))
        os.replace(tmp, ini)
    old_lines = set((user or "").split("\n"))
    return {"mode": "fresh" if user is None else "update", "changed": changed, "backup": backup,
            "lines_changed": sum(1 for l in new.split("\n") if l not in old_lines) if user is not None else None}


def _opt(argv, name, default=None):
    if name in argv:
        i = argv.index(name)
        v = argv[i + 1]
        del argv[i:i + 2]
        return v
    return default


def main(argv):
    argv = list(argv)
    ini = _opt(argv, "--ini", INI)
    template = _opt(argv, "--template", TEMPLATE)
    choices_file = _opt(argv, "--choices")
    tag = _opt(argv, "--tag", "install")
    cmd = argv[0] if argv else "model"
    choices = None
    if choices_file:
        with open(choices_file, encoding="utf-8") as f:
            choices = json.load(f)
    if cmd == "model":
        ttext, _ = read_text(template)
        user = read_text(ini)[0] if os.path.exists(ini) else None
        m = model(ttext, user)
        m["ini"] = ini
        if "--json" in argv:
            print(json.dumps(m, indent=1))
            return 0
        print("%s (%s)" % (ini, "no file yet: fresh install" if user is None else "update"))
        for g in m["groups"]:
            print("\n%s" % g["title"])
            for s in g["sections"]:
                print("  %-3s %-34s [%s] %s" % ("" if s["on"] is None else "on" if s["on"] else "off", s["title"], s["name"], "" if s["state"] in ("shipped", "kept") else s["state"]))
        for r in m["recommended"]:
            print("\nrecommended: [%s] %s %s -> %s: %s" % (r["section"], r["key"], r["from"], r["to"], r["why"]))
        print("\n%s" % ", ".join("%d %s" % (v, k) for k, v in m["counts"].items()))
        return 0
    if cmd == "apply":
        r = install(ini, template, choices, tag, dry_run="--dry-run" in argv)
        print(json.dumps(r))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
