#!/usr/bin/env python3
"""Start, stop and sync Kote Coach on Linux, macOS and Windows.

  make <command> [PORT=9000]          Linux/macOS (the Makefile calls this file)
  kote <command> [port]               Windows (kote.cmd calls this file)
  python3 coach/run.py <command> [port]

  up        pull data, start the server in the background, open the browser (default)
  start     start the server in the background
  stop      wait for AI jobs, stop the server, pause timers, push data
  halt      stop the server only
  restart   halt + start, without syncing (after code edits)
  status    is it running?
  log       follow the server log
  open      open the browser
  dev       run in the foreground (Ctrl+C to stop)
  sync      sync data only
  setup URL connect data/ to your own private repository (records stay local until then)
"""
import os
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PID = ROOT / ".server.pid"
LOG = ROOT / ".server.log"
SERVER = ROOT / "coach" / "server.py"
SYNC = ROOT / "coach" / "sync.py"
WIN = os.name == "nt"
# children read and write utf-8 even where the system code page is cp949
ENV = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def alive(pid):
    if WIN:
        # os.kill(pid, 0) would terminate the process on Windows; ask for its exit code instead
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        got = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return bool(got) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def running():
    """The server's pid if it is running, else None."""
    try:
        pid = int(PID.read_text().strip())
    except (OSError, ValueError):
        return None
    return pid if alive(pid) else None


def listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def sync(cmd, *args):
    return subprocess.run([sys.executable, str(SYNC), cmd, *args], cwd=ROOT, env=ENV).returncode


def start(port):
    url = f"http://127.0.0.1:{port}"
    if running():
        print(f"Already running → {url}")
        return 0
    if listening(port):
        print(f"Port {port} is used by another program (make PORT=9000 picks another)")
        return 1
    kw = {"cwd": ROOT, "env": ENV, "stdin": subprocess.DEVNULL, "stderr": subprocess.STDOUT}
    if WIN:
        # its own hidden console: survives closing the terminal, and g++ or the AI CLI open no windows
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True  # like nohup: survives closing the terminal
    with open(LOG, "wb") as log:
        p = subprocess.Popen([sys.executable, str(SERVER), str(port)], stdout=log, **kw)
    PID.write_text(str(p.pid))
    # done as soon as it accepts connections (about 0.1 s; this used to be a fixed 0.7 s wait)
    end = time.monotonic() + 5
    while p.poll() is None and not listening(port) and time.monotonic() < end:
        time.sleep(0.03)
    if p.poll() is None:
        print(f"Server started → {url}")
        return 0
    print("Server failed to start. Log:")
    print(LOG.read_text(encoding="utf-8", errors="replace"))
    PID.unlink(missing_ok=True)
    return 1


def halt():
    pid = running()
    if pid:
        if WIN:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            import signal
            os.kill(pid, signal.SIGTERM)
        print("Server stopped")
    else:
        print("No server running")
    PID.unlink(missing_ok=True)
    return 0


def stop():
    if running():
        sync("wait")
    halt()
    sync("pause")
    sync("push")
    return 0


def status(port):
    print(f"Running → http://127.0.0.1:{port}" if running() else "Not running")
    return 0


def open_browser(port):
    url = f"http://127.0.0.1:{port}"
    try:
        if WIN:
            os.startfile(url)
            return 0
        # through the desktop's opener with its output silenced: a browser started straight from here
        # prints its own warnings into the terminal (Chrome's sandbox notice on Ubuntu, for one)
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        subprocess.Popen([opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return 0
    except OSError:
        pass
    if not webbrowser.open(url):
        print(f"Open {url} in a browser")
    return 0


def follow_log():
    try:
        with open(LOG, encoding="utf-8", errors="replace") as f:
            for line in f.readlines()[-50:]:
                print(line, end="")
            while True:
                line = f.readline()
                if line:
                    print(line, end="", flush=True)
                else:
                    time.sleep(0.5)
    except FileNotFoundError:
        print("No log yet")
    except KeyboardInterrupt:
        pass
    return 0


def dev(port):
    try:
        return subprocess.run([sys.executable, str(SERVER), str(port)], cwd=ROOT, env=ENV).returncode
    except KeyboardInterrupt:
        return 0


def main():
    for f in (sys.stdout, sys.stderr):  # a Windows console may not take every character
        f.reconfigure(errors="replace")
    args = sys.argv[1:]
    cmd = args[0] if args else "up"
    if cmd == "setup":
        return sync("setup", *args[1:2])
    port = int(args[1]) if len(args) > 1 else int(os.environ.get("PORT") or 8765)
    if cmd == "up":
        sync("pull")
        return start(port) or open_browser(port)
    actions = {
        "start": lambda: start(port), "stop": stop, "halt": halt,
        "restart": lambda: halt() or start(port), "status": lambda: status(port),
        "log": follow_log, "open": lambda: open_browser(port), "dev": lambda: dev(port),
        "sync": lambda: sync("pull") and 0,
    }
    if cmd not in actions:
        print(__doc__)
        return 2
    return actions[cmd]()


if __name__ == "__main__":
    sys.exit(main())
