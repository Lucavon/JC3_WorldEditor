"""Place individual vanilla props (CRigidObject: model + collision) from a JSON list: the editor object writer v1.

Usage (from workspace/):
  python tools/re/objects_place.py find <model .lod path> [...]       vanilla CRigidObjects that use the model (templates)
  python tools/re/objects_place.py build <objects.json> <out_dir> [--index-from DIR]
  python tools/re/objects_place.py selftest [N]                         RTPC/SARC writers vs N vanilla bundles' .blo

objects.json: {"name": "island_props", "folder": "locations/world_locations/jc3mod_island/",
               "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
               "heightmap": "build/hm_v4/heightmap.npy", "cell": [cx, cz] (LOD 12 cell the heightmap covers; both are
                            needed by "y": "ground"),
               "objects": [{"asset": "models/.../rock_boulder_03.lod", "pos": [x, y, z], "yaw": deg,
                            "pitch", "roll": deg (optional, project convention: ob_matrix; absent = yaw only),
                            "y": "ground" (optional: y = terrain height + pos[1]), "cut": true/false (navmesh, default true),
                            "with": "group" | "prefab" | "population" (prefab + vanilla population within "population_radius" m, default 30) | "chaos" (a chaos prop's default: the whole vanilla chaos object, chaos_nodes) | [.lod, ...] (optional: the vanilla prefab round the template,
                                    group_nodes / only when the template is glued to other parts by ids, prefab_nodes (the
                                    editor's default for new props) / the nearest CRigidObject per .lod, group_parts),
                            "children": "all" (default: every sub-object, ids and events relinked) | "minimal" (v1),
                            "collision": "hull" (+ "hull_lod": N) | "vanilla" (+ "collision_from": location path:
                                    the model's piece of that location's .pfs) | "decomp" (+ "decomp": {"budget": 8, ...}:
                                    convex decomposition, docs 6f), "new_model": {"path", "scale"},
                            "chaos": {"type": EChaosType name, "amount", "required"} (G4: the prop is a chaos object: its prefab's
                                    CChaosReward gets a fresh event channel, or one is added; add_chaos; <name>_chaos.json lists them),
                            "lod_factor": F (O6c: LOD switch / far-clip distances x F: a .lod copy <stem>_lf<F>.lod)},
                           {"kind": "light", "pos": [x, y, z], "y": "ground", "spot": bool, "yaw" (compass), "pitch" (beam),
                            "frame_pitch", "frame_roll" (optional: the entity frame's tilt, light_world), "color",
                            "multiplier", "radius", ... (LIGHT_DEFAULTS)}]}
               O4 streaming, on props and lights: "location": name (default: the spec's name; every name is its own
               location: bundle, AABB, index row), "near_distance", "far_distance": m (the location's: the largest
               explicit value of its objects; absent = half diagonal + 500 / + 1000), "persistent": true (the location is a
               global one: <loc>.bl + .bl.toc, index type 2, loaded once per session, never unloaded).
Writes <out>/<folder><name>.nl (SARC: the props' files embedded in vanilla dependency order, then the .blo) and
<out>/<index> (our location entry; with --index-from, the entries of an existing index, e.g. the buildings', are kept).
Also <out>/../<name>_cutouts.json: one rotated rectangle per prop footprint for navmesh_gen.py --cutouts.

How a prop is built (docs/asset-pipeline.md 6c):
  - template = a vanilla CRigidObject node that uses the same model (`filename` = hashlittle(.lod)), copied with **all**
    its sub-objects (lights, speakers, effects, SDCRef...); "with": "group" adds the rest of the vanilla prefab (damage
    controllers, constraints, triggers, the other parts) with transforms relative to the template;
  - a template that is a hidden debris piece of a vanilla fence (visible 0: the sandbag models) is made visible (debris 0) unless the
    spec sets "visible"; copied as it is the object has no model instance and no body in the game (S3D-F, test_hidden_template.py);
  - relink: a new CFFF8405 per node, one new _entity_object_id per top-level node shared by its sub-objects (6a rule 4),
    objectid links and event tokens remapped inside the copied set; links that leave the set are dropped (warning);
  - `world` = yaw about +Y at pos; node names (container ids) unique under the root;
  - the bundle carries each model's closure (.lod -> .rbm -> .ddsc, the _col.pfxc in `collision`), embedded (vanilla
    style) or as reference entries when the file is a top-level archive file.
  - "kind": "light" = a top-level CDynamicLightObject (make_light), night-only by default.
"""
import hashlib
import json
import math
import os
import re
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from asset_catalog import hashlittle  # noqa: E402
from asset_names import aaf_decompress  # noqa: E402
from asset_bundles import sarc_entries  # noqa: E402
from asset_closure import Store, TEX_RX, cache_load as _cache_load, cache_save as _cache_save, sources_key  # noqa: E402
from asset_test import sarc_write  # noqa: E402
import plaincache  # noqa: E402
import propfile  # noqa: E402
import rtpc  # noqa: E402

WS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
DB = os.path.join(WS, "build", "assets.db")
WORLD_BIN = os.path.join(WS, "extracted", "locations_patch", "locations", "world.bin")
H = lambda s: hashlittle(s.encode("latin-1"))
HX = lambda s: "%08X" % H(s)

CLASS, FILENAME, COLLISION, WORLD = 0x1473B179, 0x32B409E0, 0xF16ECA7D, 0x6CA6D4B9
ENTITY_ID, NODE_ID, NAME_HASH, NAME = 0x73D4D940, 0xCFFF8405, 0x7D3A868C, 0xD31AB684
EFFECT = 0x8370EA1C                        # hashlittle("effect")


def i32(v):
    return struct.unpack("<i", v)[0]


def u32b(x):
    return struct.pack("<I", x & 0xFFFFFFFF)


# ---------------------------------------------------------------- finding templates
def bundles_with(store, name):
    """Bundles (hash) that embed `name`, smallest first."""
    # the inner SELECT only groups the candidate bundles (grouping the whole entry table took 0.5 s per call; same rows, same order)
    rows = store.con.execute("""SELECT b.bundle, e.size FROM bentry b JOIN (SELECT hash, MIN(size) size FROM entry
                                WHERE hash IN (SELECT bundle FROM bentry WHERE name_hash = ? AND offset != 0)
                                GROUP BY hash) e ON e.hash = b.bundle WHERE b.name_hash = ? AND b.offset != 0
                                ORDER BY e.size""", (H(name), H(name))).fetchall()
    return [r[0] for r in rows if r[0] in store.top]


def rigid_objects(blo_node, lod_hash):
    for n, _ in rtpc.walk(blo_node):
        if n.get(CLASS) == b"CRigidObject" and n.get(FILENAME) is not None and i32(n.get(FILENAME)) == i32(u32b(lod_hash)):
            yield n


KEEP_CHILDREN = (b"SPhysicsParams", b"SEffects", b"CGrapplingHookPropData")   # "children": "minimal" (the v1 behaviour)
GENERIC = ("models/jc_environments/structures/infrastructure/guard_rail_a/guard_rail_a_4m.lod",
           "locations/region_02/bridges/bridge_harbor_02.nl")    # static rail (T2 in-game: renders, collides)


def generic_template(store):
    d = aaf_decompress(store.read(GENERIC[1])[2])
    for name, o, s in sarc_entries(d):
        if name.endswith(".blo") and o:
            root = rtpc.parse(d[o:o + s])
            for n in rigid_objects(root, H(GENERIC[0])):
                ROOTS[id(n)] = root
                return GENERIC[1], name, n
    raise LookupError(GENERIC)


ROOTS = {}   # id(template node) -> its .blo root (for "with" groups)


def group_parts(tpl, lods):
    """Vanilla objects placed together with the template (e.g. a street light's base and lamp head, separate
    CRigidObjects next to the pole): for each .lod in `lods` the nearest CRigidObject using it in the template's .blo,
    with its transform relative to the template's ([(node, lod, rel)], p_world = p_local @ rel @ M)."""
    if not lods:
        return []
    root = ROOTS[id(tpl)]
    W = np.frombuffer(tpl.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)
    out = []
    for lod in lods:
        cands = list(rigid_objects(root, H(lod)))
        assert cands, f"{lod} not in the template's .blo"
        wm = lambda n: np.frombuffer(n.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)
        n = min(cands, key=lambda n: np.linalg.norm(wm(n)[3, :3] - W[3, :3]))
        out.append((n, lod, wm(n) @ np.linalg.inv(W)))
    return out


GROUP_RADIUS = 10.0     # m round the template for "with": "group" (vanilla street lights stand 80 m apart)


def node_ids(n):
    """(CFFF8405 ids defined in the subtree, objectid values it references, event tokens it uses)."""
    ids, refs, toks = set(), set(), set()
    for m, _ in rtpc.walk(n):
        for h, t, v in m.props:
            if t == 13 and h == NODE_ID:
                ids.add(v)
            elif t == 13 and h != ENTITY_ID and v != bytes(8):
                refs.add(v)
            elif t == 14:
                toks.update(v[4 + 8 * i:12 + 8 * i] for i in range(struct.unpack_from("<I", v)[0]))
    return ids, refs, toks


def group_nodes(tpl, radius=GROUP_RADIUS, events=True, skip_twins=False):
    """"with": "group": the vanilla prefab round the template = every top-level node of the template's .blo within
    `radius` m (horizontal) of it that is linked to the set, repeated until nothing joins: linked = it references a
    node id of the set (CConstraint bodies, CDamageController master_object, SDCRef), the set references one of its
    ids, or (events) they share an event token. [(node, rel)] with p_world = p_local @ rel @ M (rel = world @ inv(template))."""
    root = ROOTS[id(tpl)]
    wm = lambda n: np.frombuffer(n.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)
    W = wm(tpl)
    cand = [n for n in root.children if n is not tpl and n.get(WORLD) is not None
            and np.hypot(*(wm(n)[3, [0, 2]] - W[3, [0, 2]])) <= radius]
    if skip_twins:      # another CRigidObject with the template's own model is a neighbouring copy, never a part of its prefab
        cand = [n for n in cand if not (n.get(CLASS) == b"CRigidObject" and n.get(FILENAME) is not None
                                        and n.get(FILENAME) == tpl.get(FILENAME))]
    info = {id(n): node_ids(n) for n in cand + [tpl]}
    ids, refs, toks = (set(s) for s in info[id(tpl)])
    out, grew = [], True
    while grew:
        grew = False
        for n in cand:
            if any(n is o for o in out):
                continue
            i, r, t = info[id(n)]
            if i & refs or r & ids or (events and t & toks):
                out.append(n)
                ids |= i
                refs |= r
                toks |= t
                grew = True
    out.sort(key=lambda n: root.children.index(n))       # vanilla order
    return [(n, wm(n) @ np.linalg.inv(W)) for n in out]


def prefab_nodes(tpl, radius=GROUP_RADIUS):
    """"with": "prefab" (SLB, 2026-10-22; the editor's default for new props): the whole group (group_nodes) only when the
    template is glued to other parts by object ids (constraints, damage controllers, SDCRef: a real prefab such as the
    rural street light: 11 parts = pole pieces, lantern with its lights, base, 2 constraints, 2 controllers, fade-out
    trigger), else nothing. Shared event tokens alone don't count: a sandbag's group is a 47-node wall (cover points,
    controllers of the neighbours), a railing's its event trigger. Without it a placed street light was only `mesh_full`
    (pole + arm, no lantern, no light, no base) in tester-b's r1 town (docs/ux-tests/tester-b-r1.md G3).
    (Finding 6, 2026-10-23: a cargo container's damage controller shares event tokens with the neighbouring container's, so
    the group pulled that whole container in, 9.5 m away: every placed container showed twice. Twins of the template's own
    model are skipped, and the group does not grow through them.)"""
    return group_nodes(tpl, radius, skip_twins=True) if group_nodes(tpl, radius, events=False, skip_twins=True) else []


CHAOS_RADIUS = 16.0     # m round the template for "with": "chaos" (a vanilla sphere tank with its base: ~9 m, a circuit breaker 16 m)
IS_CHAOS, REWARD_TYPE = 0xB4E6CF44, H("type")       # CRigidObject is_chaos_object, CChaosReward type (the display text)


def chaos_nodes(tpl, radius=CHAOS_RADIUS):
    """"with": "chaos" (R3-k, user 2026-10-29: "the sphere tank having a platform, a base, and probably even more parts"; the
    default of a chaos prop): the whole vanilla chaos object round the template, as measured on every vanilla chaos object
    (tools/re/r3_chaos_parts.py, build/reports/ui-r3.md R3-r4). It is the template's prefab instance (every top-level node that
    shares the template's _entity_object_id: a sphere tank's 86 = dome, platform, debris, catwalk lights, constraints, damage
    controllers, triggers) plus everything LINKED to it, repeated until nothing joins (group_nodes' rule: an object id named either
    way or a shared event token): the base is not part of the prefab but hangs off it (a sphere tank's base platform, legs,
    crossmembers and brackets with their joints and damage controllers), the rubble and scorch decals are shown by a CEventRepeater
    that has no position. Positioned nodes join within `radius` m (horizontal), position-less ones always. Never joining: the
    neighbouring copies of the template's model and their prefab, another chaos object (a prefab with an is_chaos_object model) and
    any CChaosReward (add_chaos takes the one that listens to this object). [(node, rel)], rel None for a position-less node."""
    root = ROOTS[id(tpl)]
    wm = lambda n: np.frombuffer(n.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)
    W = wm(tpl)
    eo_of = lambda n: n.get(ENTITY_ID) if n.get(ENTITY_ID) not in (None, bytes(8)) else None
    eo = eo_of(tpl)
    seed = [n for n in root.children if n is not tpl and eo is not None and eo_of(n) == eo]
    twin = lambda n: n.get(CLASS) == b"CRigidObject" and n.get(FILENAME) is not None and n.get(FILENAME) == tpl.get(FILENAME)
    other = {eo_of(n) for n in root.children if eo_of(n) not in (None, eo) and n.get(CLASS) == b"CRigidObject"
             and (n.get(IS_CHAOS) == u32b(1) or twin(n))}
    near = lambda n: n.get(WORLD) is None or np.hypot(*(wm(n)[3, [0, 2]] - W[3, [0, 2]])) <= radius
    have = {id(n) for n in seed} | {id(tpl)}
    cand = [n for n in root.children if id(n) not in have and n.get(CLASS) != b"CChaosReward" and not twin(n)
            and eo_of(n) not in other and near(n)]
    ids, refs, toks = set(), set(), set()
    for n in seed + [tpl]:
        i, r, t = node_ids(n)
        ids |= i
        refs |= r
        toks |= t
    info = {id(n): node_ids(n) for n in cand}
    out, grew = list(seed), True
    while grew:
        grew = False
        for n in cand:
            if id(n) in have:
                continue
            i, r, t = info[id(n)]
            if i & refs or r & ids or t & toks:
                out.append(n)
                have.add(id(n))
                ids |= i
                refs |= r
                toks |= t
                grew = True
    out.sort(key=lambda n: root.children.index(n))       # vanilla order
    return [(n, wm(n) @ np.linalg.inv(W) if n.get(WORLD) is not None else None) for n in out]


