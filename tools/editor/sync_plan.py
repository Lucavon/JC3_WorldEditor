"""build.py plan (L1c): what a live Sync has to do after installing a new build over an old one (docs/research/L1_live_link.md
§3, §5d; hot-reload.md). From the two manifests (and the old/new files where the rows matter: location index, base edits,
objects.json) it lists

  commands   link lines for the running game, in order, each with its phase:
               "reload"       after `build.py install --live`: reload locations, world locreset / locadd / locmove /
                              locenable 0, reload terrain (+ world vegx 4), world horizon / ghf / roads / vegx 1 / terrx
               "after_finish" after `build.py finish-live` (a file left the dropzone and vanilla's copy must come back:
                              the reload must read the archives, not our old file)
  restart    paths whose change the running game cannot pick up (regions, rails, PDA, changed models at the
             same path, untested kinds), with the reason; the live install still writes them, they apply at the next start
  deferred   paths the new build no longer has: `install --live` leaves them in the dropzone until `finish-live`
             (after the "reload" phase: a removed file may belong to a location that is still loaded)
  manual     live, but only by moving (navmesh tiles re-stream when the player leaves the area and comes back)
  notes      things that are not applied until the next start but don't matter much (index AABB / distances; "later" paths:
             the PDA map tiles, also listed in `later`)
  entities   from objects.json: added / removed / changed (position, oid) entity ids, oid_changed (ids the editor must re-read)

Old side: a build dir (manifest.json), a manifest.json, or any folder in dropzone layout without a manifest (e.g. the
published mod special-mods/<project>/ = what is installed now; hashed here). Files of the old side are read only when their
hash still matches (a rebuilt-in-place old dir has none: the index and base-edit rows are then unknown -> restart).
"""
import hashlib
import json
import os
import re
import sys

from dropzone import load_manifest

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
RE = os.path.join(WS, "tools", "re")
if RE not in sys.path:
    sys.path.insert(0, RE)

FORMAT, VERSION = "jc3-sync-plan", 1
LOCMOVE_MIN = 25.0          # m: with a DLL that has no `world locbox`, a row whose centre moved less keeps its old row live
NOT_GAME = {"objects.json", "mod.json"}
ROW_FILE, ROW_POS, ROW_MAX, ROW_MIN = "6F57DC91", "01DFC541", "B37D021F", "ABFB1DC7"   # location index row values (propfile)
ROW_NEAR, ROW_FAR = "31534BC7", "4915C6F8"                                              # near_load_distance, far_load_distance

