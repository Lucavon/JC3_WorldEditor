"""Terrain projection slots, as built by the engine (CalcProjections 0x1410fb860) and read by ps_volumetricterrain4.

Six projection lists (setup at 0x14110007d), slot = list offset + FindBestProjection (max dot, strict >, first wins):
  type 0: cube-grid directions n=5 (98)   GenerateGridProjection 0x1410fb400: surface points of an n^3 grid, normalised
  type 1: n=9 (386)    type 2: n=3 (26)    type 3: box +Y +X -X +Z -Z -Y (GenerateBoxProjection 0x1410fb5d0)
  type 4: top-down +Y (1)
  type 5: rings 0x1410fde90(64, 6): tilt j*7.5 deg from +Y (j = 1..6) x 64 azimuths, then +X -X +Z -Z -Y. **No +Y**:
          flat ground lands on ring 1 and the azimuth of the tiny tilt picks one of 64 slots.
Material -> type: ShaderRules[material].ProjectionType (climate/terrainsystem.terrainsystemc; cached in
extracted/terrainsystem_dlc/projection_types.json). Shader: normal = PatchNormals texel at 2*duplex texel, cube face +
minor coords quantised to 64 steps (round_ne(63 * (c + 1) / 2)), ProjectionSlots[(face*4096 + u*64 + v)*6 + type].
The table lookup is emulated by quantising the normal the same way and running FindBestProjection on it."""
import json
import math
import os

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
TYPES_JSON = os.path.join(HERE, "..", "..", "..", "extracted", "terrainsystem_dlc", "projection_types.json")


def _grid(n):
    out = []
    for k in range(n):
        for j in range(n):
            for i in range(n):
                if 0 in (i, j, k) or n - 1 in (i, j, k):
                    v = np.array([i, j, k], float) / (n - 1) * 2 - 1
                    a, b, c = v.tolist()
                    out.append(v / math.sqrt(a * a + b * b + c * c))     # not a 1-D np.linalg.norm: BLAS (terrain_gen.dot3)
    return out


def _rings(na=64, nr=6):
    out = []
    for j in range(1, nr + 1):
        t = j * (np.pi / 4) / nr
        for i in range(na):
            p = i * 2 * np.pi / na
            out.append(np.array([np.sin(t) * np.cos(p), np.cos(t), np.sin(t) * np.sin(p)]))
    return out + [np.array(v, float) for v in ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1), (0, -1, 0))]


BOX = [np.array(v, float) for v in ((0, 1, 0), (1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1), (0, -1, 0))]
LISTS = [np.array(_grid(5)), np.array(_grid(9)), np.array(_grid(3)), np.array(BOX), np.array([[0.0, 1.0, 0.0]]),
         np.array(_rings())]
OFFSETS = np.cumsum([0] + [len(x) for x in LISTS])[:-1]


def projection_types():
    return np.array(json.load(open(TYPES_JSON)), np.int64)


def quantise(n):
    """n: (..., 3) normals -> cube-face point with the minor coordinates on the shader's 64-step grid."""
    n = n / np.max(np.abs(n), -1, keepdims=True)
    major = np.argmax(np.abs(n), -1)
    q = np.round((n + 1) / 2 * 63) / 63 * 2 - 1        # np.round = round half to even, like round_ne
    out = q.copy()
    np.put_along_axis(out, major[..., None], np.take_along_axis(n, major[..., None], -1), -1)
    return out


def slots(normals, ptype):
    """Projection slot per normal for one projection type."""
    if len(LISTS[ptype]) == 1:
        return np.full(normals.shape[:-1], OFFSETS[ptype], np.int64)
    d = quantise(normals)
    d = d / np.linalg.norm(d, axis=-1, keepdims=True)
    L = LISTS[ptype]
    out = np.empty(d.shape[:-1], np.int64)
    for r in range(len(d)):                        # the dots written out, a row at a time (no `@`: BLAS rounding would decide the ties, terrain_gen.dot3)
        dots = d[r, ..., 0, None] * L[:, 0] + d[r, ..., 1, None] * L[:, 1] + d[r, ..., 2, None] * L[:, 2]
        out[r] = np.argmax(dots, -1)               # argmax keeps the first of equal maxima, like the strict > loop
    return OFFSETS[ptype] + out
