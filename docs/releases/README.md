# Release notes

One file per release, `<version>.md` (for example `0.1.0.md`), committed **before** the tag `v<version>` is made: the release
builder refuses a tag without its notes (`tools/release/make_release.py`, gate "version"; [updater plan](../work-plans/updater.md)
UP-0). The files ship with the editor, so its What's new page and the update dialog show the notes of every version between the
player's and the new one.

## Versions

`MAJOR.MINOR.PATCH`, and the tag `v<version>` is the only source of a release (`make_release.py --ref v1.3.0`).

- PATCH: fixes only.
- MINOR: new features.
- MAJOR: a project is converted to a new format when opened (`tools/editor/project_migrate.py`), or players must rebuild and
  reinstall their mods.

## Format

```markdown
---
rebuild_mods: true
rebuild_mods_why: the hook DLL reads road files differently
---
- Roads can now cross rivers on a bridge without a pillar in the water.
- Fixed: the Assets panel forgot its search after a build.
```

- The front matter between the two `---` lines is optional: `key: value` lines (`true`, `false`, a number or text) for what the code
  cannot know. Known keys: `rebuild_mods` (players must rebuild and reinstall their projects) with `rebuild_mods_why`.
- The rest is for players: a few short lines in plain words, what they can now do or what no longer goes wrong. No internal names,
  no work-package numbers.
- What an update costs a player (terrain remade, game data parts made again, projects converted) is **not** written here: the release
  records the code digests (`tools/setup/digests.py`, in `version.json`) and the update computes it on the player's PC.