# path rules, first match wins: (regex, kind, detail). kind: restart (detail = reason), cmd (detail = link line),
# manual (detail = how), later (detail = what waits: applied at the next game start, listed in the notes, no restart prompt;
# H2: a sculpt changes the PDA tiles and the landmarks every time), landmarks, location (title from the regex group 1), index,
# base_edit, none
RULES = [
    (r"^(objects\.json|mod\.json|world_base\.json)$", "none", "not a game file"),      # world_base.json: B1d, -> mod.json base
    (r"^base_edit\.json$", "base_edit", None),
    # SL: settlement / province / region records live through the DLL's `settle` when the running game answers it (settle_sync.py)
    (r"^global/(jc3mod_regions|[^/]*_regions)\.(bl|bl\.toc|blo)$", "regions_bl",
     "regions / provinces / restart points: the revolution records are built at world start (revolution.md §2)"),
    (r"^global/revolution\.revolutionc$", "revolution",
     "regions / provinces / settlements: revolution records load at world start (revolution.md §2)"),
    (r"^global/revolution\.stringlookup$", "settle_later",
     "revolution names (regions / provinces / settlements): the name table loads at world start (a new name shows after the next start)"),
    (r"^profile/task\.onlinec$", "settle_later",
     "revolution progress tasks are read at login (G4): a new settlement's progress is saved only after the next start"),
    (r"^global/(rails\.blo|railroadgraph\.roadgraphc|routes\.routec)$", "restart",
     "rails / trains: restart until a live rail reload is tested (L1 §3)"),
    (r"^terrain/(water_(nvwaveworks|gerstner)_mod|nv_water_cull_mask)\.rawc$", "dll", "world water"),       # the ocean's wave maps, all four at once
    (r"^textures/water/water_mod\.ddsc$", "dll", "world water"),
    (r"^terrain/water_[^/]*\.rawc$", "restart", "water map: the game reads it once at its start"),
    (r"^textures/water/", "restart", "water texture: the resource cache keeps the first loaded copy (hot-reload.md)"),
    (r"^textures/ui/", "later", "the in-game map (PDA) shows the change after the next game start (tile loader untraced, "
                                "hot-reload.md)"),
    (r"^global/all_lightobjects\.light_infoc$", "dll", "world lights"),     # O6d: live when the running DLL answers, else restart
    (r"^terrain/jc3/terrain\.occludersc$", "restart", "terrain occluder boxes: the landscape reads the list once at engine start "
                                                      "(T7-R: CLandscapeManager::InitializeSystem, no reload)"),
    (r"^global/[^/]*_water\.(bl|bl\.toc|blo)$", "restart", "water boxes / rivers: live reload untested (L1 §3), fallback restart"),
    (r"^global/[^/]*air_traffic[^/]*$", "restart", "air splines: registered at load, live reload untested (R4c), fallback restart"),
    (r"^locations/.*(_ai|_sea_lanes)(_\d+x\d+)?\.(nl|fl|bl|blo)(\.toc)?$", "restart",
     "AI paths / sea lanes: registered at load, live reload untested (R4c), fallback restart"),
    # population (parked cars, people, cover): a reloaded location re-creates its rules and their PostInit re-arms them (Reset ->
    # Activate unless they wait for an activate event): in-game SP g1 2026-10-25 (new slots in 0.4 s, old cars gone), so the generic
    # location rule below (`reload locations`) applies (docs/research/SP_spawns.md §5)
    (r"^terrain/jc3/patches/[^/]+\.streampatch$", "cmd", "reload terrain"),
    (r"^textures/landscape/horizon_\d+\.ddsc$", "cmd", "world horizon"),
    (r"^terrain/global_heightfield\.rawc$", "cmd", "world ghf"),
    (r"^global/roadgraph\.roadgraphc$", "cmd", "world roads"),
    (r"^climate/vegetation\.vegetationinfo$", "cmd", "world vegx 1"),
    (r"^climate/terrainsystem\.terrainsystemc$", "cmd", "world terrx"),
    (r"^ai/tiles/[^/]+\.navmeshc$", "navtile", "navmesh tiles re-stream when the player leaves the area and comes back"),
    (r"^global/landmarks_gen\.(bl|bl\.toc|blo)$", "landmarks", None),
    (r"^models/landmarks/", "landmarks", None),
    (r"^(dlc/[^/]+/[^/]+_world\.bin|locations/world\.bin)$", "index", None),
    (r"^(locations/.+?)\.(nl|fl|bl|blo)(\.toc)?$", "location", None),
    (r"^(global/.+?)\.(bl|blo)(\.toc)?$", "global", None),
    (r"^(models|textures)/", "asset", None),         # top-level files the location bundles reference (generated collision ...)
]
CMD_ORDER = ["reload terrain", "world vegx 4", "world horizon", "world ghf", "world roads", "world vegx 1", "world terrx"]
# kind "dll": a `world` command only a newer DLL has, behind its own ini gate (D4). Planned only when the running game answers
# `world <cmd> status` (game_link.dll_answers; tests set DLL_PROBE), else a restart with this reason.
DLL_ORDER = ["world water", "world lights"]      # after CMD_ORDER
DLL_RESTART = {"world lights": "distant light dots: the list is read once at engine start, and the running game's DLL has no "
                               "`world lights` or it is off ([world_reload] lights=0; O6_distant_lod.md §6)",
               "world water": "ocean waves: the game reads its wave maps once at its start, and the running game's mod has no `world water` or it is "
                              "off ([live_terrain] apply=0)"}
DLL_PROBE = None


def dll_live(cmd, cache):
    if cmd not in cache:
        probe = DLL_PROBE
        if probe is None:
            tools = os.path.join(WS, "tools")
            if tools not in sys.path:
                sys.path.insert(0, tools)
            import game_link
            probe = game_link.dll_answers
        cache[cmd] = bool(probe(cmd[len("world "):]))
    return cache[cmd]


PATCH_RX = re.compile(r"^terrain/jc3/patches/patch_(\d\d)_(\d\d)_(\d\d)\.streampatch$")
RESTREAM_MAX = 256                 # patches; more = F9 (`reload terrain`) is as good
RESTREAM_PER_LINE = 32
RESTREAM_PROBE = None              # tests: callable() -> bool instead of asking the running game


def restream_lines(rels, cache):
    """LT-5: [(link line, why)] that re-stream exactly these patch files (`lt restream LOD X Z ...`, live_terrain.cpp), or [] when the
    running DLL has no `lt restream` (or [live_terrain] apply=0) or there are too many: then the plan keeps `reload terrain`."""
    pts = []
    for r in sorted(rels):
        m = PATCH_RX.match(r)
        if not m:
            return []
        pts.append((int(m.group(1)), int(m.group(2)), int(m.group(3)), r))
    if not pts or len(pts) > RESTREAM_MAX:
        return []
    if "lt restream" not in cache:
        probe = RESTREAM_PROBE
        if probe is None:
            tools = os.path.join(WS, "tools")
            if tools not in sys.path:
                sys.path.insert(0, tools)
            import game_link
            probe = game_link.restream_answers
        cache["lt restream"] = bool(probe())
    if not cache["lt restream"]:
        return []
    out = []
    for i in range(0, len(pts), RESTREAM_PER_LINE):
        part = pts[i:i + RESTREAM_PER_LINE]
        out.append(("lt restream " + " ".join("%d %d %d" % (L, x, z) for L, x, z, _ in part), [r for *_, r in part]))
    return out


NAV_RX = re.compile(r"^ai/tiles/(\d+)_(\d+)\.navmeshc$")
NAVRELOAD_PROBE = None             # tests: callable() -> bool instead of asking the running game