def chaos_posture(tpl, gset):
    """4x4 rotation a whole vanilla chaos object (tpl + its chaos_nodes `gset`) is placed with before the prop's own, None = as its lead model
    stands. A type's lead model can lie in the object (a fuel tank's is a pipe elbow turned by 90 degrees, a doppler radar's its tilted head):
    set upright it laid the whole tank on its side (2026-12-29). When the object stood upright in the game (its scorch decals, else most of
    its models, are level there and not in line with a tilted lead model) the lead model keeps its vanilla tilt, its heading taken out.
    A trailer that stood on a slope as a whole (its decals tilted with it) is placed level."""
    unit = lambda M: M[:3, :3] / np.linalg.norm(M[:3, :3], axis=1, keepdims=True)
    R = unit(np.frombuffer(tpl.get(WORLD), "<f4").reshape(4, 4).astype(np.float64))
    level = math.cos(math.radians(1.0))
    if R[1, 1] >= level:
        return None
    rels = lambda c: [rel for n, rel in gset if rel is not None and n.get(CLASS) == c]
    upright = lambda M: np.abs(M[:, 1]).max() >= level
    rels = [unit(np.asarray(r, np.float64)) for r in rels(b"CStaticDecalObject") or rels(b"CRigidObject")]
    if sum(upright(r @ R) for r in rels) <= sum(upright(r) for r in rels):
        return None
    a = math.atan2(R[0, 2] - R[2, 0], R[0, 0] + R[2, 2])                       # the turn about the world's vertical in R
    c, s = math.cos(a), math.sin(a)
    P = np.eye(4)
    P[:3, :3] = R @ np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]]).T
    return P


