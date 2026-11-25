"""Makes or updates the public source repository (installer plan P9: the public repository is a fresh one, made from this one's tree,
never this repository's history).

  python tools/release/make_public.py OUT --ref REF [--version X.Y.Z] [--author "Name <mail>"]
  python tools/release/make_public.py OUT --worktree   [--version X.Y.Z] ...      the working tree (tracked and new files) instead of a ref

What it does, in order:
  1. stage   the files tools/release/public.txt takes (from REF, or from the working tree), in <OUT>.stage
  2. gates   names (no PDB, map, memory or agent file), leak (no path of this PC, user name or private host in any byte), game files
             (no file is one of the game's): make_release.py's own gates. A gate that fails stops here; OUT is not touched
  3. sync    OUT becomes exactly the staged tree (everything but OUT/.git is replaced); `git init` the first time
  4. commit  one commit "JC3 Map Editor X.Y.Z" (or "Update from <commit>") and, with --version, the tag vX.Y.Z

Then the release is made from that repository's tag, which proves the public tree builds on its own:
  python tools/release/make_release.py X.Y.Z --repo OUT --ref vX.Y.Z
The author defaults to a neutral name, so no personal name or mail goes public unless --author says so.
Exit code 0 = committed (or nothing changed), 1 = a gate failed, 2 = usage.
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
import make_release as mr  # noqa: E402

AUTHOR = "JC3 Map Editor contributors <contributors@jc3-map-editor.invalid>"
TRAILER = "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"


def gates(dest, assets_db=None):
    return [mr.gate_names(dest), mr.gate_leak(dest, mr.private_strings()), mr.gate_game_files(dest, db=assets_db)]


def sync(stage_dir, repo):
    """repo becomes exactly stage_dir (repo/.git is kept)."""
    os.makedirs(repo, exist_ok=True)
    for name in os.listdir(repo):
        if name == ".git":
            continue
        p = os.path.join(repo, name)
        shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.remove(p)
    for name in os.listdir(stage_dir):
        src, dst = os.path.join(stage_dir, name), os.path.join(repo, name)
        shutil.copytree(src, dst) if os.path.isdir(src) else shutil.copyfile(src, dst)


def run_git(repo, args, author=None):
    env = dict(os.environ)
    if author:
        name, _, mail = author.partition("<")
        env.update(GIT_AUTHOR_NAME=name.strip(), GIT_COMMITTER_NAME=name.strip(),
                   GIT_AUTHOR_EMAIL=mail.rstrip(">").strip(), GIT_COMMITTER_EMAIL=mail.rstrip(">").strip())
    r = subprocess.run(["git", "-C", repo, "-c", "core.autocrlf=true", "-c", "core.quotepath=off"] + args,
                       capture_output=True, text=True, errors="replace", env=env)
    if r.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args), (r.stderr or r.stdout).strip()))
    return r.stdout


def main(argv):
    if not argv or argv[0].startswith("-"):
        print(__doc__)
        return 2

    def opt(name, default=None):
        return argv[argv.index(name) + 1] if name in argv else default

    repo = os.path.abspath(argv[0])
    ref, worktree, version = opt("--ref"), "--worktree" in argv, opt("--version")
    if bool(ref) == worktree:
        print("give --ref REF or --worktree")
        return 2
    work = repo.rstrip("\\/") + ".stage"
    staged = mr.stage(work, ref=ref, worktree=worktree, manifest=os.path.join(HERE, "public.txt"))
    dest = os.path.join(work, "stage")
    print("staged %d files from %s" % (len(staged), "the working tree" if worktree else ref))
    found = gates(dest, opt("--assets-db"))
    for g in found:
        print("gate %-11s %s" % (g.name, "passed" if g.ok else "FAILED: " + "; ".join(g.findings[:5]) + (" ..." if len(g.findings) > 5 else "")))
    if not all(g.ok for g in found):
        print("%s was not changed" % repo)
        return 1
    sync(dest, repo)
    if not os.path.isdir(os.path.join(repo, ".git")):
        run_git(repo, ["init", "-q", "-b", "main"])
    run_git(repo, ["add", "-A"])
    if not run_git(repo, ["status", "--porcelain"]).strip():
        print("nothing changed in %s" % repo)
    else:
        source = mr.git(["rev-parse", "--short=12", (ref or "HEAD") + "^{commit}"]).strip()
        title = "JC3 Map Editor %s" % version if version else "Update from %s" % source
        body = "%s\n\nMade by tools/release/make_public.py from %s%s.\n\n%s\n" % (
            title, source, " plus the working tree" if worktree else "", TRAILER)
        run_git(repo, ["commit", "-q", "-m", body], author=opt("--author", AUTHOR))
        print("committed: %s" % run_git(repo, ["log", "-1", "--format=%h %s"]).strip())
    if version:
        run_git(repo, ["tag", "-f", "v" + version])
        print("tagged v%s" % version)
    shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