def navreload_lines(rels, cache):
    """LT-6R: [(link line, why)] that reload these navmesh tiles in the running game (`navreload X Z ...`, nav_probe.cpp; tiles the
    streamer does not hold are skipped there: they load from the new file when the camera comes), or [] without such a DLL."""
    pts = []
    for r in sorted(rels):
        m = NAV_RX.match(r)
        if m:
            pts.append((int(m.group(1)), int(m.group(2)), r))
    if not pts:
        return []
    if "navreload" not in cache:
        probe = NAVRELOAD_PROBE
        if probe is None:
            tools = os.path.join(WS, "tools")
            if tools not in sys.path:
                sys.path.insert(0, tools)
            import game_link
            probe = game_link.navreload_answers
        cache["navreload"] = bool(probe())
    if not cache["navreload"]:
        return []
    return [("navreload " + " ".join("%d %d" % (x, z) for x, z, _ in pts[i:i + 32]), [r for *_, r in pts[i:i + 32]])
            for i in range(0, len(pts), 32)]


def _json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


class Side:
    """One side of the plan: {rel: sha1} + where its files are (read only while their hash matches)."""

    def __init__(self, p):
        p = os.path.abspath(p)
        if os.path.isfile(p):                                   # a manifest.json
            self.man = load_manifest(p)
            self.root = os.path.join(os.path.dirname(p), "out")
            self.dir = os.path.dirname(p)
        elif os.path.exists(os.path.join(p, "manifest.json")):  # a build dir
            self.man = load_manifest(p)
            self.root = os.path.join(p, "out")
            self.dir = p
        elif os.path.isdir(p):                                  # a folder in dropzone layout (special-mods/<project>/)
            files = {}
            for d, _, fs in os.walk(p):
                for f in fs:
                    rel = os.path.relpath(os.path.join(d, f), p).replace("\\", "/")
                    if rel in NOT_GAME and rel != "objects.json":
                        continue
                    q = os.path.join(d, f)
                    files[rel] = {"sha1": sha1(q), "size": os.path.getsize(q), "step": "?"}
            self.man = {"project": None, "files": files}
            self.root = p
            self.dir = p
        else:
            raise SystemExit("plan: %s is neither a build dir, a manifest nor a folder" % p)
        self.files = {k.lower(): v for k, v in self.man["files"].items()}
        self.rels = {k.lower(): k for k in self.man["files"]}

    def read(self, key):
        """Bytes of a path of this side, or None when the file is gone or no longer what the manifest says."""
        if key not in self.files:
            return None
        p = os.path.join(self.root, *self.rels[key].split("/"))
        if not os.path.isfile(p) or sha1(p) != self.files[key]["sha1"]:
            return None
        with open(p, "rb") as f:
            return f.read()


def classify(rel):
    for rx, kind, detail in RULES:
        m = re.match(rx, rel, re.I)
        if m:
            return kind, detail, m
    return "restart", "no live reload known for this kind of file (untested)", None


def index_rows(data):
    import propfile
    n = propfile.Reader(data).node()
    return n["values"], n["children"]


def row_title(row):
    v = row["values"].get(ROW_FILE)
    return v[1] if v and v[0] == 3 else None


def row_vec(row, key):
    v = row["values"].get(key)
    return list(v[1]) if v and v[0] == 5 else None


def row_num(row, key):
    v = row["values"].get(key)
    return float(v[1]) if v and v[0] in (1, 2) else None


def locbox_line(old, new):
    """The `world locbox` line that gives the running game the row `new` in place of `old` (0 0 = the distances did not change), or None for a
    row without a box (global locations store an inverted one)."""
    t, lo, hi = row_title(new), row_vec(new, ROW_MIN), row_vec(new, ROW_MAX)
    if not t or not lo or not hi or any(a > b for a, b in zip(lo, hi)):
        return None
    dist = [row_num(new, k) for k in (ROW_NEAR, ROW_FAR)]
    if None in dist or dist == [row_num(old, k) for k in (ROW_NEAR, ROW_FAR)]:
        dist = [0.0, 0.0]
    return "world locbox %s %s" % (t, " ".join("%.2f" % v for v in (*lo, *hi, dist[0], max(dist))))


def unique(title, titles):
    """`world locmove/locenable` act on every info whose title CONTAINS the substring: refuse an ambiguous one."""
    return not any(t != title and title.lower() in t.lower() for t in titles)


def edit_locations(data):
    """{location path (lower case) or None for key-form targets: canonical JSON of that location's edits} of a base_edit.json."""
    out = {}
    if data is None:
        return out
    for e in json.loads(data.decode("utf-8")).get("edits", []):
        loc = str(e.get("target", "")).split(":", 1)[0]
        key = None if loc.lower().startswith("0x") else re.sub(r"\.(nl|fl|bl|blo)$", "", loc.lower())
        out.setdefault(key, []).append(json.dumps(e, sort_keys=True))
    return out


DROPZONE = None                    # tests: the folder whose files `unless` names (default: the editor's install layout's dropzone)


