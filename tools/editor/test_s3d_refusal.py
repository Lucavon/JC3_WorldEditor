"""Sculpt patches the writer refuses (quad budget, surface guards): the build stops with an error at the strokes and keeps nothing (2026-11-22; S3D-R
pass 8 had kept the previous file). The editor takes such strokes back when the live bake's writer refuses them (LiveBake); this is the build's last line.
    python -E -P tools/editor/test_s3d_refusal.py [--unit]      (--unit: only the fast part, no build)

Unit part: steps/sculpt3d.py refusals / surface_refusals / refusal_errors / gen_check on crafted terrain_gen output (the writer's sentences).
Build part (P8-3): a copy of the s3d_test project gets rough Noise strokes (the kernel test's recipe: radius 30, strength 3, growing rings) until the kernel refuses a patch:
  with an earlier build and without one, the build stops with an @issue error at the strokes (the patch, the fix).
"""
import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools", "re"))
fails = []


def check(ok, what):
    print(("ok   " if ok else "FAIL ") + what, flush=True)
    if not ok:
        fails.append(what)


SENTENCE = ("patch_09_11_43: 9100 quads after coarsening to 2 m exceed the 8192 a patch holds: the sculpt here is too detailed for one patch "
            "(smooth or optimize it, or spread it over the patch border)")


def unit():
    from steps import sculpt3d
    from steps import terrain
    import worldlayout
    out = "FAILED patch_09_11_43.streampatch: %s\n1 patch(es) failed:\n  patch_09_11_43.streampatch: %s\n" % (SENTENCE, SENTENCE)
    refs = sculpt3d.refusals(out)
    check(list(refs) == ["patch_09_11_43.streampatch"] and refs["patch_09_11_43.streampatch"]["quads"] == 9100 and refs["patch_09_11_43.streampatch"]["limit"] == 8192,
          "the kernel's refusal sentence is read (patch, quads, limit)")
    check(not sculpt3d.other_failures(out), "a refusal is not 'another failure'")
    check(sculpt3d.other_failures(out + "FAILED patch_09_11_44.streampatch: a quad at (1, 2) needs sphere code 3\n") != [], "any other FAILED line still counts as a failure")
    # 2026-11-22 (isla_nicla, a pulled spire): the writer's surface guard
    why = ("texels 4.48 m off their surface (after 1 simpler meshes were refused too: surface guard 7 (SphereCodeVanilla): patch 9_11_43: a 3-texel "
           "quad needs sphere code 3 (> 1, vanilla's largest for that tile))")
    sout = "FAILED patch_09_11_43.streampatch: patch 9_11_43: %s\n1 patch(es) failed:\n  patch_09_11_43.streampatch: patch 9_11_43: %s\n" % (why, why)
    srefs = sculpt3d.surface_refusals(sout)
    check(list(srefs) == ["patch_09_11_43.streampatch"] and "4.48 m off their surface" in srefs["patch_09_11_43.streampatch"]["why"],
          "a surface-guard refusal is read (patch, the writer's reason)")
    check(not sculpt3d.other_failures(sout), "...and is not 'another failure' (refusal_errors says it)")
    check(sculpt3d.other_failures("FAILED patch_09_11_44.streampatch: a quad at (1, 2) needs sphere code 3\n") != [],
          "a steep-ground sphere-code refusal (no sculpt wording) is a plain failure")
    x0, z0 = worldlayout.patch_origin(11, 43, 512)
    recs = [{"n": 1, "tool": "add", "bbox": [x0 + 100, z0 + 100, x0 + 200, z0 + 200]}, {"n": 2, "tool": "grab", "bbox": [x0 + 10, z0 + 10, x0 + 30, z0 + 30]}]
    for text, word in ((out, "holds too much detail"), (sout, "too thin or spiky")):
        buf = io.StringIO()
        with redirect_stdout(buf):
            r = sculpt3d.refusal_errors(text, recs)
        iss = [json.loads(l[7:]) for l in buf.getvalue().splitlines() if l.startswith("@issue ")]
        check(isinstance(r, str) and word in r and len(iss) == 1 and iss[0]["severity"] == "error" and word in iss[0]["msg"] and "build stops" in iss[0]["msg"]
              and iss[0]["pos"] == [x0 + 20, z0 + 20], "%s: an ERROR at the newest stroke on the patch, the step fails, nothing kept" % word)
        with redirect_stdout(io.StringIO()):
            r = terrain.gen_check(text, 1, None, None)
        check(r is not None, "%s: gen_check without the builder still fails the step" % word)
    with redirect_stdout(io.StringIO()):
        r = sculpt3d.refusal_errors(sout, [])
    check(isinstance(r, str) and "4.48 m" in r, "a surface refusal on a patch WITHOUT strokes: the plain failure line")
    buf = io.StringIO()
    with redirect_stdout(buf):
        r = sculpt3d.refusal_errors(sout, recs + [{"n": 3, "tool": "tunnel", "road": "r1", "bbox": [x0 + 5, z0 + 5, x0 + 40, z0 + 40]}])
    check(isinstance(r, str) and "@issue" not in buf.getvalue(), "a road tunnel's patch is left to tunnel_issues (no sculpt error)")
    check(sculpt3d.refusal_errors("FAILED patch_09_11_44.streampatch: something else\n", recs) is None, "no sculpt refusal: nothing to say")

