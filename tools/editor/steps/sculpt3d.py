"""S3D: a layer's 3D sculpt in the build (docs/terrain.md "3D sculpt: baked terrain"). Not a step of its own: the terrain step bakes it into the patches
(terrain_gen.py --sculpt3d), the navmesh step drops what it buries and adds its floors (navmesh_gen.py --sculpt3d), and both read it through here.

Data (docs/editor-project-format.md): `layers/<dir>/sculpt3d/strokes.jsonl`, the sculpt kernel's op log (S3D-K), replayed in order; `bricks.bin` beside it is the
editor's / game's cache and is never read by the build (the log is the source). Layer key `terrain.sculpt3d` {enabled} (absent = on when the log has strokes).

RD-11 road tunnels: the heightmap step derives a tunnel stroke per bore of the layer's roads (`work/heightmap/tunnels.jsonl`, r6_track.py bores, docs/roads.md
§6g). The build bakes them through the same log, first, then the layer's own strokes (a sculpt can reshape a portal). They are the build's, not the editor's:
`terrain.sculpt3d.enabled` false turns off the layer's own strokes only. After them come the beds of the roads that lie on sculpted ground
(`work/heightmap/beds.jsonl`, docs/roads.md §6h): they plane the road's strip into what the layer's strokes made.
"""
import hashlib
import json
import os
import re
import shutil

from .context import StepError, issue

LOG = "strokes.jsonl"


def log_path(b):
    """The layer's op log, or None (no folder, no file, or turned off)."""
    if "sculpt3d" in b.shared:
        return b.shared["sculpt3d"]
    conf = b.t.get("sculpt3d") or {}
    p = b.proj.layer_file(b.layer, os.path.join("sculpt3d", LOG))
    out = p if conf.get("enabled", True) and os.path.isfile(p) and os.path.getsize(p) > 0 else None
    b.shared["sculpt3d"] = out
    return out


def logs(b):
    """The logs the build bakes, in order: the road tunnels' strokes (RD-11, steps/heightmap.tunnels), the layer's own, the beds of the roads on
    sculpted ground (steps/heightmap.beds). One without a stroke (no roads, no bores, the step not run yet) is left out."""
    from . import heightmap
    return [p for p in (heightmap.tunnels(b), log_path(b), heightmap.beds(b)) if p and os.path.isfile(p) and os.path.getsize(p) > 0]


def log_bytes(b):
    """The log the build bakes: `logs` as one (b"" when none has a stroke)."""
    import sculpt_log
    return sculpt_log.joined(logs(b))


def records(path):
    """The log's records; StepError on a line that is not JSON (it names the line: the editor wrote it, the kernel would refuse it)."""
    out = []
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                out.append(json.loads(line))
            except ValueError as e:
                raise StepError("3D sculpt: line %d of %s is not a stroke (%s). Undo the last stroke in the editor, or delete that line." % (i, path, e))
    return out


def inspect(b):
    """(records, spec) of the layer's log, or (None, None). spec = what goes into the terrain step's stamp: strokes and the log's hash. Runs the rules."""
    ps = logs(b)
    key = [(p, os.stat(p)[8:]) for p in ps]                  # (the heightmap step may write the roads' strokes after an early call)
    if b.shared.get("sculpt3d_spec_key", key) == key and "sculpt3d_spec" in b.shared:
        return b.shared["sculpt3d_spec"]
    out = (None, None)
    if ps:
        recs = [r for p in ps for r in records(p)]
        if recs and rules(b, recs):
            out = (recs, {"strokes": len(recs), "sha1": hashlib.sha1(log_bytes(b)).hexdigest()})
    b.shared["sculpt3d_spec"] = out
    b.shared["sculpt3d_spec_key"] = key
    return out


def stage(b, step="terrain"):
    """Copy the log into the step's work folder (the generator and the checker read the copy, so an edit during a build cannot mix two logs). The path, or None."""
    if inspect(b)[1] is None:
        return None
    data = log_bytes(b)
    dst = b.d(step, "sculpt3d.jsonl")
    if not (os.path.isfile(dst) and open(dst, "rb").read() == data):
        with open(dst, "wb") as f:
            f.write(data)
    return dst


