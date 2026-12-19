# Kote Coach — local Baekjoon practice tracker with AI coaching

Details live in two docs. Read the matching section before changing an area, and update it in the same change:
- `docs/server.md`: the data model with full schemas, every flow (timer, finish, run, AI coach, hints, model answer, Q&A, difficulty ladder, reviews, recommendations, sync), the solved.ac API, the HTTP API, Windows support, and the desktop app.
- `docs/ui.md`: the UI concept and every screen, plus palette, type, corners, motion, Monaco and tooltips.

## Context
- The app was built on 2026-12-04 for the AhnLab coding test, which is over. Since 2026-12-06 (user decision) the target is **company coding tests in general, mixed**:
  - general companies (Kakao, Naver, …): mostly Programmers-style `solution` functions, varied topics, efficiency;
  - **Samsung SW 역량테스트**: 2 problems in 3 h, stdin/stdout, grid simulation, BFS, backtracking, all test cases must pass.
- **The user practices on Baekjoon (BOJ) problems by choice.** Do not add Programmers problems or support. Claude did this once without asking, and the user had it reverted. Samsung past problems on BOJ are fine.
- In this folder, Claude is the user's 1:1 coding-test coach. Talk to the user in **Korean**.
- Before changing direction or scope (platform, plan difficulty, big refactors, the UI concept), **ask first**.
- Skill level: solved.ac B3. About 11 S1–G5 problems are solved in the app (BFS/backtracking), often with level-3 hints; 15649 was given up. Main language C++. Adjust the plan if the user says it's too hard or too easy.

## Run
```
make            # start server in background + open browser → http://127.0.0.1:8765
make stop       # wait for AI jobs, stop, pause timers, push data
make restart    # stop + start without syncing (after code edits)
make sync       # sync data only · make setup REPO=<url>: connect data/ to a private repo
make status | make log
make dev        # foreground (Ctrl+C to stop)
make PORT=9000  # other port
make app        # Ubuntu desktop app (.deb, Electron in desktop/; branch desktop-app)
```
- Python standard library only (no pip installs; 3.10+).
- The server binds to 127.0.0.1 and checks `Host`/`Origin` (CSRF, DNS rebinding).
- The PID and log go in `.server.pid` / `.server.log`.
- Every target is `coach/run.py <command> [port]`. `kote.cmd` runs the same on Windows without WSL, which has not been tested on a real Windows machine yet (see docs/server.md).

## Git and sync (user decisions 2026-12-07)
- Remote: `origin` = github.com/bogamie/kote-coach (renamed from `baekjoon-recommender` on 2026-12-18), **public** since 2026-12-16 (user decision: let others use the app). Never commit personal data or secrets to `main`.
  - Its first 21 commits are an older Spring Boot recommender by the user; keep them.
  - The local history was rewritten on 2026-12-07. The pre-rewrite history is kept locally as `backup/pre-rewrite`; never push it.
- **Commit count and authorship matter to the user.**
  - Commits are authored by the user only: **no `Co-Authored-By` trailer**, no extra commits.
  - Group small changes into meaningful commits, and ask before committing.
- `data/` is its own clone of the **private** repo github.com/bogamie/kote-data (ignored by `main`; moved there from a `data` branch of the public repo on 2026-12-16), so records never add commits to `main` and stay private. Other users' `data/` stays local until they run `make setup REPO=<url>`.
  - `coach/sync.py` keeps one commit per day (`Data YYYY-MM-DD`, amended and pushed with `--force-with-lease`).
  - `make` pulls first; `make stop` pauses running timers before it pushes.
  - If both computers changed data since the last sync, it warns and changes nothing; merge by hand.
- A fresh clone needs `make setup REPO=https://github.com/bogamie/kote-data.git`, then copy `data/solvedac.json` by hand. The same command moves an old-layout `data/` (a worktree) over.

