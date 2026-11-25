"""W0c: a switchable merger mod `blank_world` that takes the vanilla world out of JC3 (docs/research/W0c_blank_world.md).

Usage (from workspace/):
  python tools/re/blank_world.py build [--out build/w0c/blank_world] [--keep KIND ...]   write the mod (dropzone layout + mod.json)
  python tools/re/blank_world.py check [--out DIR]          re-read every written file, print the counts
  python tools/re/blank_world.py decisions [--md]           the location-row decision table (JSON or markdown)
  python tools/re/blank_world.py publish [--out DIR] [--island hm_island]
                                                            copy the mod to ..\\special-mods\\blank_world and write the merger
                                                            profile ..\\special-mods\\profiles\\blank.json = [blank_world, island]
  python tools/re/blank_world.py unpublish                  remove both again (refused while profile `blank` is installed)
Install / remove are the merger's: `python tools\\modmerge.py install blank`, back with `python tools\\modmerge.py install editor`.

Nothing vanilla is edited in place: every output is a whole replacement file for the dropzone, built from the live archives
(build/assets.db, VFS order) and checked by decoding it again. Merging with an island (three-way against vanilla) keeps the
island's own records, graph edges, landmarks and rails, because blank_world *deletes* vanilla units and the island *adds* its own.

What it writes (KIND: name for --keep, which leaves that part vanilla):
  index     locations/world.bin + the 4 non-empty dlc/<dlc>/<dlc>_world.bin: rows disabled (`enabled` 0) and their
            `enable_event` list cleared (an enable event would switch a row back on; load events are already gated by the
            enabled flag, SLocationInfo::HandleEvent 0x1404bbaa0). Keep-list: logic-only globals and event rows (DECISIONS).
  revolution global/revolution.revolutionc + the 3 DLC copies: every array emptied (regions, provinces, settlements, chaos,
            ROMs, chops, priests, resupply points). `--keep roms` keeps the ROM (challenge) records.
  frontend  the 27 always-loaded CRestartPoints: their location row global/frontend_global is disabled (index); nothing else
            in it survives (interaction contexts, placement rules, a beach seat)
  regions   global/region_{1,2,3}_global.blo: CRegion / CProvince / CAITrafficZone removed, the CMusicTrack objects stay (region
            entities of our projects use Region 1's music track ids)
  landmarks global/landmarks_gen.blo: all 700 CLandmark removed (the DLC landmark rows are disabled in the index)
  rails     global/rails.blo: the 30 vanilla rail CRoadObjects and 2 CTrainRoutes removed
  seatraffic global/global.blo: the 6 water CAmbientTrafficRules removed (the ambient spawner puts boats on random water points
            within 800 m of the player, no water roads needed: seen in-game round the island); the other rules stay
  graphs    global/{roadgraph,railroadgraph,waterroadgraph,pedestrianroadgraph}.roadgraphc: no edges (nodes kept edge-less, as
            the merger's road-graph adapter rebuilds them) + global/routes.routec: no routes
  lights    global/all_lightobjects.light_infoc: no distant light dots (58,619 far sprites of vanilla lamps, drawn at night where
            the towns were: seen in-game; read once at engine start, CLightManager::CreateStaticLightRepresentation 0x1400dbf50)
  occluders terrain/jc3/terrain.occludersc: no boxes (they are carved under the vanilla heightfield and would cull a new ground)
  navmesh   ai/tiles/X_Z.navmeshc: an empty (0-byte) file for each of the 1,366 vanilla tiles (CNavMeshStreamer::BeginQueueLoad
            0x140671670 skips missing or empty tiles)
  collect   global/collection.collectionc + DLC copies: no collectibles (PDA icons at vanilla places)
  mrestart  missions/restartpoints.restartpointsc + DLC copies: no mission / settlement restart points
  dlcart    the DLC art of the PDA map (Sea Heist rigs, Lacrima, Sky Fortress): the images ui/comm_map.gfx draws for it, same size,
            transparent. The clips and the movie's code stay, so nothing that shows or hides them can miss one
"""
import hashlib
import json
import os
import shutil
import struct
import sys
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
GAME = os.path.dirname(WS)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools"))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))

import propfile  # noqa: E402
import rtpc  # noqa: E402
from hash_names import hashlittle  # noqa: E402