def chaos_ground(mats):
    """World y of the ground a whole vanilla chaos object stood on: the height its scorch decals lie at (the median; they sit within +-0.2 m
    of it). mats = [(class, matrix)]; None without decals. In-game 2026-10-30: not its lowest point, vanilla sinks a sphere tank's base 7.8 m."""
    ys = sorted(float(M[3, 1]) for c, M in mats if M is not None and c == b"CStaticDecalObject")
    return ys[len(ys) // 2] if ys else None


def chaos_reward_type(tpl, gset):
    """The type (display text) of the vanilla CChaosReward that listens to the template's chaos object, None without one."""
    got = vanilla_reward(tpl, [(n, None, None) for n, _ in gset] + [(tpl, None, None)])
    t = got[0].get(REWARD_TYPE) if got else None
    return t.rstrip(b"\0").decode("latin-1") if t else None


def _template_root(store, bh, name, size):
    """The parsed .blo of a _template_plan entry: from the disk cache, else parsed from its bundle again."""
    root = _cache_load(_blo_key(bh, name, size))
    if root is None:                                       # the parsed .blo went missing: parse it from its bundle again
        d = store._bundle(bh)
        ent = next((o, s) for n_, o, s in sarc_entries(d) if n_ == name)
        root = _parsed_blo(bh, name, d[ent[0]:ent[0] + ent[1]])
    return root

def _scan_templates(store, lod, lim, measure):
    """find_templates without keeping the parsed .blo files: (plan, records) for every vanilla CRigidObject of the .lod in the first
    `lim` bundles, in plan order then walk order; a record is (bundle name, blo name, plan index, match index, sub-objects outside
    KEEP_CHILDREN, measure(node)). measure runs while the node's .blo root is in ROOTS (group_nodes / chaos_nodes need it); the root
    is dropped right after. find_templates(limit=PLAIN_LIMIT) holds up to 60 parsed .blo files at once (~15 GB for one city's chaos
    props); _reload_template gets the one that was picked."""
    plan = _template_plan(store, lod, lim)
    recs = []
    for pi, (bh, bname, name, bsize) in enumerate(plan):
        root = _template_root(store, bh, name, bsize)
        for mi, n in enumerate(rigid_objects(root, H(lod))):
            ROOTS[id(n)] = root
            try:
                m = measure(n)
            finally:
                del ROOTS[id(n)]
            recs.append((bname, name, pi, mi, sum(c.get(CLASS) not in KEEP_CHILDREN for c in n.children), m))
        root = None
    return plan, recs

def _reload_template(store, lod, plan, rec):
    """(bundle name, blo name, node) of a _scan_templates record, its root registered in ROOTS again."""
    bh, bname, name, bsize = plan[rec[2]]
    root = _template_root(store, bh, name, bsize)
    n = list(rigid_objects(root, H(lod)))[rec[3]]
    ROOTS[id(n)] = root
    return bname, name, n

def chaos_template(store, lod, ctype):
    """(bundle name, blo name, node) of the template a chaos prop copies with "with": "chaos": a vanilla CRigidObject of the model
    that is part of a vanilla chaos object of the prop's type (its reward's display text), base game before DLC, the smallest
    whole object first (a lone sphere tank, not two that share a base); None when no vanilla chaos object of that type uses the
    model (the caller falls back to "prefab"). The plain-file preference of best_template does not apply: vanilla chaos objects
    live in the *_chaos.blo files (template_tier 3). Cached per (.lod, type). One parsed .blo at a time (_scan_templates)."""
    import chaos_types
    key = (H(lod), "chaos:" + ctype)
    if key in _BEST:
        return _BEST[key]
    want = chaos_types.chaos_entry(ctype)[1].lower()

    def measure(n):
        gset = chaos_nodes(n)
        return len(gset) if (chaos_reward_type(n, gset) or "").lower() == want else None

    def search():
        recs = _scan_templates(store, lod, PLAIN_LIMIT, measure)[1]
        pool = sorted((r for r in recs if r[5] is not None), key=lambda r: (r[1].startswith("dlc/"), r[4]))     # find_templates' order
        return min(pool, key=lambda r: (r[1].startswith("dlc/"), r[5], r[1])) if pool else None

    pick = _saved_pick(lod, "chaos:" + want, search)
    _BEST[key] = _reload_template(store, lod, _template_plan(store, lod, PLAIN_LIMIT), pick) if pick else None
    return _BEST[key]


def first_template(store, lod):
    """find_templates(store, lod)[0] or None, loading only the .blo that holds it (leak_check asks this for every model of a build)."""
    def search():
        recs = _scan_templates(store, lod, 6, lambda n: None)[1]
        return min(recs, key=lambda r: (r[1].startswith("dlc/"), r[4])) if recs else None     # find_templates' order, its limit

    pick = _saved_pick(lod, "first", search)
    return _reload_template(store, lod, _template_plan(store, lod, 6), pick) if pick else None


def own_damage_controllers(tpl):
    """[(CDamageController node, rel)] the template's SDCRef sub-objects point at (by node id), in the same relative form as
    group_nodes. Not the neighbours that share events with it (group_nodes would pull in a whole railing's controllers)."""
    root = ROOTS[id(tpl)]
    wm = lambda n: np.frombuffer(n.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)
    W = wm(tpl)
    refs = node_ids(tpl)[1]
    return [(n, wm(n) @ np.linalg.inv(W)) for n in root.children
            if n.get(CLASS) == b"CDamageController" and n.get(NODE_ID) in refs and n.get(WORLD) is not None]


def copy_node(n):
    return rtpc.Node(n.name, list(n.props), [copy_node(c) for c in n.children])


def relink(nodes, tag, share_entities=False, keep=(), entity_node=False, salt=False):
    """Fresh ids for a copied prefab (top-level nodes with all their sub-objects), references kept inside the set:
    - every node gets a new CFFF8405 (hashlittle("<tag> node k"), second word kept); each top-level node's subtree
      shares one new _entity_object_id (asset-pipeline 6a rule 4). share_entities (building clones, O2): top-level nodes
      that shared an entity id in the source keep sharing one (the first node's new id) instead of the last one winning;
      entity_node (prefabs, "with": "prefab"): the shared entity id is also the new node id of the prefab's CEntityObject, as in
      vanilla (a barrel's 12 nodes share ONE entity id = the id of its CEntityObject node; without this every part was its own entity);
      salt (g-barrels): the third 16 bits of every new id / event token (SObjectID = 48-bit name hash + 16-bit user data; the low
      half of the second word is the hash's third part) are new too, per copy, instead of the template's: vanilla's are random per
      object, 302 copies of one prefab would all share them;
    - objectid properties (type 13) that hold a CFFF8405 / entity id of the set get its new value; any other non-zero
      one points outside the set: zeroed (except the property hashes in `keep`: global ids such as sound aliases, GLOBAL_IDS),
      and an SDCRef left without its damage controller is removed;
    - event tokens (type-14 pairs) used in two or more slots of the set get one new value everywhere
      (hashlittle("<tag> event <hash>:<id>"), id kept): emitter and listeners stay connected. A token used in only one
      slot has no partner in the set (its emitter or listener is elsewhere in the source location): dropped.
    Returns warning strings."""
    warn = []
    ids, ents, k = {}, {}, 0
    ent_nodes = []

    def second(what, old):
        """Second dword of a new id: the template's, or with salt a new third hash part (user data, the high 16 bits, kept)."""
        lo, hi = struct.unpack("<HH", old[4:8])
        return struct.pack("<I", (hi << 16) | (H("%s salt %s %s" % (tag, what, old.hex())) & 0xFFFF)) if salt else old[4:8]
    for j, top in enumerate(nodes):
        ent = H("%s ent %d" % (tag, j))
        for m, _ in rtpc.walk(top):
            if m.get(NODE_ID) is not None:
                old = m.get(NODE_ID)
                ids[old] = struct.pack("<I", H("%s node %d" % (tag, k))) + second("node", old)
                m.set(NODE_ID, ids[old])
                k += 1
            if m.get(ENTITY_ID) is not None:
                old = m.get(ENTITY_ID)
                if not (share_entities and old in ents):
                    ents[old] = struct.pack("<I", ent) + second("ent", old)
                m.set(ENTITY_ID, ents[old])
                ent_nodes.append((m, old))
    if entity_node:
        for old in ents:
            if old in ids:
                ents[old] = ids[old]
        for m, old in ent_nodes:
            m.set(ENTITY_ID, ents[old])
    count = {}
    for top in nodes:
        for m, _ in rtpc.walk(top):
            for h, t, v in m.props:
                if t == 14:
                    for tok in {v[4 + 8 * i:12 + 8 * i] for i in range(struct.unpack_from("<I", v)[0])}:
                        count[tok] = count.get(tok, 0) + 1
    newtok = {tok: struct.pack("<I", H("%s event %08X:%08X" % (tag, *struct.unpack("<II", tok)))) + second("event", tok)
              for tok, c in count.items() if c >= 2}
    dropped = sorted("%08X:%08X" % struct.unpack("<II", tok) for tok, c in count.items() if c < 2)
    if dropped:
        warn.append("events with no partner in the prefab dropped: " + " ".join(dropped))

    def fix(m):
        name = (m.get(NAME) or b"?").decode("latin-1")
        for i, (h, t, v) in enumerate(m.props):
            if t == 13 and h not in (NODE_ID, ENTITY_ID) and h not in keep and v != bytes(8):
                nv = ids.get(v) or ents.get(v)
                if nv is None:
                    warn.append("%s.%08X -> %08X:%08X outside the prefab: zeroed" % (name, h, *struct.unpack("<II", v)))
                    nv = bytes(8)
                m.props[i] = (h, t, nv)
            elif t == 14:
                toks = [newtok[v[4 + 8 * j:12 + 8 * j]] for j in range(struct.unpack_from("<I", v)[0])
                        if v[4 + 8 * j:12 + 8 * j] in newtok]
                m.props[i] = (h, t, struct.pack("<I", len(toks)) + b"".join(toks))
        kept = []
        for c in m.children:
            if c.get(CLASS) == b"SDCRef" and all(v == bytes(8) for h, t, v in c.props if t == 13 and h != NODE_ID):
                warn.append("%s: SDCRef '%s' without its damage controller: removed" % (name, c.get(NAME).decode()))
                continue
            fix(c)
            kept.append(c)
        m.children[:] = kept
    for top in nodes:
        fix(top)
    return warn


# ---------------------------------------------------------------- placeable lights
LIGHT_TEMPLATE = ("models/jc_environments/structures/infrastructure/streetlight/streetlight_rural_a_lamp.lod", b"light_spot")
LIGHT_DEFAULTS = {"color": [1.0, 0.57, 0.15], "multiplier": 0.8, "radius": 10.0, "spot": False, "spot_angle": 45.0,
                  "spot_inner_angle": 20.0, "shadow": False, "cull_distance": 500.0, "on_during_daytime": 0,
                  "falloff_start": 0.2, "volumetric": False, "volumetric_mode": None, "volume_intensity": 0.004,
                  "fade_in": 0.2, "fade_out": 0.0, "duration": -1.0, "near_cap": 0.1, "priority": 1,
                  "specular_multiplier": 1.0, "yaw": 0.0, "pitch": -90.0}
# Every value above is what the rural street light's light_spot node held (the build before O1 copied them); the vanilla
# ranges are in schema/vanilla/CDynamicLightObject.json. volumetric_mode: 0 off, 1 on, 2 volume only (ELIGHT_VOLUME_*);
# None = the legacy bool "volumetric".


def light_checks(o):
    """Warnings for light values the engine takes but vanilla never uses."""
    w = []
    if o["spot_inner_angle"] > o["spot_angle"]:
        w.append("spot_inner_angle %g > spot_angle %g" % (o["spot_inner_angle"], o["spot_angle"]))
    if not 0 < o["spot_angle"] <= 360:
        w.append("spot_angle %g outside (0, 360]" % o["spot_angle"])
    if o["cull_distance"] <= 0:
        w.append("cull_distance %g must be > 0" % o["cull_distance"])
    if o["volumetric_mode"] not in (0, 1, 2):
        w.append("volumetric_mode %r is not 0, 1 or 2" % o["volumetric_mode"])
    return w


def light_matrix(pos, yaw_deg, pitch_deg):
    """Row 0 = the spot direction (CDynamicLightObject::UpdateLight 0x140496d10 copies rows 0 and 1 into the SLight of a
    spot light, +0x20 / +0x2c; row 3 = position, +0x14), row 1 horizontal (as in every vanilla spot), row 2 = row 0 x row 1.
    yaw 0 = north (-Z), 90 = east; pitch + = up, -90 = straight down."""
    y, p = math.radians(yaw_deg), math.radians(pitch_deg)
    d = np.array([math.sin(y) * math.cos(p), math.sin(p), -math.cos(y) * math.cos(p)])
    r1 = np.array([math.cos(y), 0.0, math.sin(y)])
    m = np.eye(4)
    m[0, :3], m[1, :3], m[2, :3], m[3, :3] = d, r1, np.cross(d, r1), pos
    return m.astype(np.float32)


def light_world(pos, o):
    """A light's world matrix: light_matrix(yaw, pitch) (yaw = compass) for an upright light; with the entity frame's
    "frame_pitch" / "frame_roll" (spec keys of a tilted frame, project convention) the beam (local: compass 0 = -Z, pitch
    `pitch`) is turned by the frame's full rotation, whose project yaw is -compass."""
    if not (o.get("frame_pitch") or o.get("frame_roll")):
        return light_matrix(pos, o["yaw"], o["pitch"])
    L = light_matrix((0, 0, 0), 0.0, o["pitch"]).astype(np.float64)
    m = np.eye(4)
    m[:3, :3] = L[:3, :3] @ euler_rot(-o["yaw"], o.get("frame_pitch", 0.0), o.get("frame_roll", 0.0))
    m[3, :3] = pos
    return m.astype(np.float32)


def set_value(n, key, val, what="property"):
    """Set an existing property of node `n` by name or 8-digit hash, packed as the node's own type (int, float, vec3, string)."""
    h = int(key, 16) if re.fullmatch(r"[0-9A-Fa-f]{8}", key) else H(key)
    t = next((t for ph, t, _ in n.props if ph == h), None)
    if t is None:
        raise SystemExit("%s: the node has no property '%s'" % (what, key))
    if t == 1:
        v = struct.pack("<i", int(val))
    elif t == 2:
        v = struct.pack("<f", float(val))
    elif t == 5:
        v = struct.pack("<3f", *val)
    elif t == 3:
        v = str(val).encode("latin-1")
    else:
        raise SystemExit("%s: property '%s' has type %d, not settable here" % (what, key, t))
    n.set(h, v)


def make_light(store, ob):
    """Top-level CDynamicLightObject from objects.json {"kind": "light", ...} (LIGHT_DEFAULTS), copied from the vanilla
    rural street light's `light_spot` node (build/lights/findings.md lists the fields); no projected texture
    (B2B3447E = 0, 49C101EC = 0), event lists empty (always on; on_during_daytime 0 = night only). Every field the writer
    sets is a spec key (R9 LT4-LT13); "rtpc" {name | hash: value} overrides any other property of the node (the unresolved
    ones: 2EDC1454, 08B484C3, D43E40DF). "distant" (O6a): true / "on" writes has_distant_lod = 1, which the distant_lights
    step turns into an entry of the distant-light list; absent / false / "off" writes 0 (as before)."""
    o = dict(LIGHT_DEFAULTS, **ob)
    if o["volumetric_mode"] is None:
        o["volumetric_mode"] = 1 if o["volumetric"] else 0
    lamp = find_templates(store, LIGHT_TEMPLATE[0])[0][2]
    src = next(c for c in lamp.children if c.get(NAME) == LIGHT_TEMPLATE[1])
    n = rtpc.Node(0, [(h, t, (b"\0" * 4 if t == 14 else v)) for h, t, v in src.props])
    f, i = (lambda x: struct.pack("<f", float(x))), (lambda x: struct.pack("<i", int(x)))
    n.set(H("diffuse"), struct.pack("<3f", *o["color"]))
    for key, val in (("multiplier", f(o["multiplier"])), ("radius", f(o["radius"])), ("is_spot_light", i(o["spot"])),
                     ("spot_angle", f(o["spot_angle"])), ("spot_inner_angle", f(o["spot_inner_angle"])),
                     ("is_shadow_caster", i(o["shadow"])), ("cull_distance", f(o["cull_distance"])),
                     ("on_during_daytime", i(o["on_during_daytime"])), ("falloff_start", f(o["falloff_start"])),
                     ("volumetric_mode", i(o["volumetric_mode"])), ("volume_intensity", f(o["volume_intensity"])),
                     ("fade_in_duration", f(o["fade_in"])), ("fade_out_duration", f(o["fade_out"])),
                     ("duration", f(o["duration"])), ("near_cap", f(o["near_cap"])), ("priority", i(o["priority"])),
                     ("specular_multiplier", f(o["specular_multiplier"])),
                     ("has_distant_lod", i(1 if o.get("distant") in (True, "on") else 0)), ("enabled", i(1)),
                     ("name", ("jc3mod_light").encode())):
        n.set(H(key), val)
    n.set(0xB2B3447E, i(0))
    n.set(0x49C101EC, i(0))
    for k, v in (o.get("rtpc") or {}).items():
        set_value(n, k, v, "light rtpc")
    n.set(NAME_HASH, i(H("jc3mod_light") - (1 << 32) if H("jc3mod_light") >= 1 << 31 else H("jc3mod_light")))
    for w in light_checks(o):
        print("     warning: " + w)
    return n, o


# ---------------------------------------------------------------- O3 scenery: decal, AO volume, effect emitter, speaker
# kind -> (class, spec key naming the vanilla template, default key). The template is one vanilla node per key value
# (scenery_index.py: a top-level node with the fewest children, base game first); defaults = the most used vanilla values,
# except the effect (the most used, generic_fire_single_01, only plays on a destruction event).
SCENERY = {"decal": ("CStaticDecalObject", "texture", "models/jc_environments/shared/textures/concrete/concrete_04_d_dmg_dif.tga"),
           "ao_volume": ("CAOVolumeObject", "preset", "AOVolumeObject1"),
           "effect": ("CEffectPointEmitter", "effect", "effects/fire/generic_fire_sm_01.effc"),
           "speaker": ("CSpeaker", "sound", "speaker_light_buzz")}
# objectid-typed properties that hold global ids (sound aliases: 126 / 92 / 14 distinct values over 54,588 speakers and
# 934,920 emitters, none points at a node of its own location): kept by relink(keep=)
GLOBAL_IDS = (0xC9084562, H("sound_object"), H("sound_layer_alias"), H("alias"))
# spec key -> (property, kinds); absent = the template's value. Writer defaults (a standalone object has no parent and no
# events to switch it on): enabled 1, decal visible 1, effect play_on_enabled 1, speaker enable_with_parent 0
SCENERY_PROPS = {"enabled": ("enabled", None), "visible": ("visible", ("decal",)), "color": ("color", ("decal",)),
                 "diffuse_weight": ("diffuseweight", ("decal",)), "normal_weight": ("normalweight", ("decal",)),
                 "fade_begin": ("distance_fade_begin", ("decal",)), "fade_end": ("distance_fade_end", ("decal",)),
                 "falloff": ("falloff", ("ao_volume",)), "max_ao": ("max_ao", ("ao_volume",)),
                 "rain_occluder": ("RainOccluder", ("ao_volume",)),
                 "play": ("play_on_enabled", ("effect",)), "play_count": ("play_count", ("effect",)),
                 "retrigger_time": ("retrigger_time", ("effect",)),
                 "energy": ("energy", ("speaker",)), "one_shot": ("one_shot", ("speaker",)),
                 "fade_in_time": ("fade_in_time", ("speaker",)), "fade_out_time": ("fade_out_time", ("speaker",))}
SCENERY_FORCED = {"decal": {"enabled": 1, "visible": 1}, "ao_volume": {"enabled": 1}, "effect": {"enabled": 1, "play": 1},
                  "speaker": {"enabled": 1}}
DECAL_TEXTURES = ("diffuse_texture", "normal_texture", "B2AD8598", "973F74B6")    # string paths (.tga / .dds sources)
_SCN_ROOTS = {}


def scenery_template(store, kind, key):
    """(vanilla template node, its index entry) of a scenery kind's key value."""
    import scenery_index
    cls = SCENERY[kind][0]
    idx = scenery_index.load()[cls]
    k = ("%08X" % H(key)) if kind == "effect" else key
    if k not in idx:
        raise SystemExit("%s: %r is not a vanilla %s key (python tools/re/scenery_index.py show %s)" % (kind, key, cls, cls))
    t = idx[k]["t"]
    rk = (t["file"], t["ext"])
    if rk not in _SCN_ROOTS:
        data = store.read(t["file"] + t["ext"])[2]
        d = aaf_decompress(data)
        roots = [rtpc.parse(d)] if d[:4] == b"RTPC" else [rtpc.parse(d[o:o + s]) for n, o, s in sarc_entries(d)
                                                          if n.endswith(".blo") and o]
        _SCN_ROOTS[rk] = roots[0]
    a, b = (int(x, 16) for x in t["oid"].split(":"))
    for m, _ in rtpc.walk(_SCN_ROOTS[rk]):
        v = m.get(NODE_ID)
        if v and struct.unpack_from("<I", v)[0] == a and struct.unpack_from("<I", v, 4)[0] & 0xFFFF == b:
            return m, idx[k]
    raise LookupError((kind, key, t))


def compiled_texture(path):
    """Source texture path (.tga / .dds / .png) -> the compiled .ddsc the game loads (IntermediateToCompiledExtension)."""
    return re.sub(r"\.(tga|dds|png|psd)$", ".ddsc", path, flags=re.I)


_EFFECT_NAMES = {}
# FS: disk caches of what every build looked up again (build/cache/objects_place/): the effects/ name map (a long query over the
# asset DB) and the parsed vanilla .blo files the templates come from (rtpc.parse of whole location bundles). Keyed by the
# asset DB's size + mtime (the map) and by bundle hash + entry name + size (a parsed .blo). Delete the folder to rebuild them.


def _effect_names(store):
    """hash -> effects/ path, from the disk cache when the asset DB is unchanged."""
    st = os.stat(DB)
    key = "effect_names_%d_%d.pkl" % (st.st_size, int(st.st_mtime))
    names = _cache_load(key)
    if names is None:
        names = dict(store.con.execute("SELECT DISTINCT name_hash, name FROM bentry WHERE name LIKE 'effects/%'"))
        names.update(store.con.execute("SELECT hash, name FROM name WHERE name LIKE 'effects/%'"))
        _cache_save(key, names)
    return names


_CODE_KEY = []


def _code_key():
    """sha1 over the code that shapes a location's bytes (this file and the writers it uses) + the asset DB stamp."""
    if not _CODE_KEY:
        here = os.path.dirname(os.path.abspath(__file__))
        st = os.stat(DB)
        _CODE_KEY.append("%s %d %d" % (sources_key(os.path.join(here, f) for f in (
            "objects_place.py", "pfxc.py", "rtpc.py", "propfile.py", "asset_test.py", "asset_closure.py", "asset_bundles.py",
            "population_place.py", "terrain_gen_vanilla.py")), st.st_size, int(st.st_mtime)))     # SP: seat_npc (prop npc, population_place) writes rules into the location; LO: terrain_gen_vanilla = ground outside the project
    return _CODE_KEY[0]


def _saved_pick(lod, what, search):
    """What a template search picked (search(): a _scan_templates record or None), kept on disk per (.lod, what) while the code that decides and the
    asset DB are the same (one file each, overwritten): a build then loads only the chosen .blo. One sphere tank scanned 54 parsed .blo files per build."""
    name = "pick_%08x_%s.pkl" % (H(lod), hashlib.sha1(what.encode("utf-8")).hexdigest()[:16])
    c = _cache_load(name)
    if c is not None and c["code"] == _code_key():
        return c["pick"]
    pick = search()
    _cache_save(name, {"code": _code_key(), "pick": pick})
    return pick


def _file_sha1(path):
    if not path or not os.path.exists(path):
        return ""
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _blo_key(bh, name, size):
    return "blo_%08x_%s_%d.pkl" % (bh & 0xFFFFFFFF, hashlib.sha1(name.encode("utf-8", "replace")).hexdigest()[:16], size)


def _parsed_blo(bh, name, data):
    """rtpc.parse of a vanilla .blo (a template's location), from the disk cache when parsed before."""
    key = _blo_key(bh, name, len(data))
    root = _cache_load(key)
    if root is None:
        root = rtpc.parse(data)
        _cache_save(key, root)
    return root


def effect_closure(store, effc, seen=None):
    """An .effc and the files it references: the u32-aligned hashes in it that name a known effects/ file (textures, .trim,
    nested .effc: vanilla bundles carry them next to the .effc; generic_fire_sm_01 -> 2 textures + 2 .trim). Recursive."""
    if not _EFFECT_NAMES:
        _EFFECT_NAMES.update(_effect_names(store))
    out, visiting = ([], set()) if seen is None else seen
    if effc in visiting:
        return out
    visiting.add(effc)
    d = store.read(effc)[2]
    if d:
        for v in np.frombuffer(d[:len(d) // 4 * 4], "<u4"):
            nm_ = _EFFECT_NAMES.get(int(v))
            if nm_ and nm_ not in out and nm_ != effc:
                if nm_.endswith(".effc"):
                    effect_closure(store, nm_, (out, visiting))       # nested effects before the one using them
                elif nm_.rsplit(".", 1)[1] in ("ddsc", "trim"):
                    out.append(nm_)
    out.append(effc)
    return out


TUNE_RX = re.compile(r"\.[a-z_]*tune$")      # .etune, .ftune, .wtune ... (docs/asset-pipeline.md file types)


def tune_files(store, nodes, classes=None):
    """[(path, bytes)] of the compiled tune files the nodes name by string property (`.etune` / `.ftune` -> `...c`): a CForcePulse's
    explosion settings (barrel_explosion.ftune), a CRigidObject's effect settings (rigid_object_effect_settings_*.etune). The
    engine reads them through the location's resource cache = the entries of its bundle: without the file the handle stays null
    (a barrel's CForcePulse::Explode read through it and crashed the game on the first explosion; g-barrels). Vanilla bundles
    embed them (45x23.nl: 3 .etunec + 2 .ftunec after the .pfxc files). `classes`: only nodes of these classes (b"CForcePulse"),
    default all."""
    out = {}
    for top in nodes:
        for m, _ in rtpc.walk(top):
            if classes and m.get(CLASS) not in classes:
                continue
            for h, t, v in m.props:
                if t == 3 and h not in (NAME, CLASS):
                    s = v.split(b"\0")[0].decode("latin-1")
                    if TUNE_RX.search(s) and s + "c" not in out:
                        d = store.read(s + "c")[2]
                        if d:
                            out[s + "c"] = d
    return list(out.items())


def make_scenery(store, ob, pos):
    """O3 scenery object from an objects.json entry {"kind": decal | ao_volume | effect | speaker, <key>, "size", props}
    -> (node, world matrix (float64, rows scaled by size), files the bundle needs, description)."""
    kind = ob["kind"]
    cls, keyname, default = SCENERY[kind]
    key = ob.get(keyname) or default
    tpl, entry = scenery_template(store, kind, key)
    n = copy_node(tpl)
    T = np.frombuffer(tpl.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)
    tsize = np.linalg.norm(T[:3, :3], axis=1)
    size = np.array([float(v) for v in ob["size"]]) if ob.get("size") is not None else tsize
    if len(size) != 3 or not (size > 0).all():
        raise SystemExit("%s: size %r: three values > 0" % (kind, ob.get("size")))
    M = ob_matrix(pos, ob).astype(np.float64)
    M[:3, :3] = M[:3, :3] * size[:, None]
    n.set(WORLD, M.astype("<f4").tobytes())
    vals = dict(SCENERY_FORCED[kind])
    vals.update({k: ob[k] for k in SCENERY_PROPS if ob.get(k) is not None})
    for k, v in vals.items():
        prop, kinds = SCENERY_PROPS[k]
        if kinds and kind not in kinds:
            raise SystemExit("%s: '%s' is not a %s setting" % (kind, k, kind))
        if isinstance(v, bool):
            v = int(v)
        set_value(n, prop, v, "%s %s" % (kind, key))
    if kind == "speaker" and n.get(H("enable_with_parent")) is not None:
        set_value(n, "enable_with_parent", 0, kind)                # a standalone speaker has no parent to follow
    for k, v in (ob.get("rtpc") or {}).items():
        set_value(n, k, v, "%s rtpc" % kind)
    files = []
    if kind == "decal":
        for p in DECAL_TEXTURES:
            h = int(p, 16) if re.fullmatch(r"[0-9A-F]{8}", p) else H(p)
            v = n.get(h)
            if v:
                src = v.split(b"\0")[0].decode("latin-1")
                if src:
                    files.append(compiled_texture(src))
    for m, _ in rtpc.walk(n):
        eff = m.get(EFFECT) if m.get(CLASS) == b"CEffectPointEmitter" else None
        if eff and i32(eff) not in (0, -1):
            ename = name_of(store, i32(eff) & 0xFFFFFFFF)
            if ename:
                files += [f for f in effect_closure(store, ename) if f not in files]
    desc = "%s %s (template %s, %d vanilla), size %s" % (cls, key, entry["t"]["file"].rsplit("/", 1)[1], entry["n"],
                                                        np.round(size, 2).tolist())
    return n, M, files, desc


_USES, _BLO = {}, {}


def _placed(lod):
    """False only when the model catalogue (tools/editor/model_catalog.py `n`) says vanilla places the model nowhere: 11,800 of the 14,900
    models, whose bundles then need no reading. True without a catalogue: the search finds the same, only later."""
    if not _USES:
        p = os.path.join(WS, "build", "cache", "model_catalog.json")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                _USES.update((e["v"], e["n"]) for e in json.load(f)["kinds"]["models"])
        _USES.setdefault("", 1)
    return _USES.get(lod, 1) > 0


def _blo_bundles(store):
    """The bundles that hold a .blo at all (half of a model's smallest ones are editor entities without one)."""
    if id(store.con) not in _BLO:
        _BLO[id(store.con)] = {r[0] for r in store.con.execute("SELECT DISTINCT bundle FROM bentry WHERE name LIKE '%.blo' AND offset != 0")}
    return _BLO[id(store.con)]


def _template_plan(store, lod, limit):
    """[(bundle hash, bundle name, blo name, blo size)] of the .blo files that hold CRigidObjects of the .lod (FS: cached per
    .lod, so a later build reads only those parsed .blo files and decompresses no bundle). They come from the `limit` smallest bundles
    with the model; when none of those places it, from the first `limit` further ones that do (2026-12-29: the smallest bundles of
    sandbags_hesco_01 are editor entities without a .blo, so 4,005 vanilla copies were never found; 99 models were like that)."""
    key = "tpl_%08x_%d.pkl" % (H(lod), limit)
    plan = _cache_load(key)
    if plan:
        return plan
    raw = u32b(H(lod))                                     # the filename property's bytes: a .blo without them needs no parsing

    def places(bh):
        d = store._bundle(bh)
        out = []
        for name, o, s in sarc_entries(d):
            if name.endswith(".blo") and o and raw in d[o:o + s] and any(True for _ in rigid_objects(_parsed_blo(bh, name, d[o:o + s]), H(lod))):
                bname = store.con.execute("SELECT name FROM name WHERE hash = ?", (bh,)).fetchone()
                out.append((bh, bname[0] if bname else "%08x" % bh, name, s))
        return out
    bundles = bundles_with(store, lod)
    if plan is None:
        plan = [p for bh in bundles[:limit] for p in places(bh)]
        _cache_save(key, plan)
    if not plan:
        far = "tplfar_%08x_%d.pkl" % (H(lod), limit)
        plan = _cache_load(far)
        if plan is None:
            plan, held = [], 0
            for bh in bundles[limit:] if _placed(lod) else []:
                got = places(bh) if bh in _blo_bundles(store) else []
                plan, held = plan + got, held + bool(got)
                if held == limit:
                    break
            _cache_save(far, plan)
    return plan


MISSION_RX = re.compile(r"/missions?/|destruction_frenzies|_logic|_combat|scrapyard|pickups|/rom/|chaos|escort|_main\.blo|"
                        r"boss_base|pit_mine|_leadup")


def template_tier(blo):
    """0 = a plain base-game props/world-location .blo, 1 = any other base-game .blo that is not mission content, 2 = DLC
    props, 3 = mission / destruction-frenzy / combat / pickup logic. A placed prop copies the nodes round its template: a
    barrel from df_r1_radar_01_logic.blo came with that mission's timers and damage controllers (tb_race crash hunt)."""
    if MISSION_RX.search(blo):
        return 3
    if blo.startswith("dlc/"):
        return 2
    return 0 if ("_props" in blo or "world_locations" in blo) else 1


def find_templates(store, lod, limit=6, plain=False):
    """[(bundle name, blo name, node)] for vanilla CRigidObjects whose filename is the .lod's hash; base-game bundles
    first, then the simplest object (fewest sub-objects outside KEEP_CHILDREN).
    plain=True (best_template, "with": "prefab" / "group"): plain (non-mission) .blo files first (template_tier), base-game
    before DLC, then the simplest object; the `limit` smallest bundles are read first and the search widens to PLAIN_LIMIT
    when they hold only mission content. plain=False is the v1 order (the frozen island's hand-written props rely on it)."""
    out = []
    for lim in ((limit, max(limit, PLAIN_LIMIT)) if plain else (limit,)):
        out = []
        for bh, bname, name, size in _template_plan(store, lod, lim):
            root = _template_root(store, bh, name, size)
            for n in rigid_objects(root, H(lod)):
                out.append((bname, name, n))
                ROOTS[id(n)] = root
        if not out or any(template_tier(t[1]) < 3 for t in out):
            break
    tier = (lambda t: template_tier(t[1])) if plain else (lambda t: t[1].startswith("dlc/"))
    out.sort(key=lambda t: (tier(t), sum(c.get(CLASS) not in KEEP_CHILDREN for c in t[2].children)))
    return out


PLAIN_LIMIT = 60
_BEST = {}


def _best_plain(store, lod, kind):
    """best_template for "group" / "prefab" / "population": the plain (template_tier) .blo first, base-game before DLC, the smallest
    prefab (kind "group": group_nodes, else prefab_nodes); the first 6 bundles are read first and the search widens to PLAIN_LIMIT
    when they hold only mission content. One parsed .blo at a time (_scan_templates)."""
    size = lambda n: len(group_nodes(n) if kind == "group" else prefab_nodes(n)) or 10 ** 6
    for lim in (6, max(6, PLAIN_LIMIT)):
        plan, recs = _scan_templates(store, lod, lim, size)
        if not recs or any(template_tier(r[1]) < 3 for r in recs):
            break
    if not recs:
        return None
    recs.sort(key=lambda r: (template_tier(r[1]), r[4]))
    pool = [r for r in recs if template_tier(r[1]) == template_tier(recs[0][1])][:80]
    pick = min(pool, key=lambda r: r[5]) if min(r[5] for r in pool) < 10 ** 6 else recs[0]
    return _reload_template(store, lod, plan, pick)


def best_template(store, lod, with_=()):
    """(bundle name, blo name, node) of the template a placed prop copies: the first of find_templates, but for "with": "prefab" /
    "group" the plain (template_tier) one whose prefab is the smallest (one barrel with its 5 debris pieces, not the 25-node
    pile of three barrels that happen to stand together); any other `with` keeps the v1 choice. Cached per (.lod, with)."""
    key = (H(lod), with_ if isinstance(with_, str) else "")
    if key in _BEST:
        return _BEST[key]
    if key[1] in ("group", "prefab", "population"):
        _BEST[key] = _best_plain(store, lod, key[1])
    else:
        ts = find_templates(store, lod)
        _BEST[key] = ts[0] if ts else None
    return _BEST[key]


def name_of(store, h):
    """Path for a hash: bundle inner names, then the name table, then the hash dictionary."""
    r = store.con.execute("SELECT name FROM bentry WHERE name_hash = ? LIMIT 1", (h,)).fetchone() or         store.con.execute("SELECT name FROM name WHERE hash = ?", (h,)).fetchone()
    return r[0] if r else rtpc.names().get(h)


def find(argv):
    st = Store(DB)
    nm = rtpc.names()
    for lod in argv:
        ts = find_templates(st, lod)
        print(f"{lod}: {len(ts)} CRigidObjects")
        for b, blo, n in ts[:3]:
            col = n.get(COLLISION)
            print(f"  {b} {blo}: collision {nm.get(i32(col) & 0xFFFFFFFF, '?') if col else None} "
                  f"children {[c.get(CLASS).decode() for c in n.children]}")


# ---------------------------------------------------------------- building
def yaw_matrix(pos, yaw_deg):
    """Row-vector world matrix (rows = basis, row 3 = translation). yaw about +Y, +90 turns +X to -Z (seen from above
    counter-clockwise; world -Z = north), the same convention as location_clone.placement."""
    a = math.radians(yaw_deg)
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, -s, 0], [0, 1, 0, 0], [s, 0, c, 0], [pos[0], pos[1], pos[2], 1]], np.float32)


