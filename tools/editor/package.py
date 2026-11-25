"""Map packages: a build as one .zip that other players install by copying its dropzone folder into the game (docs/map-packages.md).

  python tools/editor/package.py export <build dir> --out FILE.zip [--name N] [--author A] [--description D] [--with MOD ...]
         [--profile P] [--vanilla-db DB] [--json FILE]
        merge(vanilla, [--with mods..., the build]) with the mod merger, base edits applied, into one standalone file set:
        - the project's location index moves from the DLC index its build uses (dlc/w901_scorpiongun/..._world.bin; a DLC the game
          reads only for players who own it, GetAppId -> ISteamApps::BIsDlcInstalled) into locations/world.bin, which every copy reads;
        - a file a DLC also ships (Mech Land Assault: the 32 horizon maps, the global heightfield, the water maps) and that the game
          STREAMS (horizon slices 2-31: an owner's game takes them from the DLC unless the mod DLL puts the dropzone first) is rebased onto
          the base game's copy (the merger's own adapter, vanilla = the DLC copy, inputs = [base game, map]), because the DLC's copy
          carries the DLC's own island; the copy built on the DLC goes to with_dlc/<dlc>/ for owners who run the DLL. Files read at
          STARTUP, before the DLCs mount (STARTUP below: every player reads the dropzone copy), stay built on the DLC's copy, right for
          its owners; mod.json / README say what a player without the DLC sees;
        - for owners WITHOUT the DLL: dlc_win64/<dlc>/<folder>/gameN.tab/.arc, the next free archive number of that DLC's folder, holding
          the copies built on the DLC of every file of the map the DLC ships. The DLC's mount loads game0.. up to the first gap and
          searches the highest number first, so it overrides the DLC's own copies (tools/re/tab_archive.py; in-game 2026-11-15);
        - mod.json says what the map needs (Steam launch options always; the mod DLL for a bigger world), README.txt says it in plain
          words, files.txt lists every file with its sha1.
        --with MOD: also bake in another mod of special-mods (a base the map needs, e.g. blank_world); picks of --profile (default
        editor) between the included mods carry over.
  python tools/editor/package.py check FILE.zip [--json FILE]
        what a player's merger would do with it (the zip safety rules), every file against files.txt, and the requirements.

The zip is also a mod for the mod merger as it is (special-mods/<name>.zip): root = dropzone/, dlc_variants = with_dlc/<dlc>/.
"""
import datetime
import hashlib
import json
import os
import re
import shutil
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from steps.context import WS, wj  # noqa: E402
import ini_world  # noqa: E402
import mergeinstall  # noqa: E402
import naming  # noqa: E402
from dropzone import load_manifest  # noqa: E402

sys.path.insert(0, os.path.join(WS, "tools", "re"))
import propfile  # noqa: E402
import tab_archive  # noqa: E402

FORMAT, VERSION = "jc3-map-package", 1
LAUNCH = "--vfs-fs dropzone --vfs-archive patch_win64 --vfs-archive archives_win64 --vfs-fs ."
WORLD_INDEX = "locations/world.bin"
DLC_INDEX = re.compile(r"^dlc/([a-z0-9_]+)/\1_world\.bin$")
GAME_TAB = re.compile(r"^(dlc_win64/[a-z0-9_]+(?:/[a-z0-9_]+)?)/game(\d+)\.tab$")    # an archive table of a DLC folder
NOT_GAME = ["world_base.json"]          # out/ files that are not game files (objects.json, base_edit.json: the merger's own list)
LIVE_MOD = "jc3mod_live"                # the editor's live files: never part of a map
ZIP_TIME = (1980, 1, 1, 0, 0, 0)        # all entries: the same build gives the same zip
# Read once at startup, before the DLCs mount: every player's game takes the dropzone copy, DLL or not (in-game file_log, both
# over_dlc values, build/reports/map-packages.md "In-game"). Everything else a DLC ships is streamed later, from the DLC for its owners.
STARTUP = {"textures/landscape/horizon_0.ddsc", "textures/landscape/horizon_1.ddsc", "terrain/global_heightfield.rawc",
           "terrain/nv_water_cull_mask.rawc", "terrain/water_gerstner_mod.rawc", "terrain/water_nvwaveworks_mod.rawc"}
