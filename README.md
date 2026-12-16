# 코테 코치 (Kote Coach)

백준 문제로 기업 코딩테스트를 연습하는 로컬 웹앱이에요. VS Code처럼 생긴 화면에서 문제를 풀고, 결과를 기록하면 AI 코치가 피드백과 모범 답안을 써 줘요. 다음 문제는 푼 결과에 맞춰 난이도와 유형을 바꿔 가며 골라 줘요.

- 유형별 난이도 사다리: 잘 풀면 올라가고 막히면 내려가요 (정답률 85% 근처를 목표로 해요).
- 유형 섞기: 같은 유형이 연달아 나오지 않고, 아직 안 해 본 유형이 먼저 나와요.
- 풀기 전에는 유형과 티어를 숨겨요. 어떤 방법으로 풀지 스스로 알아보는 연습이에요.
- 힌트 3단계(접근 방향 / 핵심 아이디어 / 의사코드), 막혔던 문제는 며칠 뒤 복습.
- 코드는 컴퓨터에서 바로 컴파일하고 예제로 실행해 볼 수 있어요 (C++, C, Python, Java).

모든 것이 내 컴퓨터에서만 돌아가요. 서버는 `127.0.0.1`에만 열리고, 기록은 `data/` 폴더에 저장돼요.

## 준비물

| 무엇 | 왜 | 설치 |
|---|---|---|
| Python 3.10 이상 | 서버 (추가 패키지 없음) | [python.org](https://www.python.org/downloads/). Windows는 설치할 때 "Add to PATH"를 체크하세요. |
| 컴파일러 | 코드 실행 | C/C++: Linux `sudo apt install g++`, macOS `xcode-select --install`, Windows [MSYS2](https://www.msys2.org)에서 `pacman -S mingw-w64-ucrt-x86_64-gcc` 후 `C:\msys64\ucrt64\bin`을 PATH에. Java: JDK 17 이상. Python은 따로 필요 없어요. |
| AI CLI 하나 | 피드백, 힌트, 모범 답안, 질문 | [Claude Code](https://code.claude.com/docs), [Gemini CLI](https://github.com/google-gemini/gemini-cli), [Codex CLI](https://github.com/openai/codex) 중 하나. 설치하고 터미널에서 한 번 실행해 로그인해 두세요. 각자 자기 계정으로 돌아가요. |
| solved.ac 앱 키 | 문제 정보와 추천 | [solved.ac 개발자 페이지](https://backstage.solved.ac/ko/developer/apps)에 로그인해서 새 앱을 만들면 Client ID와 Client Secret이 나와요. |
| Git (선택) | 저장소 받기, 기록 동기화 | 기록을 여러 컴퓨터에서 쓰고 싶을 때만 필요해요. |

AI CLI가 없어도 문제를 풀고 기록할 수는 있지만, 피드백과 힌트는 받을 수 없어요.

## 실행

```sh
git clone https://github.com/bogamie/baekjoon-recommender.git
cd baekjoon-recommender
make            # 서버를 켜고 브라우저를 열어요 → http://127.0.0.1:8765
```

Windows에서는 `make` 대신 `kote`를 써요 (`kote`, `kote stop`, …). Windows에는 `make`가 기본으로 없고, `kote.cmd`는 Python만 있으면 돌아요. 둘 다 같은 `coach/run.py`를 실행해요. WSL에서는 `make` 그대로 쓰면 돼요.

처음 열면 **시작하기** 화면이 나와요. 다섯 단계를 따라가면 첫 계획이 만들어져요.

1. solved.ac 앱 키를 넣어요. 키는 이 컴퓨터의 `data/solvedac.json`에만 저장돼요.
2. 백준 아이디를 넣어요 (선택). 이미 맞힌 문제는 계획에서 빠지고, 티어로 시작 난이도를 추천해요.
3. 목표 기업과 시험 날짜를 골라요 (선택). 코치가 그 기업의 시험 형식에 맞춰 봐 줘요.
4. 언어와 AI 코치를 골라요. 컴파일러와 CLI가 설치돼 있는지도 여기서 확인해요.
5. 시작 난이도를 정하고 첫 계획을 만들어요. 유형마다 한 문제씩 골라요.

| 명령 | 하는 일 |
|---|---|
| `make` | 기록을 받아오고, 서버를 켜고, 브라우저를 열어요 |
| `make stop` | AI 작업이 끝나길 기다렸다가 서버를 끄고, 타이머를 멈추고, 기록을 올려요 |
| `make restart` | 서버만 다시 켜요 |
| `make status` / `make log` | 켜져 있는지 확인 / 서버 로그 보기 |
| `make PORT=9000` | 다른 포트로 실행 |
| `make setup REPO=<url>` | 기록을 내 private 저장소에 연결해요 (아래 참고) |

## 기록 동기화 (선택)

기록은 기본으로 이 컴퓨터의 `data/`에만 저장돼요. 여러 컴퓨터에서 이어서 풀고 싶다면 **비어 있는 private 저장소**를 하나 만들고 연결하세요.

```sh
make setup REPO=https://github.com/<나>/<기록-저장소>.git      # Windows: kote setup <url>
```

그다음부터 `make`는 기록을 받아오고, `make stop`은 하루에 커밋 하나로 올려요. 다른 컴퓨터에서는 코드를 받은 뒤 **시작하기 화면에서 설정하기 전에** 같은 명령을 먼저 실행하세요. 그러면 계획, 기록, 설정을 그대로 받아 와서 어느 컴퓨터에서든 같은 다음 문제가 나와요. 시작하기에서 첫 계획을 먼저 만들면 양쪽에 기록이 생겨서 연결이 거부돼요. solved.ac 키는 올라가지 않으니 컴퓨터마다 다시 넣어 주세요. 두 컴퓨터에서 동시에 풀어서 기록이 갈라지면 아무것도 덮어쓰지 않고 알려 줘요.

기록 저장소는 꼭 private으로 만드세요. 풀이 코드와 피드백이 들어 있어요.

## 알아 둘 것

- 백준 채점 결과, 문제 지문, 예제는 가져오지 않아요 (BOJ와 solved.ac 페이지를 긁어 오지 않아요). 백준에 제출하고 나온 결과를 직접 고르고, 예제는 붙여 넣어 주세요.
- 문제 정보와 추천은 solved.ac 공개 API(v4)만 써요.
- 편집기(Monaco), 아이콘, 글꼴은 CDN에서 받아 오니 인터넷 연결이 필요해요.
- AI 코치가 설명하는 오답 원인은 코드를 보고 추론한 것이지, 숨은 테스트를 돌려 본 결과가 아니에요.
- Windows 지원은 코드에는 들어 있지만 아직 실제 Windows에서 충분히 써 보지 않았어요. 문제가 있으면 이슈로 알려 주세요.

## 개발

코드 구조와 동작 규칙은 [`docs/server.md`](docs/server.md)와 [`docs/ui.md`](docs/ui.md)에 있어요. Python 표준 라이브러리만 쓰고, 화면은 `coach/static/index.html` 한 파일이에요.
