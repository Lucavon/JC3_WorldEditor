"""The builder's steps: one module per step (steps/<step>.py), each with NAME and plan(b).

plan(b) derives the step's spec from the flattened project (b.flat, b.layer) and calls b.step(...) (runs now) or b.later(...)
(runs concurrently; only for leaf steps nothing else reads before assemble). Steps hand values to later ones through
accessor functions of their module (heightmap.H/S/curves, props.cutouts) and b.index_base. REGISTRY is both the plan order
and the order assemble() merges the stages in; a new step = a new module + one entry here.
"""
from . import buildings, bridges, heightmap, terrain, maps, pda, locations, props, statics, population, tracks, road_lamps, regions, navmesh, landmarks, distant_lights, base_edits

REGISTRY = (buildings, bridges, heightmap, terrain, maps, pda, locations, props, statics, population, tracks, road_lamps, regions, navmesh, landmarks, distant_lights, base_edits)
STEPS = tuple(m.NAME for m in REGISTRY)


def plan_all(b):
    """Plan (and run) every step in registry order, then wait for the concurrent ones. A step the project has no use for any more (its last road,
    prop, bridge ... was deleted) gives up its old output at once: assemble() ships the stage of every step with a stamp, and later steps read it."""
    for m in REGISTRY:
        m.plan(b)
        if m.NAME not in b.planned:
            b.drop(m.NAME)
    b.join()