# What an owner of the DLC that ships a streamed file, without the mod DLL, loses on this map (that DLC's copy wins over dropzone).
EFFECTS = [
    ("textures/landscape/horizon_", "terrain sun shadows at most times of day (hills, cliffs and tunnels stay lit)"),
]
# What a player WITHOUT the DLC sees when a startup file is built on the DLC's copy that differs from the base game's.
NON_OWNER = {"terrain/global_heightfield.rawc": "the coarse height map still holds the DLC's own island over open sea: boats and AI "
                                                "pilots treat that stretch of sea as land"}


class PackageError(Exception):
    pass


def _mm():
    _, core, _, _ = mergeinstall._mm()
    from modmerge import adapters, layers
    from modmerge.vanilla import Vanilla
    return core, adapters, layers, Vanilla


def effect(path):
    for prefix, what in EFFECTS:
        if path.startswith(prefix):
            return what
    return "the map's copy of " + path


def dlc_of(archive):
    """'dlc_win64/mech_land_assault/arc/game3.tab' -> 'mech_land_assault'."""
    return archive.replace("\\", "/").split("/")[1]


def dlc_app(vanilla, dlc):
    """The Steam app id in dlc/<dlc>/<dlc>.dlcinstallinfo (line 4), or None."""
    d = vanilla.read("dlc/%s/%s.dlcinstallinfo" % (dlc, dlc))
    try:
        return int(d.decode("latin-1").splitlines()[3])
    except (AttributeError, IndexError, ValueError):
        return None


def project_world(bdir, man):
    """(world dict or None, ocean mask (x, z) or None) of the build: project.json `world`, the maps step's cull window."""
    world = None
    pp = man.get("project_path")
    if pp:
        p = os.path.join(pp if os.path.isabs(pp) else os.path.join(WS, pp), "project.json")
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                world = json.load(f).get("world")
    wm = os.path.join(bdir, "work", "maps", "state", "world_maps.json")
    mask = None
    if os.path.isfile(wm):
        with open(wm, encoding="utf-8") as f:
            d = json.load(f)
        if "ocean_mask_x" in d:
            mask = (d["ocean_mask_x"], d["ocean_mask_z"])
        if world is None and d.get("plan"):
            world = {"size": d["plan"]["size"], "origin": d["plan"]["origin"]}
    return world, mask


# ---------------------------------------------------------------- the location index

def move_index(files, vanilla, warnings):
    """files = {path: bytes or abs path}. Every location a DLC index of the merge adds (one vanilla's copy of that index does not have)
    moves into locations/world.bin; the DLC index leaves the set when nothing else of it changed. Returns the moved count."""
    moved = 0
    for path in sorted(p for p in files if DLC_INDEX.match(p)):
        ours = propfile.Reader(_bytes(files[path])).node()
        van = vanilla.read(path)
        vn = propfile.Reader(van).node() if van and len(van) > 1 else {"values": {}, "children": {}}
        added = {k: c for k, c in ours["children"].items() if k not in vn["children"]}
        rest = {k: c for k, c in ours["children"].items() if k in vn["children"]}
        if not added:
            continue
        wb = files.get(WORLD_INDEX)
        wb = _bytes(wb) if wb is not None else vanilla.read(WORLD_INDEX)
        if wb is None:
            raise PackageError("no %s in vanilla to move the locations into" % WORLD_INDEX)
        world = propfile.Reader(wb).node()
        clash = sorted(k for k in added if k in world["children"])
        if clash:
            warnings.append("%d location(s) of %s replace a %s entry of the same file (first: %s)" % (len(clash), path, WORLD_INDEX, clash[0]))
        world["children"].update(added)
        files[WORLD_INDEX] = propfile.write_node(world)
        moved += len(added)
        if rest != vn["children"] or ours["values"] != vn["values"]:
            ours["children"] = rest
            files[path] = propfile.write_node(ours)
            warnings.append("%s also changes the DLC's own locations: kept, works only for owners of %s" % (path, DLC_INDEX.match(path).group(1)))
        else:
            del files[path]
    return moved