DB = os.path.join(WS, "build", "assets.db")
OUT = os.path.join(WS, "build", "w0c", "blank_world")
MODS = os.path.join(GAME, "special-mods")
MOD = "blank_world"
PROFILE = "blank"
KINDS = ("index", "revolution", "regions", "landmarks", "rails", "seatraffic", "graphs", "lights", "occluders", "navmesh",
         "collect", "mrestart", "dlcart")
KEEPABLE = KINDS + ("roms",)

DLCS = ("bavarium_sea_heist", "mech_land_assault", "skin_flame", "sky_fortress")      # the non-empty DLC location indexes
REV_DLCS = ("bavarium_sea_heist", "mech_land_assault", "sky_fortress")              # DLCs with revolution / collection / mission files
INDEXES = ["locations/world.bin"] + ["dlc/%s/%s_world.bin" % (d, d) for d in DLCS]


def _h(name):
    return "%08X" % hashlittle(name.encode())


K_FILE, K_TYPE, K_ENABLED, K_ENABLE_EV = _h("file"), _h("location_type"), _h("enabled"), _h("enable_event")
CLS = 0x1473B179                                                                    # `_class`

# ---------------------------------------------------------------- location rows
# location_type 2 = global (loaded once per session): every vanilla row decided by hand from its .bl content (census
# build/r5_census, classes per row in docs/research/W0c_blank_world.md §3). keep = logic only (rules, scripts, sound, UI, music,
# resources); drop = something placed in the vanilla world; strip = row stays (our projects add to the same file), the vanilla
# objects go (see BLO_STRIPS).
GLOBALS = {
    "global/airplane_paths": ("drop", "42 CAIAirTrafficSpline: ambient planes fly the vanilla air lanes"),
    "global/bookmarks_gen": ("drop", "331 CBookMark (disabled in vanilla already)"),
    "global/context_icons": ("keep", "CResourceObject + one CEventTrigger: UI context icons"),
    "global/environment_presets": ("keep", "CDayCycle / CSunFlare / weather CEventTriggers"),
    "global/frontend_global": ("drop", "the 27 load-game CRestartPoints with their CInteractionContexts, CPlacementRules "
                               "(parked cars) and a beach seat, all at vanilla places"),
    "global/global": ("strip", "traffic / encounter / sprinkle rules, fades, scripts stay: positionless, they spawn only where "
                      "roads, navmesh and provinces exist; the 6 water traffic rules go (boats on any open water)"),
    "global/global_behaviors": ("keep", "21 CExternalBehaviorTree"),
    "global/global_dialogue": ("keep", "CDialogue + scripts"),
    "global/global_music": ("keep", "47 CMusicTrack"),
    "global/global_physics_effects": ("keep", "sound / effect layer emitters"),
    "global/global_resources": ("keep", "9 CResourceObject"),
    "global/global_slowmo_sfx": ("keep", "2 effect emitters (slow-motion sound)"),
    "global/global_sound_layers": ("keep", "ambient sound layers, listener effects"),
    "global/gui": ("keep", "152 CEffectUIEmitter: UI sounds"),
    "global/heat": ("keep", "50 CHeatRule + 3 CRoadblockRule: heat response, positionless"),
    "global/lakes": ("drop", "21 CWaterBox: the vanilla lakes and rivers"),
    "global/landmarks_gen": ("strip", "700 CLandmark (far stand-ins of vanilla towns); the row stays for our own landmarks"),
    "global/main_character": ("keep", "CTeleport / CNamedPoint / CTimeTrigger used by scripts (no model)"),
    "global/propaganda_vocals": ("keep", "vocals layer + script"),
    "global/rails": ("strip", "30 rail CRoadObjects + 2 CTrainRoutes; the row stays for our own rails"),
    "global/region_1_global": ("strip", "CRegion + 9 CProvince + 2 CAITrafficZone go; 13 CMusicTrack stay"),
    "global/region_1_occluders": ("drop", "201 landscape occluder boxes (.obc)"),
    "global/region_2_global": ("strip", "CRegion + 7 CProvince go; 13 CMusicTrack stay"),
    "global/region_2_occluders": ("drop", "151 landscape occluder boxes (.obc)"),
    "global/region_3_ao": ("drop", "7 CAOVolumeObject at vanilla places"),
    "global/region_3_global": ("strip", "CRegion + 13 CProvince go; 13 CMusicTrack stay"),
    "global/region_3_occluders": ("drop", "51 landscape occluder boxes (.obc)"),
    "global/region_3_occluders_01": ("drop", "81 landscape occluder boxes (.obc)"),
    "global/set.daytime": ("keep", "time-of-day triggers / CDayCycle"),
    "global/volcano_vfx": ("drop", "volcano effect bundle (no objects of its own)"),
    "global/water_roads": ("drop", "605 water CRoadObjects (boat lanes)"),
    "global/weapons": ("keep", "CResourceObject"),
    "locations/world_locations/world_roads/region_03_roads": ("drop", "885 CRoadObject + 12 CJunctionObject (road meshes)"),
    "dlc/bavarium_sea_heist/global/bavarium_sea_heist_landmarks": ("drop", "28 CLandmark"),
    "dlc/bavarium_sea_heist/global/dlc3_global_mission_unlocks": ("drop", "CMissionChecker + script: DLC3 mission unlocks "
                                                                   "(their missions' locations are gone)"),
    "dlc/bavarium_sea_heist/global/dlc3_heat": ("drop", "DLC3 heat / traffic rules (gated to Region_6) + 2 air splines"),
    "dlc/bavarium_sea_heist/global/global_sound_dlc3": ("keep", "DLC3 dialogue / sound"),
    "dlc/bavarium_sea_heist/global/region_6_global": ("drop", "Region_6 / Province_6A objects + music"),
    "dlc/bavarium_sea_heist/locations/sea/dlc3_starfish_lightning_shield": ("drop", "7 effect emitters at the DLC3 rig"),
    "dlc/mech_land_assault/global/dlc2_frontend_global": ("drop", "4 load-game CRestartPoints on Lacrima"),
    "dlc/mech_land_assault/global/dlc2_global_mission_unlocks": ("drop", "CMissionChecker + scripts: DLC2 mission unlocks"),
    "dlc/mech_land_assault/global/dlc2_heat": ("drop", "DLC2 heat / traffic rules (gated to Region_5) + 5 air splines"),
    "dlc/mech_land_assault/global/dlc2_occluders": ("drop", "DLC2 landscape occluder boxes (.obc)"),
    "dlc/mech_land_assault/global/dlc2_ui_sfx": ("keep", "4 CEffectUIEmitter"),
    "dlc/mech_land_assault/global/global_sound_dlc2": ("keep", "DLC2 dialogue / sound"),
    "dlc/mech_land_assault/global/lakes": ("drop", "2 CWaterBox on Lacrima"),
    "dlc/mech_land_assault/global/mech_land_assault_landmarks": ("drop", "39 CLandmark"),
    "dlc/mech_land_assault/global/region_5_global": ("drop", "Region_5 / 4 provinces + music + scripts"),
    "dlc/mech_land_assault/locations/roads/roads_01": ("drop", "76 CRoadObject on Lacrima"),
    "dlc/sky_fortress/global/dlc1_gui": ("keep", "11 CEffectUIEmitter"),
    "dlc/sky_fortress/global/global_mission_unlocks": ("drop", "CMissionChecker + triggers: DLC1 mission unlocks"),
    "dlc/sky_fortress/global/global_sound_dlc1": ("keep", "DLC1 dialogue"),
    "dlc/sky_fortress/global/region_4_global": ("drop", "Region_4 / Province_4A objects, music, triggers"),
    "dlc/sky_fortress/global/sky_fortress_landmarks": ("drop", "1 CLandmark (the fortress)"),
}
# location_type 1 = event rows (loaded by a script or event, never by distance): kept only where they hold no world object.
EVENT_KEEP = (
    ("locations/barks/", "bark scripts (dialogue only)"),
    ("dlc/bavarium_sea_heist/locations/barks/", "bark scripts (dialogue only)"),
    ("dlc/mech_land_assault/locations/barks/", "bark scripts (dialogue only)"),
    ("locations/character/", "Rico's gear (CCharacterUpgrade / CAttachableInventoryItem)"),
    ("dlc/skin_flame/locations/character/", "DLC gear on Rico"),
    ("dlc/sky_fortress/locations/character/", "DLC gear on Rico"),
    ("locations/frontend/", "the title-screen scene"),
)
EVENT_DROP_WHY = (
    ("/missions/", "mission location (objects, POIs, scripts at vanilla places; mission calls included: a call would start a "
                   "mission whose world is gone)"),
    ("/rom/", "challenge (ROM) location: checkpoints, rings, targets at vanilla places"),
    ("locations/debug/", "debug location"),
    ("/military/", "military set pieces at vanilla places"),
    ("/world_locations/", "world location (statics / easter egg) at vanilla places"),
    ("/region_3_location_refl", "35 reflection probes at vanilla places"),
    ("/jc_prototype/", "prototype location"),
    ("/locations/sea", "DLC3 sea rig (3,016 rigid objects)"),
    ("/locations/island", "DLC2 island content"),
)
# Top-level .blo files of kept ("strip") globals: (kind, classes removed from the root, names) = whole root nodes of those classes
# (and, when names is given, only those names) with their children.
SEA_RULES = {"B06_MilitaryWaterTrafficRule", "B06_RebelWaterTrafficRule2", "AmbientWaterTrafficRuleLakes",
             "AmbientWaterTrafficRuleSea", "AmbientWaterTrafficRuleSeaOutsideSettlementsMilitary", "AmbientWaterTrafficRuleSeaLarge"}
