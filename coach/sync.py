"""Sync data/ with the `data` branch of the GitHub remote.

data/ is a git worktree of the `data` branch, so practice records never add
commits to main. Each day keeps one commit ("Data YYYY-MM-DD"): later syncs on
the same day amend it.

Usually run through `make` (Linux/macOS) or `kote` (Windows), see coach/run.py.

  python3 coach/sync.py setup   mount the data branch at data/ (fresh clone)
  python3 coach/sync.py pull    before starting: save local changes, take the remote's
  python3 coach/sync.py push    after stopping: save local changes and upload them
  python3 coach/sync.py wait    before stopping: wait for running AI jobs
  python3 coach/sync.py pause   after stopping: pause running timers (time away isn't counted)
  python3 coach/sync.py status
"""
import datetime
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
BRANCH = "data"
REMOTE = "origin"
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
    return ok("remote", "get-url", REMOTE, cwd=ROOT)


def mounted():
    return (DATA / ".git").exists()


def commit_local():
    """Commit local changes as today's data commit. Returns True if it amended."""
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


def fetch():
    try:
        git("fetch", "-q", REMOTE, BRANCH, timeout=30)
        return True
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        say(f"Could not reach the remote; continuing with local data ({e})")
        return False


def sync():
    if not mounted():
        say("data/ is not mounted on the data branch. Run `make setup` (Windows: `kote setup`) first.")
        return 1
    old = git("rev-parse", "HEAD")
    synced = git("rev-parse", "-q", "--verify", f"{REMOTE}/{BRANCH}", check=False)  # last seen remote
    amended = commit_local()
    if not has_remote():
        say("No remote; saved locally only")
        return 0
    if not fetch():
        return 0
    head = git("rev-parse", "HEAD")
    remote = git("rev-parse", f"{REMOTE}/{BRANCH}")
    if head == remote:
        say("Already up to date")
    elif ok("merge-base", "--is-ancestor", remote, head):
        git("push", "-q", REMOTE, f"HEAD:{BRANCH}", timeout=60)
        say("Pushed")
    elif ok("merge-base", "--is-ancestor", head, remote):
        git("merge", "-q", "--ff-only", remote)
        say("Pulled records from the other computer")
    elif head == synced:
        # nothing new here; the other computer amended today's commit
        git("reset", "-q", "--hard", remote)
        say("Pulled records from the other computer")
    elif amended and remote == old:
        git("push", "-q", f"--force-with-lease={BRANCH}:{remote}", REMOTE, f"HEAD:{BRANCH}", timeout=60)
        say("Amended today's commit and pushed")
    else:
        say("⚠ Local and remote records have diverged (solved here before the other computer pushed).")
        say("  Nothing was overwritten. Continuing with local records; ask Claude to merge them.")
        return 1
    return 0


def running_jobs():
    jobs = []
    for meta in (DATA / "records").glob("*/meta.json"):
        try:
            r = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for k, name in (("feedback_status", "feedback"), ("solution_status", "model answer"), ("hint_status", "hint")):
            if r.get(k) == "running":
                jobs.append(f"{meta.parent.name} {name}")
        qa = meta.parent / "qa.json"
        if qa.exists():
            try:
                if json.loads(qa.read_text(encoding="utf-8")).get("status") == "running":
                    jobs.append(f"{meta.parent.name} question")
            except (OSError, ValueError):
                pass
    try:
        if json.loads((DATA / "coach" / "overall.json").read_text(encoding="utf-8")).get("status") == "running":
            jobs.append("overall review")
    except (OSError, ValueError):
        pass
    return jobs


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


def setup():
    if mounted():
        say("Already mounted")
        return 0
    if DATA.exists() and any(DATA.iterdir()):
        say("data/ is not empty, so it was not mounted. Empty or move it, then retry.")
        return 1
    if DATA.exists():
        DATA.rmdir()
    git("fetch", "-q", REMOTE, BRANCH, cwd=ROOT, timeout=60)
    if ok("rev-parse", "--verify", "-q", f"refs/heads/{BRANCH}", cwd=ROOT):
        git("worktree", "add", "-q", str(DATA), BRANCH, cwd=ROOT)
    else:
        git("worktree", "add", "-q", "--track", "-b", BRANCH, str(DATA), f"{REMOTE}/{BRANCH}", cwd=ROOT)
    say("Mounted data/. Copy the solved.ac keys (data/solvedac.json) by hand.")
    return 0


def status():
    if not mounted():
        say("data/ is not mounted")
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
        sys.exit(fn())
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        say(f"Failed: {e}")
        sys.exit(1)