def _bytes(v):
    if isinstance(v, bytes):
        return v
    with open(v, "rb") as f:
        return f.read()


# ---------------------------------------------------------------- DLC-shipped files

def rebase(files, vanilla, warnings):
    """Files a DLC also ships. Streamed ones: the default copy goes onto the base game's copy (what a player without the DLC loads; an
    owner without the DLL gets the DLC's own copy anyway), the copy built on the DLC goes to the variants. Startup ones (STARTUP) stay as
    built: every player reads the dropzone copy. Returns ({dlc: {path: bytes or abs path}}, [dlc record]); a record's `effects` = what an
    owner without the DLL loses on this map, `non_owner` = what a player without the DLC sees."""
    _, adapters, _, _ = _mm()
    variants, recs = {}, {}
    for path in sorted(files):
        arcs = vanilla.dlc_archives(path)
        if not arcs:
            continue
        loaded = vanilla.winner(path) if hasattr(vanilla, "winner") else None     # the DLC whose copy the game loads (FakeVanilla: the first)
        win = dlc_of(loaded[0]) if loaded and loaded[0].startswith("dlc_win64/") else dlc_of(arcs[0])
        if len({dlc_of(a) for a in arcs}) > 1:
            warnings.append("%s is shipped by several DLCs (%s): the variant is for %s" % (path, ", ".join(sorted({dlc_of(a) for a in arcs})), win))
        rec = recs.setdefault(win, {"dlc": win, "app": dlc_app(vanilla, win), "files": [], "streamed": 0, "effects": [], "non_owner": [],
                                    "rebased": 0, "kept": []})
        rec["files"].append(path)
        base = vanilla.base_game(path)
        dlc_copy = vanilla.read(path)
        differs = base is not None and dlc_copy is not None and base[1] != dlc_copy
        if path in STARTUP:
            if differs and path in NON_OWNER and NON_OWNER[path] not in rec["non_owner"]:
                rec["non_owner"].append(NON_OWNER[path])
            continue
        rec["streamed"] += 1
        e = effect(path)
        if e not in rec["effects"]:
            rec["effects"].append(e)
        if not differs:
            continue                                      # one base for everyone: nothing to rebase
        ours = _bytes(files[path])
        ad = adapters.find(path)
        try:
            if ad is None:
                raise adapters.CannotMerge("no adapter claims it")
            # the DLC's copy is the base both sides were made from: the base game's copy takes the DLC's island out, the map adds its own
            m = ad.merge(path, dlc_copy, [("base game", base[1]), ("map", ours)], {})
        except adapters.CannotMerge as e:
            rec["kept"].append(path)
            warnings.append("%s: no base-game copy (%s); players without %s get the copy built on that DLC" % (path, e, win))
            continue
        out = m.data if m.data is not None else (base[1] if m.source == "base game" else ours)
        if out != ours:
            variants.setdefault(win, {})[path] = files[path]
            files[path] = out
            rec["rebased"] += 1
    return variants, [recs[k] for k in sorted(recs)]


def dlc_archives(recs, files, variants, vanilla, work, warnings):
    """For each DLC that ships a streamed file of the map: the archive an owner without the DLL copies into the DLC's folder, the next
    free gameN after the DLC's own (as this PC's install has them), holding the copies built on the DLC of every file of the map that DLC
    ships. Sets rec["archive"] ('dlc_win64/<dlc>/<folder>/gameN') and rec["archive_files"]. Returns {zip path: written file}."""
    out = {}
    for rec in recs:
        if not rec["streamed"]:
            continue
        dlc = rec["dlc"]
        found = [GAME_TAB.match(a) for p in rec["files"] for a in vanilla.dlc_archives(p) if dlc_of(a) == dlc]
        folders = sorted({m.group(1) for m in found if m})
        if len(folders) != 1:
            warnings.append("%s: no single archive folder of the DLC (%s): owners without the mod DLL get no archive for it" % (
                dlc, ", ".join(folders) or "none"))
            continue
        folder = folders[0]
        nums = [int(m.group(2)) for m in (GAME_TAB.match(a) for a in vanilla.archives(folder + "/")) if m and m.group(1) == folder]
        if sorted(nums) != list(range(len(nums))):
            warnings.append("%s: the archives of %s have gaps (%s); the game stops at the first one" % (dlc, folder, nums))
        stem = os.path.join(work, "dlc", dlc, "game%d" % (max(nums) + 1))
        os.makedirs(os.path.dirname(stem), exist_ok=True)
        tab_archive.write(stem, [(p, variants.get(dlc, {}).get(p, files[p])) for p in rec["files"]])
        rec["archive"] = "%s/game%d" % (folder, max(nums) + 1)
        rec["archive_files"] = len(rec["files"])
        for ext in (".tab", ".arc"):
            out[rec["archive"] + ext] = stem + ext
    return out