BLO_STRIPS = {
    "global/landmarks_gen.blo": ("landmarks", {"CLandmark"}, None),
    "global/rails.blo": ("rails", {"CRoadObject", "CTrainRoute"}, None),
    "global/region_1_global.blo": ("regions", {"CRegion", "CProvince", "CAITrafficZone"}, None),
    "global/region_2_global.blo": ("regions", {"CRegion", "CProvince", "CAITrafficZone"}, None),
    "global/region_3_global.blo": ("regions", {"CRegion", "CProvince", "CAITrafficZone"}, None),
    "global/global.blo": ("seatraffic", {"CAmbientTrafficRule"}, SEA_RULES),
}
K_NAME = hashlittle(b"name")
GRAPHS = ["global/%s.roadgraphc" % g for g in ("roadgraph", "railroadgraph", "waterroadgraph", "pedestrianroadgraph")]
ROUTES = "global/routes.routec"
OCCLUDERS = "terrain/jc3/terrain.occludersc"
LIGHTS = "global/all_lightobjects.light_infoc"
REVOLUTIONS = ["global/revolution.revolutionc"] + ["dlc/%s/global/revolution.revolutionc" % d for d in REV_DLCS]
COLLECTIONS = ["global/collection.collectionc"] + ["dlc/%s/global/collection.collectionc" % d for d in REV_DLCS]
MRESTARTS = ["missions/restartpoints.restartpointsc"] + ["dlc/%s/missions/restartpoints.restartpointsc" % d for d in REV_DLCS]
# The PDA's DLC art: three clips of ui/comm_map.gfx drawn in map-image space, over the map tiles. Sub-image ids (GFx DefineSubImage):
# MCI_starfish (Sea Heist rigs) 267-270, MCI_lacrima 274, MCI_airship (Sky Fortress) 278. All the images are in patch_win64/game6.tab
# (no DLC archive, no bundle). The blue paint splatter (64) is the panel's own decoration and stays.
MAP_MOVIE = "ui/comm_map.gfx"
DLC_ART_SUBIMAGES = (267, 268, 269, 270, 274, 278)
# Profile picks. routes.routec: an island's copy still holds the 2 vanilla routes, whose rail edges blank_world deletes. Before the
# routes adapter's version 2 it could not remap that copy ("route ... uses edge 12, not in the merged rail graph") and fell back to a
# whole-file decision, where by order the island's copy would win with vanilla routes pointing at edges that are gone; this pick made
# blank_world's empty list win instead (no route, no trains: roads.md). The adapter now drops vanilla's routes by the three-way rule and
# remaps the island's own, so the pick only decides when the adapter still refuses (a route edited on edges that are gone).
PICKS = {ROUTES: MOD}


