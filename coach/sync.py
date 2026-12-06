"""Sync data/ with the `data` branch of the GitHub remote.

data/ is a git worktree of the `data` branch, so practice records never add
commits to main. Each day keeps one commit ("Data YYYY-MM-DD"): later syncs on
the same day amend it.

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
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if check and p.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {p.stderr.strip() or p.stdout.strip()}")
    return p.stdout.strip()


def ok(*args, cwd=DATA):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True).returncode == 0


def say(msg):
    print(f"[동기화] {msg}")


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
        say(f"원격 저장소에 연결하지 못해 로컬 데이터로 계속해요 ({e})")
        return False


def sync():
    if not mounted():
        say("data/가 data 브랜치에 연결돼 있지 않아요. `make setup`을 먼저 하세요.")
        return 1
    old = git("rev-parse", "HEAD")
    synced = git("rev-parse", "-q", "--verify", f"{REMOTE}/{BRANCH}", check=False)  # last seen remote
    amended = commit_local()
    if not has_remote():
        say("원격 저장소가 없어 로컬에만 저장했어요")
        return 0
    if not fetch():
        return 0
    head = git("rev-parse", "HEAD")
    remote = git("rev-parse", f"{REMOTE}/{BRANCH}")
    if head == remote:
        say("이미 최신이에요")
    elif ok("merge-base", "--is-ancestor", remote, head):
        git("push", "-q", REMOTE, f"HEAD:{BRANCH}", timeout=60)
        say("올렸어요")
    elif ok("merge-base", "--is-ancestor", head, remote):
        git("merge", "-q", "--ff-only", remote)
        say("다른 컴의 기록을 받았어요")
    elif head == synced:
        # nothing new here; the other computer amended today's commit
        git("reset", "-q", "--hard", remote)
        say("다른 컴의 기록을 받았어요")
    elif amended and remote == old:
        git("push", "-q", f"--force-with-lease={BRANCH}:{remote}", REMOTE, f"HEAD:{BRANCH}", timeout=60)
        say("오늘 커밋에 합쳐서 올렸어요")
    else:
        say("⚠ 이 컴과 원격의 기록이 갈라졌어요 (다른 컴에서 올리기 전에 여기서도 풀었을 때).")
        say("  아무것도 덮어쓰지 않았어요. 로컬 기록으로 계속하고, 합치는 건 Claude에게 부탁하세요.")
        return 1
    return 0


def running_jobs():
    jobs = []
    for meta in (DATA / "records").glob("*/meta.json"):
        try:
            r = json.loads(meta.read_text())
        except (OSError, ValueError):
            continue
        for k, name in (("feedback_status", "피드백"), ("solution_status", "모범 답안"), ("hint_status", "힌트")):
            if r.get(k) == "running":
                jobs.append(f"{meta.parent.name} {name}")
        qa = meta.parent / "qa.json"
        if qa.exists():
            try:
                if json.loads(qa.read_text()).get("status") == "running":
                    jobs.append(f"{meta.parent.name} 질문")
            except (OSError, ValueError):
                pass
    try:
        if json.loads((DATA / "coach" / "overall.json").read_text()).get("status") == "running":
            jobs.append("전체 리뷰")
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
            say(f"기다리다 그만 끌게요. 끝나지 않은 작업: {', '.join(jobs)}")
            return 0
        if jobs != shown:
            say(f"AI 작업이 끝나길 기다려요: {', '.join(jobs)} (Ctrl+C로 취소)")
            shown = jobs
        time.sleep(3)


def pause():
    """Pause running timers; same as the server's pause_session. Run only with the server stopped."""
    for f in (DATA / "records").glob("*/session.json"):
        try:
            sess = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if sess.get("running"):
            el = sess.get("accumulated", 0) + time.time() - sess["resumed_at"]
            sess["accumulated"] = int(el)
            sess["running"] = False
            f.write_text(json.dumps(sess, ensure_ascii=False, indent=2))
            say(f"{f.parent.name} 타이머를 일시정지했어요 ({int(el) // 60}분)")
    return 0


def setup():
    if mounted():
        say("이미 연결돼 있어요")
        return 0
    if DATA.exists() and any(DATA.iterdir()):
        say("data/에 파일이 있어 연결하지 않았어요. 비우거나 다른 곳으로 옮긴 뒤 다시 하세요.")
        return 1
    if DATA.exists():
        DATA.rmdir()
    git("fetch", "-q", REMOTE, BRANCH, cwd=ROOT, timeout=60)
    if ok("rev-parse", "--verify", "-q", f"refs/heads/{BRANCH}", cwd=ROOT):
        git("worktree", "add", "-q", str(DATA), BRANCH, cwd=ROOT)
    else:
        git("worktree", "add", "-q", "--track", "-b", BRANCH, str(DATA), f"{REMOTE}/{BRANCH}", cwd=ROOT)
    say("data/를 연결했어요. solved.ac 키(data/solvedac.json)는 직접 복사해 주세요.")
    return 0


def status():
    if not mounted():
        say("data/가 연결돼 있지 않아요")
        return 1
    print(git("log", "-3", "--format=%h %ad %s", "--date=format:%m-%d %H:%M"))
    print(git("status", "--short") or "(변경 없음)")
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    fn = {"setup": setup, "pull": sync, "push": sync,
          "wait": wait, "pause": pause, "status": status}.get(cmd)
    if not fn:
        print(__doc__)
        sys.exit(2)
    try:
        sys.exit(fn())
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        say(f"실패: {e}")
        sys.exit(1)
