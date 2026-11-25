"""The licence texts a release carries, and their index (docs/work-plans/installer.md P6).

collect(stage, native_src) fills <stage>/licenses/ and writes <stage>/licenses/index.json: an ordered list of
{"title", "group", "file"} with `file` relative to the workspace. Two windows read that index and nothing else: the editor's
Help > Licences (godot/editor/core/licenses.gd) and the setup wizard's final page (tools/setup/wizard/src/Licenses.cs).

What goes in:
  - our own licence (LICENSE) and the overview of third-party parts (THIRD-PARTY.md), where they are staged;
  - licence files of parts that ship as files (python-fsb5, the Godot editor icons), where they are staged;
  - every licence file of every Rust crate linked into the kernel DLL, copied from cargo's registry (the crates of the kernel's
    normal dependency closure: `cargo metadata` in the kernel's source folder, offline);
  - the Rust toolchain's MIT and Apache-2.0 texts for the standard library, and zlib's licence from libz-sys.
Returns the list of what should be there and is not (a crate without a licence file, no cargo): the release's notices gate fails on it.
"""
import json
import os
import re
import shutil
import subprocess
import zipfile

LICENCE_FILE = re.compile(r"^(licen[sc]e|copying|unlicense|notice|copyright)([-._].*)?$", re.I)
STAGED = [                                       # (title, group, staged path)
    ("JC3 Map Editor", "This program", "LICENSE"),
    ("Third-party parts: overview", "This program", "THIRD-PARTY.md"),
    ("python-fsb5", "In this package", "tools/third_party/python-fsb5/LICENSE"),
    ("Godot Engine editor icons", "In this package", "godot/editor/ui/theme/icons/godot/LICENSE.txt"),
]


def find_cargo():
    p = shutil.which("cargo")
    if p:
        return p
    p = os.path.join(os.path.expanduser("~"), ".cargo", "bin", "cargo.exe")
    return p if os.path.isfile(p) else None


# The packages whose DLLs ship: the tools' kernel and the two the game loads (tools/native/build.py GAME_DLLS).
SHIPPED_PACKAGES = ("jc3kern", "jc3-sculpt3d", "jc3-patchmesh")


def kernel_crates(native_src, cargo=None):
    """[(name, version, folder)] of the registry crates in the normal dependency closure of every shipped DLL (SHIPPED_PACKAGES).
    Raises RuntimeError without cargo."""
    cargo = cargo or find_cargo()
    if not cargo:
        raise RuntimeError("no cargo: the Rust crates' licences cannot be collected")
    r = subprocess.run([cargo, "metadata", "--offline", "--format-version", "1", "--manifest-path", os.path.join(native_src, "Cargo.toml")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=native_src)
    if r.returncode != 0:
        raise RuntimeError("cargo metadata failed: %s" % r.stderr.strip()[-300:])
    meta = json.loads(r.stdout)
    pk = {p["id"]: p for p in meta["packages"]}
    nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
    roots = [i for i, p in pk.items() if p["name"] in SHIPPED_PACKAGES]
    if len(roots) != len(SHIPPED_PACKAGES):
        raise RuntimeError("not every package of %s is in %s" % (", ".join(SHIPPED_PACKAGES), native_src))
    seen, todo = set(), list(roots)
    while todo:
        i = todo.pop()
        if i in seen:
            continue
        seen.add(i)
        for d in nodes[i]["deps"]:
            if any(k.get("kind") is None for k in d.get("dep_kinds", [])):          # a normal dependency (not dev, not build)
                todo.append(d["pkg"])
    out = [(pk[i]["name"], pk[i]["version"], os.path.dirname(pk[i]["manifest_path"])) for i in seen if pk[i].get("source")]
    return sorted(out)


def rust_sysroot(cargo=None):
    cargo = cargo or find_cargo()
    rustc = os.path.join(os.path.dirname(cargo), "rustc.exe") if cargo else "rustc"
    try:
        r = subprocess.run([rustc if os.path.isfile(rustc) else "rustc", "--print", "sysroot"], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None
    except OSError:
        return None


def collect(stage, native_src=None):
    """Fills <stage>/licenses and its index. Returns (entries, missing)."""
    dest = os.path.join(stage, "licenses")
    if os.path.isdir(dest):
        shutil.rmtree(dest)
    os.makedirs(dest)
    entries, missing = [], []
    for title, group, rel in STAGED:
        if os.path.isfile(os.path.join(stage, rel)):
            entries.append({"title": title, "group": group, "file": rel})
        else:
            missing.append("%s (%s)" % (title, rel))

    def take(src, rel, title, group):
        dst = os.path.join(stage, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
        entries.append({"title": title, "group": group, "file": rel})

    if native_src and os.path.isfile(os.path.join(native_src, "Cargo.toml")):
        try:
            crates = kernel_crates(native_src)
        except RuntimeError as e:
            crates = []
            missing.append(str(e))
        for name, version, folder in crates:
            files = sorted(f for f in os.listdir(folder) if LICENCE_FILE.match(f) and os.path.isfile(os.path.join(folder, f)))
            if not files:
                missing.append("crate %s %s has no licence file in %s" % (name, version, os.path.basename(folder)))
            for f in files:
                take(os.path.join(folder, f), "licenses/rust/%s-%s/%s" % (name, version, f), "%s %s: %s" % (name, version, f), "Rust crates in the kernel")
            zlib = os.path.join(folder, "src", "zlib", "LICENSE")
            if name == "libz-sys" and os.path.isfile(zlib):
                take(zlib, "licenses/zlib/LICENSE", "zlib", "Linked into the kernel")
        root = rust_sysroot()
        texts = os.path.join(root, "share", "doc", "rust", "licenses") if root else ""
        for f in ("MIT.txt", "Apache-2.0.txt"):
            if os.path.isfile(os.path.join(texts, f)):
                take(os.path.join(texts, f), "licenses/rust-std/" + f, "Rust standard library: " + f[:-4], "Linked into the kernel")
            else:
                missing.append("the Rust toolchain's %s (for the standard library)" % f)
    else:
        missing.append("the kernel's sources (tools/native): the Rust crates' licences were not collected")
    wheels = os.path.join(stage, "wheels")
    for whl in sorted(os.listdir(wheels)) if os.path.isdir(wheels) else []:
        # a wheel carries its own licence files in its .dist-info folder (numpy's lists the libraries bundled in it as well)
        name = "-".join(whl.split("-")[:2])
        with zipfile.ZipFile(os.path.join(wheels, whl)) as z:
            found = [n for n in z.namelist() if ".dist-info/" in n and not n.endswith("/") and LICENCE_FILE.match(os.path.basename(n))]
            for n in found:
                rel = "licenses/python/%s/%s" % (name, n.split(".dist-info/", 1)[1])
                dst = os.path.join(stage, rel.replace("/", os.sep))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(dst, "wb") as f:
                    f.write(z.read(n))
                entries.append({"title": "%s: %s" % (name.replace("-", " "), os.path.basename(n)), "group": "Python packages (installed by the setup)",
                                "file": rel})
        if not found:
            missing.append("the wheel %s has no licence file" % whl)
    with open(os.path.join(dest, "index.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(entries, f, indent=1)
        f.write("\n")
    return entries, missing