## Layout
| Path | What |
|---|---|
| `coach/run.py` | start/stop/sync launcher for Linux, macOS and Windows (`Makefile` and `kote.cmd` call it) |
| `coach/server.py` | HTTP server (ThreadingHTTPServer), API routes, storage, timer sessions, code runner, AI coach jobs, solved.ac sync, difficulty ladder and next-problem picking |
| `coach/sync.py` | data sync with the `data/` repo (setup, pull, push, wait for AI jobs) |
| `coach/solvedac.py` | solved.ac API v4 client |
| `coach/static/index.html` | **Single-file UI** (HTML+CSS+JS; Monaco, Codicons and fonts from CDNs). Keep it a single file. |
| `desktop/` | Electron window for Ubuntu (`make app` → .deb); Node is needed only here, the server stays stdlib Python |
| `docs/` | `server.md`, `ui.md` (see top) |
| `data/` | all user state (JSON + code files), its own git repo when connected; `cache/` and `solvedac.json` are git-ignored there |

## Data model (`data/`, full schemas in docs/server.md)
- `settings.json`: exam name/date (optional), BOJ `handle`, `language` (`cpp`/`c`/`py`/`java`), `ai` (`claude`/`gemini`/`codex`), `targets[]` (companies), `start_level`, `setup_seen[]`/`setup_done` (시작하기).
- `problems.json`: the catalog `{id: {title, tier, topic, level, tags[], synced_at, track?}}`.
- `plan.json`: `groups[]` and an ordered `queue[]`.
  - `reason` is shown **before** solving and must not give the technique away; `why` is shown after the verdict.
  - Solved problems stay in the queue, because the 지난 풀이 sidebar lists only queue items.
- `records/<id>/`:
  - `meta.json`: status, attempts, hints, job statuses, the ladder's `next_step`.
  - `attempt_N.<ext>`: the code of each attempt.
  - `feedback.md`, `solution.json`, `qa.json`, `draft.json`, `session.json`.
- `active.json`, `coach/overall.md|json`, `cache/` (tags, solved list, sync status).
- `solvedac.json`: **solved.ac app credentials. Never print, log, or share them.** chmod 600 and git-ignored. To check them, only test whether the values are empty.
- Results are `AC WA TLE MLE RE CE GIVEUP`. `AC` and `GIVEUP` are final: they end a round.

## How it works (summary; docs/server.md has the rules)
- **Timer**: a session starts on the first edit, the BOJ link, or the button. Starting another problem pauses the running one.
  - Right-click the timer to reset it or type minutes. Only a live session can be changed, never past attempts, because time feeds the ladder.
- **Finish**: a verdict appends an attempt. A final verdict ends the round, runs `ladder_step`, then feedback and then the model answer, in one thread so they agree.
- **Local run**: compile and run with a 5 s limit, a 4 MB output cap and a 256 MB stack.
- **AI coach**: `call_ai` runs the CLI chosen in settings with the prompt on stdin. Claude Code streams answers live.
  - The coach has no memory, so every prompt carries what it needs.
  - `COACH_RULES` covers both test styles and the student's naming habits.
- **Hints**: 3 levels per round (접근 방향 / 핵심 아이디어 / 의사코드). They never hand over the answer code, and they feed the ladder's outcome.
- **코치에게 질문**: chat for finished problems only. It is saved, but never used in evaluations (user decision).
- **Difficulty ladder** (user decisions 2026-12-06, from a literature review):
  - The server picks the direction per track (2-up/1-down, settles near 85% AC) and the coach picks the problem, verified via solved.ac.
  - Next-pick interleaves tracks, with tracks not practised yet first.
  - Hard stops (give-up, hint 3, peeking) schedule spaced reviews, which are cancelled once a later easy solve shows they aren't needed.
- **Overall review**: diagnosis, plan and checklist; its recommendations go to `약점 보완`.
- **solved.ac**: API v4 with app keys.
  - Collect data **only through the API**: no scraping of BOJ or solved.ac, so verdicts are entered by hand.
  - Respect the rate limits, and don't use the solved.ac name or logo for the app.

