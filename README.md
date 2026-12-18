<h1 align="center">Kote Coach</h1>

<p align="center">Practise for company coding tests on <a href="https://www.acmicpc.net">Baekjoon</a>, with a coach that picks your next problem.<br>
<sub>The interface is in Korean.</sub></p>

<p align="center">
  <strong>English</strong> · <a href="README.ko.md">한국어</a>
</p>

<p align="center">
  <a href="#install">Install</a> •
  <a href="#how-the-next-problem-is-picked">How it works</a> •
  <a href="#faq">FAQ</a>
</p>

![One round: run the sample, record the verdict, read the feedback](docs/images/round.gif)

## Why

Pick a problem by its tag and you know the technique before you read the first line. Get stuck and the nearest blog post hands you the whole answer. Fifty problems later, you still can't say which topics are weak.

Kote Coach hides the topic until you finish, gives hints that stop short of the code, and picks your next problem from how the last one went.

## Features

### Topics stay hidden

You see the problem number, the title and a target time. The tier, the topic and the tags appear only after your verdict, so you learn to recognise the type yourself, as you must in a real test.

### Hints, not answers

Stuck? Ask for a hint. There are three levels: the direction, the key idea, then pseudocode. None of them is code, and each one counts when the app decides how hard your next problem is.

![Solving a problem: editor, sample run and a hint](docs/images/solve.png)

### Run before you submit

Paste the sample into the **예제** panel and press <kbd>Ctrl</kbd>+<kbd>Enter</kbd>. C++, C, Python and Java run on your computer with a 5-second limit and a large stack, like BOJ.

### Feedback on your own code

After the verdict the coach writes feedback that points at your own lines: what worked, what to fix, how your time compared with the target. A model answer follows. It is checked against your sample, with notes linked to its lines. You can then ask the coach about any part of either.

| Feedback and a question | Model answer |
|---|---|
| ![Feedback with a question to the coach](docs/images/feedback.png) | ![Model answer with notes](docs/images/answer.png) |

### The next problem adapts

Each topic has its own level. Solve easily and that topic gets harder; give up and it gets easier, and the problem comes back a few days later. Topics are mixed, so the same one rarely comes twice in a row.

![Progress: a level per topic, the last 20 problems of each, and a calendar](docs/images/skill.png)

## How the next problem is picked

