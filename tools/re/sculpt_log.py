"""The 3D sculpt log a build bakes from: several op logs (JSON lines) as one, in order. The build's terrain step (tools/editor/steps/sculpt3d.py) and the
live bake (lt_bake.py) read the road tunnels' strokes and the layer's own through this, so both replay the same bytes."""
import os


def joined(logs):
    """`logs` (paths, None or missing: skipped; or bytes) as one log, a line break between two."""
    out = b""
    for p in logs:
        if isinstance(p, bytes) or p and os.path.isfile(p):
            data = p
            if not isinstance(p, bytes):
                with open(p, "rb") as f:
                    data = f.read()
            out += data if not data or not out or out.endswith(b"\n") else b"\n" + data
    return out