## UI rules (user decisions; docs/ui.md has every screen)
- One IDE-like shell copying the VS Code look (Monaco + Codicons), minimal and calm, neutral dark greys, **no blue**.
  - Little UI text: icons + tooltips.
  - `corner-shape: squircle` everywhere.
  - The editor area is empty with no tab open.
  - Motion only for waiting states (exceptions the user asked for: a 실력 track opening, focus mode's fade).
  - **Focus mode** (2026-12-19): while the open code tab's timer runs, everything but the editor with its tab strip, the bottom panel and the timer turns pure `#000` (hovering the status bar or an empty coach panel brings it back) and the editor slides over the activity bar and sidebar (nothing brings them back until the timer stops); the coach panel stays lit once the round has a hint.
  - Waiting: a spinning codicon in an icon slot; a `.think` line (`thinkLine`) for a waiting message in content, never a spinner beside text (2026-12-16).
- Before changing the concept, confirm with ASCII previews and the frontend-design skill.
- Tier, topic, tags and `why` stay **hidden while solving** and appear after the verdict, because showing the technique first cancels the interleaving benefit.
- No manual problem adding and no skipping in the UI: `/api/plan/add` and `/api/skip` are for the terminal.
- **시작하기** (first run, 2026-12-16): a Get Started-style tab for new users (keys, handle, target companies, language/AI, start level → a first plan of one problem per track, no AI). It never opens for existing data.

## Coaching from the terminal (when the user asks Claude directly)
1. Read `data/records/*/meta.json` and the attempt code files.
   - Ground praise and fixes in actual code lines.
   - Comment on time against `target_min` (S 25, G5 35, G4 45, G3 60 min).
2. To recommend a problem, add it to `problems.json` (with `track`) and put it at the **front** of the `plan.json` queue.
   - Respect the ladder level of its track.
   - Verify it via `coach/solvedac.py`, not from memory.
   - Skip problems already solved (`data/cache/solved.json`) or already planned.
3. Written feedback can go into `records/<id>/feedback.md`; the web UI shows it right away.
4. Prefer habits and standard templates over long theory.
   - Judge simulation problems by Samsung standards (missed conditions, step order) and others by general-company standards (recognizing the type, efficiency).
   - Never flag naming. The student likes `[ny][mx]` on non-square grids; only a real row/column swap is a bug.

## Testing
- Never test against the real `data/`.
  - Copy `coach/` and `data/` to the session scratchpad, drop `solvedac.json` from the copy, and run the server there on another port (e.g. 8799).
  - Stop it by its PID from `ss -ltnp`. Never use `pkill -f` with a pattern: it matches the calling shell and kills it.
- solved.ac logic: monkeypatch `solvedac.get`/`problem` with spec-shaped fake responses. Do real API checks with only a handful of calls.
- UI: there are no URL routes, so drive the page with `puppeteer-core` installed in the scratchpad (not in the project).
  - Call page globals (`openTab`, `ACT`, `UI`, `PR`, `LO`) with `page.evaluate`, and screenshot.
  - Use `deviceScaleFactor` 2–4 to check corners and spacing.
  - Top-level `let` globals such as `ST` are not on `window`.
  - Copy `index.html` into the scratch copy; don't symlink it.
- AI flows without real calls: put a fake `claude` script first on `PATH`.
  - It must answer each prompt kind (feedback, overall, hint, solution and its fix round, Q&A) in a form the parsers accept.
  - With `stream-json` in its arguments, it must print `stream_event` deltas and a final `result` line.

## Known limitations
- BOJ verdicts, problem statements, and samples cannot be fetched. The user enters results and pastes samples.
- The AI's explanation of a WA is inferred from the code, not from running hidden tests.
- Test format facts in `COACH_RULES` come from public anecdotes, not official sources.
