"""OP-5: hard links instead of copies for build files that are never written again (docs/sync-speed.md "Hard links").

A terrain patch is one file on disk for its cache entry, its stage, the build's out/, the published mod and the merger's staging; dropzone
keeps real copies (the game reads there, and a hand edit there must not reach the build). What makes this safe is one rule: **a linked
file is never written in place.** A writer makes a new file: a fresh path in an emptied folder, or a temp name and os.replace. Either
leaves every other link of the old file as it was. link_or_copy() itself removes an existing dst first, for the same reason.

JC3_LINKS=off copies everywhere (the behaviour before OP-5): for a comparison, or a file system without hard links. Where a link cannot be
made (another volume, FAT or exFAT, a share, a file at NTFS's 1,023-link limit) the file is copied, without a message.
tools/modmerge/core.py has the same function for the merger, which does not import tools/re."""
import os
import shutil

ENV = "JC3_LINKS"


def enabled():
    return os.environ.get(ENV, "").strip().lower() not in ("off", "0", "no", "false")


def link_or_copy(src, dst, copy=shutil.copyfile):
    """dst = src: a hard link, else `copy(src, dst)`. An existing dst is removed first (never truncated: it may be a link). True for a link."""
    if os.path.lexists(dst):
        os.remove(dst)
    if enabled():
        try:
            os.link(src, dst)
            return True
        except OSError:
            pass
    copy(src, dst)
    return False