def dropzone():
    if DROPZONE is not None:
        return DROPZONE
    import mergeinstall
    return mergeinstall.layout().dropzone


def plan(old, new, out_dir=None, live=None, patches_kept=False, stand_ins=()):
    """The sync plan of installing build `new` over `old` (paths: see the module docstring). out_dir: where to write the
    `world locadd` file(s) (default <new build>/work/plan). live: {path: sha1} of files whose content the running game already
    holds from a live path (RL-7: the road graph the game loaded from the live worker's `roads_graph`; R2a: a roads location file
    the game shows with the pieces sent live, the worker's `roads_held`: its location gets a reload command of its own). Their reload command
    stays, with "unless": [{"file": the dropzone path, "sha1"}] (action "unless live"): `game_link.py sync` skips it when the
    installed file has those bytes. The install decides them, not the build: a profile that merges road graphs (the editor's,
    Europe's) installs the merge of the build's file with the other projects' (review #2), so the build's own sha1 says nothing.
    Terrain patches in `live` (the finished patches the game shows, LiveBake) are no merges: one whose new file has those bytes is not
    re-streamed at all. patches_kept: the game holds finished patches for areas it has not loaded; it forgets them (`s3d bake clear`) before
    anything streams in from the new files. stand_ins: titles of the live locations that hold new roads until the real ones exist (LiveRoads;
    their objects have the ids of the built ones and are tagged with the title): they go before anything else."""
    A, B = Side(old), Side(new)
    out_dir = out_dir or os.path.join(B.dir, "work", "plan")
    keys = sorted(set(A.files) | set(B.files))
    changed = []
    for k in keys:
        a, b = A.files.get(k), B.files.get(k)
        if a and b and a["sha1"] == b["sha1"]:
            continue
        change = "added" if not a else "removed" if not b else "changed"
        changed.append({"path": B.rels.get(k) or A.rels[k], "key": k, "change": change, "step": (b or a).get("step", "?")})
    doc = {"format": FORMAT, "version": VERSION, "old": A.dir, "new": B.dir, "changed": [], "commands": [], "restart": [],
           "deferred": [], "manual": [], "notes": [], "entities": {}}
    reload_titles, global_titles, cmds, after_titles = {}, {}, {}, {}
    locenable, locadd_rows, locmove, locbox = {}, {}, [], []
    restart = doc["restart"]

    def want_reload(title, path, store=None):
        (reload_titles if store is None else store).setdefault(title, []).append(path)

    def need_restart(path, reason):
        restart.append({"path": path, "reason": reason})

    later = {}                                       # detail -> paths applied at the next game start (no restart prompt)
    unless = {}                                      # RL-7: detail -> [{"file", "sha1"}] the running game holds live
    navtiles = []                                    # LT-6R: changed navmesh tiles (navreload, else manual)
    after_cmds, dll_cache = {}, {}                   # "dll" commands that must wait for finish-live; DLL probe answers

    removed_locs = set()
    settle_items = []                                # SL: revolution / regions / names / tasks (settle_sync.py)
    for c in changed:
        if c["change"] == "removed" and classify(c["path"])[0] != "none":
            doc["deferred"].append(c["path"])
    # locations whose every bundle file is gone: unloaded (locenable 0), never reloaded
    for c in changed:
        kind, _, m = classify(c["path"])
        if kind == "location" and c["change"] == "removed":
            t = m.group(1)
            if not any(re.match(r"^%s\.(nl|fl|bl|blo)(\.toc)?$" % re.escape(t.lower()), k) for k in B.files):
                removed_locs.add(t)
    for c in changed:
        rel, ch = c["path"], c["change"]
        kind, detail, m = classify(rel)
        c["action"] = kind
        if kind == "none":
            pass
        elif kind == "asset":
            # a new path loads with the location that references it (whose bundle changed too); a changed one keeps the
            # cached copy; a removed one waits for finish-live
            if ch == "changed":
                need_restart(rel, "changed file at the same path: the resource cache keeps the first loaded copy "
                                  "(asset-pipeline.md 6e)")
            else:
                c["action"] = "with its location" if ch == "added" else "deferred delete"
        elif kind == "restart":
            need_restart(rel, detail)
        elif kind == "dll":
            if not dll_live(detail, dll_cache):
                need_restart(rel, DLL_RESTART[detail])
            elif ch == "removed":
                after_cmds.setdefault(detail, []).append(rel)    # vanilla's copy must be back first (finish-live)
            else:
                cmds.setdefault(detail, []).append(rel)
        elif kind == "cmd":
            if detail == "world roads" and not dll_live(detail, dll_cache):
                # crash 2026-10-28 (CTrainRoute::GetRoadGraphIterator, and in the control run CRoadManager::GetCardinalSplineByEdgeId):
                # LoadGraphs re-reads and RELEASES the old graphs and train routes while live trains still point into them. A DLL
                # that keeps the old instances alive ([world_reload] roads_keep_old=1, answers `world roads status`) is safe; any
                # other running game needs a restart for a road graph change (docs/roads.md)
                need_restart(rel, "road graph reload frees the graphs and train routes that live trains still use (crashed the game, "
                                  "2026-10-28): the running DLL does not keep them ([world_reload] roads_keep_old): restart")
                continue
            if PATCH_RX.match(rel) and ch != "removed" and (live or {}).get(rel, "").lower() == B.files[c["key"]]["sha1"]:
                c["action"] = "shown live"
                continue
            cmds.setdefault(detail, []).append(rel)
            if live and B.files.get(c["key"]) is not None and live.get(rel):
                # RL-7: the game loaded these bytes live; the reload is skipped after the install when it wrote the same (no second
                # reload, no leak)
                unless.setdefault(detail, []).append({"file": os.path.join(dropzone(), *rel.split("/")), "sha1": live[rel].lower()})
                c["action"] = "unless live"
                doc["notes"].append("%s: the running game holds %s live: `%s` is sent only when the installed file has other bytes"
                                    % (rel, live[rel][:12].lower(), detail))
            if detail == "reload terrain":
                # V1 C1 (in-game 2026-10-22): after `reload terrain` the GPU near vegetation of the reloaded patches is gone
                # until the vegetation system re-reads all patches (vegx 4 = ReloadAllPatches, after the render-idle wait)
                cmds.setdefault("world vegx 4", []).append(rel)
            if detail == "world roads":
                doc["notes"].append("road graph reloaded live; traffic on the new graph is untested (L1 §3)")
        elif kind == "navtile":                          # LT-6R: `navreload` when the running DLL has it, else manual
            navtiles.append((rel, detail))
        elif kind == "manual":
            doc["manual"].append({"path": rel, "how": detail})
        elif kind == "later":
            c["action"] = "next start"
            later.setdefault(detail, []).append(rel)
        elif kind == "landmarks":
            # g-dll (in-game 2026-10-22, build/g_dll/report.json): the DLL re-queues a flagged global once it is released, so
            # `reload locations global/landmarks_gen` comes back by itself in ~1 s (before: never, U1; hot-reload.md). A
            # changed model at the same path stays a restart (the resource cache); new models load with the landmarks location.
            if rel.lower().startswith("models/"):
                if ch == "changed":
                    need_restart(rel, "changed landmark model at the same path: the resource cache keeps the first loaded copy "
                                      "(asset-pipeline.md 6e)")
                elif ch == "added":
                    c["action"] = "with the landmarks"
            else:
                want_reload("global/landmarks_gen", rel, global_titles)
        elif kind == "location":
            t = m.group(1)
            if t in removed_locs:
                continue
            want_reload(t, rel)
        elif kind == "global":
            if ch == "removed" and not any(k.startswith(m.group(1).lower() + ".") for k in B.files):
                need_restart(rel, "a global location left the build: globals load once per session")
            else:
                want_reload(m.group(1), rel, global_titles)
        elif kind == "index":
            _index(A, B, c, doc, locenable, locadd_rows, locmove, locbox, removed_locs, need_restart, dll_cache)
        elif kind == "base_edit":
            _base_edits(A, B, c, doc, want_reload, after_titles, need_restart)
        elif kind in ("revolution", "regions_bl", "settle_later"):
            settle_items.append((c, kind, detail))
    settle_lines = _settle(A, B, settle_items, doc, need_restart, later, dll_cache)
    added_titles = {row_title(r) for k, r in locadd_rows.items() if k != "_values"}
    for t in list(reload_titles):                    # not in the live index yet (locadd loads it) or being unloaded
        if t in added_titles or t in removed_locs:
            del reload_titles[t]
    for t in sorted(removed_locs):
        if t not in locenable:
            locenable[t] = [p for p in doc["deferred"] if p.lower().startswith(t.lower() + ".")]
    # ---- commands, in order
    C = doc["commands"]
    for t in stand_ins:
        C.append({"cmd": "lo rm tag=%s handover" % t, "phase": "reload", "why": [], "what": "new roads shown live: the new files hold them", "optional": True})
        C.append({"cmd": "world locenable %s 0" % t, "phase": "reload", "why": [], "what": "the live location they stood in", "optional": True})
    for line in settle_lines:                        # SL: records first (a reloaded chaos prop then finds its record)
        C.append({"cmd": line, "phase": "reload", "why": ["global/revolution.revolutionc"], "what": "settlement / border record (settle_live)"})
    titles_all = [t for t in list(reload_titles) + list(global_titles) + list(after_titles) + list(locenable)]
    for t, why in sorted(locenable.items()):
        C.append({"cmd": "world locenable %s 0" % t, "phase": "reload", "why": why,
                  "what": "unload the removed location before its files are deleted (finish-live)"})
    # index rows first (the streamer then tests the new rows), then the reloads
    if locadd_rows:
        import propfile
        os.makedirs(out_dir, exist_ok=True)
        data = propfile.write_node({"values": locadd_rows.pop("_values"), "children": locadd_rows})
        p = os.path.join(out_dir, "locadd_%s.bin" % hashlib.sha1(data).hexdigest()[:10])
        with open(p, "wb") as f:
            f.write(data)
        C.append({"cmd": "world locadd " + os.path.abspath(p), "phase": "reload",
                  "why": sorted(row_title(r) for r in locadd_rows.values()),
                  "what": "index rows of new locations (ReadLocationInfos + reset, R4b)"})
    for line, why in locbox:
        C.append({"cmd": line, "phase": "reload", "why": why, "what": "the location's index row as built: box, centre, distances"})
    for t, d, why, pb in locmove:
        if pb and dll_live("world locpos", dll_cache):   # SL-B6: absolute, so a live far drag (house locsync) never adds to it
            C.append({"cmd": "world locpos %s %.3f %.3f %.3f" % (t, *pb), "phase": "reload", "why": why,
                      "what": "index row centre set to the built one; box size and distances apply at the next start"})
            continue
        C.append({"cmd": "world locmove %s %.3f %.3f %.3f" % (t, *d), "phase": "reload", "why": why,
                  "what": "index row centre moved; box size and distances apply at the next start"})
    # R2a (RL doc §3.1): a location whose every changed file the running game already shows (`live`: the live road worker's
    # `roads_held`, the roads location with the pieces sent live) keeps its reload, alone and with "unless" (as `world roads`):
    # `game_link.py sync` skips it when the installed files have those bytes
    byrel = {c["path"]: c for c in changed}
    held = {}
    for t, ps in sorted(reload_titles.items()):
        if live and all(live.get(p) and p in byrel and B.files.get(byrel[p]["key"]) is not None for p in ps):
            held[t] = [{"file": os.path.join(dropzone(), *p.split("/")), "sha1": live[p].lower()} for p in sorted(ps)]
            for p in ps:
                byrel[p]["action"] = "unless live"
            doc["notes"].append("%s: the running game shows %s live: its `reload locations` is sent only when the installed file%s other "
                                "bytes" % (t, ", ".join(sorted(ps)), " has" if len(ps) == 1 else "s have"))
    titles = sorted(t for t in reload_titles if t not in held) + sorted(global_titles)
    for i in range(0, len(titles), 8):
        part = titles[i:i + 8]
        C.append({"cmd": "reload locations " + " ".join(part), "phase": "reload", "wait": True,
                  "why": sorted(p for t in part for p in (reload_titles.get(t) or global_titles.get(t)))})
    for t in sorted(held):
        C.append({"cmd": "reload locations " + t, "phase": "reload", "wait": True, "why": sorted(reload_titles[t]), "unless": held[t]})
    gone = sorted(road_oids(A) - road_oids(B))
    for i in range(0, len(gone), ROADS_PER_LINE):    # after the reloads: other roads may stand in their place, whose asphalt is made first
        C.append({"cmd": "rl gone " + " ".join(gone[i:i + ROADS_PER_LINE]), "phase": "reload", "why": [], "optional": True,
                  "what": "roads that left the build: their asphalt goes (the engine would leave it drawn)"})
    over = sorted({(t, u) for t in titles + sorted(held) for u in titles_all + [_title(p) for p in B.rels.values() if _title(p)]
                   if u and u != t and t.lower() in u.lower()})
    for t, u in over:
        doc["notes"].append("reload filter %s also matches %s (substring): that location reloads too (harmless)" % (t, u))
    if global_titles:
        C.append({"cmd": "world locreset", "phase": "reload", "why": sorted(global_titles),
                  "what": "flagged global locations come back only after a reset (hot-reload.md)"})
    nl = navreload_lines([r for r, _ in navtiles], dll_cache) if navtiles else []
    if navtiles and not nl:
        doc["manual"] += [{"path": r, "how": d} for r, d in navtiles]
    n_live = sum(c.get("action") == "shown live" for c in changed)
    if n_live:
        doc["notes"].append("%d terrain patch%s: the running game shows the new file already" % (n_live, "" if n_live == 1 else "es"))
    if patches_kept:
        C.append({"cmd": "s3d bake clear", "phase": "reload", "why": [], "what": "finished terrain patches kept for areas not loaded: the new files hold them"})
    for k in CMD_ORDER + DLL_ORDER:
        if k in cmds:
            if k == "reload terrain":
                rs = restream_lines(cmds[k], dll_cache)
                if rs:                                   # LT-5: only the changed patches re-stream (F9 reloads every loaded one)
                    C += [{"cmd": line, "phase": "reload", "why": why} for line, why in rs]
                    # no `world vegx 4` after a restream (rl-r2a-dll.md 9.4, in-game 9.6): the engine's cascade takes the restreamed cell's finer layers down and rebuilds
                    # them, vegetation included; the whole-landscape flag only existed for `reload terrain` (F9), which does not
                    cmds.pop("world vegx 4", None)
                    continue
            C.append({"cmd": k, "phase": "reload", "why": sorted(cmds[k])})
            if len(unless.get(k, [])) == len(cmds[k]):       # (every file of the command is held live)
                C[-1]["unless"] = unless[k]
    C += [{"cmd": line, "phase": "reload", "why": why} for line, why in nl]
    ta = sorted(after_titles)
    for i in range(0, len(ta), 8):
        C.append({"cmd": "reload locations " + " ".join(ta[i:i + 8]), "phase": "after_finish", "wait": True,
                  "why": sorted(p for t in ta[i:i + 8] for p in after_titles[t])})
    for k in DLL_ORDER:
        if k in after_cmds:
            C.append({"cmd": k, "phase": "after_finish", "why": sorted(after_cmds[k])})
    _entities(A, B, doc)
    doc["changed"] = [{k: v for k, v in c.items() if k != "key"} for c in changed]
    for detail, paths in later.items():
        doc["notes"].append("next start (%d file%s, %s%s): %s" % (len(paths), "" if len(paths) == 1 else "s", paths[0],
                                                                 ", ..." if len(paths) > 1 else "", detail))
    doc["later"] = sorted(p for ps in later.values() for p in ps)
    doc["restart_needed"] = bool(restart)
    doc["live"] = not restart
    doc["summary"] = {"changed": len(changed), "commands": len(C), "restart": len(restart), "deferred": len(doc["deferred"]),
                      "manual": len(doc["manual"])}
    return doc


