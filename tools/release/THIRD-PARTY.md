# Third-party parts

JC3 Map Editor is an unofficial fan tool. It is not affiliated with or endorsed by Avalanche Studios or Square Enix.
Just Cause 3, its data and its art belong to their owners; this package contains no file of the game.

The installer does not contain the Godot engine, Python or any Microsoft runtime: you install those yourself.

## Inside this package

| Part | Where | Licence |
| --- | --- | --- |
| python-fsb5 (Simon Pinfold) | `tools/third_party/python-fsb5` | MIT (its `LICENSE` is beside it) |
| Godot Engine editor icons (Godot Engine contributors; Juan Linietsky, Ariel Manzur) | `godot/editor/ui/theme/icons/godot` | MIT (its `LICENSE.txt` is beside them) |
| zlib 1.3 (Jean-loup Gailly, Mark Adler) | linked into `build/native/bin/jc3kern-*.dll` | zlib |
| Rust standard library | linked into the kernel DLL | MIT or Apache-2.0 |
| Microsoft C runtime | linked into `dinput8.dll` | shipped inside our program as the Visual Studio licence allows |

Rust crates linked into the kernel DLL (each under the licence named; where a choice is offered we take MIT):

| Crate | Licence |
| --- | --- |
| bytemuck, bytemuck_derive | Zlib, Apache-2.0 or MIT |
| cfg-if, crc32fast, either, flate2, itoa, libc, libz-sys, memmap2 | MIT or Apache-2.0 |
| crossbeam-deque, crossbeam-epoch, crossbeam-utils | MIT or Apache-2.0 |
| rayon, rayon-core | MIT or Apache-2.0 |
| serde, serde_core, serde_derive, serde_json | MIT or Apache-2.0 |
| proc-macro2, quote, syn | MIT or Apache-2.0 |
| unicode-ident | (MIT or Apache-2.0) and Unicode-3.0 |
| memchr | Unlicense or MIT |
| zmij | MIT |

## Installed by the setup wizard into its private Python environment

| Part | Licence |
| --- | --- |
| NumPy | BSD 3-Clause (with the licences of the libraries bundled in its wheel, listed in the wheel) |
| Pillow | MIT-CMU (HPND) |

## Thanks

- **jc3vr** by Philpax (MIT): its notes on the engine's types and addresses were a starting point for ours.
- **Rick (Gibbed)'s Just Cause 3 tools** (zlib licence): our readers of the game's archive and property formats follow the layouts
  those tools documented, and the asset path list in `tools/re/asset_names.tsv.gz` grew from their file lists.
- **RBM-Importer** by Brooen (MIT): the layout of the game's texture header.
