"""Sync data/ with a private git repository of your own.

data/ holds every practice record. Until it is connected it stays on this
computer only. `make setup REPO=<url>` (Windows: `kote setup <url>`) connects it:
data/ becomes a clone of that repository (keep it private), so records never
add commits to the code repository. Each day keeps one commit
("Data YYYY-MM-DD"): later syncs on the same day amend it.

Usually run through `make` (Linux/macOS) or `kote` (Windows), see coach/run.py.

  python3 coach/sync.py setup <url>  connect data/ to a repository (also moves the old
                                     layout, a worktree of the code repository's data branch)
  python3 coach/sync.py pull    before starting: save local changes, take the remote's
  python3 coach/sync.py push    after stopping: save local changes and upload them
  python3 coach/sync.py wait    before stopping: wait for running AI jobs
  python3 coach/sync.py pause   after stopping: pause running timers (time away isn't counted)
  python3 coach/sync.py status
"""
import datetime
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
REMOTE = "origin"
IGNORE = "cache/\nsolvedac.json\n"   # never committed: the solved.ac keys and refetchable caches
WAIT_MAX = 480  # seconds; the coach's own timeout is 420


def git(*args, cwd=DATA, check=True, timeout=60):
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    if check and p.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {p.stderr.strip() or p.stdout.strip()}")
    return p.stdout.strip()


def ok(*args, cwd=DATA):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True).returncode == 0


def say(msg):
    print(f"[sync] {msg}")


def has_remote():
    return ok("remote", "get-url", REMOTE)


def mounted():
    return (DATA / ".git").is_dir()


def old_layout():
    return (DATA / ".git").is_file()   # a worktree's .git is a file pointing into the code repository


def branch(cwd=DATA):
    return git("symbolic-ref", "--short", "HEAD", cwd=cwd)


def ensure_ignore():
    f = DATA / ".gitignore"
    have = f.read_text(encoding="utf-8").split() if f.exists() else []
    missing = [x for x in IGNORE.split() if x not in have]
    if missing:
        text = f.read_text(encoding="utf-8") if f.exists() else ""
        f.write_text(text + ("" if not text or text.endswith("\n") else "\n") + "\n".join(missing) + "\n",
                     encoding="utf-8", newline="\n")


def commit_local():
    """Commit local changes as today's data commit. Returns True if it amended."""
    ensure_ignore()
    if not git("status", "--porcelain"):
        return False
    msg = f"Data {datetime.date.today().isoformat()}"
    git("add", "-A")
    last = git("log", "-1", "--format=%s", check=False)
    if last == msg:
        git("commit", "-q", "--amend", "--no-edit", "--no-verify")
        return True
    git("commit", "-q", "--no-verify", "-m", msg)
    return False


def fetch(br):
    """'ok' after fetching, '' if the remote has no such branch yet, None if unreachable."""
    # one round trip: fetch every branch, then look for ours locally (ls-remote first cost a second one, ~0.7 s)
    try:
        git("fetch", "-q", "--prune", REMOTE, timeout=30)
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        say(f"Could not reach the remote; continuing with local data ({e})")
        return None
    return "ok" if ok("rev-parse", "-q", "--verify", f"refs/remotes/{REMOTE}/{br}") else ""


def sync():
    if old_layout():
        say("data/ is still a worktree of the code repository's data branch.")
        say("Move it to its own private repository once: make setup REPO=<url> (Windows: kote setup <url>)")
        return 1
    if not mounted():
        return 0   # not connected: records stay on this computer
    br = branch()
    old = git("rev-parse", "-q", "--verify", "HEAD", check=False)
    synced = git("rev-parse", "-q", "--verify", f"{REMOTE}/{br}", check=False)  # last seen remote
    amended = commit_local()
    if not has_remote():
        say("No remote; saved locally only")
        return 0
    got = fetch(br)
    if got is None:
        return 0
    head = git("rev-parse", "-q", "--verify", "HEAD", check=False)
    if got == "":
        if head:
            git("push", "-q", "-u", REMOTE, f"HEAD:{br}", timeout=60)
            say("Pushed")
        return 0
    remote = git("rev-parse", f"{REMOTE}/{br}")
    if head == remote:
        say("Already up to date")
    elif not head:
        git("reset", "-q", "--hard", remote)
        say("Pulled records")
    elif ok("merge-base", "--is-ancestor", remote, head):
        git("push", "-q", REMOTE, f"HEAD:{br}", timeout=60)
        say("Pushed")
    elif ok("merge-base", "--is-ancestor", head, remote):
        git("merge", "-q", "--ff-only", remote)
        say("Pulled records from the other computer")
    elif head == synced:
        # nothing new here; the other computer amended today's commit
        git("reset", "-q", "--hard", remote)
        say("Pulled records from the other computer")
    elif amended and remote == old:
        git("push", "-q", f"--force-with-lease={br}:{remote}", REMOTE, f"HEAD:{br}", timeout=60)
        say("Amended today's commit and pushed")
    else:
        say("⚠ Local and remote records have diverged (solved here before the other computer pushed).")
        say("  Nothing was overwritten. Continuing with local records; ask Claude to merge them.")
        return 1
    return 0


def running_jobs():
    import server   # the job list lives there; importing it starts nothing
    return [label for label, _ in server.running_jobs()]