# ---------------------------------------------------------------- export

def export(bdir, out_zip, name=None, author="", description="", with_mods=(), profile=mergeinstall.DEFAULT_PROFILE, vanilla=None,
           root=None, mods_dir=None, log=print):
    """Writes the package; returns the result dict (also mod.json's `package`). vanilla: the assets.db path (default build/assets.db)
    or a vanilla object (tests: modmerge.vanilla.FakeVanilla)."""
    t0 = time.time()
    core, _, layers, Vanilla = _mm()
    bdir = os.path.abspath(bdir)
    man = load_manifest(bdir)
    if man.get("checks") != "passed":
        raise PackageError("the build's checks did not pass: fix the problems and build again")
    mergeinstall.verify_build(bdir, man)
    project = man["project"]
    name = (name or project).strip()
    own = vanilla is None or isinstance(vanilla, str)
    if own:
        db = vanilla or os.path.join(WS, "build", "assets.db")
        if not os.path.isfile(db):
            raise PackageError("no vanilla database %s: run tools/editor/setup_vanilla.py" % db)
        vanilla = Vanilla(db)
    warnings = []
    try:
        lay_game = mergeinstall.layout(root, None, mods_dir)
        sel = {}
        if with_mods:
            found, problems = core.scan(lay_game)
            for w in with_mods:
                if w == LIVE_MOD:
                    raise PackageError("%s holds the editor's live files: never part of a map" % LIVE_MOD)
                if w not in found:
                    raise PackageError("no mod %r in %s%s" % (w, lay_game.mods, "".join("; " + p for p in problems if p.startswith(w))))
                sel[w] = found[w]
        me = naming.slug(project)
        if me in sel:
            raise PackageError("--with %s is this project: it is always in the package" % me)
        out = os.path.join(bdir, "out")
        sel[me] = core.Mod(me, "folder", out, out, {"ignore": NOT_GAME}, [])
        picks = {}
        prof_path = core.profile_path(lay_game, profile)
        if with_mods and os.path.isfile(prof_path):
            for p, v in core.load_profile(lay_game, profile).get("picks", {}).items():
                keep = {u: m for u, m in v.items() if m in sel} if isinstance(v, dict) else (v if v in sel else None)
                if keep:
                    picks[p] = keep
        work = os.path.join(bdir, "work", "package")
        lay = layers.DirLayout(os.path.join(work, "merge"), os.path.join(work, "staging"))
        log("package %s: merging %s over vanilla" % (name, ", ".join(sel)))
        rep = core.merge(lay, "package", vanilla, profile={"mods": list(sel), "picks": picks}, log=lambda s: None, mods=sel)
        if rep["errors"]:
            raise PackageError("merge failed: " + "; ".join(rep["errors"]))
        warnings += [w for w in rep["warnings"] if "outrank dropzone" not in w]     # the DLC paths are this tool's business
        lost = [e for e in rep.get("edits", []) if e.get("status") in ("orphaned", "lost")]
        if lost:
            warnings.append("%d edit(s) of objects that are not in vanilla or the included mods are left out (first: %s)" % (
                len(lost), lost[0].get("target", lost[0].get("path", "?"))))
        if os.path.isfile(os.path.join(out, mergeinstall.WORLD_FILE)):
            warnings.append("the terrain is built on other projects' ground (terrain base \"world\"): include them with --with, "
                            "or players see this project's copy of their patches only")
        staged = core.rj(lay.staging_index("package"), {}) or {}      # {path: {rel (as the mod spells it), sha1, size, mtime}}
        files, spell, known = {}, {}, {}
        for e in rep["paths"]:
            k = e["path"]
            if e.get("vanilla") == "same":
                continue            # no effect for this player; for a DLC-shipped path it would hand non-owners the DLC's copy
            if k not in staged:
                raise PackageError("%s is in the merge report but not staged" % k)
            files[k] = os.path.join(lay.out, *staged[k]["rel"].split("/"))
            spell[k], known[files[k]] = staged[k]["rel"], staged[k]["sha1"]
        moved = move_index(files, vanilla, warnings)
        variants, dlcs = rebase(files, vanilla, warnings)
        archives = dlc_archives(dlcs, files, variants, vanilla, work, warnings)
        uncovered = any(d["streamed"] and not d.get("archive") for d in dlcs)   # owners need the DLL for these
        world, mask = project_world(bdir, man)
        big = not ini_world.is_vanilla_world(world)
        ini = {}
        if big:
            if mask is None:
                raise PackageError("a bigger world without a recorded ocean cull window (work/maps/state/world_maps.json): build the maps step")
            try:
                ini["world_size"] = ini_world.world_keys(world, mask)
            except ValueError as e:
                raise PackageError(str(e)) from e
        if big or uncovered:
            ini["dropzone"] = {"over_dlc": "1"}
        dll = "required" if big else ("recommended" if uncovered else "no")
        bh = mergeinstall.build_hash(man)
        result = {"format": FORMAT, "version": VERSION, "project": project, "build_hash": bh, "built": man.get("built", ""),
                  "packaged": datetime.datetime.now().isoformat(timespec="seconds"), "mods": list(sel),
                  "world": world or {"size": ini_world.VANILLA_SIZE, "origin": list(ini_world.VANILLA_ORIGIN)},
                  "requires": {"launch_options": LAUNCH, "dll": dll, "ini": ini,
                               "why": _why(big, world, dlcs)},
                  "dlc": dlcs, "locations_moved": moved, "built_with_dlcs": _dlcs_in(vanilla),
                  "warnings": warnings}
        meta = {"name": name, "version": bh[:12], "author": author or "", "description": description or "", "checks": "passed",
                "root": "dropzone", **({"dlc_variants": {d: "with_dlc/" + d for d in sorted(variants)}} if variants else {}),
                "package": result}
        n, size = _write_zip(out_zip, meta, files, variants, spell, known, archives,
                             lambda total: _readme(name, meta, result, len(files), total, variants))
        result.update({"zip": os.path.abspath(out_zip), "zip_bytes": os.path.getsize(out_zip), "files": n, "bytes": size,
                       "seconds": round(time.time() - t0, 1)})
        log("package %s: %s, %d files (%.1f MB unpacked, %.1f MB zipped), mod DLL: %s, %.0f s" % (
            name, out_zip, n, size / 1e6, result["zip_bytes"] / 1e6, dll, result["seconds"]))
        for w in warnings:
            log("  warning: " + w)
        return result
    finally:
        if own:
            vanilla.close()