class BlankError(Exception):
    pass


def decide_row(file, ltype):
    """(action, reason) for one vanilla index row: keep / drop / strip."""
    if ltype == 2:
        if file not in GLOBALS:
            raise BlankError("global location %s has no decision (a new game version?): add it to GLOBALS" % file)
        return GLOBALS[file]
    if ltype == 1:
        for prefix, why in EVENT_KEEP:
            if file.startswith(prefix):
                return "keep", why
        for part, why in EVENT_DROP_WHY:
            if part in "/" + file:
                return "drop", why
        return "drop", "event location with world objects"
    return "drop", "streamed world location (every type-0 row has a world AABB)"


# ---------------------------------------------------------------- vanilla access
_V = None


def vanilla():
    global _V
    if _V is None:
        from modmerge.vanilla import Vanilla
        if not os.path.exists(DB):
            raise BlankError("%s missing (tools/re/asset_catalog.py builds it)" % DB)
        _V = Vanilla(DB)
    return _V


def vread(path):
    d = vanilla().read(path)
    if d is None:
        raise BlankError("%s: not in the live archives" % path)
    return d


# ---------------------------------------------------------------- writers (each returns new bytes, or None = leave vanilla)
def index_file(path, keep_globals=()):
    """(bytes, rows) for one location index: dropped rows disabled and their enable events cleared."""
    d = vread(path)
    root = propfile.Reader(d).node()
    if propfile.write_node(root) != d:
        raise BlankError("%s does not round-trip through propfile" % path)
    rows = []
    for key, row in root["children"].items():
        v = row["values"]
        file, ltype = v[K_FILE][1], v[K_TYPE][1]
        act, why = decide_row(file, ltype)
        if file in keep_globals:
            act, why = "keep", "kept by --keep"
        was = v.get(K_ENABLED, (1, 1))[1]
        if act == "drop":
            v[K_ENABLED] = (1, 0)
            if K_ENABLE_EV in v:
                v[K_ENABLE_EV] = (14, [])
        rows.append({"index": path, "key": key, "file": file, "type": ltype, "action": act, "why": why, "vanilla_enabled": was})
    return propfile.write_node(root), rows


