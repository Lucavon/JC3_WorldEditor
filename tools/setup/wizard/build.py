"""Builds the setup wizard (docs/work-plans/installer.md section 4) with the C# compiler that is part of Windows: no SDK, no download.

  python tools/setup/wizard/build.py                  build/wizard/JC3MapEditor-Setup.exe with a development payload (only version.json)
  python tools/setup/wizard/build.py --payload ZIP    with a real payload (tools/release/make_release.py passes it)
  python tools/setup/wizard/build.py --out EXE        another output file
  python tools/setup/wizard/build.py --test           also build and run the locator tests (build/wizard/wizard_tests.exe)

The compiler is .NET Framework 4's csc.exe (C# 5): keep the sources to that language level. The exe uses only .NET Framework 4.6
APIs, which every Windows 10 and 11 has. The payload is embedded as a .NET resource named payload.zip. The exe's name, version (the
payload's version.json) and icon are what Explorer shows; a program without them also looks suspicious to virus scanners.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", "..", ".."))
OUT = os.path.join(WS, "build", "wizard")
FRAMEWORK = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Microsoft.NET", "Framework64", "v4.0.30319")
CSC = os.path.join(FRAMEWORK, "csc.exe")
REFS = ["System.dll", "System.Core.dll", "System.Drawing.dll", "System.Windows.Forms.dll", "System.IO.Compression.dll",
        "System.IO.Compression.FileSystem.dll", "System.Web.Extensions.dll"]
SOURCES = ["Program.cs", "WizardForm.cs", "Pages.cs", "Pages2.cs", "Engine.cs", "Toggles.cs", "Uninstall.cs", "Licenses.cs", "Controls.cs", "Theme.cs",
           "FolderPicker.cs", "Trace.cs", "Locators.cs", "Vdf.cs", "Payload.cs"]
ICON = os.path.join(WS, "godot", "editor", "icon.ico")                 # tools/release/make_icon.py
PRODUCT, COMPANY = "JC3 Map Editor", "The JC3 Map Editor contributors"  # the names in LICENSE
TEST_SOURCES = ["Locators.cs", "Vdf.cs"]          # the window-free part, plus tests/LocatorTests.cs

sys.path.insert(0, os.path.join(WS, "tools", "release"))
import versioninfo  # noqa: E402


def csc(args):
    if not os.path.isfile(CSC):
        sys.exit("the C# compiler of .NET Framework 4 is not at %s (it is part of Windows 10 and 11)" % CSC)
    r = subprocess.run([CSC, "/nologo", "/utf8output", "/warnaserror+", "/optimize+", "/debug-", "/platform:anycpu", "/langversion:5"]
                       + ["/r:" + x for x in REFS] + args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        sys.exit("csc failed:\n" + r.stdout + r.stderr)
    return r.stdout


def dev_payload():
    """A payload with only version.json, so the wizard starts and its locators run without a release."""
    path = os.path.join(OUT, "payload_dev.zip")
    info = zipfile.ZipInfo("tools/release/version.json", date_time=(2020, 1, 1, 0, 0, 0))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(info, json.dumps(versioninfo.build(when="dev"), indent=1))
    return path


def assembly_info(payload):
    """The C# attributes that become the exe's version information, with the version of the payload's version.json."""
    with zipfile.ZipFile(payload) as z:
        version = json.loads(z.read("tools/release/version.json"))["version"]
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
    number = ".".join(m.groups() if m else ("0", "0", "0")) + ".0"      # "dev" has no number
    rows = [("Title", PRODUCT + " Setup"), ("Description", "Installs, updates and removes the JC3 Map Editor, an unofficial fan tool for Just Cause 3"),
            ("Product", PRODUCT), ("Company", COMPANY), ("Copyright", "Copyright (c) " + COMPANY + ", MIT License"),
            ("Version", number), ("FileVersion", number), ("InformationalVersion", version)]
    return "using System.Reflection;\n" + "".join("[assembly: Assembly%s(%s)]\n" % (k, json.dumps(v)) for k, v in rows)


def build(payload=None, out=None):
    os.makedirs(OUT, exist_ok=True)
    out = out or os.path.join(OUT, "JC3MapEditor-Setup.exe")
    payload = payload or dev_payload()
    src = os.path.join(HERE, "src")
    with tempfile.TemporaryDirectory(prefix="jc3_wizard_") as tmp:
        info = os.path.join(tmp, "AssemblyInfo.cs")
        with open(info, "w", encoding="utf-8") as f:
            f.write(assembly_info(payload))
        csc(["/target:winexe", "/out:" + out, "/win32manifest:" + os.path.join(src, "app.manifest"), "/win32icon:" + ICON,
             "/resource:%s,payload.zip" % payload, info] + [os.path.join(src, s) for s in SOURCES])
    return out


def test():
    os.makedirs(OUT, exist_ok=True)
    exe = os.path.join(OUT, "wizard_tests.exe")
    csc(["/target:exe", "/out:" + exe] + [os.path.join(HERE, "src", s) for s in TEST_SOURCES] + [os.path.join(HERE, "tests", "LocatorTests.cs")])
    r = subprocess.run([exe], capture_output=True, text=True, errors="replace", timeout=300)
    print(r.stdout.rstrip())
    if r.returncode != 0:
        sys.exit("the locator tests failed" + ("\n" + r.stderr if r.stderr.strip() else ""))


def main(argv):
    payload = argv[argv.index("--payload") + 1] if "--payload" in argv else None
    out = argv[argv.index("--out") + 1] if "--out" in argv else None
    exe = build(payload, out)
    print("built %s (%.0f KB)" % (exe, os.path.getsize(exe) / 1024.0))
    if "--test" in argv:
        test()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