def _title(rel):
    m = re.match(r"^(locations/.+?|global/.+?)\.(nl|fl|bl|blo)(\.toc)?$", rel, re.I)
    return m.group(1) if m else None


def _index(A, B, c, doc, locenable, locadd_rows, locmove, locbox, removed_locs, need_restart, cache):
    """Location index rows: new -> world locadd, gone -> world locenable 0, changed -> world locbox: the whole row, however little it changed,
    because the engine culls a location's models by the row's box when it loads (CLocation::LoadModelCollection), so a house rebuilt a few
    metres up or turned on the spot vanished in plain view with the old one. An older DLL: centre moved >= LOCMOVE_MIN -> world locmove."""
    rel = c["path"]
    da, db = A.read(c["key"]), B.read(c["key"])
    if c["change"] == "changed" and da is None:
        need_restart(rel, "the location index changed and the old index is not available (rebuilt in place?): rows unknown")
        return
    if c["change"] == "added" and db is not None:
        da = None
    if db is None and c["change"] != "removed":
        need_restart(rel, "the new location index is not readable")
        return
    va, ra = index_rows(da) if da else ({}, {})
    vb, rb = index_rows(db) if db else ({}, {})
    titles = [row_title(r) for r in list(ra.values()) + list(rb.values()) if row_title(r)]
    for k, r in rb.items():
        t = row_title(r)
        if k not in ra:
            locadd_rows.setdefault("_values", vb)
            locadd_rows[k] = r
        elif r != ra[k]:
            pa, pb = row_vec(ra[k], ROW_POS), row_vec(r, ROW_POS)
            d = [y - x for x, y in zip(pa, pb)] if pa and pb else [0.0, 0.0, 0.0]
            dist = sum(v * v for v in d) ** 0.5
            line = locbox_line(ra[k], r)
            if line and dll_live("world locbox", cache):
                locbox.append((line, [rel]))
            elif dist >= LOCMOVE_MIN and t and unique(t, titles):
                locmove.append((t, d, [rel], pb))
            elif dist >= LOCMOVE_MIN:
                need_restart(rel, "index row of %s moved %.0f m but its title is not unique for locmove" % (t, dist))
            else:
                doc["notes"].append("index row of %s changed (AABB / distances, centre %.1f m): the running game keeps the old "
                                    "row until the next start: what it holds can vanish while in view" % (t, dist))
    for k, r in ra.items():
        if k not in rb:
            t = row_title(r)
            if t and unique(t, titles):
                locenable.setdefault(t, [rel])
                removed_locs.add(t)
            else:
                need_restart(rel, "index row of %s removed, title not unique for locenable" % t)