def _empty_like(arr):
    from avadf.values import Array
    if getattr(arr, "data", None) is not None:
        return Array(arr.type, (), b"", arr.own_storage)
    return Array(arr.type, [], None, arr.own_storage)


def adf_empty(path, fields=None, keep=()):
    """An ADF file with the named top-level arrays of instance 0 emptied (all arrays when fields is None)."""
    from modmerge.ad_adf import decode_adf
    from avadf import encode_instances
    from avadf.values import Array
    adf, lib, vals = decode_adf(vread(path))
    top = vals[0]
    counts = {}
    for k in list(top.keys()):
        if isinstance(top[k], Array) and (fields is None or k in fields) and k not in keep:
            counts[k] = len(top[k])
            top[k] = _empty_like(top[k])
    if not any(counts.values()):
        return None, counts
    encode_instances(adf, vals, lib)
    return adf.to_bytes(), counts


def graph_empty(path):
    """The graph rebuilt with no edges (vanilla's nodes stay, edge-less: what the merger's adapter writes for a mod that deletes
    every vanilla edge)."""
    from modmerge.ad_graph import _vanilla_graph, rebuild
    from avadf import encode_instances
    adf, lib, vals, G = _vanilla_graph(vread(path))
    out = rebuild(G, [])
    encode_instances(adf, out, lib)
    return adf.to_bytes(), {"edges": len(G.E), "nodes": len(G.N)}


def stripped(node, classes, names):
    """True for a root child blank_world removes: its class is listed (and, with names, its `name` too)."""
    if (node.get(CLS) or b"").decode("latin-1") not in classes:
        return False
    return names is None or (node.get(K_NAME) or b"").decode("latin-1") in names


def blo_strip(path, classes, names=None):
    d = vread(path)
    root = rtpc.parse(d)
    if rtpc.build(root) != d:
        raise BlankError("%s does not rebuild byte for byte" % path)
    gone = [c for c in root.children if stripped(c, classes, names)]
    if names is not None and len(gone) != len(names):
        raise BlankError("%s: %d of the %d named objects found" % (path, len(gone), len(names)))
    root.children = [c for c in root.children if c not in gone]
    return rtpc.build(root), {"removed": len(gone), "kept": len(root.children)}


def navmesh_tiles():
    V = vanilla()
    return ["ai/tiles/%d_%d.navmeshc" % (x, z) for z in range(64) for x in range(64)
            if V.winner("ai/tiles/%d_%d.navmeshc" % (x, z))]


