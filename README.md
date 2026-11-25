# JC3 Map Editor

A map editor for **Just Cause 3**: make new islands anywhere in the sea, edit the terrain, roads, trees, towns and
restart points of the world, build them into game data and see them in the running game.

It has three parts:

- **The editor** (`godot/editor/`): a Godot 4 application where you paint, sculpt and place things.
- **The build tools** (`tools/`): Python, with Rust kernels for the heavy parts (`tools/native/`). They turn a project into
  the game's own file formats and install them into the game's `dropzone` folder.
- **The hook DLL** (`mod/`): installed next to the game as `dinput8.dll`. It changes the running game in memory (live
  editing, a larger world, map and streaming fixes). **The game's exe on disk is never changed.**

> An unofficial fan tool, not affiliated with or endorsed by Avalanche Studios or Square Enix. Just Cause 3, its data and its
> art belong to their owners and are not part of this repository or its releases. You need your own copy of the game.

## Use at your own risk

This software is provided **as is, without any warranty**, and its authors accept **no responsibility or liability** for
anything that happens through its use: to your game, your saves, your Steam account, your PC or anything else (see
[LICENSE](LICENSE)). It changes the running game in memory and writes files into the game folder. Back up your saves
(`Documents\Square Enix\Just Cause 3\Saves`) and anything else you care about before you use it, and don't rely on it for
anything that matters. There is no promise of support, fixes or updates.

## Installing (players)

Download `JC3MapEditor-Setup-<version>.exe` from the [Releases](../../releases) page and run it. The wizard goes through
eight steps:

1. **Just Cause 3**: finds your Steam copy (or you point to it).
2. **Godot 4.7.2**: finds it, or shows where to download it. The editor runs on Godot; it is not bundled.
3. **Python 3.13 or newer**: finds it, or shows where to get it. The build tools run on Python; it is not bundled.
4. **Steam launch options**: the line to paste into the game's launch options (the setup never writes Steam's files).
5. **Game settings**: an overview of the hook DLL's settings (`jc3mod.ini`) before anything is written.
6. **Install**: copies the editor into `<Just Cause 3>\workspace`, the DLL next to the game, makes a private Python
   environment with numpy and Pillow, and adds Start-menu shortcuts and an entry under Windows' installed apps.
7. **Game data**: reads what the editor needs from your installed game (about 17 minutes and 5 GB, once).
8. **Done**: checks everything and starts the editor.

The same exe repairs, updates and uninstalls (`--uninstall`), and runs without a window with `--unattended`.

**Requirements:** Windows 10 or 11 (64-bit), the Steam version of Just Cause 3 (the DLL supports only that exe build and
checks it), and a processor with AVX2 (about 2015 or newer) to build islands.

## Building from source (developers)

The tools expect this repository to sit in a folder named `workspace` inside the game folder:

```bat
cd "C:\Program Files (x86)\Steam\steamapps\common\Just Cause 3"
git clone <this repository> workspace
```

What you need:

| For | Needs |
| --- | --- |
| the build tools and the editor | Python 3.13+ with `numpy` (2.x) and `Pillow`; Godot 4.7.2 (`Godot_v4.7.2-stable_win64.exe` and its `_console` twin in `workspace\godot\`) |
| the Rust kernels (`tools/native`) | Rust (stable, MSVC toolchain) and Visual Studio's C++ tools |
| the hook DLL (`mod/`) | Visual Studio with the C++ tools and CMake (found through `vswhere`, or set `JC3_VS` to the Visual Studio folder) |
| the setup wizard (`tools/setup/wizard`) | nothing: it is compiled with the C# compiler that is part of Windows |

Then:

```bat
python tools\native\build.py                    :: the Rust kernels (build\native)
tools\build-mod.cmd                             :: the hook DLL (build\mod\dinput8.dll); "install" also copies it next to the game
python tools\editor\setup_vanilla.py            :: reads the game data the tools need (once; --check shows what is there)
godot\editor\start_editor.cmd                   :: the editor
```

Tests are next to the code they test (`test_*.py`, `godot/editor/tests/`, `mod/tests/`, the crates' `tests/`). Some of them
need the full game data from `setup_vanilla.py`, and some need data sets that are not part of this repository; those skip.

### Making a release

```bat
python tools\release\make_release.py 0.1.0 --ref v0.1.0
```

It stages the files `tools/release/manifest.txt` takes from that tag, builds the DLL and the kernels from the same tag, checks
the result (no symbol file, no private path, no file of the game, only Windows' own DLLs imported, every licence text present)
and packs `JC3MapEditor-Setup-0.1.0.exe` with its sha256 into `build/release/0.1.0/`. The game-files check needs the catalogue
`setup_vanilla.py` makes (`build/assets.db`).

## Layout

| Path | What |
| --- | --- |
| `godot/editor/` | the editor (GDScript) and its tests |
| `tools/editor/` | project model, build pipeline (`build.py`), setup of the game data (`setup_vanilla.py`) |
| `tools/re/` | readers and writers of the game's formats, terrain and world generation |
| `tools/native/` | Rust kernels (one DLL, loaded by the Python tools) |
| `tools/modmerge/`, `special-mods/` | merges several mods and projects into one `dropzone` |
| `tools/setup/` | the install engine (`install.py`, `doctor.py`, `ini_plan.py`) and the setup wizard (C#) |
| `tools/release/` | the release builder and its gates, the notices (`THIRD-PARTY.md`) |
| `mod/` | the hook DLL (C++), its settings template `jc3mod.ini` and its tests |
| `projects/` | example and test projects |

## Licence

MIT, see [LICENSE](LICENSE): free to use, change and share, provided as is, with no warranty, and without liability of the
authors for any claim or damage. Parts by others and their licences: [tools/release/THIRD-PARTY.md](tools/release/THIRD-PARTY.md).