def euler_rot(yaw_deg, pitch_deg=0.0, roll_deg=0.0):
    """3x3 row-vector rotation of the project's Euler angles (jc3proj.rot_matrix): R = Rx(roll) Rz(pitch) Ry(yaw), all
    right-handed; yaw about +Y (+90 turns +X to -Z), pitch about the local Z (+ raises local +X), roll about the local X."""
    y, p, r = (math.radians(v) for v in (yaw_deg, pitch_deg, roll_deg))
    Ry = np.array([[math.cos(y), 0, -math.sin(y)], [0, 1, 0], [math.sin(y), 0, math.cos(y)]])
    Rz = np.array([[math.cos(p), math.sin(p), 0], [-math.sin(p), math.cos(p), 0], [0, 0, 1]])
    Rx = np.array([[1, 0, 0], [0, math.cos(r), math.sin(r)], [0, -math.sin(r), math.cos(r)]])
    return Rx @ Rz @ Ry


def ob_matrix(pos, ob):
    """World matrix of a spec object: yaw_matrix when it has no "pitch"/"roll" (the bytes of every yaw-only build), else
    the full rotation (P1: vanilla tilts a third of its rigid objects)."""
    if not (ob.get("pitch") or ob.get("roll")):
        return yaw_matrix(pos, ob.get("yaw", 0.0))
    m = np.eye(4)
    m[:3, :3] = euler_rot(ob.get("yaw", 0.0), ob.get("pitch", 0.0), ob.get("roll", 0.0))
    m[3, :3] = pos
    return m.astype(np.float32)


def footprint(lo, hi, M, yaw_deg):
    """Navmesh cutout rectangle of a model box (lo, hi) under world matrix M, in the heading frame (yaw): centre x, z and
    length / width = the extent of the 8 projected corners along the heading's X and Z."""
    corners = np.array([[x, y, z, 1] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])]) @ M
    a = math.radians(yaw_deg)
    ux, uz = np.array([math.cos(a), -math.sin(a)]), np.array([math.sin(a), math.cos(a)])     # heading X, Z in world xz
    xz = corners[:, [0, 2]]
    u, v = xz @ ux, xz @ uz
    cu, cv = (u.min() + u.max()) / 2, (v.min() + v.max()) / 2
    c = cu * ux + cv * uz
    return float(c[0]), float(c[1]), float(u.max() - u.min()), float(v.max() - v.min())


def strip_template(n):
    """Copy of a CRigidObject node with only the KEEP_CHILDREN sub-objects (no SDCRef damage-controller links, cover
    points, context actions...) and every event list emptied (no links to event targets of the source location)."""
    keep = lambda k: n.get(CLASS) != b"CRigidObject" or k.get(CLASS) in KEEP_CHILDREN
    return rtpc.Node(n.name, [(h, t, (b"\0" * 4 if t == 14 else v)) for h, t, v in n.props],
                     [strip_template(k) for k in n.children if keep(k)])


def set_ids(n, ent, tag):
    """Vanilla id rules: _entity_object_id shared with sub-objects, new per-node id (keeps the source's second word)."""
    k = 0
    for m, _ in rtpc.walk(n):
        if m.get(ENTITY_ID) is not None:
            m.set(ENTITY_ID, struct.pack("<II", ent, struct.unpack("<II", m.get(ENTITY_ID))[1]))
        if m.get(NODE_ID) is not None:
            m.set(NODE_ID, struct.pack("<II", H("%s node %d" % (tag, k)), struct.unpack("<II", m.get(NODE_ID))[1]))
            k += 1


# ---------------------------------------------------------------- prop physics / flags (R9 P3-P7)
RIGID_TYPES = {"fixed": 1, "keyframed": 2, "dynamic": 3}                  # CRigidObject::RigidObject_Type (STATIC 0 is unused)
GRAPPLING = {"normal": 0, "reel_in": 1, "ungrappable": 2}                 # CPhysicsGameObject::EGrapplingMode
PROP_FLAGS = ("cast_shadows", "collision_enabled", "visible", "debris", "clip", "dynamic_pathfinding", "is_chaos_object",
              "force_daytime_emissive", "force_activate_on_spawn")        # CRigidObject int flags
PROP_PHYSICS = ("mass", "mass_category", "override_mass", "gravity", "buoyancy", "drag_coefficient", "linear_damping",
                "angular_damping", "center_of_mass", "despawn_pool", "solver_stabilization")      # SPhysicsParams
PROP_DAMAGE = ("health", "invulnerable")                                  # CDamageController
# Named presets = spec keys under a prop's own keys (an explicit key wins). The numbers are the most frequent vanilla values
# (schema/vanilla/SPhysicsParams.json: mass 10/5/100/30, gravity 0, buoyancy 2.5, drag 1.0, damping 0.1, despawn_pool -1/0).
PROP_PRESETS = {
    "fixed": {"type": "fixed", "collision_enabled": 1},
    "keyframed": {"type": "keyframed", "collision_enabled": 1},
    "dynamic": {"type": "dynamic", "collision_enabled": 1, "override_mass": 1, "mass": 30.0, "mass_category": -1,
                "gravity": 0.0, "buoyancy": 2.5, "drag_coefficient": 1.0, "linear_damping": 0.1, "angular_damping": 0.1,
                "solver_stabilization": 1, "despawn_pool": -1},
    "decoration": {"type": "fixed", "collision_enabled": 0, "dynamic_pathfinding": 0},      # walk-through, no navmesh cut
    "debris": {"type": "dynamic", "collision_enabled": 1, "debris": 1, "override_mass": 1, "mass": 5.0, "mass_category": -1,
               "gravity": 0.0, "buoyancy": 2.5, "drag_coefficient": 1.0, "linear_damping": 0.1, "angular_damping": 0.1,
               "solver_stabilization": 1, "despawn_pool": 0},
}
PART_KEYS = ("part_despawn_pool", "part_collision_enabled", "part_type", "part_drop", "part_master_off", "id_salt")     # the prefab's OTHER parts (barrel debris ...)
PROP_KEYS = (("type", "grappling_mode", "preset", "rtpc", "physics_rtpc") + PART_KEYS + PROP_FLAGS + PROP_PHYSICS + PROP_DAMAGE)
PART_DROP = {"debris": b"CRigidObject", "controllers": b"CDamageController", "timers": b"CTimeTrigger", "entity": b"CEntityObject",
             "constraints": b"CConstraint"}       # part_drop words: classes of the prefab's other nodes left out (tb_barrels fixtures)


def drop_parts(gset, spec):
    """`gset` ([(node, rel)]: the prefab's other nodes) without the classes the prop's "part_drop" names (comma list of PART_DROP
    words or class names). The placed prop itself is never dropped; a dropped CDamageController also removes the SDCRef that
    pointed at it (relink)."""
    words = [w.strip() for w in str(spec or "").split(",") if w.strip()]
    if not words:
        return gset
    names = {w[5:].encode() for w in words if w.startswith("name:")}      # "name:damage_impact": nodes of that name
    cls = {PART_DROP.get(w, w.encode()) for w in words if not w.startswith("name:")}
    return [(n, rel) for n, rel in gset if n.get(CLASS) not in cls and n.get(NAME) not in names]


def prop_settings(ob):
    """The physics / flag settings of a spec object: its preset's values, then its own keys on top."""
    pre = ob.get("preset")
    if pre not in (None, "default") and pre not in PROP_PRESETS:
        raise SystemExit("prop preset %r: one of %s" % (pre, ", ".join(sorted(PROP_PRESETS))))
    out = dict(PROP_PRESETS.get(pre, {}))
    out.update({k: ob[k] for k in PROP_KEYS if k in ob and ob[k] is not None and k not in ("preset", "rtpc", "physics_rtpc")})
    return out