def _base_edits(A, B, c, doc, want_reload, after_titles, need_restart):
    """base_edit.json: reload every location whose edits changed; one whose edits are all gone reloads after finish-live
    (the merger removes our copy of the vanilla file, the reload must read the archives)."""
    da, db = A.read(c["key"]), B.read(c["key"])
    if c["change"] == "changed" and da is None:
        need_restart(c["path"], "base_edit.json changed and the old file is not available: edited locations unknown")
        return
    ea, eb = edit_locations(da), edit_locations(db)
    for loc in sorted(set(ea) | set(eb), key=str):
        if ea.get(loc) == eb.get(loc):
            continue
        if loc is None:
            need_restart(c["path"], "base edit with a key-form target (0x...): its location is not known to plan")
            continue
        title = loc
        if title.startswith("global/") or "/global/" in title:
            need_restart(c["path"], "base edit in a global location %s: live untested" % title)
        elif loc in eb:
            want_reload(title, c["path"])
        else:
            after_titles.setdefault(title, []).append(c["path"])
            doc["notes"].append("base edits of %s removed: run finish-live first, then reload it (vanilla's copy returns)" % title)




def _settle(A, B, items, doc, need_restart, later, cache):
    """SL: the revolution records, the regions location, names and tasks. With a DLL that answers `settle` (settle_live), border /
    type / new / removed settlement changes become `settle` lines and what waits for a world start is listed (no prompt); anything
    else, or no such DLL, is a restart with its reason (settle_sync.py)."""
    if not items:
        return []
    import settle_sync
    if not settle_sync.answers(cache):
        for c, kind, detail in items:
            need_restart(c["path"], detail + (" (no live path: the running DLL has no `settle` or [settle_live] enabled=0)"
                                              if kind != "settle_later" else ""))
        return []
    lines = []
    for c, kind, detail in items:
        rel = c["path"]
        if kind == "settle_later":
            c["action"] = "next start"
            later.setdefault(detail, []).append(rel)
            continue
        if kind == "regions_bl" and rel.lower().endswith(".toc"):
            c["action"] = "with its location"
            continue
        da, db = A.read(c["key"]), B.read(c["key"])
        if db is None:
            need_restart(rel, detail + " (file removed or unreadable)")
            continue
        d = settle_sync.diff(da, db) if kind == "revolution" else settle_sync.regions_bl(da, db)
        for r in d["restart"]:
            need_restart(rel, r)
        lines += d.get("lines", [])
        for x in d["later"]:
            later.setdefault(x, []).append(rel)
        doc["notes"] += [n for n in d["notes"] if n not in doc["notes"]]
        c["action"] = "settle" if not d["restart"] else "restart"
    return lines


