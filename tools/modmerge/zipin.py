"""Safe extraction of a zipped mod (mods are untrusted data; docs/modmerge.md "Safety").

The whole archive is checked before anything is kept: every entry name must be a plain relative path (no absolute or drive
paths, no '..', no device names, no ':' streams, no symlinks), entries must be unencrypted, and sizes are capped both as
declared and as actually inflated (a zip may lie about its sizes). Extraction goes into a fresh temp folder that is renamed
into place only when every entry passed; any failure removes it, so a rejected zip leaves nothing behind.
"""
import os
import re
import shutil
import stat
import zipfile

LIMITS = {
    "max_entries": 200_000,
    "max_file": 2 << 30,        # 2 GiB per file
    "max_total": 16 << 30,      # 16 GiB inflated in total
    "max_ratio": 1000,          # inflated / compressed, for entries over 1 MiB
}
_DEVICE = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9]|conin\$|conout\$)(\..*)?$", re.I)
_BAD_CHARS = re.compile(r'[\x00-\x1f<>:"|?*]')


class UnsafeZip(Exception):
    pass


def safe_member_path(name):
    """Normalised relative path (with '/') for a zip entry name, or raise UnsafeZip."""
    n = name.replace("\\", "/")
    if n.startswith("/") or re.match(r"^[A-Za-z]:", n):
        raise UnsafeZip("absolute path: %r" % name)
    parts = [p for p in n.split("/") if p != ""]
    if not parts:
        raise UnsafeZip("empty path: %r" % name)
    for p in parts:
        if p in (".", ".."):
            raise UnsafeZip("path traversal: %r" % name)
        if _BAD_CHARS.search(p):
            raise UnsafeZip("forbidden character in %r" % name)
        if p != p.rstrip(" ."):
            raise UnsafeZip("trailing dot or space in %r" % name)
        if _DEVICE.match(p):
            raise UnsafeZip("device name in %r" % name)
        if len(p) > 200:
            raise UnsafeZip("name too long: %r" % name)
    return "/".join(parts)


def check(zf, limits=None):
    """Validate all entries; returns [(ZipInfo, relpath, is_dir)]."""
    lim = dict(LIMITS, **(limits or {}))
    infos = zf.infolist()
    if len(infos) > lim["max_entries"]:
        raise UnsafeZip("too many entries (%d > %d)" % (len(infos), lim["max_entries"]))
    seen, out, total = {}, [], 0
    for zi in infos:
        rel = safe_member_path(zi.filename)
        mode = zi.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise UnsafeZip("symlink entry: %r" % zi.filename)
        if zi.flag_bits & 0x1:
            raise UnsafeZip("encrypted entry: %r" % zi.filename)
        is_dir = zi.filename.endswith(("/", "\\"))
        key = rel.lower()
        if key in seen and not (is_dir and seen[key]):
            raise UnsafeZip("duplicate entry (case-insensitive): %r" % zi.filename)
        seen[key] = is_dir
        if not is_dir:
            if zi.file_size > lim["max_file"]:
                raise UnsafeZip("entry too large: %r (%d bytes)" % (zi.filename, zi.file_size))
            if zi.file_size > (1 << 20) and zi.file_size > lim["max_ratio"] * max(zi.compress_size, 1):
                raise UnsafeZip("suspicious compression ratio: %r" % zi.filename)
            total += zi.file_size
            if total > lim["max_total"]:
                raise UnsafeZip("archive too large when inflated (> %d bytes)" % lim["max_total"])
        out.append((zi, rel, is_dir))
    # a file and a folder with the same name can't both exist
    files = {r.lower() for _, r, d in out if not d}
    for _, r, _ in out:
        parts = r.lower().split("/")
        for i in range(1, len(parts)):
            if "/".join(parts[:i]) in files:
                raise UnsafeZip("entry %r lies under a file entry" % r)
    return out


def extract(zip_path, dest, limits=None):
    """Extract zip_path into dest (must not exist yet). Raises UnsafeZip (nothing left behind) or returns the file count."""
    lim = dict(LIMITS, **(limits or {}))
    if os.path.exists(dest):
        raise FileExistsError(dest)
    tmp = dest + ".partial"
    if os.path.exists(tmp):
        shutil.rmtree(tmp)
    os.makedirs(tmp)
    root = os.path.realpath(tmp)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            entries = check(zf, lim)
            total, n = 0, 0
            for zi, rel, is_dir in entries:
                target = os.path.realpath(os.path.join(root, *rel.split("/")))
                if os.path.commonpath([root, target]) != root or target == root:
                    raise UnsafeZip("entry escapes the folder: %r" % zi.filename)
                if is_dir:
                    os.makedirs(target, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                written = 0
                with zf.open(zi) as src, open(target, "xb") as dst:
                    while True:
                        chunk = src.read(1 << 20)
                        if not chunk:
                            break
                        written += len(chunk)
                        total += len(chunk)
                        if written > zi.file_size or written > lim["max_file"] or total > lim["max_total"]:
                            raise UnsafeZip("entry inflates beyond its declared size or the limits: %r" % zi.filename)
                        dst.write(chunk)
                if written != zi.file_size:
                    raise UnsafeZip("entry size mismatch: %r" % zi.filename)
                n += 1
    except (UnsafeZip, zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError, OSError, EOFError) as e:
        shutil.rmtree(tmp, ignore_errors=True)
        if isinstance(e, UnsafeZip):
            raise
        raise UnsafeZip("unreadable zip: %s" % e) from e
    os.rename(tmp, dest)
    return n