- **Easy, ok, struggle, fail.** A solve within the target time and without hints is *easy*. One hint, within the target time, is *ok*. Two or more hints, going over the target, or looking at another solution is a *struggle*. Giving up is a *fail*.
- **Two easy solves move a topic up.** A fail moves it down. Until a topic settles, it moves faster: one easy solve raises it, and a fail drops it two tiers. This keeps you solving about 85% of your problems, the success rate [Wilson et al. (2019)](https://doi.org/10.1038/s41467-019-12552-4) suggest is best for learning.
- **Topics are mixed.** A topic waits after it has come up twice in your last six problems, and topics you haven't tried yet come first. Mixing topics helps you tell problem types apart ([Brunmair & Richter, 2019](https://doi.org/10.1037/bul0000209); [Rohrer et al., 2020](https://doi.org/10.1037/edu0000367)).
- **Hard problems come back.** After a give-up, the third hint level or a look at another solution, you get a similar problem a few days later and then the original again ([Cepeda et al., 2008](https://doi.org/10.1111/j.1467-9280.2008.02209.x)). If you later solve that topic easily, the review is dropped.
- **The coach picks the problem, the app checks it.** The coach suggests a problem at the new level, and the app checks its tier and tags with solved.ac before adding it.

None of these studies tested algorithm practice, so treat the numbers as a sensible starting point.

## Install

You need:

- **Python 3.10 or newer.** There are no packages to install.
- **A compiler** for your language: `g++` for C++, `gcc` for C, a JDK 17+ for Java. Python needs nothing extra.
- **One AI command-line tool**, signed in with your own account: [Claude Code](https://code.claude.com/docs), [Gemini CLI](https://github.com/google-gemini/gemini-cli) or [Codex CLI](https://github.com/openai/codex).
- **A solved.ac app key** for looking up problems. Sign in at the [solved.ac developer page](https://backstage.solved.ac/ko/developer/apps) and create an app to get a Client ID and a Client Secret.
- **An internet connection**, for the editor, icons and fonts.

Then follow the steps for your system.

<details>
<summary><strong>Linux (Ubuntu, Debian)</strong></summary>
<br>

```sh
sudo apt install python3 g++ make git
git clone https://github.com/bogamie/kote-coach.git
cd kote-coach
make
```

For Java, also run `sudo apt install openjdk-17-jdk`. Your browser opens at http://127.0.0.1:8765.

</details>

<details>
<summary><strong>macOS</strong></summary>
<br>

```sh
xcode-select --install
git clone https://github.com/bogamie/kote-coach.git
cd kote-coach
make
```

The first command installs `make`, `git` and a C/C++ compiler. If `python3 --version` shows a version older than 3.10, install Python from [python.org](https://www.python.org/downloads/). For Java, install a JDK 17 or newer from [Adoptium](https://adoptium.net). Your browser opens at http://127.0.0.1:8765.

Apple's compiler has no `<bits/stdc++.h>`, so include the standard headers you need (`<iostream>`, `<vector>`, …) instead.

</details>

<details>
<summary><strong>Windows</strong></summary>
<br>

1. Install [Python](https://www.python.org/downloads/). On the first installer screen, tick **Add python.exe to PATH**.
2. For C or C++, install [MSYS2](https://www.msys2.org), run `pacman -S mingw-w64-ucrt-x86_64-gcc` in the **MSYS2 UCRT64** terminal, and add `C:\msys64\ucrt64\bin` to your PATH. For Java, install a JDK 17 or newer from [Adoptium](https://adoptium.net) instead.
3. Install [Git for Windows](https://git-scm.com/download/win).
4. In PowerShell:
   ```powershell
   git clone https://github.com/bogamie/kote-coach.git
   cd kote-coach
   .\kote
   ```

Your browser opens at http://127.0.0.1:8765. Windows has no `make`, so use `.\kote` wherever this guide says `make` (see [Commands](#commands)). Windows support is less tested than Linux; please [open an issue](https://github.com/bogamie/kote-coach/issues) if something doesn't work. With WSL, follow the Linux steps instead.

</details>

## Getting started

The first time you open the app, a **시작하기** (Get Started) tab asks for five things:

1. **Your solved.ac app key.** It is checked, then saved only on this computer.
2. **Your BOJ username** (optional). Problems you have already solved are left out, and your tier suggests a starting level.
3. **Target companies and a test date** (optional). The coach judges your code by that company's test style.
4. **Language and AI coach.** The app checks that your compiler and AI tool are installed.
5. **A starting level.** Your first plan has one problem per topic.

## A practice round

1. Open the next problem from the **계획** (Plan) sidebar. Hover over it for its link on BOJ. The timer starts when you open that link or start typing.
2. Write your code, paste the sample and press <kbd>Ctrl</kbd>+<kbd>Enter</kbd>.
3. Stuck? Ask for a hint in the right-hand panel.
4. Submit your code on the BOJ website yourself, then record the verdict in the **판정** (Verdict) panel. A wrong answer keeps the timer running; "맞았습니다" or giving up ends the round.
5. Read the feedback and the model answer, ask about anything unclear, and open the next problem.

## Commands

Run these in the app folder.

| Linux, macOS | Windows | What it does |
|---|---|---|
| `make` | `.\kote` | Start the app and open the browser |
| `make stop` | `.\kote stop` | Stop the app, after any coach answer in progress |
| `make restart` | `.\kote restart` | Restart the app |
| `make status` | `.\kote status` | Check whether the app is running |
| `make log` | `.\kote log` | Show the app's log |
| `make PORT=9000` | `.\kote up 9000` | Use another port if 8765 is taken |
| `make setup REPO=<url>` | `.\kote setup <url>` | Keep your records in your own repository (below) |

<details>
<summary><strong>Practising on more than one computer</strong></summary>
<br>

Your records (plan, code, feedback, settings) live in the `data/` folder. To continue on another computer, keep them in a **private** GitHub repository of your own:

1. Create an empty **private** repository on GitHub. Your code and feedback will be in it, so don't make it public.
2. On the first computer, run `make setup REPO=https://github.com/<you>/<repository>.git`.
3. On the other computer, install the app and run the same command **before** finishing 시작하기, so it uses your records instead of making a new plan.

From then on, `make` downloads your latest records and `make stop` uploads them. Your solved.ac key is never uploaded, so enter it again on each computer. If you practised on both computers without syncing in between, the app warns you and changes nothing.

</details>

## FAQ

**Does my code leave my computer?**
Only to the AI tool you chose, under your own account, when you ask for a hint, feedback, a model answer or an answer to a question. The app itself listens only on `127.0.0.1`, and your records are uploaded only if you set up a repository.

**Can it read my BOJ verdicts or problem statements?**
No. The app never connects to BOJ, and neither the app nor the AI submits anything for you. You submit your code on the BOJ website yourself, then record the verdict here, and you paste the samples from the problem page. Problem data comes only from the official solved.ac API.

**Do I need an AI tool?**
No. Without one you still get the plan, the timer, local runs and the progress view. Hints, feedback and model answers need one.

**How does the coach know why my answer was wrong?**
It reads your code. It cannot see BOJ's hidden tests, so its explanation of a wrong answer is an informed guess.

## License

[MIT](LICENSE)