def _dlcs_in(vanilla):
    """The DLC folders this PC's vanilla database knows (the DLCs the package was made with)."""
    con = getattr(vanilla, "con", None)
    if con is None:
        return sorted({dlc_of(a) for arcs in getattr(vanilla, "dlc", {}).values() for a in arcs})
    return sorted({dlc_of(a) for (a,) in con.execute("SELECT DISTINCT archive FROM entry WHERE archive LIKE 'dlc_win64/%'")})


def _why(big, world, dlcs):
    out = []
    if big:
        out.append("a %d m world: the game streams, draws and collides only 32,768 m without the DLL's [world_size]" % int(world["size"]))
    for d in dlcs:
        if d["streamed"] and d.get("archive"):
            out.append("owners of %s (Steam app %s) also copy %s.tab / .arc into the game folder, else that DLC's copy of %d streamed "
                       "file(s) wins: %s (with the mod DLL: with_dlc/%s into dropzone instead)" % (
                           d["dlc"], d["app"], d["archive"], d["streamed"], "; ".join(d["effects"]), d["dlc"]))
        elif d["streamed"]:
            out.append("owners of %s (Steam app %s) without the DLL get that DLC's copy of %d streamed file(s): %s" % (
                d["dlc"], d["app"], d["streamed"], "; ".join(d["effects"])))
        for n in d["non_owner"]:
            out.append("players without %s: %s" % (d["dlc"], n))
    return out