def apply_prop_settings(top, parts, st):
    """Set the physics / flag properties on the placed prop `top` (CRigidObject; its SPhysicsParams child) and on the
    CDamageController nodes of its prefab (`parts`). Absent keys keep the template's value."""
    w = []
    for k in ("type", "grappling_mode") + PROP_FLAGS:
        if k in st:
            v = st[k]
            tab = RIGID_TYPES if k == "type" else GRAPPLING if k == "grappling_mode" else None
            set_value(top, k, tab[v] if tab and v in tab else int(bool(v)) if tab is None else v, "prop " + k)
    phys = [k for k in PROP_PHYSICS if k in st]
    sp = next((c for c in top.children if c.get(CLASS) == b"SPhysicsParams"), None)
    if (phys or st.get("physics_rtpc")) and sp is None:
        w.append("no SPhysicsParams sub-object (children: minimal?): physics settings ignored")
    elif sp is not None:
        for k in phys:
            set_value(sp, k, st[k], "prop " + k)
        for k, v in (st.get("physics_rtpc") or {}).items():
            set_value(sp, k, v, "prop physics_rtpc")
    for k, v in (st.get("rtpc") or {}).items():
        set_value(top, k, v, "prop rtpc")
    for pn in parts:
        if pn is top or pn.get(CLASS) != b"CRigidObject":
            continue
        # the prefab's other rigid parts (a barrel's hidden debris: dynamic, collision on, despawn_pool 0). Ruled out as the crash
        # of 100+ prefab barrels: the despawn pool's 128-entry ring (K / J). part_collision_enabled / part_type: tb_barrels fixtures
        if "part_despawn_pool" in st:
            psp = next((c for c in pn.children if c.get(CLASS) == b"SPhysicsParams"), None)
            if psp is not None:
                set_value(psp, "despawn_pool", st["part_despawn_pool"], "prefab part despawn_pool")
        if "part_collision_enabled" in st:
            set_value(pn, "collision_enabled", int(bool(st["part_collision_enabled"])), "prefab part collision_enabled")
        if "part_type" in st:
            if st["part_type"] not in RIGID_TYPES:
                raise SystemExit("part_type %r: one of %s" % (st["part_type"], ", ".join(RIGID_TYPES)))
            set_value(pn, "type", RIGID_TYPES[st["part_type"]], "prefab part type")
    dcs = [p for p in parts if p.get(CLASS) == b"CDamageController"]
    if st.get("part_master_off"):
        # diagnostic: the damage controllers of the prefab have no master object (no contact-impulse subscription of the master body)
        for dc in dcs:
            for m, _ in rtpc.walk(dc):
                if m.get(CLASS) == b"CDamageController" and m.get(H("master_object")) is not None:
                    m.set(H("master_object"), bytes(8))
    for k in PROP_DAMAGE:
        if k in st:
            if not dcs:
                w.append("%s: the prefab has no CDamageController (children: minimal?)" % k)
            for dc in dcs:
                set_value(dc, k, st[k], "prop " + k)
    return w


# ---------------------------------------------------------------- G4 chaos objects (docs/research/G4_settlements.md §2.1 step 4)
DO_REWARD, ON_DESTROY = 0x3B4DDEF0, 0x138B2A05          # CChaosReward do_reward (receive list), CDamageController on_destroy
REWARD_SOURCE = "locations/region_01/military/cima_gallo/centcom/cima_gallo_centcom_tower_pristine.blo"
CHAOS_KEYS = ("type", "amount", "required")


def pairs_of(v):
    return [v[4 + 8 * i:12 + 8 * i] for i in range(struct.unpack_from("<I", v)[0])] if v else []


def vanilla_reward(tpl, parts):
    """(node, rel) of the vanilla CChaosReward of the template's .blo that listens to the prefab (its do_reward pair is also in
    the prefab's own event slots: the damage controller's on_destroy), the nearest one; None if there is none."""
    toks = set()
    for pn, _, _ in parts:
        toks |= node_ids(pn)[2]
    wm = lambda n: np.frombuffer(n.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)
    W = wm(tpl)
    cands = [n for n in ROOTS[id(tpl)].children if n.get(CLASS) == b"CChaosReward" and n.get(WORLD) is not None
             and toks & set(pairs_of(n.get(DO_REWARD)))]
    if not cands:
        return None
    n = min(cands, key=lambda n: np.linalg.norm(wm(n)[3, :3] - W[3, :3]))
    return n, wm(n) @ np.linalg.inv(W)


def reward_source(store):
    """A vanilla CChaosReward with its object links and event lists cleared (the base of a reward written from scratch)."""
    d = store._bundle(bundles_with(store, REWARD_SOURCE)[0])
    for name, o, s in sarc_entries(d):
        if name == REWARD_SOURCE:
            src = next(n for n in rtpc.parse(d[o:o + s]).children if n.get(CLASS) == b"CChaosReward")
            return rtpc.Node(src.name, [(h, t, b"\0" * 4 if t == 14 else bytes(8) if t == 13 and h not in (NODE_ID, ENTITY_ID) else v)
                                        for h, t, v in src.props], [])
    raise LookupError(REWARD_SOURCE)


class NotChaos(Exception):
    """add_chaos: why this prop can count for no settlement."""


def add_chaos(st, ob, tpl, parts, M, lod, tag, minimal, generic):
    """"chaos": {"type": EChaosType name, "amount": points, "required": bool}: the prop's vanilla prefab comes with its own
    CChaosReward (the do_reward channel already matches the last damage stage's on_destroy; relink gives it a fresh channel);
    a prop without a vanilla one gets a CChaosReward from reward_source() and one fresh pair put into both the last
    CDamageController.on_destroy and the reward's do_reward. A prop that can never be destroyed (no vanilla prefab, no CDamageController)
    raises NotChaos: it is placed as a plain prop, with a warning (user, 2026-12-29: one such object stopped a whole build).
    Appends the reward to `parts` and returns it (type / amount / required / string_id / icon set; the engine reads none of
    them, the ChaosInfo record settlement_place writes does)."""
    import chaos_types
    cfg = ob["chaos"]
    bad = sorted(set(cfg) - set(CHAOS_KEYS))
    if bad:
        raise SystemExit("%s: chaos keys %s: one of %s" % (lod, bad, CHAOS_KEYS))
    try:
        idx, text, sid, pts = chaos_types.chaos_entry(cfg.get("type", "FUEL_TANK"))
    except ValueError as e:
        raise SystemExit("%s: %s" % (lod, e))
    if minimal or generic:
        raise NotChaos("its copy keeps no parts ('children': 'minimal')" if minimal else "the game places this model nowhere as an object of its own")
    if not any(pn.get(CLASS) == b"CDamageController" for pn, _, _ in parts):
        for gn, rel in own_damage_controllers(tpl):
            parts.append((copy_node(gn), None, (rel @ M.astype(np.float64)).astype(np.float32)))
    dcs = [pn for pn, _, _ in parts if pn.get(CLASS) == b"CDamageController"]
    if not dcs:
        raise NotChaos("no copy of this model in the game can be destroyed")
    own = [x for x in parts if x[0].get(CLASS) == b"CChaosReward"]          # the glued prefab may already carry its reward
    got = None if own else vanilla_reward(tpl, parts)
    if own:
        rn = own[0][0]
        parts[:] = [x for x in parts if x[0].get(CLASS) != b"CChaosReward" or x is own[0]]      # a second one would count twice
    elif got:
        rn, rel = copy_node(got[0]), got[1]
        PM = (rel @ M.astype(np.float64)).astype(np.float32)
    else:
        rn, PM = copy_node(reward_source(st)), M
        pair = struct.pack("<II", H("g4 chaos pair " + tag), H("g4 chaos pair b " + tag) & 0xFFFF)
        on_destroy = next(((i, v) for i, (h, t, v) in enumerate(dcs[-1].props) if h == ON_DESTROY and t == 14), None)
        if on_destroy is None:
            raise NotChaos("nothing in the game hears when this model is destroyed")
        dcs[-1].props[on_destroy[0]] = (ON_DESTROY, 14, struct.pack("<I", len(pairs_of(on_destroy[1])) + 1)
                                        + b"".join(pairs_of(on_destroy[1])) + pair)
        rn.set(DO_REWARD, struct.pack("<I", 1) + pair)
    for k, t, v in (("type", 3, text.encode("latin-1")), ("string_id", 3, sid.encode("latin-1")),
                    ("chaos", 1, struct.pack("<i", int(cfg.get("amount", pts)))),
                    ("required", 1, struct.pack("<i", int(bool(cfg.get("required", True))))), ("icon", 1, struct.pack("<i", idx))):
        h = H(k)
        rn.props = [p for p in rn.props if p[0] != h] + [(h, t, v)]
    rn.props.sort(key=lambda p: p[0])
    if not own:
        parts.append((rn, None, PM))
    return rn


def chaos_record(rn, ob, pos, loc, i, lod):
    """The sidecar row of a placed chaos reward (after relink): its object id, what settlement_place needs for the ChaosInfo."""
    pack = lambda v: ((struct.unpack("<I", v[:4])[0] & 0xFFFF) << 48) | ((struct.unpack("<I", v[:4])[0] >> 16) << 32) | \
        ((struct.unpack("<I", v[4:])[0] & 0xFFFF) << 16)
    a, b = struct.unpack("<II", rn.get(NODE_ID))
    lights = [pack(rn.get(H("light%d" % j))) for j in range(20)
              if rn.get(H("light%d" % j)) is not None and rn.get(H("light%d" % j)) != bytes(8)]
    cfg = ob["chaos"]
    return {"id": "%08X:%d" % (a, b), "record_id": pack(rn.get(NODE_ID)), "pos": [round(float(v), 3) for v in pos],
            "type": i32(rn.get(H("icon"))), "type_name": cfg.get("type", "FUEL_TANK"), "name": rn.get(H("type")).decode("latin-1"),
            "string_id": rn.get(H("string_id")).decode("latin-1"), "amount": i32(rn.get(H("chaos"))),
            "required": i32(rn.get(H("required"))), "lights": lights, "location": loc, "index": i, "asset": lod}


def lod_closure(store, lod, col, gen=None):
    """[(path, bytes, where)] in vanilla dependency order: textures, meshes, .lod, collision. `gen`: generated files
    (path -> bytes, embedded), looked up before the archives."""
    gen = gen or {}
    _read = store.read
    store = type("S", (), {"read": staticmethod(lambda p: ("generated", {}, gen[p]) if p in gen else _read(p))})
    tex, rbms = [], []
    _, _, ld = store.read(lod)
    assert ld, lod
    for line in ld.decode("latin-1").splitlines():
        line = line.strip()
        if line.endswith(".rbm") and line not in rbms:
            rbms.append(line)
    files = {}
    for r in rbms:
        where, _, d = store.read(r)
        assert d, (r, where)
        files[r] = (d, where)
        for t in TEX_RX.findall(d):
            t = t.decode("latin-1")
            t = t[:t.rfind(".")] + ".ddsc"
            if t not in tex:
                tex.append(t)
    out = []
    for t in tex:
        where, _, d = store.read(t)
        if d is None:
            print(f"    texture {t}: {where} (skipped)")
            continue
        out.append((t, d, where))
    out += [(r, *files[r]) for r in rbms]
    out.append((lod, ld, store.read(lod)[0]))
    if col:
        where, _, d = store.read(col)
        assert d, (col, where)
        out.append((col, d, where))
    return out


HULL_TEMPLATE = "models/jc_environments/structures/industrial/cargo_container_a/cargo_container_a_full_col.pfxc"
COMPOUND_TEMPLATE = ("models/jc_environments/structures/rural/elements/electrical_addons/"
                     "electrical_addons_conduit_box_02_col.pfxc")


def vanilla_collision(store, lod, location):
    """A model's vanilla static collision as a standalone _col.pfxc (docs/asset-pipeline.md 6d "Vanilla collision"):
    the location's .pfic names the piece "<model>_col.pfxc" (no such file exists); the matching .pfs instance's shape
    (for buildings a nested hknpStaticCompoundShape of convex polytopes, in model space: instance transform = MDIC
    transform - origin) is copied byte for byte into a vanilla compound _col.pfxc (pfxc.compound_file) with the .pfs
    body's material and quality. Returns (bytes, info)."""
    import hkpackfile
    import pfxc
    from location_clone import Location
    L = Location(store, location)
    _, _, pc, pfs = L.statics()
    want = lod[:-4] + "_col.pfxc"
    hits = [i for i, e in enumerate(pc["ents"]) if e[1] == want]
    assert hits, f"{location}: no .pfic piece {want}"
    pk = bytes(pfs.d[pfs.pk:])
    pf = hkpackfile.Packfile(pk)
    inst0 = pfs.inst - pfs.pk - pf.base
    shapes = {pf.ptr[inst0 + 128 * i + 0x50] for i in hits}
    assert len(shapes) == 1, (want, "pieces with different shapes", len(shapes))
    sh = shapes.pop()
    block = pfxc.shape_block(pk, sh)
    _, cinfo = pfxc.body_shape(pf)
    out = pfxc.compound_file(store.read(COMPOUND_TEMPLATE)[2], block,
                             ("Maya 2014", location + ".pfs", lod.rsplit("/", 1)[1][:-4] + "_COL"), "rule",
                             pfxc.material(pk)[1], pf.d[pf.base + cinfo + 0x10])
    cls = dict(pf.objs)
    kids = [n for _, n in block[3]].count("hknpConvexPolytopeShape")
    return out, {"pieces": len(hits), "shape": cls[sh], "convex": kids, "bytes": len(block[0])}


LOD_FACTOR_RANGE = (0.05, 64.0)     # accepted .lod factors; vanilla's are 1-8 (O6_distant_lod.md 2.2)


def lod_factor_text(lines, factor):
    """The lines of a .lod with the LOD factor (its last line; LOD switches and the far-clip distance are x factor,
    O6_distant_lod.md 2.1) replaced by `factor`."""
    f = float(factor)
    if not f > 0:   # UF-1: LOD_FACTOR_RANGE is the usual range, the editor warns past it
        raise SystemExit("lod_factor %g: above 0" % f)
    try:
        float(lines[-1])
    except ValueError:
        raise SystemExit("a .lod without a factor line (last line %r)" % lines[-1])
    return lines[:-1] + [repr(f)]


def lod_variant(store, lod, factor, gen, gen_box=None):
    """O6c: the model `lod` with another LOD factor as a new .lod `<stem>_lf<F>.lod` listing the same meshes (W3: a changed
    factor is a new path, the engine keeps the first copy of a path). Written into `gen`; the bundle order rule puts it after
    its .rbm files. Returns the path, or `lod` itself when it already has that factor."""
    lines = (gen[lod] if lod in gen else store.read(lod)[2]).decode("latin-1").splitlines()
    out = lod_factor_text(lines, factor)
    if float(lines[-1]) == float(factor):
        return lod
    path = "%s_lf%s.lod" % (lod[:-4], ("%g" % float(factor)).replace(".", "p"))
    gen[path] = "\r\n".join(out).encode("latin-1") + b"\r\n"
    if gen_box is not None:
        gen_box[path] = gen_box[lod] if lod in gen_box else model_box(store, lod)
    return path