# ---------------------------------------------------------------- the builder's rules (checked before the bake; the plain fixes follow docs/ui-guidelines.md)

MAX_VOXEL = 2.0          # m: coarser voxels than this lose the 4 m mesh's detail
MIN_RADIUS = 2.0         # m: a brush under the mesh's 4 m cells changes nothing the patch can show


def findings(b, recs):
    """(errors, warnings) of the log, each {"text", "pos" (world [x, z] or None)}: what the build refuses and what it warns about before any bake (the voxel
    size, strokes outside the layer's terrain, brushes too small for the near terrain's 4 m mesh). One list for the build
    (rules) and the editor's pre-check (steps/terrain.py check -> tools/editor/precheck.py RULES "sculpt3d.*"). The mesh's own limits (quads per patch,
    features thinner than its cells) come from the bake: generator lines and `failure`."""
    import worldlayout
    import terrain_sculpt3d
    from . import heightmap
    errs, warns = [], []
    boxes = [terrain_sculpt3d.stroke_box(r) for r in recs]
    mids = [None if bx is None else ((bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2) for bx in boxes]
    first = next((m for m in mids if m), None)
    ex = heightmap.extent(b)
    cx, cz = b.cell
    nx, nz = ex.get("cells", [1, 1])
    x0, z0 = worldlayout.cell_origin(cx, cz)
    x1, z1 = x0 + 4096 * nx, z0 + 4096 * nz
    vs = {float(r.get("vs", terrain_sculpt3d.VS)) for r in recs}
    if len(vs) > 1:
        errs.append({"text": "3D sculpt: the strokes use different voxel sizes (%s m). Clear the sculpt and sculpt again at one size."
                     % ", ".join("%g" % v for v in sorted(vs)), "pos": first})
    elif max(vs) > MAX_VOXEL:
        errs.append({"text": "3D sculpt: voxel size %g m is coarser than %g m, too coarse for the near terrain. Set a smaller voxel size and sculpt again."
                     % (max(vs), MAX_VOXEL), "pos": first})
    for i, (r, box, mid) in enumerate(zip(recs, boxes, mids), 1):
        if box is None:
            continue
        box = (box[0] + terrain_sculpt3d.REACH, box[1] + terrain_sculpt3d.REACH, box[2] - terrain_sculpt3d.REACH, box[3] - terrain_sculpt3d.REACH)
        if box[0] < x0 or box[2] > x1 or box[1] < z0 or box[3] > z1:
            warns.append({"text": "3D sculpt: stroke %d (%s) reaches past this layer's terrain (x %.0f..%.0f, z %.0f..%.0f). The part outside is not built. "
                          "Undo it and sculpt further inside, or make the layer bigger (terrain.cells)." % (i, r.get("tool", "?"), x0, x1, z0, z1), "pos": mid})
        if float(r.get("r", MIN_RADIUS)) < MIN_RADIUS and r.get("tool") != "optimize":
            warns.append({"text": "3D sculpt: stroke %d (%s) has a %.1f m brush, smaller than the near terrain's 4 m cells: it may not show. Use a brush of %g m or more."
                          % (i, r.get("tool", "?"), float(r["r"]), MIN_RADIUS), "pos": mid})
    return errs, warns


def rules(b, recs):
    """The build's side of findings(): warnings on the map, the first error refuses the step (all errors on the map). True: the build bakes the
    sculpt (a vanilla-base layer too: terrain_gen_vanilla.py edit --sculpt3d)."""
    errs, warns = findings(b, recs)
    for w in warns:
        issue(severity="warning", step="terrain", pos=w["pos"], msg=w["text"])
    for e in errs:
        issue(severity="error", step="terrain", pos=e["pos"], msg=e["text"])
    if errs:
        raise StepError(errs[0]["text"])
    return True


# ---------------------------------------------------------------- one patch over the quad budget (S3D-R pass 8): the others still build

# the kernel's refusal (tools/native/crates/mesher/src/sculpt.rs, wrapped by terrain_gen.py as "FAILED patch_09_X_Z.streampatch: ..."): keep its wording stable
REFUSED = re.compile(r"(patch_(\d+)_(\d+)_(\d+)\.streampatch).*?(\d+) quads after coarsening to 2 m exceed the (\d+) a patch holds")


def refusals(text):
    """{patch file name: {"lod", "px", "pz", "quads", "limit"}} of the quad-budget refusals in a terrain_gen run's output."""
    out = {}
    for line in text.splitlines():
        m = REFUSED.search(line)
        if m and m.group(1) not in out:
            out[m.group(1)] = {"lod": int(m.group(2)), "px": int(m.group(3)), "pz": int(m.group(4)), "quads": int(m.group(5)), "limit": int(m.group(6))}
    return out


# the writer's surface guards on a patch's sculpt (terrain_gen's adaptive ladder, the last rung's reason first): texels the mesh cannot put on the
# sculpted surface, a quad over its sphere code. A feature thinner than the mesh's cells (a pulled spire, 2026-11-22) ends here.
SURFACE = re.compile(r"^FAILED (patch_(\d+)_(\d+)_(\d+)\.streampatch): (?:patch \d+_\d+_\d+: )*(.*(?:texels [\d.]+ m off their surface|surface guard \d+).*)$")


def surface_refusals(text):
    """{patch file name: {"lod", "px", "pz", "why"}} of the surface-guard refusals (not the quad budget's) in a terrain_gen run's output."""
    out = {}
    for line in text.splitlines():
        m = SURFACE.match(line.strip())
        if m and not REFUSED.search(line) and m.group(1) not in out:
            out[m.group(1)] = {"lod": int(m.group(2)), "px": int(m.group(3)), "pz": int(m.group(4)), "why": m.group(5).strip()}
    return out


def other_failures(text):
    """The FAILED lines of a terrain_gen run that are neither a quad-budget nor a surface-guard refusal (refusal_errors says those at their strokes)."""
    return [l for l in text.splitlines() if l.startswith("FAILED ") and not REFUSED.search(l) and not SURFACE.match(l.strip())]


def refusal_spot(recs, lod, px, pz):
    """World (x, z) where the refused patch's strokes are: the middle of the union of the strokes' boxes that touch it (the patch's middle when none does)."""
    import worldlayout
    import terrain_sculpt3d
    size = 512 << (lod - 9)
    x0, z0 = worldlayout.patch_origin(px, pz, size)
    hit = [bx for bx in (terrain_sculpt3d.stroke_box(r) for r in recs) if bx is not None and bx[0] < x0 + size and bx[2] > x0 and bx[1] < z0 + size and bx[3] > z0]
    if not hit:
        return (x0 + size / 2, z0 + size / 2)
    return ((min(h[0] for h in hit) + max(h[2] for h in hit)) / 2, (min(h[1] for h in hit) + max(h[3] for h in hit)) / 2)


def refusal_text(name, r):
    n = name[len("patch_"):-len(".streampatch")]
    return ("3D sculpt: patch %s holds too much detail (%d quads, a patch holds %d). The terrain files cannot hold it, so the build stops. Smooth or optimize "
            "the area (Optimize tool), spread the strokes over the patch border, or undo the last strokes there (this marker is at the newest one)."
            % (n, r["quads"], r["limit"]))


def surface_text(name, r):
    n = name[len("patch_"):-len(".streampatch")]
    return ("3D sculpt: patch %s has a shape too thin or spiky for the terrain mesh (%s). The terrain files cannot hold it, so the build stops. Smooth the "
            "thin parts (Smooth tool) or undo the last strokes there (this marker is at the newest one)." % (n, r["why"]))


def refusal_errors(text, recs):
    """The terrain step's answer to a terrain_gen run whose sculpt the writer refused (quad budget, surface guards): an @issue ERROR per refused patch at its
    newest stroke (the writer names no place; the newest stroke on the patch made it most likely), and the step fails. Nothing is kept or dropped: a build
    never ships a patch other than the one the project asks for (2026-11-22, the user: the tools must not make illegal patches, nor quietly keep old
    ones). The editor takes such a stroke back as soon as this writer refuses its patches (LiveBake), so this is the last line.
    A patch a road tunnel runs through is left to tunnel_issues (the error at the road), a surface guard on a patch without strokes to the plain failure.
    Returns the failure text (None = nothing of the sculpt's to say)."""
    import worldlayout
    import terrain_sculpt3d
    refs = {name: (r, refusal_text(name, r)) for name, r in refusals(text).items()}
    for name, r in surface_refusals(text).items():
        refs.setdefault(name, (r, surface_text(name, r)))
    if not refs:
        return None
    lost = []
    for name, (r, msg) in refs.items():
        size = 512 << (r["lod"] - 9)
        x0, z0 = worldlayout.patch_origin(r["px"], r["pz"], size)
        inside = lambda bx: bx is not None and bx[0] < x0 + size and bx[2] > x0 and bx[1] < z0 + size and bx[3] > z0  # noqa: E731
        mine = [(int(s.get("n", 0)), terrain_sculpt3d.stroke_box(s)) for s in (recs or []) if not s.get("road")]
        mine = [(n, bx) for n, bx in mine if inside(bx)]
        if any(inside(terrain_sculpt3d.stroke_box(s)) for s in (recs or []) if s.get("road")) or not mine:
            lost.append(name + ": " + r.get("why", msg))  # a road tunnel's patch (tunnel_issues) or not the sculpt's: the plain failure line
            continue
        bx = max(mine, key=lambda t: t[0])[1]
        issue(severity="error", step="terrain", pos=((bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2), msg=msg)
        lost.append(msg)
    return "\n".join(lost)

# ---------------------------------------------------------------- RD-11: a road tunnel the writer refused is a problem at the road

TUNNEL_MARK = "tunnel refused here"  # the editor's Road tunnels layer / Tunnels section look for these words (BoreLayer.MARK)
FAILED_PATCH = re.compile(r"^FAILED patch_(\d+)_(\d+)_(\d+)\.streampatch: (?:patch \d+_\d+_\d+: )*(.*)$")


def tunnel_issues(text, recs):
    """A terrain_gen run's FAILED lines (not the quad-budget refusals: refusal_errors) for patches a road tunnel runs through become `@issue` errors at that road:
    "tunnel refused here: <the writer's reason> ..." (entity = the road's name, pos = where the bore is in that patch). Returns the road names named (sorted).
    The step still fails (the patch has no file); the row says which road to set to `tunnels: off`, or to move."""
    import worldlayout
    import terrain_sculpt3d
    bores = [r for r in (recs or []) if r.get("road")]
    named = {}
    if not bores:
        return []
    for line in (l for l in text.splitlines() if l.startswith("FAILED ") and not REFUSED.search(l)):  # (surface guards too: a bore's refusal is said at its road)
        m = FAILED_PATCH.match(line.strip())
        if not m:
            continue
        lod, px, pz, why = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4).strip()
        size = 512 << (lod - 9)
        x0, z0 = worldlayout.patch_origin(px, pz, size)
        for r in bores:
            bx = terrain_sculpt3d.stroke_box(r)
            if bx is None or not (bx[0] < x0 + size and bx[2] > x0 and bx[1] < z0 + size and bx[3] > z0):
                continue
            inside = [(d[0], d[2]) for d in r.get("dabs", []) if x0 <= d[0] < x0 + size and z0 <= d[2] < z0 + size]
            spot = inside[len(inside) // 2] if inside else ((bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2)
            key = (r["road"], "%d_%d_%d" % (lod, px, pz))
            if key in named:
                continue
            named[key] = spot
            msg = ("%s: %s (terrain patch %d_%d_%d). The mesher cannot write the ground around this bore. Set the road's Tunnels to off "
                   "(the build cuts the ground there instead), or move the road." % (TUNNEL_MARK, why, lod, px, pz))
            print("  terrain: road %s: %s" % (r["road"], msg), flush=True)
            issue(severity="error", step="terrain", entity=r["road"], pos=spot, msg=msg)
    return sorted({k[0] for k in named})