def _write_zip(out_zip, meta, files, variants, spell, known, archives, readme):
    """Deterministic zip (sorted entries, one time stamp): mod.json, README.txt, files.txt, dlc_win64/..., dropzone/..., with_dlc/<dlc>/...
    Written to a .partial file renamed into place. files / variants: {path: bytes or staged file}; spell: {path: the mod's spelling};
    known: {staged file: sha1} (the merger checked them); archives: {zip path: file} (dlc_archives); readme(total bytes) -> text. Returns
    (game files, their bytes)."""
    entries = [("dropzone/" + spell.get(p, p), v) for p, v in files.items()]
    for d, fs in variants.items():
        entries += [("with_dlc/%s/%s" % (d, spell.get(p, p)), v) for p, v in fs.items()]
    entries += list(archives.items())
    entries.sort(key=lambda e: e[0])
    lines, total = [], 0
    hashed = []
    for name, v in entries:
        h, n = (known[v], os.path.getsize(v)) if not isinstance(v, bytes) and v in known else _sha1_size(v)
        lines.append("%s %d %s" % (h, n, name))
        hashed.append((name, v, n))
        if name.startswith("dropzone/"):
            total += n
    os.makedirs(os.path.dirname(os.path.abspath(out_zip)), exist_ok=True)
    tmp = out_zip + ".partial"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True, compresslevel=6) as z:
        for name, data in (("mod.json", json.dumps(meta, indent=1, ensure_ascii=False).encode("utf-8")),
                           ("README.txt", readme(total).replace("\n", "\r\n").encode("utf-8")),
                           ("files.txt", ("\r\n".join(lines) + "\r\n").encode("utf-8"))):
            z.writestr(_info(name), data)
        for name, v, n in hashed:
            zi = _info(name)
            if isinstance(v, bytes):
                z.writestr(zi, v)
            else:
                with open(v, "rb") as src, z.open(zi, "w", force_zip64=n > (1 << 31)) as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
    os.replace(tmp, out_zip)
    return len(files), total


def _info(name):
    zi = zipfile.ZipInfo(name, ZIP_TIME)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = 0o644 << 16
    return zi


