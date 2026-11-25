"""stamps: image import for the editor's stamp library (docs/research/ST_shape_stamps.md §4, ST-3).
Godot loads 16-bit PNGs as 8 bit and cannot read palettes of every kind, so the editor sends such images through here once.

Usage (from workspace/):
  python tools/editor/stamps.py convert <image> <out dir> <id> [--json]
      reads any image PIL understands (8 / 16-bit greyscale, RGB(A), palette), writes <out dir>/<id>.npy = luma as float32 0..1
      (row 0 = top of the picture) and, when the picture has real transparency, <out dir>/<id>.alpha.npy; prints one JSON line
      {ok, source: {type: npy, file, alpha_file?}, w, h}.
"""
import json
import os
import sys

import numpy as np
from PIL import Image


def convert(path, out_dir, ident):
    im = Image.open(path)
    mode = im.mode
    alpha = None
    if mode in ("I;16", "I;16L", "I;16B", "I;16N"):
        lum = np.asarray(im, dtype=np.float64) / 65535.0
    elif mode == "I":
        a = np.asarray(im, dtype=np.float64)
        lum = a / (65535.0 if a.max() > 255 else 255.0)
    elif mode == "F":
        a = np.asarray(im, dtype=np.float64)
        lum = a / (a.max() if a.max() > 1.0 else 1.0)
    else:
        if "A" in mode or (mode == "P" and "transparency" in im.info) or mode == "LA":
            rgba = im.convert("RGBA")
            arr = np.asarray(rgba, dtype=np.float64) / 255.0
            alpha = arr[..., 3]
            lum = 0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]
        else:
            lum = np.asarray(im.convert("L"), dtype=np.float64) / 255.0
    if alpha is not None and alpha.min() >= 0.99:
        alpha = None
    os.makedirs(out_dir, exist_ok=True)
    src = {"type": "npy", "file": ident + ".npy"}
    np.save(os.path.join(out_dir, ident + ".npy"), np.clip(lum, 0.0, 1.0).astype(np.float32))
    if alpha is not None:
        np.save(os.path.join(out_dir, ident + ".alpha.npy"), alpha.astype(np.float32))
        src["alpha_file"] = ident + ".alpha.npy"
    return {"ok": True, "source": src, "w": int(lum.shape[1]), "h": int(lum.shape[0])}


def main(argv):
    if len(argv) >= 5 and argv[1] == "convert":
        try:
            print(json.dumps(convert(argv[2], argv[3], argv[4])))
            return 0
        except Exception as e:  # noqa: BLE001 - the editor shows the message
            print(json.dumps({"ok": False, "error": str(e)}))
            return 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
