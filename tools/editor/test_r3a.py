"""R3-a: the schema's declarative validation rules (jc3proj.rule_issues) against the parity fixtures the editor's SchemaRules also runs
(godot/editor/tests/fixtures/validation/*.json; the Godot side: suite r3, test_parity). Run: python tools/editor/test_r3a.py"""
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jc3proj  # noqa: E402

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "godot", "editor", "tests", "fixtures", "validation")


def rows(fx):
    layers = [dict(l["layer"], _entities=l["entities"]) for l in fx["layers"]]
    got = jc3proj.rule_issues(layers)
    return sorted((g["rule"], g["entity"], g["field"], g["severity"], g["point"]) for g in got)


def main():
    files = sorted(glob.glob(os.path.join(FIX, "*.json")))
    fails = 0
    for f in files:
        fx = json.load(open(f, encoding="utf-8"))
        want = sorted((x["rule"], x["entity"], x["field"], x["severity"], x.get("point", -1)) for x in fx["expect"])
        got = rows(fx)
        ok = got == want
        fails += not ok
        print("  %s %s%s" % ("ok  " if ok else "FAIL", os.path.basename(f), "" if ok else "\n    want %s\n    got  %s" % (want, got)))
    # every rule key of the schema is one the editor reads too (SchemaRules.KEYS)
    gd = open(os.path.join(FIX, "..", "..", "..", "core", "schema_rules.gd"), encoding="utf-8").read()
    keys_ok = all('"%s"' % k in gd for k in jc3proj.RULE_KEYS)
    fails += not keys_ok
    print("  %s the editor's SchemaRules knows every rule key %s" % ("ok  " if keys_ok else "FAIL", jc3proj.RULE_KEYS))
    # R3-c: the kinds that show tilt are exactly the builder's TILT_KINDS (a tilted frame of any other kind is refused)
    tilt = sorted(k for k, d in jc3proj._schema["kinds"].items() if "tilt" in d.get("transform", jc3proj.TRANSFORM_PARTS))
    t_ok = tilt == sorted(jc3proj.TILT_KINDS) and all("transform" in d for d in jc3proj._schema["kinds"].values())
    fails += not t_ok
    print("  %s every kind declares its transform; tilt only on TILT_KINDS %s" % ("ok  " if t_ok else "FAIL", tilt))
    print("%d checks, %d failed" % (len(files) + 2, fails))
    sys.exit(1 if fails or not files else 0)


if __name__ == "__main__":
    main()