def new_model(store, lod, path, k, gen, gen_box, factor=None):
    """A scaled copy of a vanilla model at a new path (asset-pipeline T7): its GeneralMK3 LOD meshes with the block scale and
    bounding box x k (asset_test.scale_rbm), a new .lod listing them (same LOD factor line, or `factor` (O6c)). Returns the
    new .lod path. k may be per axis [kx, ky, kz] (scale_rbm). A path already generated in `gen` is reused."""
    import rbm
    from asset_test import scale_rbm
    if path + ".lod" in gen:
        return path + ".lod"
    lines = store.read(lod)[2].decode("latin-1").splitlines()
    if factor is not None:
        lines = lod_factor_text(lines, factor)
    out, done = [], {}
    for ln in lines:
        t = ln.strip()
        if t.endswith(".rbm"):
            if t not in done:
                done[t] = "%s_lod%d.rbm" % (path, len(done) + 1)
                gen[done[t]] = scale_rbm(rbm, store.read(t)[2], k)
            out.append(done[t])
        else:
            out.append(ln)
    gen[path + ".lod"] = "\r\n".join(out).encode("latin-1") + b"\r\n"
    lo, hi = model_box(store, lod)
    gen_box[path + ".lod"] = (lo * np.asarray(k, np.float64), hi * np.asarray(k, np.float64))
    return path + ".lod"


def scalable(store, lod):
    """True when the vanilla model `lod` can be scaled by an entity's `scale` (every LOD mesh GeneralMK3-only, asset_test.mk3_only): the in-game
    scatter brush only gives such a model a random size (the build refuses the others)."""
    import rbm
    from asset_test import mk3_only
    data = store.read(lod)[2]
    if not data:
        return False                                      # not a model of the store
    meshes = [ln.strip() for ln in data.decode("latin-1").splitlines() if ln.strip().endswith(".rbm")]
    return bool(meshes) and all(mk3_only(rbm, store.read(t)[2]) for t in meshes)   # (a store / parse error is NOT "not scalable": it propagates)


# ---------------------------------------------------------------- entity scale (gz-scale-build)
SCALE_RANGE = (0.01, 100.0)          # accepted factors per axis
SCALED_DIR = "models/jc3mod/scaled/"


def scale_vec(ob):
    """The [sx, sy, sz] of a spec object's "scale" (a number or three numbers, rounded to 1e-3), or None when absent or 1 on
    every axis (such an object is built exactly as before)."""
    v = ob.get("scale")
    if v is None:
        return None
    try:
        k = [v] * 3 if isinstance(v, (int, float)) and not isinstance(v, bool) else list(v)
        k = [round(float(x), 3) for x in k]
    except (TypeError, ValueError):
        k = []
    if len(k) != 3 or not all(x > 0 for x in k):   # UF-1: SCALE_RANGE is the usual range, the editor warns past it
        raise SystemExit("scale %r: a number or [x, y, z], each above 0" % (v,))
    return None if k == [1.0, 1.0, 1.0] else k


def scaled_path(lod, k, factor=None):
    """Deterministic path (without .lod) of the scaled copy of model `lod`: models/jc3mod/scaled/<stem>_<hash of the source
    path>_x<k>[_lf<F>]. Equal (model, scale, LOD factor) share one copy."""
    tag = "x".join(("%g" % x).replace(".", "p") for x in ([k[0]] if k[0] == k[1] == k[2] else k))
    lf = "" if factor is None else "_lf" + ("%g" % float(factor)).replace(".", "p")
    return "%s%s_%08x_x%s%s" % (SCALED_DIR, lod.rsplit("/", 1)[1][:-4], H(lod), tag, lf)


def col_path(lod, ob, auto=False):
    """Path of a generated _col.pfxc. Unscaled: next to a new_model copy, else models/jc3mod/collision/<stem>. An entity-scaled
    model (auto): beside its scaled .lod, plus a hash of the settings that shape the collision, because equal scaled models
    share the .lod but may ask for different collision."""
    if auto:
        opt = json.dumps([ob.get("collision"), ob.get("hull_lod"), ob.get("decomp"), ob.get("user")], sort_keys=True)
        return "%s_c%08x_col.pfxc" % (lod[:-4], H(opt))
    return (lod[:-4] if ob.get("new_model") else "models/jc3mod/collision/" + lod.rsplit("/", 1)[1][:-4]) + "_col.pfxc"


def block_pieces(block):
    """Vertex sets [(n, 3)] of every convex polytope of a shape block, in the shape's own space (compound instances applied;
    pfs.block_points merges them into one cloud, this keeps the pieces)."""
    import pfs
    raw, loc, glo, objs, _ = block
    cls = dict(objs)
    ptr = {a: c for a, c in loc}
    ptr.update({a: c for a, _, c in glo})

    def rec(o):
        c = cls[o]
        if c == "hknpConvexPolytopeShape":
            return [np.asarray(pfs.poly_fields(raw, o)["verts"], np.float64)[:, :3]]
        if c in ("hknpStaticCompoundShape", "hknpDynamicCompoundShape"):
            n = struct.unpack_from("<i", raw, o + 0x68)[0]
            ia = ptr[o + 0x60]
            out = []
            for i in range(n):
                M = np.frombuffer(raw, "<f4", 16, ia + pfs.INST * i).reshape(4, 4).astype(np.float64)
                out += [P @ M[:3, :3] + M[3, :3] for P in rec(ptr[ia + pfs.INST * i + 0x50])]
            return out
        raise SystemExit("scaled collision: shape class %s not supported" % c)
    return rec(0)


def scale_collision(store, data, k, user=None):
    """A _col.pfxc scaled per axis by k: the convex pieces of the file's body shape (single polytope or compound) scaled, as a
    vanilla compound _col.pfxc (like decomp: pfs.compound_from_points + pfxc.compound_file) with the source's material and
    body quality. user: surface type of the new polytopes (default: the source's first polytope's). -> (bytes, info)."""
    import hkpackfile
    import pfs
    import pfxc
    head, pk = pfxc.split(data)
    pf = hkpackfile.Packfile(pk)
    sh, cinfo = pfxc.body_shape(pf)
    block = pfxc.shape_block(pk, sh)
    raw, loc, glo, objs, _ = block
    pieces = [P * np.asarray(k, np.float64) for P in block_pieces(block)]
    if user is None:
        first = next(o for o, c in objs if c == "hknpConvexPolytopeShape")
        user = pfs.poly_fields(raw, first)["user"]
    new, binfo = pfs.compound_from_points(store, pieces, user)
    out = pfxc.compound_file(store.read(COMPOUND_TEMPLATE)[2], new, None, "rule", pfxc.material(pk)[1], pf.d[pf.base + cinfo + 0x10])
    return out, {"pieces": binfo["pieces"], "verts": binfo["verts"]}


def model_box(store, lod):
    """Union of the LOD meshes' bounding boxes (RBM header: u32 5, 'RBMDL', 3 x u32, 6 floats)."""
    _, _, ld = store.read(lod)
    lo, hi = np.full(3, 1e9), np.full(3, -1e9)
    for line in ld.decode("latin-1").splitlines():
        line = line.strip()
        if line.endswith(".rbm"):
            d = store.read(line)[2]
            n = struct.unpack_from("<I", d, 0)[0]
            b = np.array(struct.unpack_from("<6f", d, 16 + n))
            lo, hi = np.minimum(lo, b[:3]), np.maximum(hi, b[3:])
    return lo, hi