def movie_images(gfx):
    """A Scaleform movie's external images: ({image id: path}, {sub-image id: (image id, x0, y0, x1, y1)})."""
    body = zlib.decompress(gfx[8:])
    p = (5 + 4 * (body[0] >> 3) + 7) // 8 + 4
    images, subs = {}, {}
    while p < len(body):
        cl = struct.unpack_from("<H", body, p)[0]
        p += 2
        code, ln = cl >> 6, cl & 63
        if ln == 63:
            ln = struct.unpack_from("<I", body, p)[0]
            p += 4
        if code == 1009:                                     # id, format, mode, w, h (u16), export name, file name (u8 length)
            q = p + 10
            q += 1 + body[q]
            images[struct.unpack_from("<H", body, p)[0]] = "ui/" + body[q + 1:q + 1 + body[q]].decode("latin-1")
        elif code == 1008:
            c, img, x0, y0, x1, y1 = struct.unpack_from("<HH4H", body, p)
            subs[c] = (img, x0, y0, x1, y1)
        p += ln
        if code == 0:
            break
    return images, subs


def _blocks(rect):
    x0, y0, x1, y1 = rect
    return {(bx, by) for by in range(y0 // 4, (y1 - 1) // 4 + 1) for bx in range(x0 // 4, (x1 - 1) // 4 + 1)}


def dds_cleared(d, rects=None, spare=()):
    """A BC3 .dds of the same size with the 4x4 blocks touching `rects` (None = all) fully transparent (zero bytes). A block that also
    touches a `spare` rect stays, so the pictures that share the image lose nothing: at most a few faint pixels of the art remain."""
    h, w = struct.unpack_from("<II", d, 12)
    across = (w + 3) // 4
    if d[84:88] != b"DXT5" or len(d) != 128 + across * ((h + 3) // 4) * 16:
        raise BlankError("not a single-mip BC3 .dds: %dx%d %r, %d B" % (w, h, d[84:88], len(d)))
    if rects is None:
        return d[:128] + bytes(len(d) - 128)
    out = bytearray(d)
    for bx, by in set().union(*map(_blocks, rects)) - set().union(set(), *map(_blocks, spare)):
        out[128 + (by * across + bx) * 16:128 + (by * across + bx + 1) * 16] = bytes(16)
    return bytes(out)


def dlc_art():
    """{path: bytes} of the movie's images with the DLC art gone: an image only the art uses goes whole, a shared one by its rects."""
    images, subs = movie_images(vread(MAP_MOVIE))
    missing = [i for i in DLC_ART_SUBIMAGES if i not in subs]
    if missing:
        raise BlankError("%s has no sub-images %s (a new game version?)" % (MAP_MOVIE, missing))
    files = {}
    for img in sorted({subs[i][0] for i in DLC_ART_SUBIMAGES}):
        art = [v[1:] for k, v in subs.items() if v[0] == img and k in DLC_ART_SUBIMAGES]
        spare = [v[1:] for k, v in subs.items() if v[0] == img and k not in DLC_ART_SUBIMAGES]
        files[images[img]] = dds_cleared(vread(images[img]), art if spare else None, spare)
    return files


# ---------------------------------------------------------------- build
def build(out=OUT, keep=()):
    keep = set(keep)
    bad = keep - set(KEEPABLE)
    if bad:
        raise BlankError("unknown --keep %s (choose from %s)" % (", ".join(sorted(bad)), ", ".join(KEEPABLE)))
    files, report = {}, {"keep": sorted(keep), "parts": {}}
    if "index" not in keep:
        rows = []
        for p in INDEXES:
            files[p], r = index_file(p)
            rows += r
        report["rows"] = rows
        n = {}
        for r in rows:
            n[(r["action"], r["type"])] = n.get((r["action"], r["type"]), 0) + 1
        report["parts"]["index"] = {"%s type %d" % k: v for k, v in sorted(n.items())}
    if "revolution" not in keep:
        for p in REVOLUTIONS:
            files[p], c = adf_empty(p, keep=("ROMs",) if "roms" in keep else ())
            report["parts"][p] = c
    for p, (kind, classes, names) in BLO_STRIPS.items():
        if kind not in keep:
            files[p], report["parts"][p] = blo_strip(p, classes, names)
    if "graphs" not in keep:
        for p in GRAPHS:
            files[p], report["parts"][p] = graph_empty(p)
        files[ROUTES], report["parts"][ROUTES] = adf_empty(ROUTES, {"Routes"})
    if "occluders" not in keep:
        files[OCCLUDERS], report["parts"][OCCLUDERS] = adf_empty(OCCLUDERS, {"TerrainOccluderBoxes"})
    if "lights" not in keep:
        files[LIGHTS], report["parts"][LIGHTS] = adf_empty(LIGHTS, {"Lights"})
    for kind, paths, field in (("collect", COLLECTIONS, "Collectibles"), ("mrestart", MRESTARTS, "RestartPoints")):
        if kind not in keep:
            for p in paths:
                data, c = adf_empty(p, {field})
                report["parts"][p] = c
                if data is not None:                    # sky_fortress ships an empty collection already
                    files[p] = data
    if "navmesh" not in keep:
        tiles = navmesh_tiles()
        for t in tiles:
            files[t] = b""
        report["parts"]["navmesh"] = {"tiles": len(tiles)}
    if "dlcart" not in keep:
        art = dlc_art()
        files.update(art)
        report["parts"]["dlcart"] = sorted(art)
    write_mod(out, files, report)
    return files, report


def write_mod(out, files, report):
    if os.path.isdir(out):
        shutil.rmtree(out)
    manifest = {}
    for p, d in sorted(files.items()):
        dst = os.path.join(out, *p.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(d)
        manifest[p] = hashlib.sha1(d).hexdigest()
    ver = hashlib.sha1(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:12]
    meta = {"name": MOD, "version": ver, "author": "tools/re/blank_world.py",
            "description": "W0c blank world: no vanilla locations, DLC content, DLC map art, regions, roads, navmesh, landmarks, lakes "
                           "(docs/research/W0c_blank_world.md). Put island mods after it in the profile.",
            "checks": "passed"}
    with open(os.path.join(out, "mod.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1)
    side = os.path.dirname(os.path.abspath(out))
    with open(os.path.join(side, MOD + "_manifest.json"), "w", encoding="utf-8") as f:
        json.dump({"version": ver, "files": manifest, "report": {k: v for k, v in report.items() if k != "rows"}}, f, indent=1)
    if "rows" in report:
        with open(os.path.join(side, MOD + "_rows.json"), "w", encoding="utf-8") as f:
            json.dump(report["rows"], f, indent=0)
    print("%s: %d files, version %s" % (out, len(files), ver))


# ---------------------------------------------------------------- check (decode what was written)
def check(out=OUT):
    from modmerge.ad_adf import decode_adf
    from modmerge.ad_graph import Graph
    problems, lines = [], []

    def rd(p):
        f = os.path.join(out, *p.split("/"))
        return open(f, "rb").read() if os.path.exists(f) else None
    for p in INDEXES:
        d = rd(p)
        if d is None:
            continue
        root = propfile.Reader(d).node()
        on = [r["values"][K_FILE][1] for r in root["children"].values() if r["values"].get(K_ENABLED, (1, 1))[1] == 1]
        ev = sum(1 for r in root["children"].values() if r["values"].get(K_ENABLED, (1, 1))[1] == 0
                 and r["values"].get(K_ENABLE_EV, (14, []))[1])
        lines.append("%s: %d rows, %d enabled, %d disabled rows with an enable event" % (p, len(root["children"]), len(on), ev))
        if ev:
            problems.append("%s: disabled rows keep enable events" % p)
        for f in on:
            if decide_row(f, 2 if f in GLOBALS else 1)[0] == "drop" and f in GLOBALS:
                problems.append("%s: %s enabled but decided drop" % (p, f))
    for p in REVOLUTIONS + COLLECTIONS + MRESTARTS + [ROUTES, OCCLUDERS, LIGHTS]:
        d = rd(p)
        if d is None:
            continue
        _, _, vals = decode_adf(d)
        lines.append("%s: %s" % (p, {k: len(v) for k, v in vals[0].items() if hasattr(v, "__len__") and not isinstance(v, str)}))
    for p in GRAPHS:
        d = rd(p)
        if d is None:
            continue
        g = Graph(decode_adf(d)[2])
        lines.append("%s: %d nodes, %d edges, %d samples" % (p, len(g.N), len(g.E), len(g.smp)))
        if g.E:
            problems.append("%s still has edges" % p)
    for p in BLO_STRIPS:
        d = rd(p)
        if d is None:
            continue
        root = rtpc.parse(d)
        cls = {}
        for c in root.children:
            k = (c.get(CLS) or b"?").decode("latin-1")
            cls[k] = cls.get(k, 0) + 1
        lines.append("%s: %s" % (p, cls))
        if any(stripped(c, *BLO_STRIPS[p][1:]) for c in root.children):
            problems.append("%s keeps stripped objects" % p)
    for p in movie_images(vread(MAP_MOVIE))[0].values():
        d = rd(p)
        if d is None:
            continue
        van = vread(p)
        lines.append("%s: %d of %d bytes differ from vanilla" % (p, sum(a != b for a, b in zip(d, van)), len(van)))
        if len(d) != len(van) or d[:128] != van[:128]:
            problems.append("%s: size or header changed" % p)
    tiles = [p for p in navmesh_tiles() if rd(p) is not None]
    lines.append("navmesh: %d empty tiles" % len(tiles))
    if any(rd(p) for p in tiles):
        problems.append("a navmesh tile is not empty")
    print("\n".join(lines))
    print("CHECK %s" % ("OK" if not problems else "FAILED: " + "; ".join(problems)))
    return problems


# ---------------------------------------------------------------- decisions table
def decisions(md=False, show=True):
    rows = []
    for p in INDEXES:
        root = propfile.Reader(vread(p)).node()
        for key, row in root["children"].items():
            v = row["values"]
            f, t = v[K_FILE][1], v[K_TYPE][1]
            a, why = decide_row(f, t)
            rows.append((p, f, t, a, why, v.get(K_ENABLED, (1, 1))[1]))
    if not md:
        if show:
            print(json.dumps(rows, indent=0))
        return rows
    agg = {}
    for p, f, t, a, why, en in rows:
        agg.setdefault((t, a), 0)
        agg[(t, a)] += 1
    print("| location_type | action | rows |\n| --- | --- | --- |")
    for (t, a), n in sorted(agg.items()):
        print("| %d | %s | %d |" % (t, a, n))
    print("\n| global row (type 2) | action | why |\n| --- | --- | --- |")
    for p, f, t, a, why, en in rows:
        if t == 2:
            print("| `%s` | %s | %s |" % (f, a, why))
    print("\n| kept event rows (type 1) |\n| --- |")
    for p, f, t, a, why, en in rows:
        if t == 1 and a == "keep":
            print("| `%s` (%s) |" % (f, why))
    return rows


# ---------------------------------------------------------------- publish (merger mod folder + profile)
def _installed_profile():
    p = os.path.join(MODS, "_state", "installed.json")
    if not os.path.exists(p):
        return None
    try:
        return json.load(open(p, encoding="utf-8")).get("profile")
    except (OSError, ValueError):
        return None


def publish(out=OUT, island="hm_island"):
    if not os.path.exists(os.path.join(out, "mod.json")):
        raise BlankError("%s has no build (run build first)" % out)
    if not os.path.isdir(os.path.join(MODS, island)):
        raise BlankError("island mod %s is not in %s" % (island, MODS))
    dst, tmp = os.path.join(MODS, MOD), os.path.join(MODS, "." + MOD + ".new")
    if os.path.isdir(tmp):
        shutil.rmtree(tmp)
    shutil.copytree(out, tmp)
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    os.rename(tmp, dst)
    prof = os.path.join(MODS, "profiles", PROFILE + ".json")
    with open(prof, "w", encoding="utf-8") as f:
        json.dump({"description": "W0c probe: the vanilla world blanked (blank_world) + one island", "mods": [MOD, island],
                   "picks": PICKS}, f, indent=1)
    print("published %s and profile %s = [%s, %s]" % (dst, prof, MOD, island))


def unpublish():
    if _installed_profile() == PROFILE:
        raise BlankError("profile %s is installed: run `python tools\\modmerge.py install editor` first" % PROFILE)
    for p in (os.path.join(MODS, MOD), os.path.join(MODS, "profiles", PROFILE + ".json")):
        if os.path.isdir(p):
            shutil.rmtree(p)
            print("removed", p)
        elif os.path.exists(p):
            os.remove(p)
            print("removed", p)


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]
    out = args[args.index("--out") + 1] if "--out" in args else OUT
    keep = [args[i + 1] for i, a in enumerate(args) if a == "--keep"]
    try:
        if cmd == "build":
            build(out, keep)
            return 1 if check(out) else 0
        if cmd == "check":
            return 1 if check(out) else 0
        if cmd == "decisions":
            decisions("--md" in args)
            return 0
        if cmd == "publish":
            publish(out, args[args.index("--island") + 1] if "--island" in args else "hm_island")
            return 0
        if cmd == "unpublish":
            unpublish()
            return 0
    except BlankError as e:
        print("error:", e)
        return 2
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
