"""What a release records about its code, so an update can say beforehand what it remakes (docs/work-plans/updater.md section 4.3, UP-0).

    python tools/setup/digests.py          prints release_digests() of the tree this file is in, as JSON

tools/release/make_release.py runs it inside the staged tree, with that tree's kernel, and writes the result into the release's
tools/release/version.json under "digests". Every value is the same on every PC with the same sources: srckey keys files by their path
relative to tools/ and hashes the normalised AST (no comments, docstrings or line endings).

What each part tells an update (the comparison of two releases, UP-1, and the update dialog, UP-6):
  terrain_code    the generator's code (the code half of terrain_gen.tool_digest): differs = every terrain cache entry is remade
  terrain_data    the generator's tracked data files that tool_digest hashes as well
  checker         the terrain checker's code (cachekeys.checker_digest): differs = every patch is checked again
  modules         {"re/x.py": AST digest, "kernels/<component>": Rust source hash} of every tool module: joined with a project's
                  build.out/<step>/stamp.json "tools" parts, it names the build steps that run again
  setup_vanilla   {step: code digest} (setup_vanilla.code_digest): the game data parts that are made again
  project_schema  the project format (jc3proj.SCHEMA): higher = projects are converted when opened (tools/editor/project_migrate.py)
  ini             sha1 of the ini template and of its metadata (recommended changes)

This module is imported by nothing, so changing it moves no step stamp and no cache key.
"""
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
RE = os.path.join(WS, "tools", "re")
EDITOR = os.path.join(WS, "tools", "editor")
for p in (EDITOR, RE):
    if p not in sys.path:
        sys.path.insert(0, p)
import srckey  # noqa: E402

FORMAT = 1
MODULE_ROOTS = ("re", "adf", "editor", "modmerge")      # below tools/: every Python file a build step or a data step can reach


def _sha1(path):
    with open(path, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()


def module_digests(tools=os.path.join(WS, "tools")):
    """{relative path: AST digest} of every Python file below MODULE_ROOTS, plus "kernels/<component>" for every kernel component."""
    files = []
    for root in MODULE_ROOTS:
        for dp, dns, fns in os.walk(os.path.join(tools, root)):
            dns[:] = sorted(d for d in dns if d not in ("__pycache__", "tests"))
            files += [os.path.join(dp, f) for f in fns if f.endswith(".py") and not f.startswith("test_")]
    out = {srckey.rel(f): srckey.ast_digest(f) for f in sorted(files)}
    out.update(srckey.kernel_digests([os.path.join(RE, k) for k in srckey.KERNELS]))
    return out


def release_digests():
    import cachekeys
    import jc3proj
    import setup_vanilla
    import terrain_gen
    # the same closure terrain_gen.tool_digest hashes first (its other parts are vanilla data files a staged tree does not have, and the fan
    # switch): a change here is a change there
    terrain_code = srckey.closure_digest([os.path.join(RE, "terrain_gen.py")], skip=("worldlayout", "srckey"), cut=terrain_gen.DIGEST_CUTS)[0]
    out = {
        "format": FORMAT,
        "terrain_code": terrain_code,
        "terrain_data": {f: _sha1(os.path.join(RE, f)) for f in ("terrain_gen_materials.json", "terrain_gen_plants.json")},
        "checker": cachekeys.checker_digest(),
        "modules": module_digests(),
        "setup_vanilla": setup_vanilla.code_digests(),
        "project_schema": jc3proj.SCHEMA,
        "ini": {f: _sha1(os.path.join(WS, "mod", f)) for f in ("jc3mod.ini", "jc3mod.meta.json")},
    }
    srckey.flush()
    return out


if __name__ == "__main__":
    json.dump(release_digests(), sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
