"""Step base_edits (M5): the project's `edit` entities (base_edit layers) -> stage/base_edit.json, the mod's edits of objects it
does not own. The mod merger applies the file on top of merge(vanilla, mods) (docs/modmerge.md "Base edits"); the build only
translates and validates it (tools/modmerge/base_edit.parse, the merger's own reader), so a bad edit fails the build here
rather than refusing the mod at install. No edits = no file (and no stage, so an old one never reaches assemble).
SL-B3: an edit whose target is a whole location (a path without ":<oid>") moves that vanilla location in place: the step writes its
.nl / .fl (+ .toc) moved by offset / turn about expect_position (tools/re/location_move.py) into the stage, beside base_edit.json.
"""
import json
import os
import shutil
import sys

from .context import WS, StepError

NAME = "base_edits"
FILE = "base_edit.json"
sys.path.insert(0, os.path.join(WS, "tools"))


def edit_json(f):
    """One edit entity (flattened) -> its base_edit.json record."""
    p = f["props"]
    e = {"target": p.get("target"), "op": p.get("op", "move")}
    op = e["op"]
    if op == "move":
        for k in ("offset", "position", "world"):
            if k in p:
                e[k] = p[k]
        if "turn" in p:
            e["yaw"] = p["turn"]
    elif op == "set":
        e["props"] = p.get("values", {})
    elif op == "restore":
        e["props"] = p["restore"] if "restore" in p else "all"
    if "linked" in p and op in ("move", "delete"):
        e["linked"] = bool(p["linked"])
    keys = ("model", "position") if ":mdic" in str(p.get("target", "")) else ("class", "name")
    exp = {k: p["expect_" + k] for k in keys if p.get("expect_" + k) not in (None, "")}
    if exp:
        e["expect"] = exp
    e["note"] = "%s (%s)" % (f["name"], f["id"])
    return e


def is_location_target(t):
    """SL-B3: "<location path>" (no ":<oid>" / ":mdic..": the whole location)."""
    return isinstance(t, str) and t != "" and ":" not in t


def location_move(f):
    """A whole-location edit -> {location, offset, yaw, pivot} for location_move.py."""
    p = f["props"]
    if p.get("op", "move") != "move" or "world" in p or "position" in p:
        raise StepError("base_edits: %s: a whole location (%s) can only be moved by offset / turn" % (f["name"], p.get("target")))
    return {"location": p["target"], "offset": [float(v) for v in (p.get("offset") or [0, 0, 0])], "yaw": float(p.get("turn") or 0.0),
            "pivot": [float(v) for v in p["expect_position"]] if p.get("expect_position") else None, "note": "%s (%s)" % (f["name"], f["id"])}


def plan(b):
    edits = [f for f in b.flat if f["kind"] == "edit" and f["layer"].get("kind") == "base_edit"]
    if not edits:
        if os.path.isdir(b.d(NAME)):
            shutil.rmtree(b.d(NAME))
        return
    moves = [location_move(f) for f in edits if is_location_target(f["props"].get("target"))]
    edits = [f for f in edits if not is_location_target(f["props"].get("target"))]
    doc = {"format": "jc3-base-edit", "version": 1, "edits": [edit_json(f) for f in edits]}
    if moves:
        doc["location_moves"] = moves                  # in the step's key only: base_edit.json never carries them

    def do():
        if moves:
            sys.path.insert(0, os.path.join(WS, "tools", "re"))
            import location_clone as lc
            import location_move
            st = lc.Store(lc.DB)
            for m in moves:
                res, rep = location_move.move(st, m["location"], m["offset"], m["yaw"], m["pivot"])
                location_move.write(res, m["location"], b.stage(NAME))
                print("  base_edits: location %s moved %s, turned %g deg (%d + %d instances, %d collision pieces, %d objects)" % (
                    m["location"], m["offset"], m["yaw"], rep.get("mdicnl", 0), rep.get("mdicfl", 0), rep["collision_pieces"],
                    rep.get("blo_objects", 0)), flush=True)
                for w in rep["warnings"]:
                    print("  base_edits: WARNING: " + w, flush=True)
        if not edits:
            return
        from modmerge import base_edit
        raw = json.dumps({k: v for k, v in doc.items() if k != "location_moves"}, indent=1).encode()
        try:
            base_edit.parse(raw, b.proj.name)
        except base_edit.EditFileError as e:
            n = str(e).split("#", 1)[1].split(":", 1)[0] if "#" in str(e) else None
            who = " (entity %s)" % edits[int(n)]["id"] if n and n.isdigit() else ""
            raise StepError("base_edits: %s%s" % (e, who))
        with open(os.path.join(b.stage(NAME), FILE), "wb") as fh:
            fh.write(raw)
        print("  base_edits: %d edit(s) -> %s" % (len(edits), FILE), flush=True)
    b.step(NAME, doc, [os.path.join(WS, "tools", "modmerge", "base_edit.py"), os.path.join(WS, "tools", "re", "location_move.py")], [], do)     # the validator's source too
