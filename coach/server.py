#!/usr/bin/env python3
"""코테 코치 - 로컬 백준 연습 기록 + AI 피드백 서버 (표준 라이브러리만 사용)."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import solvedac

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RECORDS = DATA / "records"
STATIC = Path(__file__).resolve().parent / "static"
LOCK = threading.RLock()
WIN = os.name == "nt"

LANGS = {
    "cpp": {"ext": "cpp", "label": "C++17", "tool": "g++"},   # tool: the compiler run_code needs (none for Python)
    "c": {"ext": "c", "label": "C11", "tool": "gcc"},
    "py": {"ext": "py", "label": "Python 3", "tool": None},
    "java": {"ext": "java", "label": "Java", "tool": "javac"},
}
RESULTS = ["AC", "WA", "TLE", "MLE", "RE", "CE", "GIVEUP"]
FINAL_RESULTS = {"AC", "GIVEUP"}
# 티어별 목표 시간(분) — 실전 감각 기준
TARGET_MIN = {"B": 15, "S": 25, "G5": 35, "G4": 45, "G3": 60, "G2": 70, "G1": 80, "P": 90, "D": 100, "R": 120}


# ---------------------------------------------------------------- storage
def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n")
    for i in range(20):
        try:
            tmp.replace(path)
            return
        except PermissionError:  # Windows: another thread has the file open for a moment
            if i == 19:
                raise
            time.sleep(0.05)


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def settings():
    s = read_json(DATA / "settings.json", {})
    s.setdefault("setup_done", bool(s))   # first: a settings file older than 시작하기 means an existing user
    s.setdefault("handle", "")
    s.setdefault("language", "cpp")
    s.setdefault("exam_date", "")
    s.setdefault("exam_name", "")
    s.setdefault("targets", [])        # companies the student aims at (free text, from the 시작하기 tab)
    s.setdefault("setup_seen", [])     # 시작하기 steps already passed
    if s.get("ai") not in AI_CLIS:
        s["ai"] = "claude"
    return s


def exam_days(s):
    """Days until the exam in settings, or None when no upcoming exam is set."""
    try:
        d = (datetime.strptime(s.get("exam_date") or "", "%Y-%m-%d").date() - datetime.now().date()).days
    except ValueError:
        return None
    return d if d >= 0 else None


def exam_line(s):
    today = f"오늘: {datetime.now():%Y-%m-%d %H:%M}"
    d = exam_days(s)
    if d is None:
        return f"- 정해진 시험 일정 없음. 기업 코딩테스트 전반을 꾸준히 준비하는 중. {today}"
    return f"- 목표 시험: {s.get('exam_name') or '코딩테스트'} ({s['exam_date']}, D-{d}), {today}"


def catalog():
    return read_json(DATA / "problems.json", {})


def plan():
    return read_json(DATA / "plan.json", {"groups": [], "queue": []})


def rec_dir(pid):
    return RECORDS / str(int(pid))


def record(pid):
    return read_json(rec_dir(pid) / "meta.json", None)


def target_minutes(tier):
    tier = (tier or "").upper().lstrip("~")
    if not tier:
        return 40
    if tier in TARGET_MIN:
        return TARGET_MIN[tier]
    return TARGET_MIN.get(tier[0], 40)


def problem_info(pid, cat=None):
    pid = str(int(pid))
    info = dict((cat if cat is not None else catalog()).get(pid, {}))
    info.setdefault("title", f"{pid}번")
    info.setdefault("tier", "")
    info.setdefault("topic", "")
    info["id"] = int(pid)
    info["target_min"] = target_minutes(info["tier"])
    info["url"] = f"https://www.acmicpc.net/problem/{pid}"
    return info


def save_record(pid, r):
    write_json(rec_dir(pid) / "meta.json", r)


def set_job(pid, kind, status, err="", **extra):
    """An AI job's state in its record: <kind>_status and <kind>_error (kind: feedback, solution, hint)."""
    with LOCK:
        r = record(pid)
        r.update({f"{kind}_status": status, f"{kind}_error": err, **extra})
        save_record(pid, r)


def ensure_record(pid):
    r = record(pid)
    if r is None:
        info = problem_info(pid)
        r = {"id": int(pid), "title": info["title"], "tier": info["tier"], "topic": info["topic"],
             "attempts": [], "status": "todo", "feedback_status": "none", "created_at": now_iso()}
        save_record(pid, r)
    return r


# ---------------------------------------------------------------- sessions (timer)
def session_path(pid):
    return rec_dir(pid) / "session.json"


def session_elapsed(s):
    if not s:
        return 0
    el = s.get("accumulated", 0)
    if s.get("running"):
        el += time.time() - s["resumed_at"]
    return int(el)


def all_sessions():
    out = {}
    if RECORDS.exists():
        for d in RECORDS.iterdir():
            s = read_json(d / "session.json", None)
            if s:
                out[d.name] = s
    return out


def pause_session(pid):
    p = session_path(pid)
    s = read_json(p, None)
    if s and s.get("running"):
        s["accumulated"] = session_elapsed(s)
        s["running"] = False
        write_json(p, s)
    return s


def start_session(pid):
    with LOCK:
        ensure_record(pid)
        for other, s in all_sessions().items():
            if other != str(int(pid)) and s.get("running"):
                pause_session(other)
        p = session_path(pid)
        s = read_json(p, None)
        if s is None:
            s = {"id": int(pid), "started_at": now_iso(), "accumulated": 0, "running": True,
                 "resumed_at": time.time()}
        elif not s.get("running"):
            s["running"] = True
            s["resumed_at"] = time.time()
        write_json(p, s)
        act = read_json(DATA / "active.json", {})
        act["id"] = int(pid)
        write_json(DATA / "active.json", act)
        return s


def set_session_time(pid, sec, pause=False):
    """Correct the running round's timer (e.g. after leaving it running). Only a live session, never past attempts."""
    p = session_path(pid)
    s = read_json(p, None)
    if not s:
        raise ValueError("진행 중인 타이머가 없어요")
    sec = int(sec)
    if not 0 <= sec <= 24 * 3600:
        raise ValueError("0분에서 24시간 사이로 입력해 주세요")
    s["accumulated"] = sec
    if pause:
        s["running"] = False
    if s.get("running"):
        s["resumed_at"] = time.time()
    write_json(p, s)
    return s


def session_view(pid):
    s = read_json(session_path(pid), None)
    if not s:
        return None
    return {"running": s.get("running", False), "elapsed": session_elapsed(s), "started_at": s.get("started_at")}


# ---------------------------------------------------------------- code runner
RUN_OUT_MAX = 4 << 20    # bytes per stream; an endless print loop would otherwise fill memory
RUN_SHOW = 20000         # characters of stdout sent back to the UI
# Linux/macOS: raise the stack like BOJ does (deep recursion); fall back to the hard limit (macOS caps it)
POSIX_STACK = 'ulimit -s 262144 2>/dev/null || ulimit -s "$(ulimit -H -s)" 2>/dev/null; exec "$@"'


def run_program(cmd, stdin, timeout, cwd, env):
    """Run with stdout/stderr going to files, killing the process on timeout or too much output."""
    if not WIN:
        cmd = ["sh", "-c", POSIX_STACK, "sh", *cmd]
    fin, fout, ferr = (Path(cwd) / n for n in ("in.txt", "out.txt", "err.txt"))
    fin.write_text(stdin or "", encoding="utf-8", newline="\n")
    flags = subprocess.CREATE_NO_WINDOW if WIN else 0
    with open(fin, "rb") as i, open(fout, "wb") as o, open(ferr, "wb") as e:
        t0 = time.perf_counter()
        p = subprocess.Popen(cmd, stdin=i, stdout=o, stderr=e, cwd=cwd, env=env, creationflags=flags)
        done, why = threading.Event(), []

        def watch():
            while not done.wait(0.02):
                if time.perf_counter() - t0 > timeout:
                    why.append("timeout")
                elif max(fout.stat().st_size, ferr.stat().st_size) > RUN_OUT_MAX:
                    why.append("overflow")
                else:
                    continue
                p.kill()
                return
        threading.Thread(target=watch, daemon=True).start()
        code = p.wait()
        ms = int((time.perf_counter() - t0) * 1000)
        done.set()

    def read(f):
        with open(f, "rb") as h:
            return h.read(RUN_OUT_MAX).decode("utf-8", "replace")
    return code, ms, (why[0] if why else None), read(fout), read(ferr)