def build(spec_path, out, index_from=None):
    spec = json.load(open(spec_path))
    st = Store(DB)
    name, folder = spec["name"], spec["folder"]
    cut = []
    chaos_all, plain_all = [], []
    gen = {}                       # generated files: path -> bytes (new models, generated collision); shared by all locations
    gen_box = {}                   # new model .lod -> (lo, hi)
    ground = [None]
    if spec.get("new_imports"):    # S3D-X: models imported from Blender meshes (mesh_model.install_imports)
        import mesh_model
        import rbm_write
        imp_col = {}                           # authored collision pieces of the imported models (convex_decomp.authored_pieces)
        for mpath, rep in mesh_model.install_imports(spec["new_imports"], st, gen, gen_box, col=imp_col).items():
            print("  imported model %s: %s" % (mpath, ", ".join("LOD%d %d tris" % (x["lod"], x["tris"]) for x in rep["stats"])
                                               + (", collision objects: %s" % ", ".join("%s %s x%d" % (c["name"], c["how"], c["pieces"]) for c in rep["collision"]) if rep.get("collision") else "")))
        st = rbm_write.GenStore(st, gen, imp_col)

    def ground_pos(ob):
        pos = list(ob["pos"])
        if ob.get("y") == "ground":
            if ground[0] is None:
                import terrain_gen
                if "cell" not in spec:
                    sys.exit('"y": "ground" needs "cell": [cx, cz] in the spec (the LOD 12 cell of the heightmap)')
                cx, cz = spec["cell"]
                ground[0] = (terrain_gen.HeightmapIsland(spec["heightmap"], cx, cz) if spec.get("heightmap")
                             else terrain_gen.Island(cx, cz))
            g = ground[0]
            y = None
            if not (g.x0 <= pos[0] <= g.x0 + g.w and g.z0 <= pos[2] <= g.z0 + g.d):
                # outside the project's own heightfield the original map's ground: the game's LOD 9 patch there (the heightfield's
                # own fallback is the vanilla 64 m global heightfield, 17 m off on a slope at (-1674, 4888))
                import terrain_gen_vanilla
                y = terrain_gen_vanilla.ground_y(pos[0], pos[2])
            pos[1] = (float(g(pos[0], pos[2])) if y is None else y) + pos[1]
        return pos

    # location index: one row per location (with --index-from, the entries of an existing index, e.g. the buildings', are kept)
    idx_path = os.path.join(out, spec["index"])
    if index_from:
        index = propfile.Reader(open(os.path.join(index_from, spec["index"]), "rb").read()).node()
    else:
        index = {"values": {}, "children": {}}
    # FS: a location whose objects, spec and inputs are unchanged since the last build into this folder comes from
    # <out>/../loc_cache/<location>.pkl (its bundle bytes, index row and navmesh cutouts) instead of being built again: a
    # moved prop rebuilds its own location only (one file per location name, overwritten: the cache stays one build big).
    loc_cache = os.path.join(out, "..", "loc_cache")
    hm_sha = _file_sha1(spec.get("heightmap"))
    # O4: every object goes to its "location" (default: the spec's name), each location its own bundle, AABB and index row
    for bname, objs in buckets(spec["objects"], name).items():
        sset = stream_settings(objs, bname)
        loc = folder + bname
        lkey = hashlib.sha1(json.dumps([_code_key(), hm_sha, name, folder, spec.get("cell"), spec.get("template"), bname, objs, sset],
                                       sort_keys=True, default=str).encode()).hexdigest()
        cpath = os.path.join(loc_cache, bname + ".pkl")
        hit = plaincache.load(cpath)
        if isinstance(hit, dict) and hit.get("key") == lkey and {f.replace("\\", "/") for f in hit["files"]} <= {loc + e for e in (".nl", ".bl", ".bl.toc")}:
            for rel, data in hit["files"].items():
                dst = os.path.join(out, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                open(dst, "wb").write(data)
            index["children"][HX(loc)] = hit["index"]
            cut.extend(hit["cut"])
            chaos_all.extend(hit.get("chaos", []))
            plain_all.extend(hit.get("plain", []))
            print(f"{os.path.join(out, loc)}: unchanged since the last build (location cache): {len(objs)} objects")
            continue
        cut0 = len(cut)
        chaos = []                                             # G4: one row per placed chaos reward (the sidecar <name>_chaos.json)
        plain = []                                             # the props with a `chaos` that can be none (NotChaos), in the same sidecar
        written = {}
        root = rtpc.Node(H(loc))
        files, order = {}, []
        lo, hi = np.full(3, 1e9), np.full(3, -1e9)
        cname = name if bname == name else bname              # navmesh cutout names: <location>_<i>
        for i, ob in enumerate(objs):
            if ob.get("kind") == "light":
                pos = ground_pos(ob)
                n, o = make_light(st, ob)
                n.set(WORLD, light_world(pos, o).astype("<f4").tobytes())
                relink([n], "%s %d light" % (loc, i))
                n.name = H("%s obj %d" % (loc, i))
                root.children.append(n)
                lo, hi = np.minimum(lo, np.array(pos) - 1), np.maximum(hi, np.array(pos) + 1)
                print(f"  {i}: light at {np.round(pos, 2).tolist()} {'spot' if o['spot'] else 'point'} yaw {o['yaw']} "
                      f"pitch {o['pitch']} radius {o['radius']} colour {o['color']} x{o['multiplier']}")
                continue
            if ob.get("kind") in SCENERY:
                # O3: decal, AO volume, effect emitter, speaker = a fresh copy of a vanilla node of the class (all its
                # children), ids relinked, global sound aliases kept, transform = size x frame
                pos = ground_pos(ob)
                n, M, extra, desc = make_scenery(st, ob, pos)
                for w in relink([n], "%s %d %s" % (loc, i, ob["kind"]), keep=GLOBAL_IDS):
                    print("     warning: " + w)
                n.name = H("%s obj %d" % (loc, i))
                root.children.append(n)
                for path in extra:
                    if path not in files:
                        where, _, d = st.read(path)
                        if d is None:
                            print(f"     {path}: {where} (skipped)")
                            continue
                        files[path] = (d, where)
                        order.append(path)
                c = np.array([[x, y, z, 1] for x in (-.5, .5) for y in (-.5, .5) for z in (-.5, .5)]) @ M
                lo, hi = np.minimum(lo, c[:, :3].min(0) - 1), np.maximum(hi, c[:, :3].max(0) + 1)
                print(f"  {i}: {ob['kind']} at {np.round(pos, 2).tolist()} {desc}")
                continue
            lod = ob["asset"]
            src_lod = lod
            sk = scale_vec(ob)
            if sk is not None:
                # entity scale: a scaled copy of the model (the engine strips a matrix scale from props), deterministic path,
                # one copy per (model, scale, LOD factor); its collision is scaled below
                if ob.get("new_model"):
                    raise SystemExit("%s: 'scale' and 'new_model' together: use one of them" % lod)
                ob = dict(ob, new_model={"path": scaled_path(lod, sk, ob.get("lod_factor")), "scale": sk})
            auto = sk is not None
            if ob.get("new_model"):
                lod = new_model(st, src_lod, ob["new_model"]["path"], ob["new_model"]["scale"], gen, gen_box, ob.get("lod_factor"))
            elif ob.get("lod_factor") is not None:       # O6c: another LOD factor = a .lod copy under a new path
                lod = lod_variant(st, lod, ob["lod_factor"], gen, gen_box)
            hull_col = None
            if ob.get("collision") == "hull":
                # Collision generated from the render mesh: convex hull -> hknpConvexPolytopeShape in a vanilla single-shape
                # file (pfxc.make_collision); for models with no vanilla collision file (docs/asset-pipeline.md 6d).
                import pfxc
                hull_col = col_path(lod, ob, auto)
                # "hull_lod": LOD index for the hull points (the hull is incremental pure Python: a house's LOD 0, 21k
                # vertices, does not finish in 10 min; its LOD 3 takes 1 s)
                pts = pfxc.mesh_points(st, src_lod, ob.get("new_model", {}).get("scale", 1.0), ob.get("hull_lod", 0))
                gen[hull_col], hinfo = pfxc.make_collision(st.read(HULL_TEMPLATE)[2], pts, user=ob.get("user"))
                print(f"     hull collision {hull_col}: {hinfo['verts']} vertices, {hinfo['faces']} faces, "
                      f"volume {hinfo['volume']:.2f} m3")
            elif ob.get("collision") == "decomp":
                # Convex decomposition of the render mesh (convex_decomp.py) as a nested compound of polytopes
                # (pfs.compound_from_points) in a vanilla compound _col.pfxc, with the static .pfs body's material
                # (docs/asset-pipeline.md 6f). "decomp": {"budget", "voxel", "tol", "max_verts"} as in statics_place.py.
                import convex_decomp
                import hkpackfile
                import pfs
                import pfxc
                from location_clone import Location
                hull_col = col_path(lod, ob, auto)
                own = convex_decomp.authored_pieces(st, src_lod, ob.get("new_model", {}).get("scale", 1.0))     # S3D-X: a Blender model's own collision objects
                if own is not None:
                    pts_ = own
                else:
                    V, F = convex_decomp.mesh_triangles(st, src_lod, ob.get("new_model", {}).get("scale", 1.0))
                    o = ob.get("decomp", {})
                    dp, _ = convex_decomp.decompose(V, F, o.get("voxel"), o.get("budget", 8), o.get("tol", 0.04),
                                                    max_verts=o.get("max_verts", 24))
                    pts_ = [P for P, _ in dp]
                block, binfo = pfs.compound_from_points(st, pts_, ob.get("user"))
                tp_ = Location(st, pfs.TEMPLATE_PFS).get(".fl", ".pfs")[0x44:]
                tpf = hkpackfile.Packfile(tp_)
                gen[hull_col] = pfxc.compound_file(st.read(COMPOUND_TEMPLATE)[2], block,
                                                   ("Maya 2014", "jc3mod convex_decomp", lod.rsplit("/", 1)[1][:-4] + "_COL"),
                                                   "rule", pfxc.material(tp_)[1], tpf.d[tpf.base + pfxc.body_shape(tpf)[1] + 0x10])
                print(f"     decomposed collision {hull_col}: {binfo['pieces']} convex pieces, vertices {binfo['verts']}")
            elif ob.get("collision") == "vanilla":
                # The model's real collision from a vanilla location that places it statically ("collision_from": location
                # path without extension; its .pfs piece, docs/asset-pipeline.md 6d). Not for new_model (scaled) copies.
                assert auto or not ob.get("new_model"), "collision vanilla: scaled models need a hull"
                if auto:
                    vdata, vinfo = vanilla_collision(st, src_lod, ob["collision_from"])
                    hull_col = col_path(lod, ob, auto)
                    gen[hull_col], sinfo = scale_collision(st, vdata, sk, ob.get("user"))
                    print(f"     scaled vanilla collision {hull_col}: {sinfo['pieces']} convex pieces x {sk}")
                else:
                    hull_col = "models/jc3mod/collision/" + lod.rsplit("/", 1)[1][:-4] + "_col.pfxc"
                    gen[hull_col], vinfo = vanilla_collision(st, lod, ob["collision_from"])
                print(f"     vanilla collision {hull_col}: {vinfo['shape']} of {vinfo['convex']} convex shapes from "
                      f"{ob['collision_from'].rsplit('/', 1)[1]}.pfs ({vinfo['pieces']} piece(s) there)")
            # Prefabs keep every sub-object by default (lights, speakers, effects, damage-controller links) and relink
            # their ids and events inside the copy (relink); "children": "minimal" = the v1 copy (KEEP_CHILDREN, no events).
            minimal = ob.get("children", "all") == "minimal"
            copy = strip_template if minimal else copy_node
            wth = ob.get("with", "prefab" if ob.get("chaos") else [])          # G4: a chaos prop needs its prefab
            ts = None
            if ob.get("chaos") and wth in ("prefab", "chaos"):    # R3-k: the whole vanilla chaos object (chaos_nodes)
                ts = chaos_template(st, src_lod, str(ob["chaos"].get("type", "FUEL_TANK")))
                if ts is None:
                    print(f"     no vanilla {ob['chaos'].get('type', 'FUEL_TANK')} chaos object uses {src_lod.rsplit('/', 1)[1]}: "
                          "its prefab only")
                wth = "chaos" if ts else "prefab"
            ts = ts or best_template(st, src_lod, wth)
            if ts:
                src_bundle, src_blo, tpl = ts
                n = copy(tpl)
            else:
                # No vanilla CRigidObject uses the model (e.g. rocks: static MDIC/vegetation instances): the generic static
                # template with filename and collision (<model>_col.pfxc, must exist, or a generated hull) swapped in.
                col = src_lod[:-4] + "_col.pfxc"
                assert hull_col or st.locate(col)[0] != "missing", f"{lod}: no template and no {col}"
                src_bundle, src_blo, tpl = generic_template(st)
                n = copy(tpl)
                n.set(COLLISION, u32b(H(lod[:-4] + "_col.pfxc" if not auto else col)))
                src_blo = "generic " + src_blo
            if auto and not hull_col:
                # no collision of our own: the template's (or the model's own) _col.pfxc, scaled
                tc = n.get(COLLISION)
                scol = name_of(st, i32(tc) & 0xFFFFFFFF) if tc and i32(tc) else None
                if scol is None and src_blo.startswith("generic"):
                    scol = src_lod[:-4] + "_col.pfxc"
                if scol is not None:
                    hull_col = col_path(lod, ob, auto)
                    gen[hull_col], sinfo = scale_collision(st, st.read(scol)[2], sk, ob.get("user"))
                    print(f"     scaled collision {hull_col} from {scol.rsplit('/', 1)[1]}: {sinfo['pieces']} convex pieces x {sk}")
            n.set(FILENAME, u32b(H(lod)))
            stem = lod.rsplit("/", 1)[1][:-4]
            n.set(NAME, stem.encode())
            n.set(NAME_HASH, u32b(H(stem)))              # vanilla name_hash = hashlittle(name); the template's belonged to its own name
            sett = prop_settings(ob)
            # A template can be a hidden debris piece of a vanilla fence (visible 0, debris 1: the only vanilla CRigidObjects of
            # sandbags_sandbag01 / 02 / 03 are those of dlc2_harbor_01_fence). Copied as it is, the object has no model instance and no
            # body in the game: it never shows (S3D-F, in-game 2026-11-16). A placed prop is meant to be seen: the spec's own keys win.
            if struct.unpack("<i", n.get(H("visible")) or b"\x01\x00\x00\x00")[0] == 0 and "visible" not in sett:
                sett["visible"] = 1
                if struct.unpack("<i", n.get(H("debris")) or b"\x00\x00\x00\x00")[0] == 1 and "debris" not in sett:
                    sett["debris"] = 0
                print(f"     template of {lod.rsplit('/', 1)[1]} was a hidden debris piece ({src_blo.rsplit('/', 1)[-1]}): made visible")
            surf = {k: ob[k] for k in ("friction", "restitution", "quality") if ob.get(k) is not None}
            if ob.get("user") is not None and not (hull_col and ob.get("collision") in ("hull", "decomp")):
                raise SystemExit("%s: 'user' (surface type) needs collision hull or decomp" % lod)
            if surf:
                # own copy of the collision file with the physics material (friction, restitution) / body quality set
                import pfxc
                if hull_col:
                    data = gen[hull_col]
                else:
                    tc = n.get(COLLISION)
                    cname = name_of(st, i32(tc) & 0xFFFFFFFF) if tc and i32(tc) else None
                    assert cname, "%s: no collision file to change" % lod
                    data = st.read(cname)[2]
                    hull_col = ("models/jc3mod/collision/" + stem + "_col.pfxc")
                hull_col = hull_col[:-len("_col.pfxc")] + "_s%08x_col.pfxc" % H(json.dumps(surf, sort_keys=True))
                gen[hull_col] = pfxc.set_surface(data, **surf)
                print("     collision surface %s: %s" % (hull_col.rsplit("/", 1)[1], surf))
            if hull_col:
                n.set(COLLISION, u32b(H(hull_col)))
            pos = ground_pos(ob)
            M = ob_matrix(pos, ob)
            parts = [(n, lod, M)]
            with_ = wth
            if with_ in ("group", "prefab", "population", "chaos"):
                gset = (group_nodes(tpl) if with_ == "group" else chaos_nodes(tpl) if with_ == "chaos"
                        else [] if src_blo.startswith("generic") else prefab_nodes(tpl))
                if with_ == "population" and not src_blo.startswith("generic"):     # X1a: + the vanilla population round it
                    import population_place
                    W = np.frombuffer(tpl.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)
                    r = float(ob.get("population_radius", 30.0))
                    have = {id(g) for g, _ in gset} | {id(tpl)}
                    gset = list(gset) + [(g, rel) for g, rel in population_place.population_nodes(
                        ROOTS[id(tpl)], W, lambda x, z: math.hypot(x - W[3, 0], z - W[3, 2]) <= r) if id(g) not in have]
                posture = chaos_posture(tpl, gset) if with_ == "chaos" else None
                if posture is not None:
                    M = (posture @ M.astype(np.float64)).astype(np.float32)
                    parts = [(n, lod, M)]
                for gn, rel in drop_parts(gset, ob.get("part_drop")):
                    fn = gn.get(FILENAME)
                    glod = name_of(st, i32(fn) & 0xFFFFFFFF) if gn.get(CLASS) == b"CRigidObject" and fn else None
                    parts.append((copy(gn), glod, None if rel is None else (rel @ M.astype(np.float64)).astype(np.float32)))
                if with_ == "chaos":
                    print(f"     whole vanilla chaos object: {len(parts)} nodes from {src_blo}")
            else:
                for gn, glod, rel in group_parts(tpl, with_):
                    parts.append((copy(gn), glod, (rel @ M.astype(np.float64)).astype(np.float32)))
            if ob.get("npc", "auto") != "auto":                       # SP: who sits on a seat prop (population_place.seat_npc)
                import population_place
                for w in population_place.seat_npc(parts, ob):
                    print("     warning: " + w)
            if auto and len(parts) > 1:
                raise SystemExit("%s: 'scale' applies to a single model, but this prop comes with %d more parts (a prefab / "
                                 "group): clear 'with' or the scale" % (src_lod, len(parts) - 1))
            if ("health" in sett or "invulnerable" in sett) and not any(pn.get(CLASS) == b"CDamageController" for pn, _, _ in parts):
                # the template's own damage controller(s) (own_damage_controllers), also without "with": "group"
                for gn, rel in own_damage_controllers(tpl):
                    parts.append((copy(gn), None, (rel @ M.astype(np.float64)).astype(np.float32)))
            chaos_rn = None
            if ob.get("chaos"):
                try:
                    chaos_rn = add_chaos(st, ob, tpl, parts, M, lod, "%s %d" % (loc, i), minimal, src_blo.startswith("generic"))
                except NotChaos as e:
                    print(f"     warning: no chaos object ({e}): placed as a plain prop")
                    plain.append({"asset": lod, "pos": [float(v) for v in pos], "why": str(e)})
            if chaos_rn is not None and (ob.get("y") == "ground" or ob.get("stand")):      # stand: a live copy (built at the origin)
                # a vanilla prefab's origin is its model's pivot (a fuel tank's shell pivot is its centre, ~7 m above the base): "on
                # the ground" means the prefab's lowest point, else the base sinks into the terrain (G4 in-game, 2026-10-24)
                # R3-k: a whole vanilla chaos object stands on its VANILLA ground (chaos_ground)
                decal_y = chaos_ground([(pn.get(CLASS), PM) for pn, _, PM in parts]) if with_ == "chaos" else None
                low = decal_y if decal_y is not None else min(
                    float((np.array([[x, y, z, 1] for x in (b0[0], b1[0]) for y in (b0[1], b1[1]) for z in (b0[2], b1[2])])
                           @ PM.astype(np.float64))[:, 1].min())
                    for _, plod, PM in parts if plod and PM is not None
                    for b0, b1 in [gen_box[plod] if plod in gen_box else model_box(st, plod)])
                lift = pos[1] - low
                parts[:] = [(pn, plod, PM if PM is None else PM + np.array([[0, 0, 0, 0]] * 3 + [[0, lift, 0, 0]], dtype=np.float32))
                            for pn, plod, PM in parts]
                M = M + np.array([[0, 0, 0, 0]] * 3 + [[0, lift, 0, 0]], dtype=np.float32)
                pos[1] += lift
                print(f"     chaos prefab lifted {lift:.2f} m so its %s stands on the ground"
                      % ("vanilla ground (its scorch decals)" if decal_y is not None else "lowest point"))
            if not minimal:
                for w in relink([pn for pn, _, _ in parts], "%s %d %s" % (loc, i, lod), keep=GLOBAL_IDS,
                                share_entities=with_ in ("prefab", "population", "chaos"), entity_node=with_ in ("prefab", "population", "chaos"),
                                salt=bool(ob.get("id_salt"))):
                    print("     warning: " + w)
            if chaos_rn is not None:
                chaos.append(chaos_record(chaos_rn, ob, pos, loc, i, lod))
            for w in apply_prop_settings(n, [pn for pn, _, _ in parts], dict(sett, rtpc=ob.get("rtpc"), physics_rtpc=ob.get("physics_rtpc"))):
                print("     warning: " + w)
            for k, (pn, plod, PM) in enumerate(parts):
                if PM is not None:                                  # a position-less node (chaos_nodes' event repeater) stays so
                    pn.set(WORLD, PM.astype("<f4").tobytes())
                if minimal:
                    tag = "%s %d %s" % (loc, i, plod) if k == 0 else "%s %d.%d %s" % (loc, i, k, plod)
                    set_ids(pn, H(tag), tag)
                pn.name = H("%s obj %d" % (loc, i)) if k == 0 else H("%s obj %d.%d" % (loc, i, k))
                root.children.append(pn)
                for m, _ in rtpc.walk(pn):
                    # effect files of CEffectPointEmitters (e.g. the street light's zap): vanilla bundles carry the .effc
                    # and what it references by hash (textures, .trim, nested effects: effect_closure, O3c)
                    eff = m.get(EFFECT) if m.get(CLASS) == b"CEffectPointEmitter" else None
                    ename = name_of(st, i32(eff) & 0xFFFFFFFF) if eff and i32(eff) not in (0, -1) else None
                    for epath in (effect_closure(st, ename) if ename else ()):
                        if epath in files:
                            continue
                        where, _, d = st.read(epath)
                        if d is None:
                            print(f"     effect {epath}: {where} (skipped)")
                            continue
                        files[epath] = (d, where)
                        order.append(epath)
                # prefabs: every tune file they name; any other prop (the island's park bench): only a CForcePulse's (bug fix: its
                # explosion crashed the game without the file); the rigid objects' effect settings stay as they were
                if True:
                    for tpath, td in tune_files(st, [pn], None if with_ in ("prefab", "population", "chaos") else (b"CForcePulse",)):
                        if tpath not in files:
                            files[tpath] = (td, "embedded")
                            order.append(tpath)
                quiet = with_ == "chaos"                              # a whole chaos object: 100-400 nodes, one summary line
                if plod is None:
                    if not quiet:
                        print(f"     + {pn.get(CLASS).decode()} '{pn.get(NAME).decode()}' "
                              f"(vanilla offset {np.round(PM[3, :3] - M[3, :3], 2).tolist() if PM is not None else '-'})")
                    continue
                col = pn.get(COLLISION)
                genname = {H(g): g for g in gen}
                colname = genname.get(i32(col) & 0xFFFFFFFF) or name_of(st, i32(col) & 0xFFFFFFFF) if col and i32(col) else None
                assert not (col and i32(col)) or colname, f"{plod}: collision hash {i32(col) & 0xFFFFFFFF:08X} has no name"
                for path, d, where in lod_closure(st, plod, colname, gen):
                    if path not in files:
                        files[path] = (d, where)
                        order.append(path)
                for cm, _ in rtpc.walk(pn):     # a model a part carries as a CHILD object (the street lights' lamp glass): same closure
                    cname = name_of(st, i32(cm.get(FILENAME)) & 0xFFFFFFFF) if cm is not pn and cm.get(CLASS) == b"CRigidObject" \
                        and cm.get(FILENAME) is not None and i32(cm.get(FILENAME)) else None
                    if cname and cname.endswith(".lod") and cname != plod:
                        ccol = cm.get(COLLISION)
                        cany = name_of(st, i32(ccol) & 0xFFFFFFFF) if ccol is not None and i32(ccol) else None
                        for path, d, where in lod_closure(st, cname, cany, gen):
                            if path not in files:
                                files[path] = (d, where)
                                order.append(path)
                plo, phi = gen_box[plod] if plod in gen_box else model_box(st, plod)
                corners = np.array([[x, y, z, 1] for x in (plo[0], phi[0]) for y in (plo[1], phi[1]) for z in (plo[2], phi[2])]) @ PM
                lo, hi = np.minimum(lo, corners[:, :3].min(0)), np.maximum(hi, corners[:, :3].max(0))
                if k == 0:
                    blo_, bhi, colname0 = plo, phi, colname
                elif not quiet:
                    print(f"     + {plod.rsplit('/', 1)[1]} '{pn.get(NAME).decode()}' "
                          f"(vanilla offset {np.round(PM[3, :3] - M[3, :3], 2).tolist()})")
            colname = colname0
            if ob.get("cut", sett.get("collision_enabled", 1) != 0):
                # navmesh_gen rectangles: centre, yaw from +X towards +Z (ours turns +X towards -Z: negate), length along the
                # model's X, width along its Z
                if ob.get("pitch") or ob.get("roll"):
                    # tilted: the box's projection onto the ground, as a rectangle in the heading frame
                    cx_, cz_, ln, wd = footprint(blo_, bhi, M.astype(np.float64), ob.get("yaw", 0.0))
                    c = np.array([cx_, 0, cz_, 1])
                else:
                    c = np.array([(blo_[0] + bhi[0]) / 2, 0, (blo_[2] + bhi[2]) / 2, 1]) @ M
                    ln, wd = bhi[0] - blo_[0], bhi[2] - blo_[2]
                cut.append({"name": "%s_%d" % (cname, i), "x": round(float(c[0]), 3), "z": round(float(c[2]), 3),
                            "yaw": -float(ob.get("yaw", 0.0)), "length": round(float(ln), 3),
                            "width": round(float(wd), 3), "asset": lod})
            tilt = f" pitch {ob['pitch']} roll {ob['roll']}" if ob.get("pitch") or ob.get("roll") else ""
            print(f"  {i}: {lod.rsplit('/', 1)[1]} at {np.round(pos, 2).tolist()} yaw {ob.get('yaw', 0)}{tilt}; template "
                  f"{src_blo.rsplit('/', 1)[1]}; collision {colname and colname.rsplit('/', 1)[1]}; "
                  f"size {np.round(bhi - blo_, 1).tolist()}")
        blo = rtpc.build(root)
        assert rtpc.build(rtpc.parse(blo)) == blo
        # Vanilla dependency order over the whole bundle: textures -> meshes -> .lod -> collision -> effects -> .blo last (6a rule 1).
        rank = {"ddsc": 0, "rbm": 1, "lod": 2, "pfxc": 3, "etunec": 3.2, "ftunec": 3.3, "wtunec": 3.4, "trim": 3.5, "effc": 4}     # .trim: vanilla puts them before .effc
        order.sort(key=lambda p: rank.get(p.rsplit(".", 1)[1], 3.4))      # other tune files next to the etunec / ftunec
        ents = []
        for p in order:
            d, where = files[p]
            ents.append((p, None, len(d)) if where == "top-level" else (p, d, None))
        ents.append((loc + ".blo", blo, None))
        ext = ".bl" if sset["persistent"] else ".nl"
        dst = os.path.join(out, loc + ext)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        data = sarc_write(ents, block=AAF_BLOCK)
        open(dst, "wb").write(data)
        written[os.path.relpath(dst, out)] = data
        sents = sarc_entries(data)
        assert [e[0] for e in sents] == [e[0] for e in ents]
        if sset["persistent"]:
            # a global location (as region_place's): bare SARC + .bl.toc (offset 0 = the top-level file of that path)
            open(dst + ".toc", "wb").write(toc_bytes(sents))
            written[os.path.relpath(dst + ".toc", out)] = toc_bytes(sents)
        print(f"{dst}: {len(ents)} entries ({sum(1 for e in ents if e[1] is None)} references), "
              f"{os.path.getsize(dst) / 1e6:.2f} MB; AABB {np.round(lo).tolist()} .. {np.round(hi).tolist()}")
        nrig = sum(c.get(CLASS) == b"CRigidObject" for c in root.children)
        if sset["persistent"]:
            index["children"][HX(loc)] = global_entry(loc, nrig)
            print(f"  {bname}: persistent (global location, loaded once per session, never unloaded)")
        else:
            # one .nl-only row (template: a vanilla .nl-only location with dynamic objects)
            e = world_entry(spec.get("template", "locations/world_locations/world_roads/region_02_roads"),
                            loc, lo - 2, hi + 2, nrig, sset["near"], sset["far"])
            index["children"][HX(loc)] = e
            for w in stream_warnings(loc, e):
                print("  warning: " + w)
        plaincache.save(cpath, {"key": lkey, "files": written, "index": index["children"][HX(loc)], "cut": cut[cut0:], "chaos": chaos, "plain": plain})
        chaos_all.extend(chaos)
        plain_all.extend(plain)
    os.makedirs(os.path.dirname(idx_path), exist_ok=True)
    open(idx_path, "wb").write(propfile.write_node(index))
    print(f"index {idx_path}: {len(index['children'])} locations")
    cp = os.path.join(out, "..", name + "_cutouts.json")
    json.dump({"cutouts": cut}, open(cp, "w"), indent=1)
    print(f"navmesh cutouts {os.path.normpath(cp)}: {len(cut)}")
    json.dump(dict({"chaos": chaos_all}, **({"plain": plain_all} if plain_all else {})), open(os.path.join(out, "..", name + "_chaos.json"), "w"), indent=1)     # G4: settlement_place reads it
    if chaos_all:
        print(f"chaos rewards {name}_chaos.json: {len(chaos_all)}")


# ---------------------------------------------------------------- O4 streaming control (docs/locations.md 2b "Streaming")
AAF_BLOCK = 32 << 20               # no SARC entry may straddle a 32 MB AAF block (asset-pipeline.md 6h); no effect below 32 MB
NEAR_EXTRA, FAR_EXTRA = 500.0, 500.0          # vanilla rule: near = AABB half diagonal + 500, far = near + 500 (2,475 of 2,547)
# CLocationInfo distance rules of the engine (AddLocationInfo 0x1404c7c40 -> 0x140480660): a location path containing one of
# these raises the "moving" distances (the extra radius at speed) to at least (near, far) m
ENGINE_NAME_RULES = {"_bridge": (1200, 1500), "_roads": (1500, 2400), "_tunnel": (1300, 1800), "gas_station": (1300, 1300),
                     "_roaddecoration": (1300, 1300), "bavarium_fields": (1200, 1500), "power_plant": (1300, 1800)}
LOC_NAME = re.compile(r"[a-z0-9_]+")


def buckets(objects, default):
    """{location name: [objects]} in first-use order; an object without "location" goes to `default` (the spec's name)."""
    out = {}
    for ob in objects:
        nm_ = ob.get("location") or default
        if not LOC_NAME.fullmatch(nm_):
            raise SystemExit("location %r must be a lower-case identifier (it names the location files)" % nm_)
        out.setdefault(nm_, []).append(ob)
    return out


def stream_settings(objs, loc):
    """A location's streaming settings from its objects: near / far = the largest explicit "near_distance" / "far_distance"
    (None = the vanilla rule), persistent if any object asks for it."""
    def mx(key):
        v = [float(o[key]) for o in objs if o.get(key) is not None]
        for x in v:
            if not x > 0:
                raise SystemExit("location %s: %s %g must be > 0" % (loc, key, x))
        return max(v) if v else None
    s = {"near": mx("near_distance"), "far": mx("far_distance"), "persistent": any(o.get("persistent") for o in objs)}
    if s["persistent"] and (s["near"] or s["far"]):
        raise SystemExit("location %s: persistent locations have no load distance (near_distance / far_distance)" % loc)
    return s


def set_distances(e, near=None, far=None, what="location"):
    """Explicit load distances on an index row (in place): near replaces near_load_distance; far replaces far_load_distance,
    absent = near + 500 (the vanilla rule) when near is given, else the row's own. A row without explicit values is not
    touched (default builds stay byte-identical). The engine measures both from world_pos (the AABB centre) to the camera in
    3-D and loads the far bundle at max(near, far), so far < near is refused."""
    if near is None and far is None:
        return e
    v = e["values"]
    kn, kf = HX("near_load_distance"), HX("far_load_distance")
    n = v[kn][1] if near is None else float(near)
    f = (v[kf][1] if near is None else n + FAR_EXTRA) if far is None else float(far)
    if f < n:
        raise SystemExit("%s: far distance %g < near distance %g (the far bundle loads at max(near, far); "
                         "far >= near)" % (what, f, n))
    v[kn], v[kf] = (2, n), (2, f)
    return e


def stream_warnings(loc, e):
    """Advice for an index row: a near distance inside its own AABB (content pops in when you are already over it) and the
    engine's name rules (larger load distances at speed than the row says)."""
    v = e["values"]
    lo, hi = v["ABFB1DC7"][1], v["B37D021F"][1]
    r = float(np.linalg.norm(np.asarray(hi) - np.asarray(lo))) / 2
    out = []
    n = v[HX("near_load_distance")][1]
    if n < r:
        out.append("%s: near distance %.0f m < its AABB half diagonal %.0f m (distances count from the AABB centre): its "
                   "outer parts are not loaded yet while you stand on them" % (loc.rsplit("/", 1)[1], n, r))
    for k, (mn, mf) in ENGINE_NAME_RULES.items():
        if k in loc:
            out.append("%s: the name contains %r: the engine raises its load distances at speed to at least %d / %d m"
                       % (loc.rsplit("/", 1)[1], k, mn, mf))
    return out


def toc_bytes(sents):
    """.toc of a written bundle: per entry u32 name length, name, u32 offset, u32 size (landmark.toc_write)."""
    out = bytearray()
    for n_, off, size in sents:
        b = n_.encode("latin-1")
        out += struct.pack("<I", len(b)) + b + struct.pack("<II", off, size)
    return bytes(out)


def global_entry(new, nobj):
    """Index row of a persistent (global) location: the vanilla global/region_1_global row (location type 2, '.bl', no AABB,
    no distances; region_place's template) with file and the CRigidObject count set."""
    root_src = propfile.Reader(open(WORLD_BIN, "rb").read()).node()
    src = next(c for c in root_src["children"].values() if c["values"].get(HX("file"), (0, ""))[1] == "global/region_1_global")
    e = json.loads(json.dumps(src))
    e = {"values": {k: tuple(v) for k, v in e["values"].items()}, "children": e["children"]}
    v = e["values"]
    v[HX("file")] = (3, new)
    for k in ("num_large_dynamic_rigid_objects", "num_havok_destruction_objects", "num_large_havok_destruction_objects",
              "num_chaos_objects", "num_bridge_ends"):
        if HX(k) in v:
            v[HX(k)] = (1, 0)
    if HX("num_dynamic_rigid_objects") in v:
        v[HX("num_dynamic_rigid_objects")] = (1, nobj)
    return e


def world_entry(template, new, lo, hi, nobj, near=None, far=None):
    """Index entry copied from a vanilla .nl location (default: region_02_roads, the T2/T4 template that streams in-game),
    with file, AABB, world_pos, load distances (the roads_clone.add_location rule: half diagonal + 500 / + 1000, then
    set_distances: explicit near / far) and the CRigidObject count (vanilla rule) set."""
    root_src = propfile.Reader(open(WORLD_BIN, "rb").read()).node()
    src = next(c for c in root_src["children"].values() if c["values"].get(HX("file"), (0, ""))[1] == template)
    e = json.loads(json.dumps(src))   # deep copy (values are tuples/lists of plain types)
    e = {"values": {k: tuple(v) for k, v in e["values"].items()}, "children": e["children"]}
    v = e["values"]
    v[HX("file")] = (3, new)
    v["B37D021F"] = (5, [float(a) for a in hi])           # AABB max
    v["ABFB1DC7"] = (5, [float(a) for a in lo])           # AABB min
    v[HX("world_pos")] = (5, [float(a + b) / 2 for a, b in zip(lo, hi)])
    v[HX("extensions")] = (3, ".nl")
    r = float(np.linalg.norm(np.asarray(hi) - np.asarray(lo))) / 2
    v[HX("near_load_distance")] = (2, r + NEAR_EXTRA)
    v[HX("far_load_distance")] = (2, r + (NEAR_EXTRA + FAR_EXTRA))
    set_distances(e, near, far, new.rsplit("/", 1)[1])
    for k in ("num_large_dynamic_rigid_objects", "num_havok_destruction_objects", "num_large_havok_destruction_objects",
              "num_chaos_objects", "num_bridge_ends"):
        if HX(k) in v:
            v[HX(k)] = (1, 0)
    if HX("num_dynamic_rigid_objects") in v:
        v[HX("num_dynamic_rigid_objects")] = (1, nobj)       # vanilla: the .blo's CRigidObject count (load priority)
    return e


def row_values(e):
    """(box min, box max, near distance, far distance) of a location index row."""
    v = e["values"]
    return np.array(v["ABFB1DC7"][1], float), np.array(v["B37D021F"][1], float), v[HX("near_load_distance")][1], v[HX("far_load_distance")][1]


def grown_row(row, title, lo, hi, near=None, far=None):
    """The index row a location gets when objects in the box lo..hi join it live, for `world locbox`: {"lo", "hi", "near", "far", "built"}. row = its
    built row (None: the build has none): the box grown by lo..hi, the distances world_entry gives that box (near / far: the objects' own), never
    below the built row's."""
    lo, hi = np.asarray(lo, float), np.asarray(hi, float)
    if row is not None:
        blo, bhi, bnear, bfar = row_values(row)
        lo, hi = np.minimum(blo, lo), np.maximum(bhi, hi)
    _, _, n, f = row_values(world_entry("locations/world_locations/world_roads/region_02_roads", title, lo, hi, 0, near, far))
    if row is not None:
        n, f = max(n, bnear), max(f, bfar)
    return {"lo": [round(float(x), 3) for x in lo], "hi": [round(float(x), 3) for x in hi], "near": round(float(n), 2),
            "far": round(float(f), 2), "built": row is not None}


def main(argv):
    if not argv:
        sys.exit(__doc__)
    if argv[0] == "find":
        find(argv[1:])
    elif argv[0] == "build":
        build(argv[1], argv[2], argv[argv.index("--index-from") + 1] if "--index-from" in argv else None)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
