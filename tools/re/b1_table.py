"""B1: the table of vanilla bridges (markdown + csv) from build/b1/bridges.json, plus per-bridge geometry facts that matter
for placing one: deck height, pillar foot height, pillar count, 20 m pillar segments, world-anchored constraints, ground
or water under the pillars.

Usage (from workspace/, after b1_analyze.py):
  python tools/re/b1_table.py          -> build/b1/table.md, build/b1/table.csv
"""
import collections
import csv
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from asset_catalog import hashlittle  # noqa: E402
import rtpc  # noqa: E402

WS = os.path.join(HERE, "..", "..")
B1 = os.path.join(WS, "build", "b1")
CLASS, WORLD = hashlittle(b"_class"), hashlittle(b"world")
BODY_A, BODY_B = 0x3E44CF13, 0x3F9C2508   # CConstraint object links (objects_place.py relink list)
SEA = 1024.0


def world_anchored(root):
    """CConstraints with one body id 0 = fixed to the world (no second body)."""
    n = 0
    for c in root.children:
        if c.get(CLASS) == b"CConstraint":
            a, b = c.get(BODY_A), c.get(BODY_B)
            if (a and a == b"\0" * 8) or (b and b == b"\0" * 8):
                n += 1
    return n


def main():
    B = json.load(open(os.path.join(B1, "bridges.json")))
    rows = []
    for r in B:
        d = os.path.join(B1, "loc", r["dir"])
        root = rtpc.parse(open(os.path.join(d, r["location"].replace("/", "__") + ".blo"), "rb").read())
        deck = max(e["pos"][1] for e in r["bridge_ends"])
        bases = [p for p in r["pieces"] if p["model"] and "base01" in p["model"]]
        mids = [p for p in r["pieces"] if p["model"] and "mid_20m" in p["model"]]
        foot = min((p["pos"][1] for p in bases), default=None)
        kind = r["type"]
        if kind == "other":
            kind = "static romantic_bridge_a (MDIC + .pfs)"
        if kind == "DLC2":
            kind = "static DLC2 nondestruct_bridge (MDIC + .pfs)"
        road = r.get("road_edges", [])
        rail = r.get("rail_edges", [])
        what = ("rail" if rail else "road" if road else "-")
        lanes = ",".join(str(e["lanes"]) for e in road)
        rows.append({
            "location": r["location"], "dir": r["dir"], "enabled": r["enabled"], "type": kind,
            "span_m": r.get("span_3d"), "spans_48": round(r["span_3d"] / 48.0, 2) if "bridge_tiles" in r["type"] else "",
            "deck_y": round(deck, 1), "foot_y": round(foot, 1) if foot is not None else "",
            "deck_above_foot": round(deck - foot, 1) if foot is not None else "",
            "deck_above_sea": round(deck - SEA, 1), "pillars": len(bases), "mid20_segments": len(mids),
            "pieces": r["destruction_pieces"], "constraints": r["constraints"], "world_anchored": world_anchored(root),
            "carries": what, "graph_edges": " ".join(str(e["edge"]) for e in road + rail), "lanes": lanes,
            "obstacles": len(r["road_obstacles"]), "persist": len([g for g in r["graph_scripts"] if "persist" in (g["script"] or "")]),
            "end_model": sorted({(e["model"] or "").rsplit("/", 1)[-1] for e in r["bridge_ends"]})[0],
            "heading": r.get("heading_deg"), "x": r["pos"][0], "z": r["pos"][2], "source": r["source"],
            "top_objects": r["top_level"]})
    cols = list(rows[0])
    with open(os.path.join(B1, "table.csv"), "w", newline="") as fo:
        w = csv.DictWriter(fo, cols)
        w.writeheader()
        w.writerows(rows)
    md = ["| Location | Type | Span m | 48 m spans | Deck Y (above sea) | Deck above pillar foot | Pillars / 20 m segs | Pieces | Constraints (world) | Carries (edges, lanes) | Obstacle / persist | Centre X, Z |",
          "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for x in sorted(rows, key=lambda x: (x["type"], x["span_m"])):
        md.append("| `%s`%s | %s | %s | %s | %s (%s) | %s | %s / %s | %s | %s (%s) | %s %s %s | %s / %s | %.0f, %.0f |" % (
            x["dir"], "" if x["enabled"] == "1" else " (disabled, mission)", x["type"], x["span_m"], x["spans_48"],
            x["deck_y"], x["deck_above_sea"], x["deck_above_foot"], x["pillars"], x["mid20_segments"], x["pieces"],
            x["constraints"], x["world_anchored"], x["carries"], x["graph_edges"], ("(%s)" % x["lanes"]) if x["lanes"] else "",
            x["obstacles"], x["persist"], x["x"], x["z"]))
    open(os.path.join(B1, "table.md"), "w").write("\n".join(md) + "\n")
    print("\n".join(md))


if __name__ == "__main__":
    main()