def _sha1_size(v):
    if isinstance(v, bytes):
        return hashlib.sha1(v).hexdigest(), len(v)
    h, n = hashlib.sha1(), 0
    with open(v, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
            n += len(b)
    return h.hexdigest(), n


# ---------------------------------------------------------------- README

def _readme(name, meta, res, n_files, total, variants):
    req = res["requires"]
    w = res["world"]
    L = ["%s: a map for Just Cause 3" % name, "=" * (len(name) + 25), ""]
    if meta["description"]:
        L += [meta["description"], ""]
    L += ["Made with the JC3 map editor%s. Package %s, %d files, %.1f MB." % (
        (" by " + meta["author"]) if meta["author"] else "", meta["version"], n_files, total / 1e6), ""]
    if req["dll"] == "required":
        L += ["NEEDS THE JC3 MOD DLL", "---------------------",
              "This map is a %d m world, bigger than the game's own %d m. The game only streams, draws and collides that much" % (
                  int(w["size"]), ini_world.VANILLA_SIZE),
              "ground with the JC3 mod DLL (dinput8.dll next to JustCause3.exe) and these lines in its jc3mod.ini:", ""]
        for sec, kv in req["ini"].items():
            L += ["[%s]" % sec] + ["%s=%s" % (k, v) for k, v in kv.items()] + [""]
    L += ["INSTALL", "-------",
          "1. Steam launch options (once): in Steam, right-click Just Cause 3 > Properties > General > Launch options, and enter",
          "       " + req["launch_options"],
          "   Without them the game never reads the dropzone folder.",
          "2. Open the game folder (Steam: right-click Just Cause 3 > Manage > Browse local files) and copy the \"dropzone\" folder",
          "   of this zip into it. If a dropzone folder is already there, let Windows merge the folders and replace the files.",
          "3. Start the game.", ""]
    if any(d["streamed"] or d["non_owner"] for d in res["dlc"]):
        L += ["DLC NOTE", "--------"]
        for d in res["dlc"]:
            if d["streamed"] and d.get("archive"):
                arc = d["archive"].replace("/", "\\")
                folder, stem = arc.rsplit("\\", 1)
                L += ["If you own the DLC %s (Steam app %s): it ships its own copy of %d of this map's files, and an installed DLC" % (
                    d["dlc"], d["app"], d["streamed"]),
                      "outranks the dropzone folder. So also copy the dlc_win64 folder of this zip into the game folder: it adds",
                      "%s.tab and %s.arc to %s, next to the DLC's own archives, and the game then takes this map's" % (stem, stem, folder),
                      "copies. Without them the map loads and plays, but you lose:"]
                L += ["  - " + e for e in d["effects"]]
                L += ["If %s already holds a %s.tab (another mod), rename ours to the next free number (both files, the" % (folder, stem),
                      "same number): the game reads the archives in order and stops at the first missing number.",
                      "With the JC3 mod DLL (\"[dropzone] over_dlc=1\"), the dropzone comes first anyway: copy the files in",
                      "with_dlc\\%s of this zip into the dropzone folder instead (those copies keep the DLC's own island)." % d["dlc"]]
            elif d["streamed"]:
                L += ["The DLC %s (Steam app %s) also ships %d of this map's files, which the game loads while you play. An installed" % (
                    d["dlc"], d["app"], d["streamed"]),
                      "DLC outranks the dropzone folder, so if you own it, the game uses the DLC's copies and on this map you lose:"]
                L += ["  - " + e for e in d["effects"]]
                L += ["The map still loads and plays. The JC3 mod DLL with \"[dropzone] over_dlc=1\" in jc3mod.ini puts the dropzone",
                      "first."]
                if d["dlc"] in variants:
                    L += ["With the DLL and %s, also copy the files in with_dlc\\%s of this zip into the dropzone folder" % (d["dlc"], d["dlc"]),
                          "(they replace %d of the files from step 2: those copies also keep the DLC's own island)." % len(variants[d["dlc"]])]
            if d["non_owner"]:
                L += ["If you don't own %s: %s." % (d["dlc"], "; ".join(d["non_owner"]))]
            L += [""]
    L += ["SEVERAL MAPS", "------------",
          "Maps share some files (the list of locations, terrain shadows, the road network). Copying a second map's dropzone over",
          "the first replaces those shared files, so only the last map installed works fully. To combine maps, put the zip files",
          "into the special-mods folder of the JC3 map editor's mod merger (special-mods\\merge.cmd): it merges them.", "",
          "UNINSTALL", "---------",
          "Delete the files listed in files.txt (the lines starting with dropzone/) from the game folder, or the whole dropzone",
          "folder if nothing else is in it, and the dlc_win64 archive files if you copied them (under the number you gave them).",
          "Remove the launch options if no other mod needs them.", ""]
    return "\n".join(L)


# ---------------------------------------------------------------- check

def _archive_problems(z, stem):
    """What would keep the game from opening the DLC archive pair <stem>.tab / .arc of the zip."""
    try:
        rs = tab_archive.rows(z.read(stem + ".tab"))
        arc = z.getinfo(stem + ".arc").file_size
    except (KeyError, ValueError) as e:
        return ["archive %s: %s" % (stem, e)]
    bad = [r for r in rs if r[1] % tab_archive.ALIGN or r[1] + r[2] > arc]
    return ["archive %s: %d row(s) outside the .arc or off the 0x800 grid" % (stem, len(bad))] if bad else []


def check(zpath):
    """{ok, problems, package (mod.json's), files, bytes}: the zip safety rules of the merger, mod.json, every listed file's sha1."""
    core, _, _, _ = _mm()
    from modmerge import zipin
    problems = []
    with zipfile.ZipFile(zpath) as z:
        try:
            ents = zipin.check(z)
        except zipin.UnsafeZip as e:
            return {"ok": False, "problems": ["unsafe zip: %s" % e]}
        names = {rel for _, rel, d in ents if not d}
        try:
            meta = json.loads(z.read("mod.json"))
            listed = [l.split(" ", 2) for l in z.read("files.txt").decode("utf-8").splitlines() if l.strip()]
        except (KeyError, ValueError) as e:
            return {"ok": False, "problems": ["not a map package: %s" % e]}
        pkg = meta.get("package", {})
        if pkg.get("format") != FORMAT:
            problems.append("mod.json: not a %s" % FORMAT)
        for k in ("name", "version", "checks"):
            if not isinstance(meta.get(k), str):
                problems.append("mod.json: %r is not a string" % k)
        games = names - {"mod.json", "README.txt", "files.txt"}
        seen, total = set(), 0
        for h, n, name in listed:
            seen.add(name)
            if name not in names:
                problems.append("listed but missing: %s" % name)
                continue
            got = hashlib.sha1()
            with z.open(name) as f:
                for b in iter(lambda: f.read(1 << 20), b""):
                    got.update(b)
            if got.hexdigest() != h or z.getinfo(name).file_size != int(n):
                problems.append("changed: %s" % name)
            if name.startswith("dropzone/"):
                total += int(n)
        problems += ["not listed: %s" % n for n in sorted(games - seen)]
        problems += ["outside dropzone/, with_dlc/ and dlc_win64/: %s" % n for n in sorted(games)
                     if not n.startswith(("dropzone/", "with_dlc/", "dlc_win64/"))]
        for d in pkg.get("dlc", []):             # a DLC archive must be a pair the game can open: 'TAB\0' 2.1, every row inside the .arc
            if d.get("archive"):
                problems += _archive_problems(z, d["archive"])
    return {"ok": not problems, "problems": problems, "package": pkg, "name": meta.get("name"),
            "files": sum(1 for _, _, nm in listed if nm.startswith("dropzone/")), "bytes": total}


# ---------------------------------------------------------------- CLI

def main(argv):
    if not argv or argv[0] not in ("export", "check"):
        sys.exit(__doc__)
    valued = {"--out", "--name", "--author", "--description", "--profile", "--vanilla-db", "--json", "--root", "--mods"}
    opts, pos, withs, it = {}, [], [], iter(argv[1:])
    for a in it:
        if a == "--with":
            withs.append(next(it))
        elif a in valued:
            opts[a] = next(it)
        else:
            pos.append(a)
    if len(pos) != 1:
        sys.exit(__doc__)
    try:
        if argv[0] == "export":
            if not opts.get("--out"):
                sys.exit("--out FILE.zip is needed")
            res = export(pos[0], opts["--out"], opts.get("--name"), opts.get("--author", ""), opts.get("--description", ""), withs,
                         opts.get("--profile", mergeinstall.DEFAULT_PROFILE), opts.get("--vanilla-db"), opts.get("--root"), opts.get("--mods"))
        else:
            res = check(pos[0])
            print("%s: %s, %d files, %.1f MB, mod DLL: %s" % (pos[0], "ok" if res["ok"] else "PROBLEMS", res.get("files", 0),
                                                            res.get("bytes", 0) / 1e6, res.get("package", {}).get("requires", {}).get("dll")))
            for p in res["problems"][:50]:
                print("  " + p)
    except PackageError as e:
        if opts.get("--json"):
            wj(os.path.abspath(opts["--json"]), {"ok": False, "error": str(e)})
        sys.exit("package: " + str(e))
    if opts.get("--json"):
        wj(os.path.abspath(opts["--json"]), dict(res, ok=res.get("ok", True)))
    if argv[0] == "check" and not res["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    main(sys.argv[1:])