def _entities(A, B, doc):
    oa = _objects(A)
    ob = _objects(B)
    if ob is None:
        doc["entities"] = {"note": "the new build has no objects.json (built before L1c)"}
        return
    ea, eb = (oa or {}).get("entities", {}), ob.get("entities", {})
    added = sorted(set(eb) - set(ea))
    removed = sorted(set(ea) - set(eb))
    changed, oid_changed = [], []
    for k in sorted(set(ea) & set(eb)):
        a, b = ea[k], eb[k]
        if a.get("target") != b.get("target") or a.get("location") != b.get("location"):
            oid_changed.append(k)
        if a.get("pos") != b.get("pos") or a.get("target") != b.get("target") or a.get("objects") != b.get("objects"):
            changed.append(k)
    doc["entities"] = {"added": added, "removed": removed, "changed": changed, "oid_changed": oid_changed}
    if oa is None:
        doc["entities"]["note"] = "the old side has no objects.json: every entity counts as added"


ROADS_PER_LINE = 256               # `rl gone` takes this many


def road_oids(side):
    """The object ids of a build's road pieces (objects.json, RL-6)."""
    return {o["oid"] for e in ((_objects(side) or {}).get("entities") or {}).values() for o in e.get("objects") or [] if o.get("class") == "CRoadObject"}