def run_code(lang, code, stdin, timeout=5, expected=None):
    """Compile and run on stdin. stdout comes back whole (up to RUN_OUT_MAX); `same` compares it with expected."""
    if lang not in LANGS:
        return {"ok": False, "stage": "setup", "stderr": f"지원하지 않는 언어: {lang}"}
    # utf-8 everywhere: Windows would otherwise use its ANSI code page (cp949) for pipes
    io = {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace"}
    with tempfile.TemporaryDirectory(prefix="coach-run-", ignore_cleanup_errors=True) as tmp:
        tmp = Path(tmp)
        exe = str(tmp / ("a.exe" if WIN else "a.out"))
        # Windows gives a program a 1 MB stack; BOJ-style deep recursion needs more (POSIX: see POSIX_STACK)
        stack = ["-Wl,--stack,268435456"] if WIN else []
        env = None
        c, limit = None, 0
        try:
            if lang in ("cpp", "c"):
                tool = shutil.which(LANGS[lang]["tool"])
                if not tool:
                    return {"ok": False, "stage": "setup",
                            "stderr": f"{LANGS[lang]['tool']}를 찾을 수 없어요. 설치하고 PATH에 넣어 주세요."}
                src = tmp / f"main.{lang}"
                src.write_text(code, encoding="utf-8", newline="\n")
                std = ["-std=c++17"] if lang == "cpp" else ["-std=c11"]
                limit = 30
                c = subprocess.run([tool, "-O2", *std, "-o", exe, str(src), *([] if lang == "cpp" else ["-lm"]), *stack],
                                   timeout=limit, **io)
                cmd = [exe]
            elif lang == "java":
                if not shutil.which("javac"):
                    return {"ok": False, "stage": "setup", "stderr": "javac를 찾을 수 없어요. JDK를 설치하고 PATH에 넣어 주세요."}
                src = tmp / "Main.java"
                src.write_text(code, encoding="utf-8", newline="\n")
                limit = 60
                c = subprocess.run(["javac", "-encoding", "UTF-8", str(src)], timeout=limit, **io)
                cmd = ["java", "-Xss256m", "-Dfile.encoding=UTF-8", "-Dstdout.encoding=UTF-8",
                       "-Dstderr.encoding=UTF-8", "-cp", str(tmp), "Main"]
            else:
                src = tmp / "main.py"
                src.write_text(code, encoding="utf-8", newline="\n")
                cmd = [sys.executable, str(src)]
                env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        except subprocess.TimeoutExpired:
            return {"ok": False, "stage": "compile", "stderr": f"컴파일 시간 초과 ({limit}초)", "compile_timeout": True}
        if c is not None and c.returncode != 0:
            return {"ok": False, "stage": "compile", "stderr": c.stderr[-8000:]}
        rc, ms, why, out, err = run_program(cmd, stdin, timeout, tmp, env)
        if why == "timeout":
            return {"ok": False, "stage": "run", "stderr": f"시간 초과 ({timeout}초)", "timeout": True}
        if why == "overflow":
            return {"ok": False, "stage": "run", "overflow": True,
                    "stderr": f"출력이 너무 많아서 멈췄어요 ({RUN_OUT_MAX >> 20}MB 넘음). 무한 루프 안에서 출력하고 있지 않은지 보세요."}
        res = {"ok": rc == 0, "stage": "run", "exit": rc, "ms": ms, "stdout": out, "stderr": err[-8000:]}
        if expected is not None and expected.strip():
            res["same"] = norm_out(out) == norm_out(expected)
        return res


# ---------------------------------------------------------------- AI coach (claude -p, gemini, codex)
COACH_RULES = """너는 백준으로 기업 코딩테스트를 준비하는 학생의 1:1 코치다. 한국어로, 짧고 구체적으로 말한다.
학생 정보에 목표 기업이 있으면 그 기업 시험의 형식과 출제 경향을 우선한다. 확실히 모르는 기업별 사실은 지어내지 않는다. 목표 기업이 없으면 기업 코딩테스트 전반을 본다. 크게 두 갈래가 있다.
- 일반 기업(카카오, 네이버 등): 주로 프로그래머스처럼 solution 함수를 완성하는 방식. 여러 문제를 몇 시간 안에 풀고, 유형이 골고루 나오며 효율성(시간복잡도)도 본다.
- 삼성 SW 역량테스트: 3시간에 2문제, 표준 입출력. 격자 시뮬레이션/구현, BFS, 백트래킹 완전탐색이 중심이고 테스트케이스를 전부 맞혀야 인정된다. 긴 지문의 조건 누락과 처리 순서 실수가 주된 실패 원인이다.
연습과 추천은 백준 문제로만 한다. 문제 성격에 맞는 쪽 기준으로 평가하고, 두 쪽에 다 쓸모 있는 습관을 우선한다.
원칙:
- 칭찬은 근거가 있을 때만, 코드의 특정 부분을 짚어서.
- '고칠 점'은 실전 코테에서 점수/시간에 영향을 주는 것 위주 (시간복잡도, 엣지케이스, 실수 유발 패턴, 입출력 속도, 구현 구조).
- 코드 스타일 잔소리는 실전에 영향이 있을 때만.
- 긴 이론 설명보다 다음 문제에서 바로 쓸 수 있는 습관과 정석 틀 위주로 조언한다. 시험 일정이 잡혀 있으면 남은 기간에 맞춘다.
- 문제 번호와 제목은 확실히 아는 것만 추천한다. 모르면 추천하지 않는다.
학생의 이름 습관 (고칠 점으로 삼지 마라):
- 변수 이름은 학생이 문제에 맞게 고른다. 코드 안에서 일관되게 쓰였다면 어떤 이름이든 괜찮다. 이름이나 '정해 둔 규칙'을 지켰는지를 고칠 점으로 평가하지 마라.
- 참고: 가로·세로 크기가 다른 격자에서 행 좌표를 행 크기 N과 짝인 ny로, 열 좌표를 열 크기 M과 짝인 mx로 쓰는 학생이 있다 (`ny >= N || mx >= M`, `grid[ny][mx]`). 비교 상대를 글자로 맞추려는 의도이니 ny/nx로 바꾸라고 하지 마라. 정사각형처럼 크기가 하나뿐이면 이 이름을 쓸 이유가 없으니 `[x][y]` 같은 다른 이름도 정상이다.
- 이름 때문에 실제로 행과 열이 뒤바뀐 경우(배열 인덱스 순서와 경계 비교 상대가 어긋나서 틀리거나 틀릴 수 있는 경우)만 버그로 지적한다.
에디터 기본 틀 (학생이 쓴 코드가 아니다):
- 새 문제를 열면 에디터가 언어별 틀을 미리 채워 둔다. C++: `#include <bits/stdc++.h>`, `using namespace std;`, `int main()`, `ios::sync_with_stdio(false);`, `cin.tie(nullptr);`, `return 0;`. C: `#include <stdio.h>`, `int main(void)`, `return 0;`. Python: `import sys`, `input = sys.stdin.readline`. Java: `import java.io.*;`, `import java.util.*;`, `public class Main`, `main`의 `throws IOException`, `BufferedReader br = new BufferedReader(new InputStreamReader(System.in));`, `StringTokenizer st;`.
- 이 줄들은 칭찬하지도, 고칠 점으로 삼지도, 요약에서 언급하지도 마라. 학생이 직접 쓴 부분만 평가한다.
- 예외: 학생 코드가 틀과 충돌해 실제로 틀리거나 느려지는 경우만 지적한다 (예: sync_with_stdio(false) 뒤에 cin/cout과 scanf/printf를 섞어 씀, 출력이 많은데 endl로 매번 flush)."""


# Which CLI answers is a setting (settings.json "ai"). Each runs non-interactively with the prompt on
# stdin and the user's own login, without tools that could change files: the prompt holds everything.
AI_CLIS = {
    "claude": {"label": "Claude Code", "bin": "claude"},
    "gemini": {"label": "Gemini CLI", "bin": "gemini"},
    "codex": {"label": "Codex CLI", "bin": "codex"},
}
_tool_cache = {"at": 0, "ai": {}, "lang": {}}


def find_cli(key):
    name = AI_CLIS[key]["bin"]
    hit = shutil.which(name)
    if hit:
        return hit
    for p in (Path.home() / ".local" / "bin" / name, Path.home() / ".local" / "bin" / f"{name}.exe"):
        if p.is_file():
            return str(p)
    return None


def tools_found():
    """Which AI CLIs and compilers are installed (cached 30 s, since /api/state is polled)."""
    if time.time() - _tool_cache["at"] > 30:
        _tool_cache.update(ai={k: bool(find_cli(k)) for k in AI_CLIS},
                           lang={k: not v["tool"] or bool(shutil.which(v["tool"])) for k, v in LANGS.items()},
                           at=time.time())
    return _tool_cache


def ai_view():
    return {k: {"label": v["label"], "found": tools_found()["ai"][k]} for k, v in AI_CLIS.items()}


def lang_view():
    return {k: {**v, "found": tools_found()["lang"][k]} for k, v in LANGS.items()}


STREAMS = {}  # job key -> {text, at, cut}: answers being written right now, read by /api/stream (memory only)


def claude_stream(exe, prompt, timeout, live):
    """Run Claude Code with partial messages, keeping live["text"] at what it has written so far."""
    cmd = [exe, "-p", "--tools", "", "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
    p = subprocess.Popen(cmd, cwd=str(DATA), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, encoding="utf-8", errors="replace")
    err, late = [], []

    def feed():
        try:
            p.stdin.write(prompt)
            p.stdin.close()
        except OSError:
            pass

    def stop():
        late.append(1)
        p.kill()

    reader = threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)
    reader.start()
    threading.Thread(target=feed, daemon=True).start()
    timer = threading.Timer(timeout, stop)
    timer.start()
    parts, final, failed = [], None, False
    try:
        for line in p.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            if ev.get("type") == "stream_event":
                e = ev.get("event") or {}
                d = e.get("delta") or {}
                if e.get("type") == "content_block_delta" and d.get("type") == "text_delta":
                    parts.append(d.get("text") or "")
                    live["text"] = "".join(parts)
            elif ev.get("type") == "result":
                final, failed = ev.get("result"), bool(ev.get("is_error"))
        p.wait()
        reader.join(2)
    finally:
        timer.cancel()
        if p.poll() is None:
            p.kill()
    if late:
        raise subprocess.TimeoutExpired(cmd[:2], timeout)
    text = final if isinstance(final, str) and final.strip() else "".join(parts)
    if failed or p.returncode != 0 or not text.strip():
        msg = (text if failed else "") or "".join(err) or text or "Claude Code 실행 실패"
        raise RuntimeError(msg.strip()[-2000:])
    return text.strip()


def stream_view():
    out = {}
    for k, v in list(STREAMS.items()):
        t = v["text"]
        if v["cut"]:  # the recommendation JSON at the end is for the server, not the reader
            i = t.rfind("```json")
            t = t[:i] if i >= 0 else re.sub(r"\n`{1,3}(j(s(on?)?)?)?$", "", t)
        out[k] = {"text": t.rstrip(), "sec": int(time.time() - v["at"])}
    return out


def call_ai(prompt, timeout=420, stream=None, cut=False):
    """stream: a job key ("qa:<id>", ...) under which the answer shows in /api/stream while it is written
    (text arrives live only from Claude Code; the other CLIs show an empty entry until they finish).
    cut: hide the trailing JSON block from that live text."""
    if not stream:
        return run_ai(prompt, timeout, None)
    live = STREAMS[stream] = {"text": "", "at": time.time(), "cut": cut}
    try:
        return run_ai(prompt, timeout, live)
    finally:
        if STREAMS.get(stream) is live:
            del STREAMS[stream]


def run_ai(prompt, timeout, live):
    key = settings()["ai"]
    label = AI_CLIS[key]["label"]
    exe = find_cli(key)
    if not exe:
        raise RuntimeError(f"{label}를 찾을 수 없어요. 설치하고 로그인했는지 확인하거나, 설정에서 다른 AI를 고르세요.")
    io = {"input": prompt, "capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace",
          "timeout": timeout}
    if key == "claude" and live is not None:
        return claude_stream(exe, prompt, timeout, live)
    # Gemini and Codex are agents that look around their folder; an empty one keeps them on the prompt
    with tempfile.TemporaryDirectory(prefix="coach-ai-", ignore_cleanup_errors=True) as tmp:
        out = Path(tmp) / "answer.txt"
        if key == "claude":
            r = subprocess.run([exe, "-p", "--tools", "", "--output-format", "text"], cwd=str(DATA), **io)
        elif key == "gemini":
            # plan = read-only approval mode; without --skip-trust an unknown folder falls back to default mode
            r = subprocess.run([exe, "-o", "text", "--approval-mode", "plan", "--skip-trust"], cwd=tmp, **io)
        else:
            r = subprocess.run([exe, "exec", "--skip-git-repo-check", "--sandbox", "read-only", "--ephemeral",
                                "--color", "never", "-o", str(out), "-"], cwd=tmp, **io)
        text = r.stdout
        if key == "codex" and out.exists():
            text = out.read_text(encoding="utf-8", errors="replace")
    if r.returncode != 0 or not text.strip():
        raise RuntimeError((r.stderr or r.stdout or f"{label} 실행 실패").strip()[-2000:])
    return text.strip()


def history_lines(limit=25, exclude=None):
    rows = []
    for r in all_records():
        if exclude and r["id"] == int(exclude):
            continue
        if not r["attempts"]:
            continue
        last = r["attempts"][-1]
        rows.append((last.get("at", ""), f"- {r['id']} {r['title']} [{r.get('tier','')}/{r.get('topic','')}] "
                     f"결과={last['result']} 소요={last['elapsed_sec']//60}분 시도={len(r['attempts'])}회"
                     f"{hint_summary(r)}"
                     f"{' 다른풀이참고' if any(a.get('hint_used') for a in r['attempts']) else ''}"
                     f"{' 메모: ' + last['memo'][:80] if last.get('memo') else ''}"))
    rows.sort(reverse=True)
    return "\n".join(x[1] for x in rows[:limit]) or "(아직 없음)"


def plan_remaining():
    pl = plan()
    done = {r["id"] for r in all_records() if r.get("status") in ("done", "skipped")}
    return [q for q in pl["queue"] if q["id"] not in done]


REC_TAGS = ("impl sim bfs dfs backtrack brute dp greedy binary_search parametric_search two_pointer prefix_sum "
            "dijkstra shortest_path dsu toposort string parse sort deque stack queue ds pq hashset "
            "graph_traversal grid_graph flood_fill tree mst bitmask math combinatorics knapsack").split()
TIER_RE = re.compile(r"^[bsgpdr][1-5]$")
# plan groups the server creates on demand; SPARE_GROUP is an older name that still counts as optional
REC_GROUP, RETRY_GROUP, WEAK_GROUP, SPARE_GROUP = "맞춤 추천", "다시 풀기", "약점 보완", "예비 문제"
FIRST_GROUP = "첫 계획"
GROUP_NOTES = {
    REC_GROUP: "푼 결과에 따라 고른 문제예요. 같은 유형이 연달아 나오지 않게 몇 문제 뒤에 올라와요.",
    RETRY_GROUP: "막혔던 문제의 복습이에요. 먼저 비슷한 문제를, 그다음 원래 문제를 며칠 간격으로 풀어요. 날짜가 되면 올라와요.",
    WEAK_GROUP: "코치 총평에서 약점을 메우려고 고른 문제예요.",
    FIRST_GROUP: "유형마다 한 문제씩, 시작 난이도에 맞춰 골랐어요. 풀기 전에 어떤 방법으로 풀지 스스로 알아보는 연습이에요.",
}


def optional_groups(groups):
    """Groups solved only after the rest of the plan."""
    return {g["name"] for g in groups if g.get("optional") or g["name"] == SPARE_GROUP}


def parse_next(text):
    m = re.findall(r"```json\s*(\{.*?\})\s*```", text, re.S)
    if not m:
        return text, []
    try:
        data = json.loads(m[-1])
    except json.JSONDecodeError:
        return text, []
    body = text[: text.rfind("```json")].rstrip()
    nxt = []
    if not isinstance(data, dict):
        return body, []

    def items(v):
        return v if isinstance(v, list) else [v] if isinstance(v, dict) else []
    for kind, item in [("next", x) for x in items(data.get("next"))[:5]] + [("review", x) for x in items(data.get("review"))[:1]]:
        if not isinstance(item, dict):
            continue
        tags = item.get("tags") or []
        tags = re.split(r"[\s,]+", tags) if isinstance(tags, str) else tags if isinstance(tags, list) else []
        try:
            pid = int(item["id"]) if item.get("id") else None
        except (ValueError, TypeError):
            pid = None
        nxt.append({"id": pid, "title": str(item.get("title") or ""),
                    "tags": [str(t).strip().lower().lstrip("#") for t in tags if str(t).strip()],
                    "tier_min": str(item.get("tier_min") or "").lower(), "tier_max": str(item.get("tier_max") or "").lower(),
                    "tier": str(item.get("tier") or ""), "topic": str(item.get("topic") or ""),
                    "reason": str(item.get("reason") or ""), "kind": kind})
    return body, nxt


def norm_title(t):
    return re.sub(r"[\W_]+", "", (t or "").lower())


def titles_match(a, b):
    a, b = norm_title(a), norm_title(b)
    return bool(a and b) and (a == b or a in b or b in a)


def search_rec(it, names, exclude, handle):
    """AI가 준 조건(태그·티어)으로 solved.ac에서 안 푼 문제 중 가장 많이 풀린 것을 고른다."""
    tags = [t for t in it["tags"] if not t.startswith("-") and (not names or t in names)][:3]
    if not tags:
        return None, "추천 조건의 태그를 solved.ac에서 찾지 못했어요"
    tags += [t for t in it["tags"] if t.startswith("-") and (not names or t[1:] in names)]
    lo = it["tier_min"] if TIER_RE.match(it["tier_min"]) else "s3"
    hi = it["tier_max"] if TIER_RE.match(it["tier_max"]) else "g4"
    q = " ".join("-#" + t[1:] if t.startswith("-") else "#" + t for t in tags) + f" *{lo}..{hi} %ko" + (f" -s@{handle}" if handle else "")
    r = solvedac.get(DATA, "/api/v4/problems", {"q": q, "sort": "solved", "direction": "desc"})
    for p in r.get("problems", []):
        pid = int(p["problemId"])
        if pid in exclude:
            continue
        return {"id": pid, "title": solvedac.pick_title(p), "tier": solvedac.level_to_tier(p.get("level")),
                "level": p.get("level", 0),
                "tags": [names.get(t["key"], t["key"]) for t in p.get("tags", []) if not t.get("isMeta")],
                "topic": it["topic"], "reason": it["reason"], "source": "search", "query": q}, None
    return None, f"조건 '{q}'에 맞는 새 문제가 없어요"


def resolve_recs(items):
    """AI 추천을 solved.ac로 검증한다. 번호·제목이 맞으면 그대로, 아니면 조건 검색으로 바꾼다."""
    keys = solvedac.load_creds(DATA) is not None
    names = {}
    if keys:
        try:
            names = solvedac.tag_names(DATA)
        except solvedac.SolvedAcError:
            names = {}
    with LOCK:
        planned = {q["id"] for q in plan()["queue"]}
        recs = {r["id"]: r for r in all_records()}
    done = {pid for pid, r in recs.items() if r.get("status") in ("done", "skipped")} | solved_before_set()
    handle = settings()["handle"]
    out, notes, taken = [], [], set()
    for it in items:
        chosen, pid = None, it["id"]
        if pid and pid not in done and pid not in taken:
            if not keys:
                chosen = {**it, "source": "ai"}
            else:
                try:
                    info = solvedac.problem(DATA, pid, names)
                    lo, hi = it.get("level_range") or (0, 99)
                    if titles_match(it["title"], info["title"]) and not lo <= (info["level"] or 0) <= hi:
                        notes.append(f"{pid}번은 지금 단계와 난이도({info['tier']})가 맞지 않아 조건으로 다시 찾았어요.")
                    elif titles_match(it["title"], info["title"]):
                        chosen = {**it, **info, "id": pid, "source": "ai"}
                    else:
                        notes.append(f"{pid}번은 코치가 말한 제목({it['title'] or '없음'})과 실제 제목({info['title']})이 달라서 조건으로 다시 찾았어요.")
                except solvedac.SolvedAcError as e:
                    notes.append(f"{pid}번을 확인하지 못해 조건으로 다시 찾았어요 ({e}).")
        elif pid:
            notes.append(f"{pid}번은 이미 풀었거나 겹쳐서 조건으로 다시 찾았어요.")
        if chosen is None and keys and it["tags"]:
            try:
                chosen, why = search_rec(it, names, done | taken | planned, handle)
                if why:
                    notes.append(why)
            except solvedac.SolvedAcError as e:
                notes.append(f"solved.ac 검색에 실패했어요 ({e}).")
        if chosen:
            taken.add(chosen["id"])
            out.append(chosen)
    return out, notes


def add_to_plan(items, group, by="claude", front=False, extra=None):
    """items를 계획에 넣는다. front=True면 묶음과 문제를 맨 앞에 둬서 바로 다음 문제가 되게 한다.
    이미 계획에 있고 아직 안 푼 문제는 맨 앞으로 옮긴다."""
    with LOCK:
        pl = plan()
        cat = catalog()
        done = {r["id"] for r in all_records() if r.get("status") in ("done", "skipped")} | solved_before_set()
        added, new_items = [], []
        for it in items:
            pid = it["id"]
            if pid in done or pid in added:
                continue
            old = next((q for q in pl["queue"] if q["id"] == pid), None)
            if old and (not front or old.get("retry_stage") or old.get("retry_after")):
                continue   # a review keeps its place, date and stage
            if old:
                pl["queue"].remove(old)
            key = str(pid)
            cur = cat.get(key, {})
            if it.get("level") is not None and it.get("title"):
                cur.update({"title": it["title"], "tier": it.get("tier", ""), "level": it["level"],
                            "tags": it.get("tags", []), "synced_at": now_iso()})
            else:
                cur.setdefault("title", it.get("title") or f"{key}번")
                if it.get("tier") and not cur.get("tier"):
                    cur["tier"] = it["tier"]
            if it.get("topic"):
                cur["topic"] = it["topic"]
            if it.get("track") in TRACK:
                cur["track"] = it["track"]
            cur.setdefault("topic", "")
            cat[key] = cur
            new_items.append({"id": pid, "group": group, "reason": it.get("reason", ""), "added_by": by,
                              "added_at": now_iso(), "source": it.get("source", by),
                              **({"why": it["why"]} if it.get("why") else {}), **(extra or {})})
            added.append(pid)
        if added:
            gnames = [g["name"] for g in pl["groups"]]
            if group in gnames:
                g = pl["groups"].pop(gnames.index(group))
            else:
                g = {"name": group, "note": GROUP_NOTES.get(group, "")}
            if front:
                pl["groups"].insert(0, g)
                pl["queue"] = new_items + pl["queue"]
            else:
                pl["groups"].append(g)
                pl["queue"] += new_items
        write_json(DATA / "problems.json", cat)
        write_json(DATA / "plan.json", pl)
    if added:
        start_sync(with_user=False)
    return added


# ---------------------------------------------------------------- difficulty ladder
# Rules come from a literature review (2026-12-06, see CLAUDE.md): interleave topics, keep ~85% solvable,
# space re-solving, share one global level across topics while each topic has few data points.
# After a final verdict the server decides the direction (ladder_step); the coach picks the problem in the
# feedback (pick_next); next_pick orders what to solve so the same track does not come twice in a row.
TRACKS = [  # key, name, solved.ac tag keys (list order = classification priority), offset from the global level, exam weight
    ("graph", "최단경로·분리집합·위상정렬", ("dijkstra", "floyd_warshall", "dsu", "toposort"), 1, 0.4),
    ("dp", "DP", ("dp",), -1, 0.6),
    ("bsearch", "이분탐색", ("binary_search", "parametric_search"), -1, 0.4),
    ("twoptr", "투포인터·누적합", ("two_pointer", "prefix_sum"), -1, 0.6),
    ("sim", "구현·시뮬레이션", ("sim",), 1, 1.0),
    ("backtrack", "완전탐색·백트래킹", ("backtrack", "brute"), 0, 1.0),
    ("bfs_dfs", "BFS·DFS", ("bfs", "dfs", "graph_traversal"), 0, 1.0),
    ("greedy", "그리디", ("greedy",), -1, 0.6),
    ("string", "문자열", ("string", "parse"), -2, 0.4),
    ("ds", "정렬·해시·자료구조", ("sort", "hashset", "set", "stack", "queue", "deque", "pq"), -2, 0.6),
]
TRACK = {k: {"key": k, "name": n, "tags": t, "offset": o, "freq": f} for k, n, t, o, f in TRACKS}
GLOBAL_START = 9                       # S2: where an untouched track starts (plus its offset) unless settings say otherwise
LEVEL_MIN, LEVEL_MAX = 5, 18           # B1 .. P3
START_MAX, START_DEFAULT = 13, 6       # 시작하기 offers B1 .. G3 and suggests S5 without a solved.ac tier
UP_STREAK = 2                          # easy solves in a row needed to move up, once a track has settled
PENDING_REC_CAP = 2                    # no new recommendation while this many are still unsolved
REC_WAIT = {"up": 2, "same": 2, "down": 0}   # other problems to finish before a recommendation comes up
RETRY_MAX_STAGE = 3                    # 1 = a similar problem, 2.. = the original again
BALANCE_WINDOW, BALANCE_CAP = 6, 2     # next problem: a track already in 2 of the last 6 solved problems waits
SUBTYPE_TAGS = {"bfs_dfs": ("grid_graph", "flood_fill"), "backtrack": ("grid_graph",)}   # a review avoids these when the original lacks them
REVIEW_RANGE = (-1, 1)                 # levels around the original allowed for a review problem the coach picks
PICK_RANGE = {"up": (0, 1), "same": (-1, 1), "down": (-1, 0)}   # allowed levels around the new level
OUTCOME_KO = {"easy": "목표 시간 안에 힌트 없이 맞힘", "ok": "맞힘", "struggle": "막히면서 맞힘", "fail": "포기"}
SHOWN_REASON = {  # shown before solving, so they must not give the technique away
    "up": "잘 풀어서 난이도를 한 단계 올린 문제예요.",
    "same": "지난번에 막힌 부분을 다시 연습하는 문제예요.",
    "down": "조금 쉬운 문제로 다시 다져요.",
    "rotation": "한동안 안 푼 유형의 문제예요.",
    "weak": "전체 리뷰에서 보완하기로 한 부분을 연습하는 문제예요.",
    "first": "처음 실력을 보는 문제예요. 어떤 방법으로 풀지부터 스스로 정해 보세요.",
}


def obj(word):
    """word + 을/를 (Latin endings like DP, BFS·DFS read without a final consonant)."""
    c = word[-1]
    return word + ("을" if "가" <= c <= "힣" and (ord(c) - 0xAC00) % 28 else "를")


def start_level():
    """The global level before any round: settings "start_level" (chosen in 시작하기), else GLOBAL_START."""
    try:
        return clamp_level(float(settings().get("start_level", GLOBAL_START)))
    except (TypeError, ValueError):
        return GLOBAL_START


def shown_tier(g, evs, st):
    """The student's level as shown ("지금 수준"): the mean level of the practised tracks. The ladder's global level `g`
    only seeds untouched tracks; every track move shifts it, so after months of practice it sat at the cap (P3) while
    every track was G5..G2. Before any round it is the start level, and "" while that is only a default (no start
    level chosen in 시작하기)."""
    played = [s["level"] for s in st.values() if s["rounds"]]
    if played:
        return level_tier(sum(played) / len(played))
    return level_tier(g) if evs or settings().get("start_level") is not None else ""


def clamp_level(lv):
    return max(LEVEL_MIN, min(LEVEL_MAX, int(lv + 0.5)))


def level_tier(lv):
    return solvedac.level_to_tier(clamp_level(lv))


def tier_to_level(tier):
    t = (tier or "").upper().lstrip("~")
    if len(t) == 2 and t[0] in solvedac.TIER_LETTERS and t[1] in "12345":
        return solvedac.TIER_LETTERS.index(t[0]) * 5 + 6 - int(t[1])
    return 0


def tag_keys(names_ko):
    """Catalog tags are Korean names; map them back to solved.ac keys."""
    names = read_json(DATA / "cache" / "tags.json", {}).get("names", {})
    inv = {v: k for k, v in names.items()}
    return {inv.get(t, t) for t in names_ko or []}


def classify_track(keys):
    for k, _, tags, _, _ in TRACKS:
        if set(keys) & set(tags):
            return k
    return "sim" if "impl" in keys else None


def problem_track(pid, info=None):
    info = info if info is not None else catalog().get(str(int(pid)), {})
    t = info.get("track")
    return t if t in TRACK else classify_track(tag_keys(info.get("tags")))


def rounds(r):
    """One entry per final verdict: how that round went."""
    out, start = [], 0
    for i, a in enumerate(r["attempts"]):
        if a["result"] not in FINAL_RESULTS:
            continue
        k, part = len(out), r["attempts"][start:i + 1]
        lv = max([h["level"] for h in r.get("hints") or [] if h.get("round", 0) == k] + [a.get("hints") or 0])
        out.append({"round": k, "result": a["result"], "elapsed_sec": a["elapsed_sec"], "at": a.get("at", ""),
                    "hint_level": lv, "peeked": any(x.get("hint_used") for x in part), "tries": len(part)})
        start = i + 1
    return out


def outcome(rd, target_min):
    if rd["result"] == "GIVEUP":
        return "fail"
    if rd["hint_level"] >= 2 or rd["peeked"] or rd["elapsed_sec"] > target_min * 60:
        return "struggle"
    return "easy" if rd["hint_level"] == 0 else "ok"


def needs_retry(rd):
    return rd["result"] == "GIVEUP" or rd["hint_level"] >= 3 or rd["peeked"]


def ladder_events(recs=None, cat=None):
    cat, ev = cat if cat is not None else catalog(), []
    for r in recs if recs is not None else all_records():
        info = cat.get(str(r["id"]), {})
        track = problem_track(r["id"], info)
        if not track:
            continue
        tier = info.get("tier") or r.get("tier") or ""
        plevel = info.get("level") or tier_to_level(tier)
        tmin = target_minutes(tier)
        for rd in rounds(r):
            ev.append({**rd, "id": r["id"], "track": track, "plevel": plevel, "target_min": tmin,
                       "outcome": outcome(rd, tmin)})
    ev.sort(key=lambda e: e["at"])
    return ev


def compute_ladder(events):
    """Replays events in time order, annotating each with before/after/need. Returns ({track: state}, global level).
    An untouched track starts at the global level plus its offset. Until a track's first reversal it moves fast
    (one easy solve: +1, a give-up: -2); after that two easy solves in a row: +1, a give-up: -1.
    Only easy solves on problems at or above the level count; ok/struggle break the streak.
    Every move of a track also moves the global level by half a step."""
    g = float(start_level())
    st = {k: {"level": None, "streak": 0, "rounds": 0, "last_at": "", "dir": 0, "settled": False, "last": None}
          for k in TRACK}
    for e in events:
        s = st[e["track"]]
        if s["level"] is None:
            s["level"] = clamp_level(g + TRACK[e["track"]]["offset"])
        need = UP_STREAK if s["settled"] else 1
        e["before"], e["need"] = s["level"], need
        move = 0
        if e["outcome"] == "fail":
            move, s["streak"] = (-1 if s["settled"] else -2), 0
        elif e["outcome"] == "easy":
            if e["plevel"] >= s["level"]:
                s["streak"] += 1
                if s["streak"] >= need:
                    move, s["streak"] = 1, 0
        else:
            s["streak"] = 0
        if move:
            if s["dir"] and (move > 0) != (s["dir"] > 0):
                s["settled"] = True
            s["dir"] = move
            s["level"] = clamp_level(s["level"] + move)
            g = min(LEVEL_MAX, max(LEVEL_MIN, g + (0.5 if move > 0 else -0.5)))
        e["after"], e["streak"] = s["level"], s["streak"]
        s["rounds"] += 1
        s["last_at"], s["last"] = e["at"], e["outcome"]
    for k, s in st.items():
        if s["level"] is None:
            s["level"] = clamp_level(g + TRACK[k]["offset"])
    return st, g


def ladder_view(st=None, g=None):
    if st is None:
        st, g = compute_ladder(ladder_events())
    return [{"track": k, "name": TRACK[k]["name"], "level": s["level"], "tier": level_tier(s["level"]),
             "streak": s["streak"], "rounds": s["rounds"], "last_at": s["last_at"], "settled": s["settled"]}
            for k, s in st.items()]


def ladder_lines():
    st, g = compute_ladder(ladder_events())
    out = [f"- 전체 기준 단계: {level_tier(g)} (아직 안 푼 유형은 여기서 시작)"]
    out += [f"- {x['name']} ({'/'.join(TRACK[x['track']]['tags'])}): 지금 단계 {x['tier']}, 푼 횟수 {x['rounds']}"
            + (f", 연속 쉬움 {x['streak']}" if x["streak"] else "") for x in ladder_view(st, g)]
    return "\n".join(out)


def decide(e):
    if e["outcome"] == "fail":
        return "down"
    if e["outcome"] == "struggle":
        return "same"
    if e["outcome"] == "easy" and e["after"] > e["before"]:
        return "up"
    return None


def struggle_why(e):
    why = []
    if e["hint_level"] >= 2:
        why.append(f"힌트 {e['hint_level']}단계")
    if e["peeked"]:
        why.append("다른 풀이 참고")
    if e["elapsed_sec"] > e["target_min"] * 60:
        why.append(f"목표 {e['target_min']}분 넘김")
    return ", ".join(why)


def step_reason(e, action):
    name, before, tier = TRACK[e["track"]]["name"], level_tier(e["before"]), level_tier(e["after"])
    if action == "up":
        times = f" {e['need']}번 연속" if e["need"] > 1 else ""
        return f"{obj(name)} 목표 시간 안에 힌트 없이{times} 맞혀서 {before}에서 {tier}로 올렸어요."
    if action == "same":
        return f"{name}에서 막혀서({struggle_why(e)}) 같은 {tier} 단계에서 한 문제 더 풀어요."
    if action == "down":
        return f"{name} 문제를 포기해서 {before}에서 {tier}로 낮췄어요."
    if e["outcome"] == "easy" and e["after"] == e["before"] and e["streak"]:
        return f"{obj(name)} 힌트 없이 맞혔어요. 한 번 더 이러면 {level_tier(e['after'] + 1)}로 올라가요. 계획대로 이어 가요."
    return f"{obj(name)} 맞혔어요. 단계는 {tier} 그대로, 계획대로 이어 가요."


def retry_gap():
    """Days until a re-solve: about 20% of the time left before the exam (2–10 days), 7 without an exam."""
    d = exam_days(settings())
    return 7 if d is None else max(2, min(10, round(0.2 * d)))


def md(date_str):
    return f"{int(date_str[5:7])}월 {int(date_str[8:10])}일"


def waiting(q, today=None):
    return bool(q.get("retry_after")) and q["retry_after"] > (today or datetime.now().strftime("%Y-%m-%d"))


def pending_items(pl, groups=None):
    """Unsolved, not waiting for a retry date, outside optional groups."""
    recs = all_records()
    st = {r["id"]: r.get("status", "todo") for r in recs}
    before = solved_before_set() - {r["id"] for r in recs if r.get("attempts")}
    opt = optional_groups(pl["groups"])
    return [q for q in pl["queue"] if st.get(q["id"], "todo") == "todo" and q["id"] not in before
            and q["group"] not in opt and not waiting(q) and (groups is None or q["group"] in groups)]


def find_problem(track, level, like=None, exclude=None):
    """Most-solved unsolved Korean problem in the track at this level (then ±1), preferring the tags of `like`."""
    names = solvedac.tag_names(DATA)
    tags = TRACK[track]["tags"]
    sets = []
    if like:
        # closest first: the original's own tags (track tags first) without the subtypes it doesn't have,
        # then one track tag with that same filter, then the bare track tag
        keys = tag_keys(catalog().get(str(int(like)), {}).get("tags"))
        mine = [t for t in tags if t in keys]
        if mine:
            sub = SUBTYPE_TAGS.get(track, ())
            has = [t for t in sub if t in keys]
            lacks = ["-" + t for t in sub if t not in keys]
            extra = [t for t in REC_TAGS if t in keys and t not in mine and t not in sub]
            sets.append((mine[:1] + has + mine[1:] + extra)[:3] + lacks)
            sets.append(mine[:1] + has[:1] + lacks)
            if "grid_graph" in keys and track == "sim":
                sets.append(mine[:1] + ["grid_graph"])
    if [tags[0]] not in sets:
        sets.append([tags[0]])
    sets = [x for i, x in enumerate(sets) if x not in sets[:i]]
    exclude, handle = taken_ids() if exclude is None else exclude, settings()["handle"]
    for lo, hi in ((level, level), (level - 1, level + 1)):
        for ts in sets:
            it = {"tags": ts, "tier_min": level_tier(lo).lower(), "tier_max": level_tier(hi).lower(),
                  "topic": TRACK[track]["name"], "reason": ""}
            item, _ = search_rec(it, names, exclude, handle)
            if item:
                return {**item, "track": track}
    return None


def put_retry(entry):
    """Insert or move a queue entry into the retry group (created at the front when missing)."""
    with LOCK:
        pl = plan()
        old = next((x for x in pl["queue"] if x["id"] == entry["id"]), None)
        if old:
            pl["queue"].remove(old)
            entry = {**old, **entry}
        entry["group"] = RETRY_GROUP
        if RETRY_GROUP not in [g["name"] for g in pl["groups"]]:
            pl["groups"].insert(0, {"name": RETRY_GROUP, "note": GROUP_NOTES[RETRY_GROUP]})
        idx = max([i + 1 for i, x in enumerate(pl["queue"]) if x["group"] == RETRY_GROUP], default=0)
        pl["queue"].insert(idx, entry)
        write_json(DATA / "plan.json", pl)


def retry_due(at_iso):
    return (datetime.fromisoformat(at_iso) + timedelta(days=retry_gap())).strftime("%Y-%m-%d")


def schedule_original(pid, at_iso, stage, why):
    """Bring the original problem back on a later date (stage 2 and on)."""
    due = retry_due(at_iso)
    put_retry({"id": pid, "retry_after": due, "retry_stage": stage,
               "reason": f"예전에 막혔던 문제예요. {md(due)}부터 혼자 다시 풀어요.", "why": why})
    return due


def review_resolved(orig, evs, cat, skip=()):
    """The round that made the review of `orig` unnecessary, or None: after the original's last hard stop
    (give-up, hint 3, peeking), an easy solve of another problem in the same track at most one level below it,
    with no new hard stop in that track since."""
    info = cat.get(str(orig), {})
    track = problem_track(orig, info)
    mine = [e for e in evs if e["id"] == orig]
    if not track or not mine:
        return None
    since = ([e for e in mine if needs_retry(e)] or mine)[-1]["at"]
    lv = info.get("level") or tier_to_level(info.get("tier"))
    other = [e for e in evs if e["id"] != orig and e["id"] not in skip and e["track"] == track and e["at"] > since]
    easy = [e for e in other if e["outcome"] == "easy" and e["plevel"] >= lv - 1]
    if not easy or any(needs_retry(e) for e in other if e["at"] > easy[-1]["at"]):
        return None
    tags = set(info.get("tags") or [])   # name the most similar of those solves
    return max(reversed(easy), key=lambda e: len(tags & set(cat.get(str(e["id"]), {}).get("tags") or [])))


def cancel_resolved_reviews():
    """Drop reviews the student no longer needs (review_resolved): an untouched similar problem (stage 1) leaves
    the plan, an original waiting to come back (stage 2+) stays done. The reason goes under the original's feedback."""
    pl = plan()
    if not any(q.get("retry_stage") for q in pl["queue"]):
        return
    evs, cat, sessions = ladder_events(), catalog(), all_sessions()
    with LOCK:
        pl = plan()
        cancelled = []
        for q in list(pl["queue"]):
            stage = q.get("retry_stage")
            if not stage or str(q["id"]) in sessions:
                continue
            r = record(q["id"])
            if stage == 1:
                if r and (r.get("attempts") or r.get("status", "todo") != "todo"):
                    continue
                orig = q.get("retry_of")
            else:
                reopened = r and r.get("status") == "todo" and r["attempts"] and r["attempts"][-1]["result"] in FINAL_RESULTS
                if not (q.get("retry_after") or reopened):
                    continue
                orig = q["id"]
            # solving the review's own similar problem easily is the plan working (stage 2 comes next), not a
            # reason to cancel it
            mine = {x["id"] for x in pl["queue"] if x.get("retry_of") == orig}
            e = orig and review_resolved(orig, evs, cat, mine)
            if not e:
                continue
            if stage == 1:
                pl["queue"].remove(q)
            else:
                for k in ("retry_after", "retry_stage"):
                    q.pop(k, None)
                q["reason"] = ""
                if reopened:
                    r["status"] = "done"
                    save_record(q["id"], r)
            cancelled.append((orig, q, e))
        if not cancelled:
            return
        write_json(DATA / "plan.json", pl)
        for orig, q, e in cancelled:
            r = record(orig)
            if not r:
                continue
            title = cat.get(str(e["id"]), {}).get("title", "")
            r["review_cancelled"] = {"at": now_iso(), "by": e["id"], "review": q["id"] if q["id"] != orig else None}
            save_record(orig, r)
            r["review_cancelled"]["note"] = cancel_note(r["review_cancelled"], orig, title)
            save_record(orig, r)
            fb = rec_dir(orig) / "feedback.md"
            if fb.exists() and r.get("feedback_status") != "running":   # a running feedback adds it (step_note)
                with fb.open("a", encoding="utf-8", newline="\n") as f:
                    f.write("\n\n" + r["review_cancelled"]["note"])


def cancel_note(c, orig, title):
    what = f"비슷한 문제 {c['review']}번으로 하려던 복습" if c.get("review") else "이 문제를 다시 푸는 복습"
    who = obj(f"{c['by']} {title}".strip())
    return f"> 복습 취소 ({md(c['at'][:10])}): 그 뒤 {who} 힌트 없이 목표 시간 안에 풀어서, {what}은 하지 않아요."


def apply_due_retries():
    """A retry whose day has come becomes solvable: a done original starts a new round (like /api/retry).
    Reviews made unnecessary by later solves are dropped first."""
    cancel_resolved_reviews()
    today = datetime.now().strftime("%Y-%m-%d")
    with LOCK:
        pl = plan()
        due = [q for q in pl["queue"] if q.get("retry_after") and q["retry_after"] <= today]
        for q in due:
            r = record(q["id"])
            if r and r.get("status") == "done":
                r["status"] = "todo"
                save_record(q["id"], r)
            del q["retry_after"]
        if due:
            write_json(DATA / "plan.json", pl)


def track_score(k, s, g, now):
    """Which track to continue when the plan is empty: exam weight, weakness, time since last practice."""
    expected = g + TRACK[k]["offset"]
    rel = min(1.0, max(0.0, 0.5 + (s["level"] - expected) / 4))
    days = (now - datetime.fromisoformat(s["last_at"])).total_seconds() / 86400 if s["last_at"] else 99
    return 0.4 * TRACK[k]["freq"] + 0.4 * (1 - rel) + 0.2 * min(days / 5, 1)


def rotation_pick(st, g, last_track=None):
    now = datetime.now()
    order = sorted((k for k in TRACK if k != last_track), key=lambda k: -track_score(k, st[k], g, now))
    for k in order[:3]:
        item = find_problem(k, st[k]["level"])
        if item:
            item["reason"] = SHOWN_REASON["rotation"]
            item["why"] = f"계획이 비어서, 출제 비중과 약한 정도와 쉰 기간으로 고른 {obj(TRACK[k]['name'])} 지금 단계({level_tier(st[k]['level'])})로 이어 가요."
            return item
    return None


def end_review(pid):
    """The original's review is over: a later give-up starts again from a similar problem (stage 1)."""
    with LOCK:
        pl = plan()
        q = next((x for x in pl["queue"] if x["id"] == pid), None)
        if q and not q.get("retry_after") and q.pop("retry_stage", None) is not None:
            write_json(DATA / "plan.json", pl)


def set_step(pid, step):
    with LOCK:
        r = record(pid)
        r["next_step"] = step
        save_record(pid, r)


def ladder_step(pid, rnd):
    """Right after a final verdict (no network): replay the ladder, decide the direction, plan the review.
    The problems themselves are picked later in the feedback (pick_next)."""
    pid = int(pid)
    step = {"round": rnd, "status": "done", "at": now_iso(), "added": [], "notes": []}
    try:
        evs = ladder_events()
        compute_ladder(evs)
        e = next((x for x in evs if x["id"] == pid and x["round"] == rnd), None)
        if e is None:
            raise RuntimeError("이 문제의 유형을 알 수 없어서 단계를 정하지 못했어요")
        action = decide(e)
        lv = e["after"]
        lo, hi = PICK_RANGE.get(action, (0, 0))
        step.update({"track": e["track"], "track_name": TRACK[e["track"]]["name"], "outcome": e["outcome"],
                     "before": level_tier(e["before"]), "after": level_tier(lv), "level": lv,
                     "range": [clamp_level(lv + lo), clamp_level(lv + hi)], "action": action,
                     "reason": step_reason(e, action), "pick": "none"})
        q = next((x for x in plan()["queue"] if x["id"] == pid), None) or {}
        if q.get("retry_of") and rnd == 0:
            # the similar problem is done: the original comes back next
            orig = q["retry_of"]
            step["retry_of"] = orig
            step["original_after"] = schedule_original(orig, e["at"], 2, f"{pid}번 복습 문제 다음 단계로, 원래 문제를 혼자 다시 풀어요.")
        elif needs_retry(e):
            stage = q.get("retry_stage", 0)
            if stage == 0:
                step["review"] = {"due": retry_due(e["at"]), "level": e["plevel"] or lv, "status": "pending"}
            elif stage < RETRY_MAX_STAGE:
                step["retry_after"] = schedule_original(pid, e["at"], stage + 1, "다시 풀어도 막혀서 같은 간격으로 한 번 더 풀어요.")
        elif q.get("retry_stage", 0) >= 2:
            end_review(pid)
        if action:
            if len(pending_items(plan(), {REC_GROUP, WEAK_GROUP})) >= PENDING_REC_CAP:
                step["pick"] = "skipped"
                step["notes"].append(f"아직 안 푼 추천이 {PENDING_REC_CAP}개 이상이라 새 문제는 넣지 않았어요.")
            else:
                step["pick"] = "pending"
    except Exception as ex:  # noqa: BLE001
        step.update({"status": "error", "error": str(ex), "pick": "none"})
    set_step(pid, step)
    return step


def taken_ids():
    """Problems a new pick may not be: planned, tried or skipped here, or solved before on BOJ."""
    with LOCK:
        planned = {q["id"] for q in plan()["queue"]}
        tried = {r["id"] for r in all_records() if r.get("attempts") or r.get("status") == "skipped"}
    return planned | tried | solved_before_set()


def verify_pick(it, track, lo, hi, names):
    """The coach's id, if it is real, in [lo, hi], in the track, and new. Returns (item, note)."""
    pid, name = it["id"], TRACK[track]["name"]
    if pid in taken_ids():
        return None, f"코치가 고른 {pid}번은 이미 풀었거나 계획에 있어서 조건으로 다시 찾았어요."
    info = solvedac.problem(DATA, pid, names)
    if not titles_match(it["title"], info["title"]):
        return None, f"코치가 고른 {pid}번의 제목({it['title'] or '없음'})이 실제({info['title']})와 달라서 조건으로 다시 찾았어요."
    if not lo <= (info["level"] or 0) <= hi:
        return None, f"코치가 고른 {pid}번 {info['title']}의 난이도({info['tier'] or '미분류'})가 지금 단계 범위({level_tier(lo)}~{level_tier(hi)})를 벗어나서 조건으로 다시 찾았어요."
    if not tag_keys(info["tags"]) & set(TRACK[track]["tags"]):
        return None, f"코치가 고른 {pid}번 {info['title']}에는 {name} 태그가 없어서 조건으로 다시 찾았어요."
    return {**it, **info, "id": pid, "source": "ai", "track": track, "topic": name}, None


def pick_checked(pid, it, track, lo, hi, level, names, notes):
    """A problem for `track` within levels [lo, hi]: the coach's pick `it` if verify_pick passes it, else a
    solved.ac search with the coach's tags, else find_problem near `level` like problem `pid`. Why the coach's
    pick was dropped goes into `notes`. Returns the item or None; solved.ac errors after the check propagate."""
    if it and it["id"]:
        try:
            chosen, why = verify_pick(it, track, lo, hi, names)
        except solvedac.SolvedAcError as e:
            chosen, why = None, f"코치가 고른 {it['id']}번을 확인하지 못해서 조건으로 다시 찾았어요 ({e})."
        if chosen:
            return chosen
        notes.append(why)
    if it and set(it["tags"]) & set(TRACK[track]["tags"]):
        q = {"tags": [t for t in it["tags"] if t in REC_TAGS][:3], "tier_min": level_tier(lo).lower(),
             "tier_max": level_tier(hi).lower(), "topic": TRACK[track]["name"], "reason": ""}
        found, why = search_rec(q, names, taken_ids(), settings()["handle"])
        if found:
            return {**found, "track": track}
        notes.append(why)
    return find_problem(track, level, like=pid)


def pick_review(pid, step, rv, items):
    """The similar problem for a review: same track, within REVIEW_RANGE of the original's level, new.
    Returns (item, notes)."""
    lo, hi = (clamp_level(rv["level"] + d) for d in REVIEW_RANGE)
    notes = []
    item = pick_checked(pid, items[0] if items else None, step["track"], lo, hi, rv["level"],
                        solvedac.tag_names(DATA), notes)
    return item, [f"복습 문제: {n}" for n in notes]


def pick_next(pid, items):
    """After the feedback: queue the coach's pick (checked) or a search result, the review problem, and refill
    an empty plan."""
    pid = int(pid)
    step = dict(record(pid).get("next_step") or {})
    keys = solvedac.load_creds(DATA) is not None
    nexts = [x for x in items if x.get("kind", "next") == "next"]
    if step.get("pick") == "pending":
        chosen, notes = None, []
        it = nexts[0] if nexts else None
        if not keys:
            notes.append("solved.ac 키가 없어서 새 문제를 찾지 못했어요.")
        else:
            names = solvedac.tag_names(DATA)
            try:
                chosen = pick_checked(pid, it, step["track"], *step["range"], step["level"], names, notes)
                if not chosen:
                    notes.append(f"{step['track_name']} {step['after']} 근처에서 안 푼 문제를 찾지 못했어요.")
            except solvedac.SolvedAcError as e:
                notes.append(f"solved.ac 오류로 새 문제를 찾지 못했어요 ({e}).")
        if chosen:
            chosen["reason"] = SHOWN_REASON[step["action"]]
            chosen["why"] = (it or {}).get("reason") or step["reason"]
            wait = REC_WAIT[step["action"]]
            if add_to_plan([chosen], group=REC_GROUP, by="ladder", front=True, extra={"wait": wait} if wait else None):
                step["added"].append({"id": chosen["id"], "title": chosen["title"], "tier": chosen.get("tier", ""),
                                      "by": "coach" if chosen.get("source") == "ai" else "search", "wait": wait})
        step["notes"] = step.get("notes", []) + notes
        step["pick"] = "done"
        set_step(pid, step)   # saved now, so a later failure can't make a re-request pick again
    rv = step.get("review")
    if rv and rv.get("status") == "pending":
        try:
            item, rnotes = pick_review(pid, step, rv, [x for x in items if x.get("kind") == "review"]) if keys else (None, [])
        except solvedac.SolvedAcError as e:
            item, rnotes = None, [f"solved.ac 오류로 복습 문제를 찾지 못했어요 ({e})."]
        step["notes"] = step.get("notes", []) + rnotes
        if item:
            info = problem_info(pid)
            add_to_plan([{**item, "reason": "", "why": ""}], group=RETRY_GROUP, by="ladder", front=True)
            put_retry({"id": item["id"], "retry_after": rv["due"], "retry_of": pid, "retry_stage": 1,
                       "reason": f"복습 문제예요. {md(rv['due'])}부터 풀어요.",
                       "why": f"{pid}번 {info['title']}에서 막힌 것과 같은 유형, 비슷한 난이도의 새 문제예요. "
                              + (f"{item['reason'].rstrip('.')}. " if item.get("reason") else "")
                              + "이걸 풀고 나면 원래 문제를 다시 풀어요."})
            rv.update({"status": "done", "id": item["id"], "title": item["title"], "tier": item["tier"],
                       "by": "coach" if item.get("source") == "ai" else "search"})
        else:
            rv["status"] = "error"
            step["notes"] = step.get("notes", []) + ["복습용 비슷한 문제를 찾지 못했어요."]
            step["retry_after"] = schedule_original(pid, step["at"], 2, "비슷한 문제를 못 찾아서 원래 문제를 다시 풀어요.")
    if keys and not pending_items(plan()):
        st, g = compute_ladder(ladder_events())
        try:
            item = rotation_pick(st, g, step.get("track"))
        except solvedac.SolvedAcError as e:
            item = None
            step["notes"] = step.get("notes", []) + [f"solved.ac 오류로 계획을 채우지 못했어요 ({e})."]
        if item and add_to_plan([item], group=REC_GROUP, by="ladder", front=False):
            step.setdefault("added", []).append({"id": item["id"], "title": item["title"], "tier": item["tier"],
                                                 "by": "search", "rotation": True})
    if step:
        set_step(pid, step)


def refill_plan():
    """POST /api/plan/refill: when nothing is left to solve, queue one problem by rotation."""
    if solvedac.load_creds(DATA) is None:
        raise ValueError("설정에서 solved.ac 앱 키를 먼저 넣어 주세요")
    apply_due_retries()
    if pending_items(plan()):
        return {"ok": True, "added": []}
    evs = ladder_events()
    st, g = compute_ladder(evs)
    item = rotation_pick(st, g, evs[-1]["track"] if evs else None)
    added = add_to_plan([item], group=REC_GROUP, by="ladder") if item else []
    return {"ok": True, "added": added, "reason": item["why"] if item else "새 문제를 찾지 못했어요"}


def next_pick(queue, groups, active, events, cat=None):
    """The problem to solve next: the running one, else the first todo by group order (optional groups last)
    that keeps topics interleaved: not the track just solved, unless that track is new or was just given up
    (a block of at most two), not a track already in BALANCE_CAP of the last BALANCE_WINDOW problems (so reviews
    and recommendations of the usual tracks can't starve the rest of the plan), and not a recommendation still
    waiting for other problems to be solved first. If the balance rule leaves nothing, it is dropped.
    A problem of a track with no finished round yet goes before all of these, whatever its group, so that
    recommendations and reviews of the practised tracks can't delay a track's first problem."""
    if active:
        return active["id"]
    doing = next((x for x in queue if x["status"] == "doing"), None)
    if doing:
        return doing["id"]
    opt = optional_groups(groups)
    order = {g["name"]: i for i, g in enumerate(groups)}
    cands = sorted((x for x in queue if x["status"] == "todo" and not x["solved_before"] and not waiting(x)),
                   key=lambda x: (x["group"] in opt, order.get(x["group"], len(order))))
    if not cands:
        return None
    cat = cat if cat is not None else catalog()
    last = events[-1] if events else None
    prev = events[-2] if len(events) > 1 else None
    first_use = last and sum(1 for e in events if e["track"] == last["track"]) == 1
    block_ok = last and (not prev or prev["track"] != last["track"]) and (last["outcome"] == "fail" or first_use)

    recent = recent_tracks(events)

    def ok(x, balance=True):
        if x.get("wait") and sum(1 for e in events if e["at"] > x.get("added_at", "")) < x["wait"]:
            return False
        t = problem_track(x["id"], cat.get(str(x["id"]), {}))
        if last and t == last["track"]:
            return block_ok
        return not balance or not t or recent.count(t) < BALANCE_CAP

    done_tracks = {e["track"] for e in events}

    def fresh(x):
        t = problem_track(x["id"], cat.get(str(x["id"]), {}))
        return t and t not in done_tracks and ok(x)

    pick = (next((x for x in cands if fresh(x)), None) or next((x for x in cands if ok(x)), None)
            or next((x for x in cands if ok(x, False)), cands[0]))
    return pick["id"]


def upcoming(queue, groups, active, events, cat=None, limit=80):
    """The predicted order of the plan, for the sidebar: next_pick again and again, as if each pick were solved
    now with an 'ok' round (no level change, no new recommendation). Problems waiting for a date are left out."""
    q, evs, order = [dict(x) for x in queue], list(events), []
    cat = cat if cat is not None else catalog()
    t = datetime.now()
    for k in range(limit):
        pid = next_pick(q, groups, active, evs, cat)
        if pid is None or pid in order:
            break
        order.append(pid)
        active = None
        x = next((y for y in q if y["id"] == pid), None)
        if x:
            x["status"] = "done"
        track = problem_track(pid, cat.get(str(pid), {}))
        if track:
            evs.append({"id": pid, "track": track, "outcome": "ok",
                        "at": (t + timedelta(seconds=k + 1)).isoformat(timespec="seconds")})
    return order


def recent_tracks(events):
    """Tracks of the last BALANCE_WINDOW different problems solved (a re-solve of the same problem counts once)."""
    seen, out = set(), []
    for e in reversed(events):
        if e["id"] not in seen:
            seen.add(e["id"])
            out.append(e["track"])
            if len(out) == BALANCE_WINDOW:
                break
    return out


def step_text(r):
    """The ladder decision for the latest round, for the feedback prompt."""
    s = r.get("next_step") or {}
    if not s:
        return "(단계 기록을 만들기 전에 푼 문제라 따로 정한 다음 단계가 없다. 이 부분은 한두 문장으로 짧게)"
    if s.get("status") != "done":
        return f"(정하지 못함: {s.get('error', '')})"
    lines = [f"- 유형 {s['track_name']}: 이번 결과 '{OUTCOME_KO.get(s['outcome'], s['outcome'])}', 단계 {s['before']} → {s['after']}",
             f"- 결정 이유: {s['reason']}"]
    lines += [f"- 이미 넣은 문제: {a['id']} {a['title']} {a['tier']}" for a in s.get("added", [])]
    if s.get("pick") == "pending":
        lines.append(f"- 새 문제는 같은 유형이 연달아 나오지 않게 {REC_WAIT[s['action']]}문제 뒤에 올라온다" if REC_WAIT[s["action"]]
                     else "- 새 문제는 바로 다음에 푼다 (포기 직후라 같은 유형을 한 번 더)")
    if s.get("review"):
        lines.append(f"- 복습: {md(s['review']['due'])}에 같은 유형, 같은 난이도의 비슷한 새 문제를 먼저 풀고, 그 뒤 며칠 지나 이 문제를 다시 푼다")
    if s.get("retry_after"):
        lines.append(f"- 이 문제는 {md(s['retry_after'])}부터 다시 풀기로 잡았다")
    if s.get("retry_of"):
        lines.append(f"- 이 문제는 {s['retry_of']}번의 복습 문제였다. 원래 문제는 {md(s['original_after'])}부터 다시 푼다")
    lines += [f"- 참고: {n}" for n in s.get("notes", [])]
    if s.get("pick") != "pending" and not s.get("added"):
        nxt = pending_items(plan())
        lines.append(f"- 새 문제 없음. 계획의 다음 문제: {nxt[0]['id']} {problem_info(nxt[0]['id'])['title']}" if nxt else "- 새 문제 없음")
    return "\n".join(lines)


def pick_instruction(r):
    """When the ladder wants a new problem and/or a review problem, the coach picks them (checked by pick_next)."""
    s = r.get("next_step") or {}
    rv = s.get("review") or {}
    want_next, want_rv = s.get("pick") == "pending", rv.get("status") == "pending"
    if not (want_next or want_rv):
        return "JSON 블록은 붙이지 마라."
    track = TRACK[s["track"]]
    tags = " ".join(f"{k}({track['name']})" if i == 0 else k for i, k in enumerate(track["tags"]))
    parts, keys = [], []
    if want_next:
        lo, hi = (level_tier(x) for x in s["range"])
        parts.append(f"""[다음 문제 고르기]
위 결정에 따라 다음에 풀 백준 문제 1개를 네가 골라라. 이번 풀이에서 막힌 지점(실패 원인, 힌트를 받은 부분, 시간을 쓴 곳)을 다시 연습할 수 있는 문제여야 한다. '## 다음 단계'에서 이 문제를 언급해도 된다.
- 난이도: {lo if lo == hi else f"{lo}~{hi}"} (solved.ac 기준). 유형: {s['track_name']}. 이 유형 태그가 하나 이상 붙은 문제: {tags}
- JSON의 "next"에 넣어라.""")
        keys.append(f'"next": [{{"id": null, "title": null, "tags": ["{track["tags"][0]}"], "reason": "이유 한 줄"}}]')
    if want_rv:
        lo, hi = (level_tier(clamp_level(rv["level"] + d)) for d in REVIEW_RANGE)
        parts.append(f"""[복습 문제 고르기]
이 문제에서 크게 막혀서 {md(rv['due'])}에 복습한다. 복습은 이 문제와 **같은 세부 유형, 같은 핵심 기법**을 쓰는 다른 백준 문제 1개로 먼저 하고, 그 뒤에 이 문제를 다시 푼다. 그 복습 문제를 네가 골라라.
- 큰 유형 이름만 같은 문제는 안 된다. 예: 1차원 상태 BFS(숨바꼭질)의 복습으로 격자 연결 요소 세기는 틀리다. 격자 최단거리 BFS면 격자 최단거리 BFS, 조합 백트래킹이면 조합 백트래킹.{" 다음 문제와는 다른 문제여야 한다." if want_next else ""}
- 난이도: {lo}~{hi} (solved.ac 기준). 이 유형 태그가 하나 이상 붙은 문제: {tags}
- JSON의 "review"에 넣어라.""")
        keys.append(f'"review": [{{"id": null, "title": null, "tags": ["{track["tags"][0]}"], "reason": "어떤 세부 유형인지 한 줄"}}]')
    common = f"""공통 규칙:
- 이미 푼 문제, 계획에 있는 문제는 안 된다 (위 기록과 계획, 이미 맞힌 문제 목록 참고).
- id, title: 번호와 정확한 제목을 확실히 알 때만. 애매하면 둘 다 null로 두고 tags만 적어라. 서버가 solved.ac에서 제목, 난이도, 유형을 확인하고, 안 맞으면 tags와 난이도로 다시 찾는다.
- tags: 위 유형 태그 1개 + 세부 유형을 좁히는 보조 태그 1~2개 (태그 키: {tag_key_help()}).
- reason: 이번 풀이의 어떤 점과 이어지는지 한 줄. 학생은 문제를 다 푼 뒤에 이걸 본다.
마지막에 반드시 이 JSON 코드블록을 붙여라:
```json
{{{", ".join(keys)}}}
```"""
    return "\n\n".join(parts + [common])


def step_note(r):
    """The decision and the queued problems as a quoted note under the feedback."""
    s = r.get("next_step") or {}
    if s.get("status") != "done":
        return ""
    lines = [f"> 다음 단계: {s['reason']}"]
    for a in s.get("added", []):
        how = "계획이 비어서 이어 넣음" if a.get("rotation") else "코치가 고름, solved.ac 확인" if a.get("by") == "coach" else "solved.ac에서 조건으로 찾음"
        when = f", {a['wait']}문제 뒤에 올라와요" if a.get("wait") else ""
        lines.append(f"> 계획에 넣음: {a['id']} {a['title']} {a['tier']} ({how}{when})")
    rv = s.get("review") or {}
    if rv.get("status") == "done":
        prob = obj(str(rv["id"]) + " " + rv["title"])
        lines.append(f"> 복습: {md(rv['due'])}에 비슷한 문제 {prob} 먼저 풀고, 그다음 이 문제를 다시 풀어요.")
    if s.get("retry_after"):
        lines.append(f"> 이 문제는 {md(s['retry_after'])}부터 다시 풀기에 올라와요.")
    if s.get("retry_of"):
        lines.append(f"> 원래 문제 {s['retry_of']}번은 {md(s['original_after'])}부터 다시 풀기에 올라와요.")
    lines += [f"> {n}" for n in s.get("notes", [])]
    out = "\n\n" + "\n>\n".join(lines)
    c = r.get("review_cancelled")
    if c and c.get("note") and c["at"] >= s.get("at", ""):
        out += "\n\n" + c["note"]
    return out


def clamp_rec(it, st):
    """Keep an overall-review recommendation within one level of the student's level in its track."""
    track = classify_track(set(it["tags"]))
    if track:
        lv = st[track]["level"]
        it.update({"track": track, "tier_min": level_tier(lv - 1).lower(), "tier_max": level_tier(lv + 1).lower(),
                   "level_range": (clamp_level(lv - 1), clamp_level(lv + 1))})
    return it


def tag_key_help():
    names = read_json(DATA / "cache" / "tags.json", {}).get("names", {})
    return " ".join(f"{k}({names[k]})" if k in names else k for k in REC_TAGS)


def recs_instruction(kind):
    return f"""마지막에 반드시 아래 JSON 코드블록을 붙여라. {kind}
여기 적은 문제는 적은 순서대로 계획 맨 앞으로 올라가 '바로 다음에 풀 문제'가 된다.
- 계획에 남은 문제 중 하나를 먼저 풀게 하고 싶으면 그 번호와 제목을 그대로 적어라 (맨 앞으로 옮겨진다).
- 계획에 없는 새 문제가 필요할 때만 새 문제를 적어라. 본문의 추천과 순서·내용이 일치해야 한다.
각 항목 규칙:
- tags (필수): solved.ac 태그 키 1~3개. 아래 목록에서만 고른다.
- tier_min, tier_max (필수): 이 학생 실력에 맞는 난이도 범위. 소문자 티어 (예: "s3", "g5").
- id, title: 백준 번호와 정확한 제목을 확실히 알 때만 적는다. 조금이라도 애매하면 둘 다 null.
  서버가 solved.ac에서 번호와 제목을 대조하고, 다르면 버리고 tags/tier 조건으로 안 푼 문제 중 많이 풀린 문제를 찾는다.
- topic: 한국어 유형 이름. reason: 이 학생에게 왜 필요한지 한 줄 (특정 번호에 의존하지 않게).
태그 키: {tag_key_help()}
```json
{{"next": [{{"id": null, "title": null, "tags": ["bfs", "grid_graph"], "tier_min": "s2", "tier_max": "s1", "topic": "격자 BFS", "reason": "이유 한 줄"}}]}}
```"""


def recs_note(added_items, notes, verb):
    lines = []
    for it in added_items:
        how = "solved.ac에서 조건으로 찾음" if it.get("source") == "search" else "코치 추천, solved.ac 확인"
        if it.get("source") == "ai" and it.get("level") is None:
            how = "코치 추천, 확인 안 됨"
        lines.append(f"> {verb}: {it['id']} {it.get('title', '')} {it.get('tier', '')} ({how})")
    lines += [f"> {n}" for n in notes]
    return ("\n\n" + "\n>\n".join(lines)) if lines else ""


def solved_ac_lines():
    c = solved_cache()
    if not c:
        return "- solved.ac 정보: (연동 안 됨)"
    u = c.get("user") or {}
    ids = c.get("ids", [])
    shown = ", ".join(map(str, ids[:400])) + (" …" if len(ids) > 400 else "")
    return (f"- solved.ac: 티어 {u.get('tier') or '?'}, 클래스 {u.get('class', '?')}, 맞힌 문제 {u.get('solved_count', len(ids))}개\n"
            f"- 백준에서 이미 맞힌 문제 (추천 금지): {shown or '(없음)'}")


def target_line(s):
    t = [x for x in s.get("targets") or [] if x]
    return f"- 목표 기업: {', '.join(t)}" if t else "- 목표 기업: 정하지 않음 (기업 코딩테스트 전반)"


def student_lines(s):
    return (f"[학생 정보]\n{exam_line(s)}\n{target_line(s)}\n"
            f"- 주 언어: {LANGS.get(s['language'], {}).get('label', s['language'])}  백준 핸들: {s['handle'] or '(미입력)'}\n"
            f"{solved_ac_lines()}")


def problem_line(pid, info, tags=True):
    tag = f", 태그: {', '.join(info.get('tags') or []) or '?'}" if tags else ""
    return f"백준 {pid} {info['title']} (티어 {info['tier'] or '?'}, 유형: {info['topic'] or '?'}{tag})"


def attempt_codes(pid, r, limit=10000):
    """The code of the last two attempts as fenced blocks."""
    out = []
    for a in r["attempts"][-2:]:
        try:
            code = (rec_dir(pid) / a["code_file"]).read_text(encoding="utf-8")
        except OSError:
            code = "(코드 없음)"
        out.append(f"### 학생 시도 #{a['n']} ({a['result']}, {a['elapsed_sec'] // 60}분)\n```{a['lang']}\n{code[:limit]}\n```")
    return "\n".join(out) or "(시도 코드 없음)"


def feedback_text(pid):
    try:
        return (rec_dir(pid) / "feedback.md").read_text(encoding="utf-8").strip()[:8000]
    except OSError:
        return ""


def build_problem_prompt(pid):
    r = record(pid)
    info = problem_info(pid)
    att_lines = []
    for a in r["attempts"]:
        att_lines.append(f"  #{a['n']} {a['result']} @ {a['elapsed_sec']//60}분{a['elapsed_sec']%60}초 "
                         f"({a['lang']}){' 다른풀이참고' if a.get('hint_used') else ''}"
                         f"{' 앱힌트' + str(a['hints']) + '개 받은 뒤 제출' if a.get('hints') else ''}"
                         f"{' 메모: ' + a['memo'] if a.get('memo') else ''}")
    before, cat = solved_before_set(), catalog()
    rem = "\n".join(f"- {q['id']} {x['title']} {x['tier']} [{q.get('group', '')}]"
                    for q in plan_remaining() if q["id"] not in before and q["id"] != int(pid)
                    for x in [problem_info(q["id"], cat)])
    return f"""{COACH_RULES}

{student_lines(settings())}

[이번 문제] {problem_line(pid, info)}
목표 시간: {info['target_min']}분
시도 기록:
{chr(10).join(att_lines)}
{hint_lines(r)}

{attempt_codes(pid, r, 12000)}

[최근 풀이 기록]
{history_lines(exclude=pid)}

[계획에 남은 문제 (순서대로 풀 예정)]
{rem or '(없음)'}

아래 형식의 마크다운으로 답해라 (제목은 그대로):
## 한 줄 평가
## 잘한 점
## 고칠 점
(우선순위 순. 실제 코드 줄을 인용해서. 실패 시도가 있었다면 왜 틀렸는지 원인을 짚어라)
## 더 나은 풀이 / 실전 팁
(필요할 때만 짧은 코드 조각)
## 시간 관리
(목표 시간 대비 평가, 어디서 시간을 썼을지 추정. 힌트를 받았다면 몇 단계 힌트로 풀렸는지로 막힌 지점을 진단:
1단계까지면 유형을 못 알아본 것, 2단계면 핵심 아이디어, 3단계면 구현이 막힌 것)
## 다음 단계
(아래 [다음 단계]의 방향과 난이도는 서버가 기록으로 이미 정한 것이다. 바꾸지 말고 학생에게 2~4문장으로 설명해라:
왜 이 단계인지, 다음 문제가 이번 문제에서 막힌 점과 어떻게 이어지는지, 다시 풀기가 잡혔다면 그때 무엇을 확인할지)

[다음 단계]
{step_text(r)}

[유형별 지금 단계]
{ladder_lines()}

{pick_instruction(r)}"""


def build_overall_prompt():
    s = settings()
    if exam_days(s) is None:
        plan_sections = ("## 앞으로 1~2주 계획\n(하루 단위로. 남은 계획 중 빼도 되는 것/먼저 할 것을 지정. "
                         "일반 기업 유형과 삼성식 구현·시뮬레이션의 비중도 정해라)\n## 실전 체크리스트\n(어느 시험이든 매번 확인할 것 5~8개)")
    else:
        plan_sections = ("## 시험 전까지 남은 시간 계획\n(구체적 시간대별로. 남은 계획 중 빼도 되는 것/먼저 할 것을 지정)\n"
                         "## 시험 당일 체크리스트")
    cat = catalog()
    rem_txt = "\n".join(f"- {q['id']} {problem_info(q['id'], cat)['title']} [{q.get('group','')}]" for q in plan_remaining()[:40])
    stats = compute_stats()
    hint_by_topic = {}
    for r in all_records():
        for h in r.get("hints") or []:
            t = hint_by_topic.setdefault(r.get("topic") or "?", {})
            t[h["level"]] = t.get(h["level"], 0) + 1
    topic_txt = "\n".join(f"- {t}: 시도 {v['tried']} / AC {v['ac']} / 평균 {v['avg_min']}분"
                          + (" / 힌트 " + ", ".join(f"{lv}단계 {n}회" for lv, n in sorted(hint_by_topic.get(t, {}).items()))
                             if hint_by_topic.get(t) else "")
                          for t, v in stats["by_topic"].items())
    return f"""{COACH_RULES}

{student_lines(s)}

[전체 풀이 기록 (최근순)]
{history_lines(limit=60)}

[유형별 통계]
{topic_txt or '(없음)'}

[남은 계획]
{rem_txt or '(없음)'}

[유형별 지금 단계] (서버가 기록으로 계산: 목표 시간 안에 힌트 없이 {UP_STREAK}번 연속 맞히면 한 단계 위, 포기하면 한 단계 아래)
{ladder_lines()}

힌트 표기: '힌트N단계까지'는 앱에서 받은 단계별 힌트(1=접근 방향, 2=핵심 아이디어, 3=의사코드)다.
1단계에서 풀리면 유형 인식이, 3단계까지 필요하면 구현이 약한 것이다. 유형별 힌트 의존도를 약점 진단과 추천에 반영해라.

지금까지의 기록 전체를 보고 코칭해라. 형식:
## 현재 상태 진단
## 강점
## 약점 & 반복되는 실수
{plan_sections}

{recs_instruction(f"{WEAK_GROUP}용 추가 문제 0~5개. 남은 계획으로 충분하면 빈 배열. 난이도는 그 유형의 지금 단계 ±1 안에서 (서버가 그 범위로 맞춘다).")}"""


def feedback_job(pid):
    d = rec_dir(pid)
    body, nxt, status, err = None, [], "done", ""
    try:
        text = call_ai(build_problem_prompt(pid), stream=f"fb:{int(pid)}", cut=True)
        body, nxt = parse_next(text)
    except Exception as e:  # noqa: BLE001
        status, err = "error", str(e)
    try:
        pick_next(pid, nxt)
    except Exception as e:  # noqa: BLE001
        with LOCK:
            r = record(pid)
            st = r.get("next_step") or {}
            if st:
                st["notes"] = st.get("notes", []) + [f"다음 문제를 고르지 못했어요 ({e})."]
                if st.get("pick") == "pending":
                    st["pick"] = "error"
                save_record(pid, r)
    if body is not None:
        try:
            (d / "feedback.md").write_text(body + step_note(record(pid)), encoding="utf-8", newline="\n")
        except OSError as e:
            status, err = "error", str(e)
    set_job(pid, "feedback", status, err, feedback_at=now_iso())


OVERALL_PATH = DATA / "coach" / "overall.json"   # the overall review's job state; the review is overall.md


def overall_job():
    try:
        text = call_ai(build_overall_prompt(), stream="overall", cut=True)
        body, nxt = parse_next(text)
        nxt = [x for x in nxt if x["kind"] == "next"]
        st, _ = compute_ladder(ladder_events())
        recs, notes = resolve_recs([clamp_rec(x, st) for x in nxt]) if nxt else ([], [])
        # the coach's reason names the technique, so it waits in `why` until the verdict
        recs = [{**x, "reason": SHOWN_REASON["weak"], "why": x.get("reason", "")} for x in recs]
        added = add_to_plan(recs, group=WEAK_GROUP, front=True) if recs else []
        body += recs_note([x for x in recs if x["id"] in added], notes, "계획 맨 앞에 추가")
        (DATA / "coach" / "overall.md").write_text(body, encoding="utf-8", newline="\n")
        write_json(OVERALL_PATH, {"status": "done", "at": now_iso()})
    except Exception as e:  # noqa: BLE001
        write_json(OVERALL_PATH, {"status": "error", "error": str(e), "at": now_iso()})


# ---------------------------------------------------------------- step-by-step hints
HINT_LEVELS = {1: "접근 방향", 2: "핵심 아이디어", 3: "의사코드"}
HINT_GUIDE = {
    1: "어떤 유형·알고리즘으로 봐야 하는지, 문제를 어떤 관점으로 보면 되는지만 2~4문장으로 말해라. "
       "상태 정의, 점화식, 구현 디테일, 코드는 말하지 마라.",
    2: "풀이의 결정적인 관찰 하나(상태 정의, 방문 처리 기준, 점화식, 정렬 기준 등)를 짚어라. "
       "학생 코드가 그 방향에서 어긋난 곳이 있으면 몇 번째 줄 근처를 다시 보라고만 말해라. 코드는 주지 마라. 3~6문장.",
    3: "언어 중립 의사코드로 전체 흐름을 10~20줄 안에서 보여줘라 (```text 블록). "
       "학생 코드에 버그가 있으면 줄 번호와 무엇이 문제인지 짚되, 고친 코드를 그대로 주지는 마라.",
}


def hint_round(r):
    """Hints restart at level 1 each time the problem is solved again (after an AC/GIVEUP)."""
    return sum(1 for a in r["attempts"] if a["result"] in FINAL_RESULTS)


def current_hints(r):
    rd = hint_round(r)
    return [h for h in r.get("hints") or [] if h.get("round", 0) == rd]


def last_round_hints(r):
    """Hints of the latest finished round (or of the round in progress when none is finished)."""
    rd = max(hint_round(r) - 1, 0) if r.get("status") == "done" else hint_round(r)
    return [h for h in r.get("hints") or [] if h.get("round", 0) == rd]


def hint_summary(r):
    hs = last_round_hints(r)
    if not hs:
        return ""
    first = min(h["elapsed_sec"] for h in hs)
    return f" 힌트{max(h['level'] for h in hs)}단계까지(첫 요청 {first // 60}분)"


def hint_lines(r):
    hs = last_round_hints(r)
    older = len(r.get("hints") or []) - len(hs)
    note = f" (이전 라운드에 받은 힌트 {older}개는 빼고)" if older else ""
    if not hs:
        return f"앱 힌트: 이번 라운드에는 받지 않음{note}"
    out = [f"이번 라운드에 앱에서 받은 힌트{note} (1=접근 방향, 2=핵심 아이디어, 3=의사코드):"]
    for h in hs:
        body = " ".join(h["text"].split())
        out.append(f"  - {h['level']}단계 {HINT_LEVELS[h['level']]} @ {h['elapsed_sec'] // 60}분: "
                   f"{body[:400]}{'…' if len(body) > 400 else ''}")
    return "\n".join(out)


def build_hint_prompt(pid, r, code, lang, level, elapsed):
    info = problem_info(pid)
    prev = current_hints(r)
    prev_txt = "\n\n".join(f"[{h['level']}단계 {HINT_LEVELS[h['level']]}]\n{h['text']}" for h in prev) or "(없음)"
    atts = [a for a in r["attempts"]][-5:]
    att_txt = ", ".join(f"#{a['n']} {a['result']}" for a in atts) or "(아직 제출 안 함)"
    numbered = "\n".join(f"{i + 1:3}| {line}" for i, line in enumerate(code.splitlines())) or "(빈 코드)"
    return f"""{COACH_RULES}

학생이 {problem_line(pid, info)}를
푸는 중에 막혀서 힌트를 요청했다. 정답을 통째로 주면 연습이 망가진다. 요청한 단계까지만 알려줘라.
문제 본문은 너에게 주어지지 않는다. 문제를 확실히 기억하면 그대로 쓰고, 확실하지 않으면 제목·태그·학생 코드로 추론했다고 한 줄 밝혀라.

목표 시간 {info['target_min']}분, 지금까지 {elapsed // 60}분 경과.
지금까지 백준 제출 결과: {att_txt}

이미 받은 힌트 (반복하지 말고 한 단계 더 나아가라):
{prev_txt}

학생의 현재 코드 ({LANGS.get(lang, {}).get('label', lang)}, 왼쪽 숫자는 에디터 줄 번호):
```
{numbered[:12000]}
```

이번 힌트: {level}단계 {HINT_LEVELS[level]}
{HINT_GUIDE[level]}

형식: 제목 없이 본문만 마크다운으로, 짧게. 마지막 줄은 '먼저 해볼 것:'으로 시작해서 학생이 지금 바로 할 행동 하나를 적어라."""


def hint_job(pid, code, lang, level, elapsed, rnd):
    try:
        text = call_ai(build_hint_prompt(pid, record(pid), code, lang, level, elapsed), timeout=240, stream=f"hint:{int(pid)}")
        err = ""
    except Exception as e:  # noqa: BLE001
        text, err = "", str(e)
    with LOCK:
        if text:
            r = record(pid)
            r.setdefault("hints", []).append({"level": level, "text": text, "at": now_iso(),
                                              "elapsed_sec": elapsed, "round": rnd, "lang": lang})
            save_record(pid, r)
        set_job(pid, "hint", "error" if err else "none", err)


def act_hint(body):
    pid = int(body["id"])
    with LOCK:
        r = ensure_record(pid)
        if r.get("hint_status") == "running":
            return {"ok": True, "status": "running"}
        level = len(current_hints(r)) + 1
        if level > 3:
            raise ValueError("힌트는 3단계까지예요")
        elapsed = session_elapsed(read_json(session_path(pid), None))
        set_job(pid, "hint", "running")
        rnd = hint_round(r)
    threading.Thread(target=hint_job, args=(pid, body.get("code", ""), body.get("lang", "cpp"), level, elapsed, rnd),
                     daemon=True).start()
    return {"ok": True, "status": "running", "level": level}


# ---------------------------------------------------------------- model answer (모범 답안)
# The coach writes a full solution and tags the lines each explanation covers with a trailing
# marker comment (//@N or #@N). Counting lines is unreliable for the model; markers are not.
MARK_RE = re.compile(r"[ \t]*(?://|#)[ \t]*@(\d+)[ \t]*$")
FENCE_RE = re.compile(r"```([\w+#-]*)[ \t]*\n(.*?)```", re.S)


def norm_out(s):
    return "\n".join(line.rstrip() for line in (s or "").replace("\r\n", "\n").strip("\n").split("\n")).strip()


def parse_solution(text):
    blocks = FENCE_RE.findall(text)
    raw = next((b for lang, b in blocks if lang.lower() != "json"), None)
    meta_raw = next((b for lang, b in reversed(blocks) if lang.lower() == "json"), None)
    if raw is None:
        raise ValueError("답변에서 코드를 찾지 못했어요")
    try:
        meta = json.loads(meta_raw) if meta_raw else {}
    except json.JSONDecodeError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    lines, marks = [], {}
    for i, line in enumerate(raw.rstrip("\n").split("\n"), 1):
        m = MARK_RE.search(line)
        if m:
            marks.setdefault(int(m.group(1)), []).append(i)
            line = line[:m.start()]
        lines.append(line.rstrip())
    notes = []
    for k, nt in enumerate(meta.get("notes") or [], 1):
        if not isinstance(nt, dict):
            continue
        m = re.search(r"\d+", str(nt.get("n") or ""))
        n = int(m.group()) if m else k
        notes.append({"n": n, "title": str(nt.get("title") or "").strip(), "text": str(nt.get("text") or "").strip(),
                      "lines": marks.get(n, [])})
    return {"raw": raw, "code": "\n".join(lines) + "\n", "notes": notes,
            "summary": str(meta.get("summary") or "").strip(), "complexity": str(meta.get("complexity") or "").strip()}


def check_solution(sol, lang, example):
    """Run the answer on the example. Returns {status: pass|fail|none, detail}."""
    if not example or not example.get("input", "").strip() or not example.get("expected", "").strip():
        return {"status": "none", "detail": "저장된 예제가 없어서 실행해 보지 못했어요."}
    r = run_code(lang, sol["code"], example["input"])
    if r.get("stage") == "setup":
        return {"status": "none", "detail": f"실행해 보지 못했어요: {r.get('stderr', '')}"}
    if r.get("compile_timeout"):
        return {"status": "none", "detail": f"실행해 보지 못했어요: {r['stderr']}"}
    if r.get("stage") == "compile":
        return {"status": "fail", "detail": "컴파일 에러:\n" + r["stderr"][-1500:]}
    if r.get("timeout"):
        return {"status": "fail", "detail": "예제에서 시간 초과(5초)"}
    if r.get("overflow"):
        return {"status": "fail", "detail": "예제에서 출력이 끝나지 않았어요 (출력 초과)"}
    if not r.get("ok"):
        return {"status": "fail", "detail": f"런타임 에러 (exit {r.get('exit')}):\n{r.get('stderr', '')[-1500:]}"}
    if norm_out(r["stdout"]) != norm_out(example["expected"]):
        return {"status": "fail", "detail": f"예제 출력과 달라요.\n기대:\n{example['expected'][:800]}\n실제:\n{r['stdout'][:800]}"}
    return {"status": "pass", "detail": f"예제를 넣어 실행했더니 출력이 같았어요 ({r.get('ms', 0)}ms)."}


def build_solution_prompt(pid, r, lang, example):
    info = problem_info(pid)
    label = LANGS.get(lang, {}).get("label", lang)
    cmt = "#" if lang == "py" else "//"
    fb = feedback_text(pid)
    fb_block = (f"""[이 문제에 대해 코치가 방금 쓴 피드백]
{fb}

피드백과 모범 답안이 서로 다른 말을 하면 학생이 헷갈린다. 위 피드백의 '고칠 점'과 '더 나은 풀이'에서 권한 방법을 답안에 그대로 반영해라.
다만 그 방법이 실수를 부르거나 학생이 이미 쓰는 틀과 어긋나서 다른 방법이 낫다고 판단하면, 그 부분 note에 피드백과 왜 다르게 썼는지 한 문장으로 밝혀라.
""" if fb else "")
    ex = (f"[학생이 붙여넣은 예제]\n입력:\n```\n{example['input'][:3000]}\n```\n출력:\n```\n{example['expected'][:1500]}\n```"
          if example and example.get("input", "").strip() else "[예제] (학생이 저장한 예제 없음)")
    return f"""{COACH_RULES}

학생이 {problem_line(pid, info)}를
다 풀었다(또는 포기했다). 이제 '모범 답안'을 보여주고, 코드의 어느 부분이 무슨 일을 하는지 설명해라.
문제 본문은 너에게 주어지지 않는다. 문제를 확실히 기억하면 그대로 풀고, 아니면 아래 학생 코드(특히 AC 코드)와 예제로 입출력 형식을 맞춰라.
{hint_lines(r)}

{attempt_codes(pid, r)}

{fb_block}
{ex}

모범 답안 조건:
- {label}, 표준 입력/출력, 백준에 그대로 내면 맞는 완전한 코드. 80줄 이내.
- 시험장에서 외워서 쓸 수 있는 정석 틀로. 꼼수나 과한 최적화는 쓰지 말고, 변수 이름은 읽기 쉽게.
- 격자/그래프 탐색이면 큐 BFS, 방문 표시는 큐에 넣을 때 한 번, 경계 검사는 배열 접근 앞에 한 번. 가로·세로 크기가 다른 격자면 위 학생 습관대로 행 크기 N, 열 크기 M, 좌표 ny·mx, 접근 `[ny][mx]`로 쓴다 (`ny < 0 || mx < 0 || ny >= N || mx >= M`). 크기가 하나뿐이면 문제 입력 순서에 맞는 자연스러운 이름을 쓴다.
- 코드 안에 설명용 주석은 쓰지 마라. 설명은 아래 notes에 쓴다.

줄 표시 규칙 (중요):
- 설명 notes의 각 항목이 가리키는 줄 끝에 `{cmt}@번호` 마커를 붙여라. 예: `if (mx < 0 || mx >= M) continue; {cmt}@3`
- 한 줄에는 마커를 하나만. 같은 번호를 연속된 여러 줄에 붙이면 그 범위를 가리킨다. 마커 뒤에는 아무것도 쓰지 마라.
- notes는 3~7개. 모든 줄을 설명하지 말고, 풀이의 핵심과 학생이 틀렸거나 막혔던 부분 위주로. 코드에 나오는 순서대로 번호를 매겨라.

답 형식: 아래 두 블록만, 다른 말 없이.
```{lang}
(마커가 붙은 전체 코드)
```
```json
{{"summary": "핵심 아이디어 1~2문장", "complexity": "시간 복잡도, 예: O(T·N·M)",
 "notes": [{{"n": 1, "title": "짧은 제목", "text": "이 부분이 하는 일과 왜 이렇게 하는지 1~3문장. 학생 코드와 다르면 그 차이를 짚어라."}}]}}
```"""


def solution_job(pid):
    d = rec_dir(pid)
    try:
        r = record(pid)
        lang = (r["attempts"][-1]["lang"] if r["attempts"] else None) or settings()["language"]
        draft = read_json(d / "draft.json", None) or {}
        example = {"input": draft.get("input", ""), "expected": draft.get("expected", "")}
        prompt = build_solution_prompt(pid, r, lang, example)
        text = call_ai(prompt, timeout=300)
        sol = parse_solution(text)
        check = check_solution(sol, lang, example)
        if check["status"] == "fail":  # one repair round with the failure
            fix = (f"{prompt}\n\n[네가 앞서 낸 답]\n```{lang}\n{sol['raw']}\n```\n\n이 코드를 예제로 실행했더니 문제가 있었다:\n"
                   f"{check['detail']}\n\n원인을 고친 전체 답을 같은 형식(코드 블록 + json 블록)으로 다시 내라. 마커 규칙도 그대로 지켜라.")
            try:
                sol2 = parse_solution(call_ai(fix, timeout=300))
                check2 = check_solution(sol2, lang, example)
                if check2["status"] != "fail":
                    sol, check = sol2, check2
            except Exception:  # noqa: BLE001
                pass
        sol.pop("raw", None)
        write_json(d / "solution.json", {**sol, "lang": lang, "check": check, "at": now_iso()})
        status, err = "done", ""
    except Exception as e:  # noqa: BLE001
        status, err = "error", str(e)
    set_job(pid, "solution", status, err)


def claim_solution(pid, force=False):
    """Mark the model answer as running. Returns "new" when the caller must run solution_job,
    "running" when one is already under way, or "" when nothing should run.
    Without force, only when none exists yet and the problem is done (auto after a final verdict)."""
    with LOCK:
        r = record(pid)
        if not r or not r["attempts"]:
            return ""
        if r.get("solution_status") == "running":
            return "running"
        if not force and (r.get("solution_status") == "done" or r.get("status") != "done"):
            return ""
        set_job(pid, "solution", "running")
    return "new"


def start_solution(pid, force=False):
    """Start the model-answer job now. Returns True while one is running."""
    c = claim_solution(pid, force)
    if c == "new":
        threading.Thread(target=solution_job, args=(pid,), daemon=True).start()
    return bool(c)


def start_feedback(pid):
    """Start feedback (then the model answer, the first time). Also called by act_finish on a final verdict,
    so the next problem gets picked even if the page never asks."""
    with LOCK:
        r = record(pid)
        if not r or not r["attempts"]:
            return None
        if r.get("feedback_status") == "running":
            return "running"
        set_job(pid, "feedback", "running")
    # the first feedback also brings the model answer, written after it so they agree
    sol = claim_solution(pid) == "new"
    threading.Thread(target=feedback_then_solution, args=(pid, sol), daemon=True).start()
    return "started"


def feedback_then_solution(pid, with_solution):
    """The model answer is written after the feedback and reads it, so the two agree."""
    feedback_job(pid)
    if with_solution:
        solution_job(pid)


# ---------------------------------------------------------------- questions to the coach (코치에게 질문)
# A side chat on the record page. Saved in records/<id>/qa.json so it can be reread, but never put into
# feedback, overall, hint, or model-answer prompts (user decision 2026-12-06).
QA_EMPTY = {"status": "none", "error": "", "messages": []}


def qa_path(pid):
    return rec_dir(pid) / "qa.json"


def read_qa(pid):
    q = read_json(qa_path(pid), None) or {}
    return {**QA_EMPTY, **q, "messages": q.get("messages") or []}


def build_qa_prompt(pid, r, msgs):
    info = problem_info(pid)
    tries = ", ".join(f"#{a['n']} {a['result']} {a['elapsed_sec'] // 60}분" for a in r["attempts"]) or "없음"
    fb = feedback_text(pid)
    sol = read_json(rec_dir(pid) / "solution.json", None)
    sol_block = ""
    if sol and sol.get("code"):
        lines = sol["code"].split("\n")
        numbered = "\n".join(f"{i + 1:>3}| {l}" for i, l in enumerate(lines))
        notes = "\n".join(f"{n['n']}. {n.get('title', '')} (줄 {', '.join(map(str, n.get('lines') or []))}): {n.get('text', '')}"
                          for n in sol.get("notes") or [])
        sol_block = f"[모범 답안] {sol.get('summary', '')} / {sol.get('complexity', '')}\n```\n{numbered}\n```\n설명:\n{notes}"
    *past, cur = msgs
    convo = "\n\n".join(
        (f"학생: {('> ' + m['quote'] + chr(10)) if m.get('quote') else ''}{m['text']}" if m["role"] == "me" else f"코치: {m['text']}")
        for m in past[-12:]) or "(처음 질문)"
    quote = f"\n학생이 이 부분을 인용했다:\n> " + cur["quote"].replace("\n", "\n> ") + "\n" if cur.get("quote") else ""
    st = settings()
    return f"""{COACH_RULES}

학생이 {problem_line(pid, info, tags=False)} 기록 화면에서 너에게 질문한다.
{exam_line(st)[2:]}
시도: {tries}
{hint_lines(r)}

{attempt_codes(pid, r)}

[코치 피드백]
{fb or '(아직 없음)'}

{sol_block or '[모범 답안] (아직 없음)'}

[지금까지 나눈 대화]
{convo}

[새 질문]{quote}
{cur['text']}

답하는 방법:
- 질문에 바로 답해라. 인사, 칭찬, 질문 되풀이는 하지 마라. 보통 3~8문장, 필요하면 짧은 코드 블록 하나.
- 학생 코드나 모범 답안을 말할 때는 그 줄을 짧게 인용해서 짚어라.
- 피드백이나 모범 답안이 틀렸거나 지나쳤다고 판단되면 감싸지 말고 그렇다고 말하고 바로잡아라.
- 이미 다 푼 문제라면 정답 코드를 보여줘도 된다.
- 쓸 수 있는 형식: 문단, 목록(- 또는 1.), **굵게**, `코드`, ``` 코드 블록. 제목(#)과 표는 쓰지 마라. 추천 JSON도 쓰지 마라."""


def qa_job(pid):
    try:
        r = record(pid)
        q = read_qa(pid)
        text = call_ai(build_qa_prompt(pid, r, q["messages"]), timeout=240, stream=f"qa:{int(pid)}")
        with LOCK:
            q = read_qa(pid)
            q["messages"].append({"role": "coach", "text": text.strip(), "at": now_iso()})
            q["status"], q["error"] = "done", ""
            write_json(qa_path(pid), q)
    except Exception as e:  # noqa: BLE001
        with LOCK:
            q = read_qa(pid)
            q["status"], q["error"] = "error", str(e)
            write_json(qa_path(pid), q)


def act_ask(body):
    """{id, text, quote?} asks a new question; {id, retry: true} asks the last unanswered one again."""
    pid = int(body["id"])
    with LOCK:
        r = record(pid)
        if not r or not r["attempts"]:
            raise ValueError("기록된 시도가 없어요")
        if r.get("status") != "done" or session_path(pid).exists():
            raise ValueError("문제를 끝낸 뒤에 질문할 수 있어요. 풀고 있는 동안은 힌트를 써요")
        q = read_qa(pid)
        if q["status"] == "running":
            raise ValueError("앞 질문에 답하는 중이에요")
        pending = bool(q["messages"]) and q["messages"][-1]["role"] == "me"
        if body.get("retry"):
            if not pending:
                raise ValueError("다시 물을 질문이 없어요")
        else:
            text = str(body.get("text", "")).strip()
            if not text:
                raise ValueError("질문을 적어 주세요")
            if pending:  # the last question never got an answer; replace it
                q["messages"].pop()
            msg = {"role": "me", "text": text[:2000], "at": now_iso()}
            quote = str(body.get("quote", "")).strip()
            if quote:
                msg["quote"] = quote[:1500]
            q["messages"].append(msg)
        q["status"], q["error"] = "running", ""
        write_json(qa_path(pid), q)
    threading.Thread(target=qa_job, args=(pid,), daemon=True).start()
    return {"ok": True, "status": "running"}


def act_ask_clear(body):
    pid = int(body["id"])
    with LOCK:
        if read_qa(pid)["status"] == "running":
            raise ValueError("답을 받는 중에는 지울 수 없어요")
        qa_path(pid).unlink(missing_ok=True)
    return {"ok": True}


# ---------------------------------------------------------------- solved.ac sync
SYNC_PATH = DATA / "cache" / "sync.json"
SYNC_LOCK = threading.Lock()


def solved_cache():
    c = read_json(DATA / "cache" / "solved.json", {})
    h = settings()["handle"]
    return c if h and c.get("handle", "").lower() == h.lower() else {}


def solved_before_set():
    return set(solved_cache().get("ids", []))


def sync_view():
    c = solved_cache()
    return {**read_json(SYNC_PATH, {"status": "none"}), "has_keys": solvedac.load_creds(DATA) is not None,
            "user": c.get("user"), "solved_count": len(c.get("ids", [])), "solved_at": c.get("at")}


SYNC_AGAIN = {}   # a sync asked for while one runs: merged kwargs, run when it ends


def sync_job(refresh_all=False, with_user=True):
    """계획·기록에 있는 문제 정보를 채우고, 핸들이 있으면 맞힌 문제 목록을 받아온다."""
    if not SYNC_LOCK.acquire(blocking=False):
        with LOCK:
            SYNC_AGAIN["refresh_all"] = SYNC_AGAIN.get("refresh_all", False) or refresh_all
            SYNC_AGAIN["with_user"] = SYNC_AGAIN.get("with_user", False) or with_user
        return
    try:
        write_json(SYNC_PATH, {"status": "running", "at": now_iso()})
        names = solvedac.tag_names(DATA)
        with LOCK:
            ids = sorted({q["id"] for q in plan()["queue"]} | {r["id"] for r in all_records()})
            cat = catalog()
        updated, missing = 0, []
        for pid in ids:
            if cat.get(str(pid), {}).get("synced_at") and not refresh_all:
                continue
            try:
                info = solvedac.problem(DATA, pid, names)
            except solvedac.SolvedAcError as e:
                if " 404" in str(e):
                    missing.append(pid)
                    continue
                raise
            with LOCK:
                fresh = catalog()
                cur = fresh.get(str(pid), {})
                cur["title"] = info["title"] or cur.get("title", "")
                cur["tier"] = info["tier"] or cur.get("tier", "")
                cur["level"] = info["level"]
                cur["tags"] = info["tags"]
                if not cur.get("topic"):
                    cur["topic"] = ", ".join(info["tags"][:2])
                cur["synced_at"] = now_iso()
                fresh[str(pid)] = cur
                write_json(DATA / "problems.json", fresh)
            updated += 1
        h = settings()["handle"]
        if h and with_user:
            u = solvedac.user(DATA, h)
            write_json(DATA / "cache" / "solved.json",
                       {"handle": h, "user": u, "ids": solvedac.solved_ids(DATA, h), "at": now_iso()})
        write_json(SYNC_PATH, {"status": "done", "at": now_iso(), "updated": updated, "missing": missing})
    except Exception as e:  # noqa: BLE001
        write_json(SYNC_PATH, {"status": "error", "error": str(e), "at": now_iso()})
    finally:
        SYNC_LOCK.release()
    with LOCK:
        again = dict(SYNC_AGAIN)
        SYNC_AGAIN.clear()
    if again:
        sync_job(**again)


def start_sync(**kw):
    if solvedac.load_creds(DATA) is None:
        return False
    threading.Thread(target=sync_job, kwargs=kw, daemon=True).start()
    return True


# ---------------------------------------------------------------- 시작하기 (first run)
SAMSUNG = "삼성"   # any target naming it (삼성, 삼성전자, 삼성 SW 역량테스트 …): the coach rules already describe that exam
FIRST_ORDER = ("ds", "bfs_dfs", "greedy", "sim", "dp", "backtrack", "twoptr", "string", "bsearch", "graph")
SAMSUNG_FIRST = ("sim", "bfs_dfs", "backtrack")   # the core of that exam goes first when it is a target


def suggest_level(user):
    """A start level from the solved.ac user's tier: the tier itself, kept within the offered range."""
    lv = tier_to_level((user or {}).get("tier"))
    return max(LEVEL_MIN, min(START_MAX, lv)) if lv else START_DEFAULT


def save_settings(b):
    """POST /api/settings: change the fields given; a new handle starts a sync."""
    s = settings()
    old_handle = s["handle"]
    for k in ("handle", "language", "exam_date", "exam_name", "ai"):
        if k in b:
            s[k] = str(b[k]).strip()
    if isinstance(b.get("targets"), list):
        s["targets"] = list(dict.fromkeys(str(t).strip()[:30] for t in b["targets"] if str(t).strip()))[:12]
    if isinstance(b.get("setup_seen"), list):
        s["setup_seen"] = [str(x) for x in b["setup_seen"]][:10]
    if "setup_done" in b:
        s["setup_done"] = bool(b["setup_done"])
    if s["ai"] not in AI_CLIS:
        raise ValueError("지원하지 않는 AI예요")
    write_json(DATA / "settings.json", s)
    if s["handle"] and s["handle"] != old_handle:
        start_sync()
    return s


def save_keys(b):
    """POST /api/keys: store the solved.ac app keys only if solved.ac accepts them (one 1-unit call)."""
    cid, sec = str(b.get("client_id", "")).strip(), str(b.get("client_secret", "")).strip()
    if not cid or not sec:
        raise ValueError("두 칸을 모두 채워 주세요")
    try:
        solvedac.get(DATA, "/api/v4/problems/1000", retries=0, creds=(cid, sec))
    except solvedac.SolvedAcError as e:
        raise ValueError(f"solved.ac가 이 키를 받지 않았어요 ({str(e).removeprefix('solved.ac ')})") from None
    f = DATA / "solvedac.json"
    write_json(f, {"client_id": cid, "client_secret": sec})
    try:
        os.chmod(f, 0o600)
    except OSError:
        pass
    start_sync()
    return {"ok": True, "sync": sync_view()}


def first_plan(b):
    """POST /api/setup/plan: one problem per track at the start level, in an order that suits the targets.
    The start level is only saved while no round has been finished, since every level is replayed from it."""
    if solvedac.load_creds(DATA) is None:
        raise ValueError("solved.ac 키를 먼저 넣어 주세요")
    with LOCK:
        s, evs = settings(), ladder_events()
        if not evs:
            try:
                s["start_level"] = max(LEVEL_MIN, min(START_MAX, int(b["start_level"])))
            except (KeyError, TypeError, ValueError):
                raise ValueError("시작 난이도가 올바르지 않아요") from None
            write_json(DATA / "settings.json", s)
        have = [q["id"] for q in plan()["queue"] if q.get("group") == FIRST_GROUP]
    if have:
        return {"ok": True, "added": have}
    order = list(FIRST_ORDER)
    if any(SAMSUNG in t for t in s.get("targets", [])):
        order = list(SAMSUNG_FIRST) + [k for k in order if k not in SAMSUNG_FIRST]
    st, _ = compute_ladder(evs)
    exclude = taken_ids()
    with ThreadPoolExecutor(4) as ex:   # 3 units a search, well inside the rate limit
        found = list(ex.map(lambda k: find_problem(k, st[k]["level"], exclude=exclude), order))
    items = []
    for k, it in zip(order, found):
        if it and it["id"] in {i["id"] for i in items}:   # two tracks found the same problem: the later one looks again
            it = find_problem(k, st[k]["level"], exclude=exclude | {i["id"] for i in items})
        if it:
            it["reason"] = SHOWN_REASON["first"]
            it["why"] = f"{TRACK[k]['name']}의 첫 문제로, 시작 단계({level_tier(st[k]['level'])})에서 많이 풀린 문제예요."
            items.append(it)
    if not items:
        raise ValueError("solved.ac에서 문제를 찾지 못했어요. 잠시 뒤 다시 해 보세요")
    return {"ok": True, "added": add_to_plan(items, group=FIRST_GROUP, by="setup")}


def host_os():
    return "win" if WIN else "mac" if sys.platform == "darwin" else "linux"


# ---------------------------------------------------------------- views
def all_records():
    out = []
    if RECORDS.exists():
        for d in sorted(RECORDS.iterdir()):
            r = read_json(d / "meta.json", None)
            if r:
                out.append(r)
    return out


def compute_stats(recs=None):
    by_topic, results = {}, {k: 0 for k in RESULTS}
    solved, total_ac_sec, ac_n, today = 0, 0, 0, 0
    today_s = datetime.now().strftime("%Y-%m-%d")
    for r in recs if recs is not None else all_records():
        if not r["attempts"]:
            continue
        for a in r["attempts"]:
            results[a["result"]] = results.get(a["result"], 0) + 1
        finals = [a for a in r["attempts"] if a["result"] in FINAL_RESULTS]
        last = finals[-1] if finals else r["attempts"][-1]
        t = r.get("topic") or "기타"
        v = by_topic.setdefault(t, {"tried": 0, "ac": 0, "sec": 0})
        v["tried"] += 1
        if last["result"] == "AC":
            v["ac"] += 1
            v["sec"] += last["elapsed_sec"]
            solved += 1
            total_ac_sec += last["elapsed_sec"]
            ac_n += 1
            if last.get("at", "").startswith(today_s):
                today += 1
    for v in by_topic.values():
        v["avg_min"] = round(v["sec"] / v["ac"] / 60) if v["ac"] else None
        del v["sec"]
    return {"solved": solved, "today": today, "avg_min": round(total_ac_sec / ac_n / 60) if ac_n else None,
            "results": results, "by_topic": by_topic}


OUTCOMES = ("easy", "ok", "struggle", "fail")


def skill_view():
    """The 실력 tab: every track with its round-by-round ladder history, plus finished rounds per day."""
    cat, recs = catalog(), all_records()
    evs = ladder_events(recs, cat)
    st, g = compute_ladder(evs)
    tracks = []
    for k, s in st.items():
        hist = [e for e in evs if e["track"] == k]
        ac = [e for e in hist if e["result"] == "AC"]
        hints = [0, 0, 0, 0]
        for e in hist:
            hints[min(3, e["hint_level"])] += 1
        tracks.append({
            "track": k, "name": TRACK[k]["name"], "level": s["level"], "tier": level_tier(s["level"]),
            "rounds": s["rounds"], "streak": s["streak"], "settled": s["settled"],
            "need": UP_STREAK if s["settled"] else 1, "last_at": s["last_at"],
            "start": hist[0]["before"] if hist else s["level"],
            "outcomes": {o: sum(e["outcome"] == o for e in hist) for o in OUTCOMES}, "hints": hints,
            "avg_min": round(sum(e["elapsed_sec"] for e in ac) / len(ac) / 60) if ac else None,
            "target_min": round(sum(e["target_min"] for e in ac) / len(ac)) if ac else None,
            "history": [{"id": e["id"], "title": cat.get(str(e["id"]), {}).get("title", ""),
                         "tier": cat.get(str(e["id"]), {}).get("tier", ""), "at": e["at"], "result": e["result"],
                         "outcome": e["outcome"], "before": e["before"], "after": e["after"],
                         "min": round(e["elapsed_sec"] / 60), "target_min": e["target_min"],
                         "hint": e["hint_level"], "peeked": e["peeked"]} for e in hist]})
    days = {}
    for r in recs:
        for rd in rounds(r):
            d = (rd["at"] or "")[:10]
            if d:
                days[d] = days.get(d, 0) + 1
    return {"global_tier": shown_tier(g, evs, st), "tracks": tracks, "days": days, "today": datetime.now().strftime("%Y-%m-%d")}


def state_view():
    apply_due_retries()
    pl, cat, rec_list = plan(), catalog(), all_records()
    recs = {r["id"]: r for r in rec_list}
    sessions = all_sessions()
    queue = []
    before = solved_before_set()
    for q in pl["queue"]:
        info = problem_info(q["id"], cat)
        r = recs.get(q["id"])
        sess = sessions.get(str(q["id"]))
        status = r.get("status", "todo") if r else "todo"
        if status == "todo" and sess:
            status = "doing"
        last = r["attempts"][-1] if r and r["attempts"] else None
        queue.append({**q, **info, "status": status,
                      "last_result": last["result"] if last else None,
                      "last_elapsed": last["elapsed_sec"] if last else None,
                      "last_at": last.get("at") if last else None,
                      "attempts": len(r["attempts"]) if r else 0,
                      "solved_before": q["id"] in before and status == "todo" and not (r and r["attempts"]),
                      "feedback_status": r.get("feedback_status", "none") if r else "none"})
    act = read_json(DATA / "active.json", {})
    active = None
    if act.get("id") and str(act["id"]) in sessions:
        active = {**problem_info(act["id"], cat), **session_view(act["id"])}
    ov = read_json(OVERALL_PATH, {"status": "none"})
    ov_md = DATA / "coach" / "overall.md"
    evs = ladder_events(rec_list, cat)
    st, g = compute_ladder(evs)
    sync = sync_view()
    return {"settings": settings(), "groups": pl["groups"], "queue": queue, "active": active,
            "running": [int(k) for k, v in sessions.items() if v.get("running")],
            "next": next_pick(queue, pl["groups"], active, evs, cat), "ladder": ladder_view(st, g),
            "upcoming": upcoming(queue, pl["groups"], active, evs, cat),
            "global_tier": shown_tier(g, evs, st),
            "stats": compute_stats(rec_list), "langs": lang_view(), "ais": ai_view(), "results": RESULTS, "sync": sync,
            "os": host_os(), "start": {"suggest": suggest_level(sync["user"]), "min": LEVEL_MIN, "max": START_MAX},
            "overall": {**ov, "md": ov_md.read_text(encoding="utf-8") if ov_md.exists() else ""}}


def problem_view(pid):
    info = problem_info(pid)
    r = record(pid) or {"attempts": [], "status": "todo", "feedback_status": "none"}
    d = rec_dir(pid)
    atts = []
    for a in r["attempts"]:
        try:
            code = (d / a["code_file"]).read_text(encoding="utf-8")
        except OSError:
            code = ""
        atts.append({**a, "code": code})
    fb = d / "feedback.md"
    q = next((x for x in plan()["queue"] if x["id"] == int(pid)), None)
    return {"info": info, "record": {**r, "attempts": atts},
            "feedback": fb.read_text(encoding="utf-8") if fb.exists() else "",
            "draft": read_json(d / "draft.json", None), "session": session_view(pid),
            "solution": read_json(d / "solution.json", None), "qa": read_qa(pid),
            "plan_reason": q.get("reason", "") if q else "", "plan_why": q.get("why", "") if q else ""}


# ---------------------------------------------------------------- actions
def act_finish(body):
    pid = int(body["id"])
    result = body["result"]
    if result not in RESULTS:
        raise ValueError("잘못된 결과")
    lang = body.get("lang", "cpp")
    with LOCK:
        r = ensure_record(pid)
        d = rec_dir(pid)
        s = read_json(session_path(pid), None)
        if r.get("status") == "done":
            # a double click would add a 0-second round and overwrite the last round's next_step
            raise ValueError("이미 끝난 문제예요. 다시 풀려면 다시 풀기를 누르세요")
        if result in FINAL_RESULTS and r.get("hint_status") == "running":
            raise ValueError("힌트를 받는 중이에요. 힌트가 나온 뒤에 기록하세요")
        elapsed = session_elapsed(s) if s else int(body.get("elapsed", 0))
        n = len(r["attempts"]) + 1
        code_file = f"attempt_{n}.{LANGS.get(lang, {'ext': 'txt'})['ext']}"
        (d / code_file).write_text(body.get("code", ""), encoding="utf-8", newline="\n")
        r["attempts"].append({"n": n, "result": result, "elapsed_sec": elapsed, "at": now_iso(),
                              "lang": lang, "code_file": code_file, "memo": body.get("memo", ""),
                              "hint_used": bool(body.get("hint_used")), "hints": len(current_hints(r))})
        rnd = None
        if result in FINAL_RESULTS:
            r["status"] = "done"
            rnd = hint_round(r) - 1
            if s:
                session_path(pid).unlink(missing_ok=True)
            act = read_json(DATA / "active.json", {})
            if act.get("id") == pid:
                write_json(DATA / "active.json", {})
        save_record(pid, r)
    if rnd is not None:
        ladder_step(pid, rnd)
        start_feedback(pid)
    return {"ok": True, "final": result in FINAL_RESULTS, "n": n}


def act_skip(body):
    pid = int(body["id"])
    with LOCK:
        r = ensure_record(pid)
        r["status"] = "skipped" if body.get("skip", True) else "todo"
        save_record(pid, r)
    return {"ok": True}


def act_retry(body):
    pid = int(body["id"])
    with LOCK:
        r = ensure_record(pid)
        if r.get("feedback_status") == "running":
            # the next verdict would overwrite next_step before this round's feedback picks its problems
            raise ValueError("피드백을 다 받은 뒤에 다시 풀 수 있어요")
        r["status"] = "todo"
        save_record(pid, r)
        pl = plan()
        q = next((x for x in pl["queue"] if x["id"] == pid), None)
        if q and q.pop("retry_after", None):
            write_json(DATA / "plan.json", pl)
    return start_session(pid)


def act_plan_add(body):
    pid = int(body["id"])
    item = {"id": pid, "title": body.get("title", "").strip(), "tier": body.get("tier", "").strip(),
            "topic": body.get("topic", "").strip(), "reason": body.get("reason", "").strip()}
    with LOCK:
        cat = catalog()
        cur = cat.get(str(pid), {})
        for k in ("title", "tier", "topic"):
            if item[k]:
                cur[k] = item[k]
        cat[str(pid)] = cur
        write_json(DATA / "problems.json", cat)
    added = add_to_plan([item], group=body.get("group") or "직접 추가", by="user")
    return {"ok": True, "added": added}


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def send(self, code, obj=None, ctype="application/json", raw=None):
        data = raw if raw is not None else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def foreign(self):
        """Refuse requests a web page could send through the browser: another site POSTing here (CSRF; /api/run
        compiles and runs what it gets) or a hostname rebound to 127.0.0.1 (DNS rebinding). Binding to 127.0.0.1
        alone stops neither. curl sends no Origin and is still allowed."""
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        origin = self.headers.get("Origin")
        if self.headers.get("Host") in hosts and (origin is None or origin.removeprefix("http://") in hosts):
            return False
        self.send(403, {"error": "forbidden"})
        return True

    def do_GET(self):
        path = self.path.split("?")[0]
        if self.foreign():
            return
        try:
            if path == "/api/state":
                return self.send(200, state_view())
            if path == "/api/stream":
                return self.send(200, stream_view())
            if path == "/api/skill":
                return self.send(200, skill_view())
            m = re.fullmatch(r"/api/problem/(\d+)", path)
            if m:
                return self.send(200, problem_view(m.group(1)))
            if path in ("/", "/index.html"):
                path = "/index.html"
            f = (STATIC / path.lstrip("/")).resolve()
            if STATIC in f.parents and f.is_file():
                ctype = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}.get(f.suffix, "text/plain")
                return self.send(200, ctype=ctype + "; charset=utf-8", raw=f.read_bytes())
            self.send(404, {"error": "not found"})
        except Exception as e:  # noqa: BLE001
            self.send(500, {"error": str(e)})

    def do_POST(self):
        path = self.path.split("?")[0]
        if self.foreign():
            return
        try:
            b = self.body()
            if path == "/api/session/start":
                start_session(b["id"])
                return self.send(200, session_view(b["id"]))
            if path == "/api/session/pause":
                with LOCK:
                    pause_session(b["id"])
                return self.send(200, session_view(b["id"]))
            if path == "/api/session/set":
                with LOCK:
                    set_session_time(b["id"], b.get("sec", 0), bool(b.get("pause")))
                return self.send(200, session_view(b["id"]))
            if path == "/api/session/reset":
                with LOCK:
                    session_path(b["id"]).unlink(missing_ok=True)
                return self.send(200, {"ok": True})
            if path == "/api/draft":
                write_json(rec_dir(b["id"]) / "draft.json",
                           {k: b.get(k, "") for k in ("code", "lang", "memo", "input", "expected")})
                return self.send(200, {"ok": True})
            if path == "/api/run":
                r = run_code(b.get("lang", "cpp"), b.get("code", ""), b.get("input", ""), expected=b.get("expected"))
                if len(r.get("stdout", "")) > RUN_SHOW:
                    r["stdout"], r["truncated"] = r["stdout"][:RUN_SHOW], True
                return self.send(200, r)
            if path == "/api/finish":
                return self.send(200, act_finish(b))
            if path == "/api/skip":
                return self.send(200, act_skip(b))
            if path == "/api/retry":
                act_retry(b)
                return self.send(200, session_view(b["id"]))
            if path == "/api/hint":
                return self.send(200, act_hint(b))
            if path == "/api/ask":
                return self.send(200, act_ask(b))
            if path == "/api/ask/clear":
                return self.send(200, act_ask_clear(b))
            if path == "/api/plan/add":
                return self.send(200, act_plan_add(b))
            if path == "/api/plan/refill":
                return self.send(200, refill_plan())
            if path == "/api/settings":
                return self.send(200, save_settings(b))
            if path == "/api/keys":
                return self.send(200, save_keys(b))
            if path == "/api/setup/plan":
                return self.send(200, first_plan(b))
            if path == "/api/sync":
                if solvedac.load_creds(DATA) is None:
                    return self.send(400, {"error": "설정에서 solved.ac 앱 키를 먼저 넣어 주세요"})
                start_sync(refresh_all=bool(b.get("refresh_all")))
                return self.send(200, {"ok": True})
            m = re.fullmatch(r"/api/feedback/(\d+)", path)
            if m:
                if start_feedback(m.group(1)) is None:
                    return self.send(400, {"error": "기록된 시도가 없습니다"})
                return self.send(200, {"ok": True, "status": "running"})
            m = re.fullmatch(r"/api/solution/(\d+)", path)
            if m:
                if not start_solution(m.group(1), force=True):
                    return self.send(400, {"error": "기록된 시도가 없습니다"})
                return self.send(200, {"ok": True, "status": "running"})
            if path == "/api/overall":
                if read_json(OVERALL_PATH, {}).get("status") != "running":
                    write_json(OVERALL_PATH, {"status": "running", "at": now_iso()})
                    threading.Thread(target=overall_job, daemon=True).start()
                return self.send(200, {"ok": True, "status": "running"})
            self.send(404, {"error": "not found"})
        except ValueError as e:   # a request the server refuses, with the reason for the student
            self.send(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001
            self.send(500, {"error": str(e)})


# AI jobs kept in a record's meta.json as <kind>_status (set_job); Q&A and the overall review have their own files
RECORD_JOBS = {"feedback": "feedback", "solution": "model answer", "hint": "hint"}
STOPPED = "서버 재시작으로 중단됨"


def running_jobs():
    """AI jobs marked running on disk, as [(label, stop)] where stop() marks one as cut off by a restart.
    recover_stale_jobs stops them all at start-up; sync.py's wait waits until there are none."""
    jobs = []
    for r in all_records():
        pid = r["id"]
        for kind, name in RECORD_JOBS.items():
            if r.get(f"{kind}_status") == "running":
                jobs.append((f"{pid} {name}", lambda pid=pid, kind=kind: set_job(pid, kind, "error", f"{STOPPED} — 다시 요청하세요")))
        if read_qa(pid)["status"] == "running":
            jobs.append((f"{pid} question", lambda pid=pid: write_json(
                qa_path(pid), {**read_qa(pid), "status": "error", "error": f"{STOPPED}. 다시 물어보세요"})))
    if read_json(OVERALL_PATH, {}).get("status") == "running":
        jobs.append(("overall review", lambda: write_json(OVERALL_PATH, {"status": "error", "error": STOPPED})))
    return jobs


def recover_stale_jobs():
    """Jobs and a sync still marked running when the server stopped become errors."""
    for _, stop in running_jobs():
        stop()
    if read_json(SYNC_PATH, {}).get("status") == "running":
        write_json(SYNC_PATH, {"status": "error", "error": STOPPED})


def main():
    for f in (sys.stdout, sys.stderr):  # a Windows console or log may not take every character
        f.reconfigure(errors="replace")
    port = int(os.environ.get("PORT", sys.argv[1] if len(sys.argv) > 1 else 8765))
    RECORDS.mkdir(parents=True, exist_ok=True)
    recover_stale_jobs()
    if start_sync():
        print("Started solved.ac sync")
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"Kote Coach running → http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped")


if __name__ == "__main__":
    main()