def wait():
    start = time.time()
    shown = None
    while True:
        jobs = running_jobs()
        if not jobs:
            return 0
        if time.time() - start > WAIT_MAX:
            say(f"Stopped waiting. Unfinished jobs: {', '.join(jobs)}")
            return 0
        if jobs != shown:
            say(f"Waiting for AI jobs: {', '.join(jobs)} (Ctrl+C to cancel)")
            shown = jobs
        time.sleep(3)


def pause():
    """Pause running timers; same as the server's pause_session. Run only with the server stopped."""
    for f in (DATA / "records").glob("*/session.json"):
        try:
            sess = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if sess.get("running"):
            el = sess.get("accumulated", 0) + time.time() - sess["resumed_at"]
            sess["accumulated"] = int(el)
            sess["running"] = False
            f.write_text(json.dumps(sess, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
            say(f"Paused timer for {f.parent.name} ({int(el) // 60} min)")
    return 0


def rmtree(path):
    def writable(fn, p, _):   # git objects are read-only, which stops rmtree on Windows
        os.chmod(p, stat.S_IWRITE)
        fn(p)
    shutil.rmtree(path, onerror=writable)


def setup(url=None):
    if not url:
        say("Give the URL of your own private repository (an empty one is fine):")
        say("  make setup REPO=<url>     Windows: kote setup <url>")
        return 2
    if mounted():
        cur = git("remote", "get-url", REMOTE, check=False)
        if cur == url:
            say("Already connected")
            return 0
        say(f"data/ is already connected to {cur or 'no remote'}; change it with: git -C data remote set-url origin <url>")
        return 1
    if not DATA.exists() or not any(DATA.iterdir()):
        DATA.mkdir(exist_ok=True)
        git("clone", "-q", url, str(DATA), cwd=ROOT, timeout=120)
        say("Connected data/ (copy the solved.ac keys, data/solvedac.json, by hand)" if mounted() else "Cloned")
        return 0
    return adopt(url)


def adopt(url):
    """Connect a data/ that already has records, without touching its files."""
    tmp = ROOT / ".data-setup"
    if tmp.exists():
        rmtree(tmp)
    git("clone", "-q", "--no-checkout", url, str(tmp), cwd=ROOT, timeout=120)
    try:
        rhead = git("rev-parse", "-q", "--verify", "HEAD", cwd=tmp, check=False)
        worktree = old_layout()
        if worktree:
            admin = Path((DATA / ".git").read_text(encoding="utf-8").split("gitdir:", 1)[1].strip())
            old_branch = branch()
            dirty = bool(git("status", "--porcelain"))
            git("fetch", "-q", str(ROOT), f"refs/heads/{old_branch}:refs/heads/kote-local", cwd=tmp)
            local = git("rev-parse", "refs/heads/kote-local", cwd=tmp)
            if not rhead or ok("merge-base", "--is-ancestor", rhead, local, cwd=tmp):
                target, hard = local, False
            elif ok("merge-base", "--is-ancestor", local, rhead, cwd=tmp):
                if dirty:
                    say("The repository has newer records and data/ has unsaved changes. Nothing was changed.")
                    return 1
                target, hard = rhead, True
            else:
                say("data/ and the repository have different records. Nothing was changed; merge them by hand.")
                return 1
            git("branch", "-q", "-D", "kote-local", cwd=tmp)
        elif rhead:
            say("Both data/ and the repository have records. Nothing was changed.")
            say("Move data/ aside and run setup again to start from the repository's records.")
            return 1
        else:
            target, hard = None, False
        git("symbolic-ref", "HEAD", "refs/heads/main", cwd=tmp)
        if target:
            git("update-ref", "refs/heads/main", target, cwd=tmp)
        if worktree:
            (DATA / ".git").unlink()
        shutil.move(str(tmp / ".git"), str(DATA / ".git"))
    finally:
        if tmp.exists():
            rmtree(tmp)
    if target:
        git("reset", "-q", *(["--hard"] if hard else []))
    if worktree:
        if admin.is_dir() and admin.parent.name == "worktrees":
            rmtree(admin)
        git("worktree", "prune", cwd=ROOT, check=False)
        git("branch", "-q", "-D", old_branch, cwd=ROOT, check=False)   # its commits now live in data/
    commit_local()
    git("push", "-q", "-u", REMOTE, "HEAD:main", timeout=60)
    say("Connected data/ to " + url)
    return 0


def status():
    if not mounted():
        say("data/ is not connected to a repository; records stay on this computer")
        return 1
    print(git("log", "-3", "--format=%h %ad %s", "--date=format:%m-%d %H:%M"))
    print(git("status", "--short") or "(no changes)")
    return 0


if __name__ == "__main__":
    for f in (sys.stdout, sys.stderr):  # a Windows console may not take every character
        f.reconfigure(errors="replace")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    fn = {"setup": setup, "pull": sync, "push": sync,
          "wait": wait, "pause": pause, "status": status}.get(cmd)
    if not fn:
        print(__doc__)
        sys.exit(2)
    try:
        sys.exit(fn(*sys.argv[2:3]) if cmd == "setup" else fn())
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        say(f"Failed: {e}")
        sys.exit(1)