def _objects(side):
    d = side.read("objects.json")
    return json.loads(d.decode("utf-8")) if d else None


def summary(doc):
    """Readable lines."""
    s = doc["summary"]
    out = ["plan %s -> %s: %d changed path(s), %d command(s), %d restart, %d deferred delete(s), %d manual" % (
        doc["old"], doc["new"], s["changed"], s["commands"], s["restart"], s["deferred"], s["manual"])]
    out.append("  live: %s" % ("yes, no restart needed" if doc["live"] else "partly: RESTART needed for %d path(s)" % s["restart"]))
    for c in doc["changed"]:
        out.append("  %-8s %-10s %s  -> %s" % (c["change"], c["step"], c["path"], c["action"]))
    if doc["commands"]:
        out.append("commands (send over the link after `build.py install <new> --live`):")
        for c in doc["commands"]:
            out.append("  [%s] %s%s%s" % (c["phase"], c["cmd"], "   (wait until reloaded)" if c.get("wait") else "",
                                          "   (unless the installed file is the live one)" if c.get("unless") else ""))
    if doc["deferred"]:
        out.append("deferred deletes (`build.py finish-live` after the reload phase): %d" % len(doc["deferred"]))
        for p in doc["deferred"][:20]:
            out.append("  " + p)
    for r in doc["restart"]:
        out.append("RESTART %s: %s" % (r["path"], r["reason"]))
    for m in doc["manual"][:5]:
        out.append("manual  %s: %s" % (m["path"], m["how"]))
    if len(doc["manual"]) > 5:
        out.append("manual  ... %d more" % (len(doc["manual"]) - 5))
    for n in doc["notes"]:
        out.append("note    " + n)
    e = doc["entities"]
    if "added" in e:
        out.append("entities: %d added, %d removed, %d changed, %d with new object ids" % (
            len(e["added"]), len(e["removed"]), len(e["changed"]), len(e["oid_changed"])))
    return out


def jsonl(doc):
    """The doc's line proposal (L1 §3): one {"cmd": ...} per command, then {"restart": [...]}, {"deferred": [...]}."""
    lines = [json.dumps({"cmd": c["cmd"], "phase": c["phase"], **({"wait": True} if c.get("wait") else {}),
                         **({"unless": c["unless"]} if c.get("unless") else {}), **({"optional": True} if c.get("optional") else {})})
             for c in doc["commands"]]
    if doc["restart"]:
        lines.append(json.dumps({"restart": sorted({r["path"] for r in doc["restart"]})}))
    if doc["deferred"]:
        lines.append(json.dumps({"deferred": doc["deferred"]}))
    return lines
