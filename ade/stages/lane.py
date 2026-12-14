# id: ade.stages.lane
# what: lane stage: a git worktree per card under $ADE_WORK on branch ade/<card>
# cmd: -
# reads: lane worktree
# writes: $ADE_WORK lanes (with this machine's .claude/settings.local.json, .agents/hooks.json and [lanes] share links), ade/<card> branch,
#   an ade block in .git/info/exclude, ade-share.json (the share folders' entry names) in each lane's git dir
import json
import os
import shutil
from pathlib import Path

from ade import host
from ade.gitx import git
from ade.install import AGY, LOCAL
from ade.refuse import refuse
from ade.stages import Result, branch, lane_path, main, moved, premise


def _hooks(ctx, lp):
    # A worktree checks out tracked files only; the hooks live in the gitignored local settings, so they go too,
    # on every pass, so a lane made before an `ade init` rerun still runs this machine's current hooks.
    for rel in (LOCAL, AGY):  # AGY: .agents/hooks.json, agy's hooks
        src = ctx.root / rel
        if src.is_file():
            (lp / rel).parent.mkdir(exist_ok=True)
            host.write(lp / rel, host.read(src))


MARK = "# ade: the [lanes] share links in lanes; every lane pass rewrites this block, `ade uninstall` removes it"
END = "# ade: end of the [lanes] share links"


