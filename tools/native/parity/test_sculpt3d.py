"""Smoke test of the S3D sculpt kernel through Python (tools/re/native_sculpt3d.py): a tunnel through a hill on a north-up height grid, its live preview
(the build's mesher: sculpted quads, the changed chunks), replay of the op-log line gives the same snapshot bytes and preview, undo, the snapshot
check, a raycast into the bore.

    python -E -P tools/native/parity/test_sculpt3d.py            # the published jc3kern.dll
    JC3_S3D_DLL=<path to jc3_sculpt3d.dll or jc3kern.dll> ...    # an unpublished build"""
import os
import sys
import tempfile

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "re"))
import native_sculpt3d as s3d  # noqa: E402


def hill():
    n, x0 = 384, -128.0
    xs = x0 + np.arange(n)
    zs = x0 + np.arange(n)[::-1]                        # north_up: row 0 = max z
    X, Z = np.meshgrid(xs, zs)
    return (30.0 * np.exp(-((X - 64) ** 2 + (Z - 64) ** 2) / (2 * 40.0 ** 2))).astype(np.float32), x0


def main():
    h, x0 = hill()
    key = 1234
    v = s3d.Volume(0.5)
    v.ground_grid(h, x0, x0, 1.0, north_up=True, key=key)
    assert len(v.sculpted_chunks()) == 0
    pts = [(10.0 + i * 13.5, 12.0, 64.0) for i in range(9)]
    line = v.stroke("tunnel", pts, radius=4.0, strength=1.0, hardness=0.6, param=0.6)
    assert '"tool":"tunnel"' in line, line
    st = v.stats()
    assert st["bricks"] > 0 and st["undo"] == 1, st
    d, g = v.field((64.0, 12.0, 64.0))
    assert d > 2.0, d
    hit = v.raycast((64.0, 12.0, 64.0), (0.0, 1.0, 0.0), 50.0)
    assert hit is not None and 14.0 < hit[0][1] < 17.0 and hit[1][1] < -0.5, hit        # the bore's ceiling, facing down

    abi2 = s3d._dll().s3d_abi() >= 2                                    # (a published ABI 1 jc3kern has no changed_chunks)
    changed = v.changed_chunks() if abi2 else v.sculpted_chunks()
    assert not abi2 or set(map(tuple, v.sculpted_chunks())) <= set(map(tuple, changed)) and len(v.changed_chunks()) == 0, (changed, v.sculpted_chunks())   # a superset: the brush boxes
    pv = v.preview(9, 0, 0, -128.0, -128.0)                                 # the build's mesher over the volume (live preview)
    assert len(pv["quads"]) > 0 and pv["solid"].sum() > 50 and pv["quads"].max() < len(pv["pos"]), (len(pv["quads"]), pv["solid"].sum())
    assert np.isfinite(pv["pos"]).all()

    with tempfile.TemporaryDirectory() as tmp:
        log = line + "\n"
        a, b = os.path.join(tmp, "a.bin"), os.path.join(tmp, "b.bin")
        v.save_snapshot(a, log)
        w = s3d.Volume(0.5, threads=1)
        w.ground_grid(h, x0, x0, 1.0, north_up=True, key=key)
        assert w.replay(log) == 1
        w.save_snapshot(b, log)
        assert open(a, "rb").read() == open(b, "rb").read(), "replay differs"
        pw = w.preview(9, 0, 0, -128.0, -128.0)
        assert np.array_equal(pw["pos"], pv["pos"]) and np.array_equal(pw["quads"], pv["quads"]), "the replay's preview differs"
        u = s3d.Volume(0.5)
        u.ground_grid(h, x0, x0, 1.0, north_up=True, key=key)
        assert u.load_snapshot(a, log)
        assert not u.load_snapshot(a, log + line + "\n")          # another log: refused
        u.ground_grid(h, x0, x0, 1.0, north_up=True, key=key + 1)
        assert not u.load_snapshot(a, None)                       # another ground: refused
    assert v.undo() and v.stats()["bricks"] == 0 and v.redo()
    assert not abi2 or len(v.changed_chunks()) == len(changed)                       # undo + redo touched the same chunks
    print(f"sculpt3d smoke: OK (preview {len(pv['pos'])} vertices, {len(pv['quads'])} quads, {int(pv['solid'].sum())} sculpted, {st['bricks']} bricks, "
          f"{st['bytes'] >> 10} KiB)")


if __name__ == "__main__":
    main()
