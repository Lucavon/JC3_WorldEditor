"""JC3 mod merger: dropzone = merge(vanilla, selected mods) (editor-gap-plan.md §3.2, docs/modmerge.md).

Usage (from workspace/, or via <game>\\special-mods\\merge.cmd):
  python tools/modmerge.py list                          mods in special-mods/, profiles, install state
  python tools/modmerge.py profile <name> <mod>...       write a profile (mods in order, later wins) [--pick <path>=<mod>]
  python tools/modmerge.py merge <profile> [--full]      merge into special-mods/_state/staging/<profile> + report
  python tools/modmerge.py install <profile>             merge, check, replace the managed part of dropzone
                                                         [--dry-run] [--force] [--move-unmanaged]
  python tools/modmerge.py view <profile> --without <mod>  merge minus the mod being edited -> build/merge_view/<profile> (read-only)
  python tools/modmerge.py report [<profile>] [--full]   the last report
  python tools/modmerge.py rollback | status | init | gui
Options before the command: --root <game folder> (tests: a stand-in), --dropzone, --mods, --vanilla-db <db|none>.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from modmerge.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