def _exclude(ctx, names):
    # A link is not a folder to git, so `node_modules/` in .gitignore misses it; the repo's own exclude file
    # (local, never committed, shared by every worktree) names each link so no lane commits one. Only the block
    # between the marks is ade's; lines before or after it are the user's and stay.
    p = Path(git(ctx.root, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "info" / "exclude"
    old = host.read(p) if p.is_file() else ""
    head, tail = old, ""
    if MARK in old:
        head, rest = old.split(MARK, 1)
        tail = rest.split(END, 1)[1].lstrip("\n") if END in rest else ""
    head = head.rstrip("\n") + "\n" if head.strip() else ""
    block = MARK + "\n" + "".join(f"/{n}\n" for n in names) + END + "\n" if names else ""
    new = head + block + tail
    if new != old and (p.is_file() or names):
        p.parent.mkdir(exist_ok=True)
        host.write(p, new)


def unexclude(ctx):
    _exclude(ctx, [])  # `ade uninstall`: the block goes, the user's own lines stay


def submodules(ctx, tree):
    """A worktree leaves submodule folders empty: when .gitmodules is tracked, check them out, or refuse naming the command."""
    if git(tree, "ls-files", "--error-unmatch", ".gitmodules", check=False).returncode:
        return
    cmd = ["git", "submodule", "update", "--init", "--recursive"]
    r = git(tree, *cmd[1:], check=False)
    if r.returncode:
        last = (r.stderr.strip() or r.stdout.strip()).splitlines()[-1:] or ["no output"]
        refuse("lane.refused", f"submodules would be missing in {tree}: `{' '.join(cmd)}` failed ({last[0]})",
               f"run `{' '.join(cmd)}` in {tree} (or fix the submodule url), then rerun the same ade command")


def _entries(d):
    # The names a share folder holds: its top level, or for a .venv its site-packages (where pip writes).
    sp = sorted(d.glob("lib/python*/site-packages")) if d.name == ".venv" else []
    return sorted(e.name for e in (sp[0] if sp else d).iterdir()) if d.is_dir() else []


def _snap(lp):
    r = git(lp, "rev-parse", "--absolute-git-dir", check=False) if lp.is_dir() else None
    return Path(r.stdout.strip()) / "ade-share.json" if r and r.returncode == 0 and r.stdout.strip() else None


def share(ctx, lp):
    """Link each [lanes] share folder (dependencies such as node_modules or .venv, gitignored so a worktree lacks
    them) from the main checkout into the worktree, so its tests run without a fresh install."""
    names = ctx.cfg.get("lanes", {}).get("share", [])
    if names:
        _exclude(ctx, names)
    seen = {}
    for n in names:
        src, dst = ctx.root / n, lp / n
        if dst.exists() or host.is_link(dst):
            continue
        if src.is_dir():
            host.link_dir(src, dst)
            seen[n] = _entries(src)
        elif src.is_file():  # a file such as .env: the lane's own copy, so an edit there never reaches the main checkout
            shutil.copy2(src, dst)
    snap = _snap(lp) if seen else None
    if snap:
        try:
            seen = {**json.loads(snap.read_text()), **seen}  # a folder added to [lanes] share later keeps the earlier names
        except (OSError, ValueError):
            pass
        snap.write_text(json.dumps(seen))


def unshare(ctx, lp):
    # Before a worktree goes: removing the link first means nothing ever deletes through it into the main checkout.
    snap = _snap(lp)
    try:
        seen = json.loads(snap.read_text()) if snap else {}
    except (OSError, ValueError):
        seen = {}
    for n in ctx.cfg.get("lanes", {}).get("share", []):
        p = lp / n
        if n in seen and host.is_link(p):
            new = sorted(x for x in set(_entries(ctx.root / n)) - set(seen[n]) if not x.startswith("."))  # a dot name is a tool cache (.vite), not an install
            if new:
                print(f"note: lane {lp.name} wrote into the main checkout's {n}: {', '.join(new)}")
        elif n in seen and p.is_dir():
            print(f"note: lane {lp.name} stopped sharing {n}: its link was replaced by a real folder (npm 10 does this)")
        if p.is_dir():
            host.unlink_dir(p)  # a folder link: Windows removes even a folder symlink with rmdir, not unlink
        elif p.is_symlink() or p.is_file():
            p.unlink()  # a file: the lane's own copy (or an older link) goes, never the original


def rename(ctx, old, new):
    # A card renumbered by records.reconcile keeps its work: its branch, its lane and its log follow the new id.
    if git(ctx.root, "rev-parse", "-q", "--verify", f"refs/heads/{branch(old)}", check=False).returncode == 0:
        git(ctx.root, "branch", "-m", branch(old), branch(new))
    lp = lane_path(ctx, old)
    if (lp / ".git").exists():
        git(ctx.root, "worktree", "move", str(lp), str(lane_path(ctx, new)))
    log = ctx.state / "lanes" / f"{old}.log"
    if log.is_file():
        log.replace(log.with_name(f"{new}.log"))


def run(ctx, c):
    lp = lane_path(ctx, c["id"])
    if (lp / ".git").exists():
        common = git(lp, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
        mine = git(ctx.root, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if common.returncode or os.path.realpath(common.stdout.strip()) != os.path.realpath(mine):
            refuse("lane.refused", f"the lane at {lp} belongs to another checkout, such as a project folder replaced at the same path",
                   f"mv {lp} {lp}.stale, run `git worktree prune` in the repo, then `ade loop {c['id']}` again")
        if git(lp, "rev-parse", "--abbrev-ref", "HEAD", check=False).stdout.strip() == main(ctx):
            refuse("lane.refused", f"lane {lp} is on the trunk branch {main(ctx)}, so its work would land on trunk itself",
                   f"git -C {lp} checkout -b {branch(c['id'])}")
        _hooks(ctx, lp)
        share(ctx, lp)
        t = main(ctx)  # a lane with no commits of its own and a clean tree follows trunk, so a parked card builds on today's
        ahead = git(lp, "rev-list", "--count", f"refs/heads/{t}..HEAD", check=False).stdout.strip()
        behind = git(lp, "rev-list", "--count", f"HEAD..refs/heads/{t}", check=False).stdout.strip()
        if ahead == "0" and behind.isdigit() and int(behind) > 0 and not git(lp, "status", "--porcelain", check=False).stdout.strip():
            if git(lp, "merge", "--ff-only", t, check=False).returncode == 0:
                return Result("advance", "; ".join(filter(None, [f"lane {lp}", moved(ctx, c)])))
        return Result("advance", f"lane {lp}")
    have = git(ctx.root, "branch", "--list", branch(c["id"]))
    if not have and git(ctx.root, "rev-parse", "-q", "--verify", f"refs/heads/{main(ctx)}", check=False).returncode:
        refuse("lane.refused", f"no local trunk branch {main(ctx)} to start {branch(c['id'])} from",
               f"git branch {main(ctx)} <remote>/{main(ctx)}")
    args = [str(lp), branch(c["id"])] if have else ["-b", branch(c["id"]), str(lp), main(ctx)]
    if os.environ.get("CODEX_SANDBOX") or os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED"):  # Codex sets these in its sandbox
        refuse("lane.sandboxed", "ADE is running inside a Codex sandbox, where git refs under .git and the build engines "
               "(codex app-server, claude) cannot run",
               "run ade loop/conduct from a plain terminal, or start the Codex pilot with --sandbox danger-full-access "
               "(ADE's lanes carry their own guards)")
    t = main(ctx)  # a trunk behind its remote-tracking ref (local refs only, no fetch) would rebuild landed work
    remote = git(ctx.root, "config", "--get", f"branch.{t}.remote", check=False).stdout.strip() or "origin"
    if git(ctx.root, "rev-parse", "-q", "--verify", f"refs/remotes/{remote}/{t}", check=False).returncode == 0:
        n = git(ctx.root, "rev-list", "--count", f"refs/heads/{t}..refs/remotes/{remote}/{t}", check=False).stdout.strip()
        if n.isdigit() and int(n) > 0:
            up = git(ctx.root, "rev-list", "--count", f"refs/remotes/{remote}/{t}..refs/heads/{t}", check=False).stdout.strip()
            pull = f"git pull --no-rebase {remote} {t}" if up.isdigit() and int(up) > 0 else "git pull --ff-only"  # diverged: ff-only fails
            refuse("lane.refused", f"{t} is {n} commits behind {remote}/{t}, so the lane would rebuild work already landed there",
                   f"{pull}, then `ade loop {c['id']}`")
    try:
        lp.parent.mkdir(parents=True, exist_ok=True)
        probe = lp.parent / f".ade-probe-{c['id']}"  # an existing folder may still be unwritable
        probe.write_text("")
        probe.unlink()
        git(ctx.root, "worktree", "prune", check=False)  # a lane folder deleted by hand leaves git a stale registration
        git(ctx.root, "worktree", "add", *args)
    except OSError as e:
        refuse("lane.work_unwritable", f"cannot write the lane folder {lp.parent} ({e.strerror or e}); the engine's sandbox "
               "allows writes only inside the workspace",
               f"let the engine write {lp.parent} (Codex: add it to writable_roots under [sandbox_workspace_write] in "
               "~/.codex/config.toml), or set ADE_WORK to a writable folder outside the repo")
    _hooks(ctx, lp)
    share(ctx, lp)
    submodules(ctx, lp)
    # The pick: say if main moved under the card's paths since it was written, so the builder rereads them, and if
    # the card names code its files do not hold. Both are notes, never stops; the builder is told the second too.
    notes = [moved(ctx, c)] + [f"{c['id']} names {', '.join(missing)}, not yet in its files"
                               for missing in [premise(ctx, c, lp)] if missing]
    return Result("advance", "; ".join([f"lane {lp}", *filter(None, notes)]))