def ground_fn(base):
    import numpy as np
    n = np.load(os.path.join(base, "work", "heightmap", "heightmap.npy")).astype(float) + 1024.0

    def g(wx, wz):
        return float(n[2048 - int(round((wz - 4096.0) / 2.0)), int(round((wx + 12288.0) / 2.0))])
    return g


def build(proj, extra=()):
    r = subprocess.run([sys.executable, "-E", "-P", os.path.join(WS, "tools", "editor", "build.py"), "build", proj, "--jobs", "4", *extra], cwd=WS, capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def make_project(root, with_old_out):
    proj = os.path.join(root, "proj.jc3proj")
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root)
    shutil.copytree(os.path.join(WS, "build", "s3d", "projects", "s3d_test.jc3proj"), proj)
    for d in os.listdir(os.path.join(proj, "layers")):
        shutil.rmtree(os.path.join(proj, "layers", d, "sculpt3d"), ignore_errors=True)
    bdir = os.path.join(root, "build")
    if with_old_out:
        shutil.copytree(os.path.join(WS, "build", "s3d", "build_base"), bdir)
    pj = os.path.join(proj, "project.json")
    d = json.load(open(pj, encoding="utf-8"))
    d["build"]["out"] = os.path.relpath(bdir, WS).replace("\\", "/")
    json.dump(d, open(pj, "w", encoding="utf-8"), indent=2)
    return proj, bdir


def noise_log(base):
    import terrain_sculpt3d
    g = ground_fn(base)
    cx, cz = -10250.0, 6300.0           # inside the island's hills; rings up to ~200 m reach several patches: one refusal is enough
    strokes = []
    for ring in range(int(os.environ.get("S3D_RINGS", "5"))):
        dabs = []
        for i in range(8):
            a = i * math.tau / 8
            x, z = cx + ring * 22.0 * math.cos(a), cz + ring * 22.0 * math.sin(a)
            dabs.append(((x, g(x, z), z), (0.0, 1.0, 0.0)))
        strokes.append(("noise", {"radius": 30.0, "strength": float(os.environ.get("S3D_STRENGTH", "3.0")), "param": 2.0}, dabs))
    return "\n".join(terrain_sculpt3d.kernel_strokes(strokes, 0.5)) + "\n"


def issues(text):
    out = []
    for l in text.splitlines():
        if l.startswith("@issue "):
            try:
                out.append(json.loads(l[7:]))
            except ValueError:
                pass
    return out


def builds(root_dir):
    base = os.path.join(WS, "build", "s3d", "build_base")
    log = noise_log(base)
    # a build whose sculpt the kernel refuses stops, with an @issue error at the strokes, whether or not an earlier build is there (nothing is kept)
    for with_old in (True, False):
        proj, bdir = make_project(os.path.join(root_dir, "with_old" if with_old else "no_old"), with_old)
        os.makedirs(os.path.join(proj, "layers", "island", "sculpt3d"))
        open(os.path.join(proj, "layers", "island", "sculpt3d", "strokes.jsonl"), "w", encoding="utf-8", newline="\n").write(log)
        rc, text = build(proj)
        errs = [i for i in issues(text) if i["severity"] == "error" and "holds too much detail" in i.get("msg", "")]
        check(rc != 0 and len(errs) >= 1 and all(e["pos"] for e in errs) and "build stops" in errs[0]["msg"],
              "%s: the build stops with an @issue error at the strokes (exit %d, %d error(s))" % ("an earlier build" if with_old else "no earlier build", rc, len(errs)))

if __name__ == "__main__":
    unit()
    if "--unit" not in sys.argv:
        builds(os.path.join(WS, "build", "s3d", "e", "refusal"))
    print("\n%s" % ("ALL OK" if not fails else "%d FAILED: %s" % (len(fails), "; ".join(fails))))
    sys.exit(1 if fails else 0)
