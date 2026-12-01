"""Shared helpers for trio, team, lask, trio-mcp, trio-setup and trio-train (standard library only).

Installed next to the scripts that import it, so `import trio_common` works from a checkout (bin/)
and from the install directory alike.
"""
import fnmatch
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

DEFAULT_LOCAL_URL = "http://127.0.0.1:11434"
DEFAULT_LOCAL_MODEL = "qwen2.5-coder"
CLOUD_CLIS = ("claude", "grok", "gemini", "codex")
TEACHER_ORDER = ("grok", "gemini", "codex", "claude")
OUTPUT_CAP = 100_000
STDIN_PROMPT = "Carry out the instructions given above on stdin."   # the one fixed -p text for Gemini

# Keys the config file may set. Only names with these prefixes are ever exported, so a config file
# cannot override PATH, HOME, LD_PRELOAD and the like.
ALLOWED_PREFIXES = ("TRIO_", "TEAM_", "GASK_", "XASK_", "CASK_", "LASK_")
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

# (key, description) in the order they are written to a new config file
CONFIG_KEYS = (
    ("TEAM_OWNER", "your name, used in the rules given to every agent"),
    ("TEAM_LOCAL_URL", "Ollama-compatible endpoint of your local model"),
    ("TEAM_LOCAL_MODEL", "local model name"),
    ("TEAM_CLAUDE_MODEL", "model alias for Claude steps"),
    ("TRIO_REPOS", "folders searched by `trio <name>` (colon separated; semicolon on Windows)"),
    ("TRIO_TEACHERS", "CLIs that grade the local model in `trio train` (comma separated)"),
    ("TRIO_TRAIN", "1 = you agreed that sessions may train the local model (sends short excerpts of tracked files to your teacher CLIs); written by `trio setup --train`"),
    ("TRIO_TRAIN_EVERY_HOURS", "minimum hours between automatic training runs per repo"),
    ("TRIO_LOCAL_CMD", "command for the fourth pane (default: lask -i if a local model answers, else a shell)"),
    ("TRIO_STATUS", "1 = show context % and tokens in each agent's status row (set up by `trio setup`)"),
    ("TRIO_LESSONS_MAX_BYTES", "most lesson text injected into a local-model prompt"),
    ("TRIO_MCP_ROOTS", "extra folders (colon separated; semicolon on Windows) the MCP tools may run in, besides where trio-mcp starts"),
    ("TRIO_STDIN_WAIT", "seconds gask/xask/cask wait for the first byte of piped input before going on without it (unset = wait for the end)"),
    ("TRIO_NAME_AGENTS", "0 = do not start Claude Code with the project name (claude -n <folder>)"),
    ("TRIO_MCP_TIMEOUT", "seconds a trio-mcp tool call may run before it is stopped"),
)


# ---------- platform helpers (native Windows has no tmux, no process groups and no #! lines) ----------

def is_windows():
    """True on native Windows. One function so tests can switch it."""
    return os.name == "nt"


def home_dir():
    """The user's home folder. Windows uses %USERPROFILE% (the HOME variable is not what Windows tools use)."""
    if is_windows():
        return Path(os.environ.get("USERPROFILE") or os.path.expanduser("~"))
    return Path.home()


def read_text(path):
    """Text of a file written by any editor: UTF-8 with or without a BOM, LF or CRLF. Raises OSError."""
    with open(str(path), "rb") as fh:
        return fh.read().decode("utf-8-sig", "replace")


def write_text(path, text, mode=None):
    """Write UTF-8 text with LF line ends on every platform. `mode` is best effort (ignored where unsupported)."""
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    if mode is not None:
        best_effort_chmod(path, mode)


def best_effort_chmod(path, mode):
    try:
        os.chmod(str(path), mode)
    except (OSError, NotImplementedError):
        pass


def harden_env():
    """Windows: a bare program name must not be looked for in the current folder (a planted gemini.cmd or git.exe
    would run instead of the real one). This variable is inherited by every child we start, wt included."""
    if os.name == "nt":
        os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"


harden_env()


def _is_current_folder(entry, cwd_norm):
    """True when this PATH entry is the folder we are standing in, however it is spelled (\\\\?\\D:\\x, a UNC
    admin share, a short name, a link): the same file-system object, else the same normalised text."""
    try:
        if os.path.samefile(entry, "."):
            return True
    except OSError:
        pass
    try:
        return os.path.normcase(os.path.realpath(entry)) == cwd_norm
    except OSError:
        return False


def _which_windows(name, path=None):
    """Where a program lives, looked up the safe way on Windows: walk PATH x PATHEXT ourselves; empty, '.',
    relative entries and the current folder are skipped; the answer is an absolute path (or None)."""
    name = str(name)
    if not name:
        return None
    if any(c in name for c in "/\\:"):                      # a path was given: only an absolute file counts
        return os.path.abspath(name) if os.path.isabs(name) and os.path.isfile(name) else None
    try:
        cwd = os.path.normcase(os.path.realpath(os.getcwd()))
    except OSError:
        cwd = None
    exts = [e for e in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if e]
    if os.name != "nt":                                       # (only reachable in tests that switch is_windows on)
        exts.append("")
    has_ext = os.path.splitext(name)[1].upper() in [e.upper() for e in exts] and os.path.splitext(name)[1] != ""
    names = ([name] if has_ext else []) + [name + e for e in exts]
    for entry in (os.environ.get("PATH", "") if path is None else path).split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or entry == "." or not os.path.isabs(entry):
            continue
        if os.name == "nt" and not os.path.splitdrive(entry)[0]:
            continue                                          # "\\x" is relative to the current drive
        if cwd is not None and _is_current_folder(entry, cwd):
            continue
        for n in names:
            p = os.path.join(entry, n)
            if os.path.isfile(p) and (os.name == "nt" or os.access(p, os.X_OK)):
                return os.path.abspath(p)
    return None


def which(name, path=None):
    """The one program lookup in trio. POSIX: shutil.which, unchanged. Windows: _which_windows."""
    if is_windows():
        return _which_windows(name, path)
    return shutil.which(name) if path is None else shutil.which(name, path=path)


def git_cmd():
    """The git program as an argv head. On Windows an absolute path (never a bare name), or a path that cannot
    start when git is not installed."""
    if is_windows():
        return [which("git") or os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "trio-git-not-installed.exe")]
    return ["git"]


MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\\ ~-]*\Z")


def checked_model(value, what):
    """A model name from the environment, or UserError: it must start with a letter or digit (an option such as
    --yolo is not a model) and use plain characters only. Every platform."""
    if value is None or not MODEL_RE.match(str(value)):
        raise UserError("%s=%s is not a plain model name (it must start with a letter or digit and use letters, digits "
                        "and . _ : / \\ - ~ and spaces only)" % (what, repr(str(value))[:60]))
    return str(value)


def pathsep_split(value):
    """Split a list of folders: ':' on POSIX, ';' on Windows (a drive letter contains a colon)."""
    return [p.strip() for p in str(value or "").split(os.pathsep) if p.strip()]


# ---------- config (plain KEY=value data, never executed) ----------------------------------------

def config_home():
    base = os.environ.get("XDG_CONFIG_HOME") or str(home_dir() / ".config")
    return Path(base) / "trio"


def data_home():
    base = os.environ.get("XDG_DATA_HOME") or str(home_dir() / ".local" / "share")
    return Path(base) / "trio"


def config_file():
    return config_home() / "config"


def parse_config(text):
    out = {}
    for line in text.lstrip("\ufeff").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        if KEY_RE.match(k) and k.startswith(ALLOWED_PREFIXES):
            out[k] = v
    return out


def load_config():
    try:
        return parse_config(read_text(config_file()))
    except OSError:
        return {}


def apply_config():
    """Export config values that are not already in the environment (an environment variable wins)."""
    cfg = load_config()
    for k, v in cfg.items():
        os.environ.setdefault(k, v)
    return cfg


def env(key, default=""):
    v = os.environ.get(key)
    return v if v not in (None, "") else default


def env_float(key, default):
    try:
        return float(os.environ.get(key, ""))
    except ValueError:
        return default


def truthy_off(value):
    return str(value).strip().lower() in ("0", "off", "false", "no", "never")


# ---------- local model (Ollama-compatible) -------------------------------------------------------

def local_url():
    return env("TEAM_LOCAL_URL", DEFAULT_LOCAL_URL).rstrip("/")


def local_models(url=None, timeout=2):
    """Names of the models the local endpoint serves, or None when it is not reachable."""
    try:
        with urllib.request.urlopen((url or local_url()) + "/api/tags", timeout=timeout) as r:
            data = json.load(r)
        return [m.get("name", "") for m in data.get("models", []) if m.get("name")]
    except Exception:
        return None


def local_model(models=None):
    """The configured model; else the first one the endpoint serves; else the built-in default."""
    m = os.environ.get("TEAM_LOCAL_MODEL")
    if m:
        return m
    models = models if models is not None else local_models()
    return models[0] if models else DEFAULT_LOCAL_MODEL


LOCAL_CTX = 16384


# ---------- live view: show a background call in that agent's pane (see bin/trio-live) -----------

def live_begin(agent, title):
    """Announce a background call. Returns the log file to append to, or "" outside a trio session."""
    if not os.environ.get("TMUX_PANE") or not title:
        return ""
    exe = which("trio-live") or str(Path(__file__).resolve().parent / "trio-live")
    if not os.path.exists(exe):
        return ""
    first = next((l.strip() for l in str(title).splitlines() if l.strip()), "")
    try:
        r = subprocess.run([exe, "start", agent, str(os.getpid()), first[:120]], capture_output=True,
                           text=True, timeout=15)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def live_finish(agent, log, text="", error=""):
    if not log:
        return
    exe = which("trio-live") or str(Path(__file__).resolve().parent / "trio-live")
    try:
        with open(log, "a", encoding="utf-8") as f:
            f.write((text or error or "").rstrip() + "\n")
        subprocess.run([exe, "end", agent, str(os.getpid()), "0" if text else "1"], capture_output=True,
                       text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        pass


# ---------- helpers for the one-shot ask scripts (gask, xask, cask) --------------------------------

def script_help(path, first=2, last=6):
    """Print the comment block at the top of a script (lines first..last) without the leading '# '."""
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")[first - 1:last]
    try:
        sys.stdout.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass
    print("\n".join(re.sub(r"^# ?", "", l) for l in lines))


def live_start(agent, title):
    """Inside a trio session, ask trio-live to show this call in the agent's pane. Returns the log file to
    append output to, or "" (not in a session, trio-live not on PATH, or the view is switched off)."""
    exe = which("trio-live") if os.environ.get("TMUX_PANE") else None
    if not exe:
        return ""
    try:
        r = subprocess.run([sys.executable, exe, "start", agent, str(os.getpid()), title],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                           universal_newlines=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip()


def live_end(agent, rc):
    exe = which("trio-live")
    if exe:
        try:
            subprocess.run([sys.executable, exe, "end", agent, str(os.getpid()), str(rc)],
                           stdin=subprocess.DEVNULL, timeout=15)
        except (OSError, subprocess.TimeoutExpired):
            pass


def isatty(fd):
    """True for a real terminal. On Windows os.isatty() also says yes for NUL, so ask the console API."""
    try:
        if not os.isatty(fd):
            return False
    except (OSError, ValueError):
        return False
    if is_windows():
        try:
            import ctypes
            import msvcrt
            handle = msvcrt.get_osfhandle(fd)
            return bool(ctypes.windll.kernel32.GetConsoleMode(ctypes.c_void_p(handle), ctypes.byref(ctypes.c_uint32())))
        except Exception:
            return True
    return True


class UserError(Exception):
    """A problem to tell the user in one plain line (no traceback)."""


def run_main(main, prog, argv):
    """Run main(argv) and exit with its code. Whatever goes wrong ends as one plain line on stderr and a
    non-zero exit code, never a traceback."""
    if is_windows():       # the default code page (cp1252) cannot print what the agents answer
        for stream in (sys.stdout, sys.stderr, sys.stdin):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, ValueError, OSError):
                pass
    try:
        rc = main(argv)
    except KeyboardInterrupt:
        try:
            sys.stderr.write("\n")
        except (OSError, ValueError):
            pass
        rc = 130
    except BrokenPipeError:
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())   # the reader went away (| head)
        except (OSError, ValueError, AttributeError):
            pass
        rc = 0
    except UserError as e:
        sys.stderr.write("%s: %s\n" % (prog, e))
        rc = 1
    except (OSError, RuntimeError, EOFError, UnicodeError) as e:
        sys.stderr.write("%s: %s\n" % (prog, e))
        rc = 1
    sys.exit(rc)


def _pipe_bytes_waiting(fd):
    """Windows only. Bytes ready to read from a pipe; 0 = none yet; -1 = the writer is gone (end of input);
    None = not a pipe (a file or device: a read does not block for long)."""
    import ctypes
    import msvcrt
    k32 = ctypes.windll.kernel32
    k32.PeekNamedPipe.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
                                  ctypes.c_void_p, ctypes.c_void_p]
    avail = ctypes.c_uint32()
    if k32.PeekNamedPipe(ctypes.c_void_p(msvcrt.get_osfhandle(fd)), None, 0, None, ctypes.byref(avail), None):
        return avail.value
    return -1 if k32.GetLastError() == 109 else None          # ERROR_BROKEN_PIPE


def _start_reader(fd):
    """A thread that reads fd to the end and queues the chunks (b"" marks the end). Used where select() does
    not work on pipes (Windows). There it polls the pipe instead of blocking in a read, so the thread never
    holds the handle when the process wants to exit (a read that is still pending can hang the exit)."""
    q = queue.Queue()

    def run():
        while True:
            try:
                n = _pipe_bytes_waiting(fd) if is_windows() and os.name == "nt" else None
                if n == 0:
                    time.sleep(0.02)
                    continue
                chunk = b"" if n == -1 else os.read(fd, 65536 if not n else min(n, 65536))
            except OSError:
                chunk = b""
            q.put(chunk)
            if not chunk:
                return
    threading.Thread(target=run, daemon=True).start()
    return q


def read_stdin_all(prog, threaded=None):
    """Piped input for the ask scripts. Not a terminal: read to the end, however long the producer takes, so
    no data is dropped. Nothing after 5 s: say so once on stderr and keep waiting. TRIO_STDIN_WAIT=<seconds>
    gives up waiting for the FIRST byte after that long (and says so); once data has started it is read to the end.
    threaded=True uses a reader thread (the default on Windows, where select() cannot watch a pipe)."""
    if sys.stdin is None or isatty(0):
        return ""
    try:
        fd = sys.stdin.fileno()
    except (OSError, ValueError, AttributeError):
        return ""
    if threaded is None:
        threaded = is_windows()
    try:
        limit = float(os.environ.get("TRIO_STDIN_WAIT", "") or 0)
    except ValueError:
        limit = 0
    q = _start_reader(fd) if threaded else None
    if not threaded:
        import select
    chunks, got, noticed, start = [], False, False, time.time()
    while True:
        timeout = None
        if not got:
            elapsed = time.time() - start
            waits = []
            if not noticed:
                waits.append(5 - elapsed)
            if limit > 0:
                waits.append(limit - elapsed)
            timeout = max(0.0, min(waits)) if waits else None
        chunk = None
        if threaded:
            try:
                chunk = q.get(timeout=timeout)
            except queue.Empty:
                chunk = None
            ready = chunk is not None
        else:
            try:
                ready = bool(select.select([fd], [], [], timeout)[0]) if (timeout is not None) else True
            except (OSError, ValueError):
                ready = True          # no select on this kind of handle: just read
        if not ready:
            elapsed = time.time() - start
            if limit > 0 and elapsed >= limit:
                sys.stderr.write("%s: no piped input arrived within %g s (TRIO_STDIN_WAIT), going on without it\n" % (prog, limit))
                return ""
            if not noticed and elapsed >= 5:
                noticed = True
                sys.stderr.write("%s: waiting for piped input; press Ctrl-C to stop, or run with %s to skip it\n" % (prog, "< NUL" if is_windows() else "</dev/null"))
            continue
        if not threaded:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
        if not chunk:
            break
        got = True
        chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", "surrogateescape")


def exit_code(rc):
    """A shell-style exit code (128 + signal) for a child that was killed by a signal."""
    return 128 - rc if rc < 0 else rc


def run_tee(cmd, stdin_data=None, stdout_files=None, stderr_files=None):
    """Run cmd; copy its stdout to every binary file in stdout_files (None = discard) and its stderr to every
    file in stderr_files, as the output arrives. stdin_data (bytes) is fed to it; None leaves stdin alone.
    Returns its exit code, or 127 when the command is not installed."""
    exe = which(cmd[0])
    if not exe:
        sys.stderr.write("%s: command not found\n" % cmd[0])
        return 127
    argv = launch_argv([exe] + list(cmd[1:]))
    p = subprocess.Popen(argv, stdin=None if stdin_data is None else subprocess.PIPE,
                         stdout=subprocess.DEVNULL if stdout_files is None else subprocess.PIPE,
                         stderr=subprocess.PIPE, **({"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)} if is_windows() else {}))

    def pump(stream, files):
        while True:
            chunk = stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536)
            if not chunk:
                break
            for f in files:
                try:
                    f.write(chunk)
                    f.flush()
                except (OSError, ValueError):
                    pass

    threads = [threading.Thread(target=pump, args=(p.stderr, stderr_files or []), daemon=True)]
    if stdout_files is not None:
        threads.append(threading.Thread(target=pump, args=(p.stdout, stdout_files), daemon=True))
    if stdin_data is not None:
        def feed():
            try:
                p.stdin.write(stdin_data)
                p.stdin.close()
            except (OSError, ValueError):
                pass
        threads.append(threading.Thread(target=feed, daemon=True))
    for t in threads:
        t.start()
    try:
        rc = p.wait()
    except KeyboardInterrupt:
        if is_windows():
            kill_tree(p)
        else:
            p.terminate()
        rc = p.wait()
    for t in threads:
        t.join(2)
    return exit_code(rc)


def local_chat(messages, timeout=600, num_ctx=LOCAL_CTX, live_title=None):
    """messages = [{"role","content"}, ...]. Returns (text, error). No tools, no files, no shell.
    live_title: show this call in the local-model pane of a trio session."""
    log = live_begin("local", live_title) if live_title else ""
    text, err = _local_chat(messages, timeout, num_ctx)
    live_finish("local", log, text, err)
    return text, err


def _local_chat(messages, timeout, num_ctx):
    body = json.dumps({"model": local_model(), "messages": messages, "stream": False,
                       "options": {"num_ctx": num_ctx}}).encode()
    req = urllib.request.Request(local_url() + "/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = (json.load(r).get("message") or {}).get("content", "")
    except Exception as e:
        return "", f"local model call failed: {e}"
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    return text, "" if text else "local model returned nothing"


# ---------- context estimate (same thresholds as bin/trio-statusline) -----------------------------

def context_line(used_tokens, window):
    """'ctx ~42% 6.9k/16k' plus a hint from the same thresholds the status row uses."""
    def short(n):
        return f"{n / 1000:.1f}k".replace(".0k", "k") if n >= 1000 else str(int(n))
    warn = int(env_float("TRIO_STATUS_WARN", 50))
    crit = int(env_float("TRIO_STATUS_CRIT", 80))
    pct = used_tokens / window * 100 if window else 0
    hint = " compact now" if pct >= crit else " compact at next break" if pct >= warn else ""
    return f"ctx ~{pct:.0f}% {short(used_tokens)}/{short(window)}{hint}"


def estimate_tokens(messages):
    return sum(len(m.get("content", "")) for m in messages) // 4 + 4 * len(messages)


# ---------- projects and lessons ------------------------------------------------------------------

def getcwd():
    try:
        return os.getcwd()
    except OSError:
        raise UserError("the current folder no longer exists; cd to a folder that does and try again")


def project_root(cwd=None):
    cwd = Path(cwd or getcwd()).resolve()
    try:
        r = subprocess.run(git_cmd() + ["-C", str(cwd), "rev-parse", "--show-toplevel"],
                           capture_output=True, encoding="utf-8", errors="replace", timeout=10, stdin=subprocess.DEVNULL)
        if r.returncode == 0 and r.stdout.strip():
            return Path(r.stdout.strip()).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return cwd


def is_git_repo(cwd):
    try:
        r = subprocess.run(git_cmd() + ["-C", str(cwd), "rev-parse", "--is-inside-work-tree"],
                           capture_output=True, encoding="utf-8", errors="replace", timeout=10, stdin=subprocess.DEVNULL)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def project_slug(root):
    root = Path(root).resolve()
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", root.name).strip("-") or "project"
    return f"{name}-{hashlib.sha1(str(root).encode()).hexdigest()[:6]}"


def lessons_dir():
    return data_home() / "lessons"


def lessons_path(root):
    return lessons_dir() / f"{project_slug(root)}.md"


LESSON_RE = re.compile(r"^\s*-\s*(?:\[(\d{4}-\d{2}-\d{2})\]\s*)?(.+?)\s*$")


def _read_lesson_file(path):
    out = []
    try:
        lines = read_text(path).splitlines()
    except OSError:
        return out
    for i, line in enumerate(lines):
        m = LESSON_RE.match(line)
        if m:
            out.append((m.group(1) or "", i, m.group(2)))
    return out


def read_lessons(root):
    """Every lesson that applies to the project (its own file plus lessons/global.md), newest first."""
    items = []
    for n, path in enumerate((lessons_path(root), lessons_dir() / "global.md")):
        for date, i, text in _read_lesson_file(path):
            items.append((date, -n, i, text))
    items.sort(reverse=True)
    return [(d, t) for d, _, _, t in items]


def lessons_cap():
    try:
        return max(200, int(os.environ.get("TRIO_LESSONS_MAX_BYTES", "6000")))
    except ValueError:
        return 6000


HEADER = "Lessons learned from earlier work on this project (apply them where relevant):\n"


def lessons_context(root, cap=None):
    """Lesson text for a system prompt: newest first, never more than `cap` bytes. '' when none."""
    cap = cap or lessons_cap()
    out, used = [], len(HEADER.encode())
    for _date, text in read_lessons(root):
        line = f"- {text}\n"
        size = len(line.encode())
        if used + size > cap:
            break
        out.append(line)
        used += size
    return HEADER + "".join(out) if out else ""


def append_lessons(root, lessons, date=None):
    path = lessons_path(root)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    date = date or time.strftime("%Y-%m-%d")
    new = not path.exists()
    with open(os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8", newline="\n") as fh:
        if new:
            fh.write(f"# trio lessons for {Path(root).name}\n\n")
        for text in lessons:
            fh.write(f"- [{date}] {' '.join(text.split())}\n")
    return path


def norm_lesson(text):
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


# ---------- secrets -------------------------------------------------------------------------------

SECRET_FILE_PATTERNS = (".env*", "*.pem", "*.key", "*.p8", "*.p12", "Secrets.plist", "*credentials*",
                        "*.keystore", "google-services.json", "GoogleService-Info.plist", "*secret*",
                        "id_rsa*", "id_ed25519*", "id_ecdsa*", "*.pfx", "*.jks", ".npmrc", ".netrc", ".pypirc",
                        "*.token", ".htpasswd")
CONFIG_LIKE_EXT = {".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".properties", ".json", ".env", ".plist",
                   ".xml", ".tfvars"}
CONFIG_LIKE_NAMES = ("config", "settings")

_TOKEN_SHAPES = re.compile("|".join((
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    r"\bgh[pousr]_[A-Za-z0-9]{30,}",
    r"\bgithub_pat_[A-Za-z0-9_]{20,}",
    r"\bglpat-[A-Za-z0-9_-]{20,}",
    r"\bnpm_[A-Za-z0-9]{30,}",
    r"\bSG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}",
    r"\bhf_[A-Za-z0-9]{30,}",
    r"\bya29\.[A-Za-z0-9_-]{20,}",
    r"\bshpat_[A-Za-z0-9]{20,}",
    r"\bdop_v1_[A-Za-z0-9]{20,}",
    r"\bsk-[A-Za-z0-9_-]{20,}",
    r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}",
    r"\bxox[baprs]-[A-Za-z0-9-]{10,}",
    r"hooks\.slack\.com/services/[A-Za-z0-9/]{20,}",
    r"\bAIza[0-9A-Za-z_-]{35}",
    r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}",
    r"(?i:\bAccountKey=[A-Za-z0-9+/]{30,})",
    r"(?i:\bauthorization[\"']?\s*[:=]\s*[\(\"']*(?:basic|bearer|token)\s+[A-Za-z0-9._~+/=-]{8,})",
    r"(?i:\bbearer\s+[A-Za-z0-9._~+/=-]{20,})",
    r"(?i:\b(?:mysql|mysqldump|mysqladmin)\b[^\n]*\s-p\S{3,})",
    r"[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]*:[^/\s@]{3,}@",      # scheme://user:pass@host
)))

REDACTION_MARK = "[line removed by trio: possible secret]"
MAX_REDACTED_FRACTION = 1 / 3

# Words that make a name "secret-bearing" when they are a part of it in snake, kebab, camel or dotted names.
_SECRET_WORDS = {"password", "passwd", "pwd", "pass", "passphrase", "secret", "token", "apikey", "credential",
                 "credentials", "bearer", "signature", "dsn", "auth", "connstr", "connstring", "connectionstring"}
_SECRET_SUFFIXES = ("password", "passwd", "secret", "token", "apikey", "passphrase", "credentials", "credential")
_BENIGN_LAST = {"count", "len", "length", "size", "min", "max", "expiry", "expires", "ttl", "timeout", "limit",
                "type", "name", "path", "url", "uri", "file", "dir", "field", "header", "endpoint"}
_LOOKUP = re.compile(r"(?i)(environ|getenv|env|config|settings|input|prompt|getpass|vault|keychain|ssm|"
                     r"get_?secret|secrets?\.get|\.get|request|params|args|headers?|argv)[A-Za-z_.]*\s*[\[(]\s*$")
_QUOTED_PLACEHOLDER = re.compile(r"(?i)\{\{.*\}\}|\$\{[^}]*\}|<[^>]*>|your[_ -].*|x{3,}|\*{3,}|change[-_]?me")
_SECRET_PAIRS = {("api", "key"), ("access", "key"), ("private", "key"), ("auth", "key"), ("secret", "key"),
                 ("conn", "string"), ("conn", "str"), ("connection", "string"), ("connection", "str"),
                 ("signing", "key"), ("encryption", "key")}
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]*")
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_QUOTED = re.compile(r"""(?:"([^"\n]{4,})"|'([^'\n]{4,})'|`([^`\n]{4,})`)""")
_TYPEWORDS = {"str", "string", "int", "integer", "float", "double", "bool", "boolean", "bytes", "any", "object",
              "number", "unknown", "void", "char", "long", "list", "dict", "set", "array", "optional", "final",
              "val", "var", "let", "const", "private", "public", "static", "readonly"}
_PLACEHOLDERS = {"none", "null", "nil", "true", "false", "undefined", "changeme", "change-me", "change_me",
                 "todo", "tbd", "required", "optional"}
_REFERENCE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+$")        # config.api_key
_PLAIN_WORD = re.compile(r"^[A-Za-z_]+$")


def _is_secret_name(name):
    words = []
    for seg in re.split(r"[_.\-]+", name):
        words += [w.lower() for w in _WORD.findall(seg)]
    if any(w in _SECRET_WORDS for w in words):
        return True
    if any(len(w) > 6 and w.endswith(_SECRET_SUFFIXES) for w in words):      # githubtoken, pgpassword
        return True
    return any(pair in _SECRET_PAIRS for pair in zip(words, words[1:]))


def _placeholder(v):
    low = v.lower().strip("\"'`")
    return (not low or low in _PLACEHOLDERS or re.fullmatch(r"x{3,}|\*{3,}|\.{3,}|_+", low) is not None
            or (low.startswith("your") and ("here" in low or "-" in low or "_" in low))
            or v[0] in "$<%@{")


def _rhs_is_literal(rest, spaced):
    """`rest` starts at the separator (= or :). True when an unquoted right-hand side is a literal value."""
    m = re.match(r"""^["'`\])]*\s*(?::[^=\n]*?(?<![=!<>:])=(?!=)|:=|=>|=|:)\s*(.*)$""", rest)
    if not m:
        return False
    rhs = m.group(1).split("#")[0].split("//")[0].strip()
    if not rhs:
        return False
    tok = re.split(r"[\s,;]", rhs, maxsplit=1)[0]
    if not tok or _placeholder(tok) or "(" in tok or tok[0] in "\"'`":   # quoted values: handled by the quote rule
        return False
    if tok.startswith(("[", "{")) or "[" in tok or tok.endswith((")", "]")):
        return False
    if tok.lower().strip(",;") in _TYPEWORDS:
        return False
    if _REFERENCE.match(tok) and not any(c.isdigit() for c in tok):
        return False                                           # config.api_key, process.env.TOKEN, os.environ
    if _PLAIN_WORD.match(tok) and spaced and "=" in rest[:rest.find(tok) + 1] and ":" not in rest[:rest.find(tok)]:
        return False                                           # `x = other_variable` in code
    return True


def line_is_secret(line):
    """The blunt rule. A line is suspect when a secret-bearing name is followed on the same line by a quoted
    literal of 4+ characters, or by an unquoted literal right-hand side; or when it holds a known token shape."""
    if _TOKEN_SHAPES.search(line):
        return True
    for q in _QUOTED.finditer(line):                           # long opaque quoted string, whatever its name
        v = q.group(1) or q.group(2) or q.group(3)
        if len(v) >= 40 and not re.search(r"\s|://", v) and not v.startswith(("/", ".", "#")) \
                and not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", v):
            return True
    for m in _NAME.finditer(line):
        name = m.group(0)
        if not _is_secret_name(name):
            continue
        rest = line[m.end():]
        words = [w.lower() for seg in re.split(r"[_.\-]+", name) for w in _WORD.findall(seg)]
        if bool(words) and words[-1] in _BENIGN_LAST:               # token_count = 0, TOKEN_URL = "https://..."
            continue
        benign = False
        for q in _QUOTED.finditer(rest):
            v = q.group(1) or q.group(2) or q.group(3)
            if benign or _LOOKUP.search(rest[:q.start()]) or _QUOTED_PLACEHOLDER.fullmatch(v):
                continue                                              # reads from env/config, or a placeholder
            return True
        if re.match(r"""^["'`\])]*\s*(?:==|!=|<=|>=)""", rest):      # a comparison, not an assignment
            continue
        if benign and _rhs_is_literal(rest, False) and re.match(r"""^["'`\])]*\s*[:=]+\s*(?:\d+|[A-Z][A-Za-z]*)\b""", rest):
            continue
        spaced = bool(re.match(r"""^["'`]?\s+[=:]|^["'`]?[=:]\s""", rest)) and " = " in line
        if _rhs_is_literal(rest, spaced):
            return True
    return False


def sanitize(text):
    """Remove every suspect line. Returns (clean_text, removed_count, total_nonblank_lines). PEM private key
    blocks are removed whole. Idempotent."""
    out, removed, total, in_pem = [], 0, 0, False
    lines = (text or "").split("\n")
    skip_next = False
    for line in lines:
        if not line.strip():
            out.append(line)
            continue
        total += 1
        if in_pem:
            removed += 1
            if "-----END" in line:
                in_pem = False
            continue
        if line.strip() == REDACTION_MARK:
            out.append(line)
            removed += 1
            continue
        bad = skip_next or line_is_secret(line)
        skip_next = False
        if bad:
            removed += 1
            out.append(REDACTION_MARK)
            if re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----", line) and "-----END" not in line:
                in_pem = True
            elif re.search(r"[:=]\s*[|>][-+]?\s*$", line):     # YAML block scalar: the value is on the next line
                skip_next = True
            continue
        out.append(line)
    return "\n".join(out), removed, total


def too_redacted(removed, total):
    return total > 0 and removed / total > MAX_REDACTED_FRACTION


def find_secret(text):
    clean, removed, _ = sanitize(text)
    return "suspect line(s) found" if removed else None


def has_secret_shape(text):
    return any(line_is_secret(l) for l in (text or "").split("\n"))


def guard_outbound(text):
    """Reason to refuse sending `text` at all (more than a third of it looked secret), else None. Prompts that
    pass are still sent through sanitize() first."""
    _, removed, total = sanitize(text)
    return f"{removed} of {total} lines looked like secrets" if too_redacted(removed, total) else None


TRAIN_NOTICE = ("Training sends short excerpts of this repo's tracked text files, the local model's answers and "
                "your own practice tasks to: {teachers}, on your own subscriptions. Secret-named and config-like "
                "files are skipped and lines that look like credentials are removed first, but this is best-effort "
                "pattern matching: do not train in a repo whose tracked files contain live secrets.")


def is_config_like(path):
    p = Path(str(path))
    return p.suffix.lower() in CONFIG_LIKE_EXT or any(n in p.name.lower() for n in CONFIG_LIKE_NAMES)


def is_secret_file(path):
    p = str(path).replace("\\", "/")
    base = p.rsplit("/", 1)[-1]
    for pat in SECRET_FILE_PATTERNS:
        if fnmatch.fnmatchcase(base, pat) or fnmatch.fnmatchcase(base.lower(), pat.lower()):
            return True
    return False


BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz", ".tar", ".tgz", ".bz2",
              ".xz", ".7z", ".jar", ".class", ".so", ".dylib", ".dll", ".exe", ".bin", ".o", ".a", ".mp3",
              ".mp4", ".mov", ".wav", ".woff", ".woff2", ".ttf", ".otf", ".eot", ".sqlite", ".db", ".pyc",
              ".wasm", ".psd", ".ai", ".heic", ".lock"}


def shareable_files(root):
    """Tracked or untracked-but-not-ignored text files, minus secret-looking and binary ones."""
    def ls(*a):
        r = subprocess.run(git_cmd() + ["-C", str(root), "ls-files", "-z", *a], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL)
        return [x for x in r.stdout.split("\0") if x] if r.returncode == 0 else []
    ignored = set(ls("-c", "-i", "--exclude-standard"))
    out = []
    for f in sorted(set(ls("-c", "-o", "--exclude-standard")) - ignored):
        if is_secret_file(f) or Path(f).suffix.lower() in BINARY_EXT:
            continue
        p = Path(root) / f
        try:
            if not p.is_file() or p.is_symlink():
                continue
            with open(p, "rb") as fh:
                if b"\0" in fh.read(2048):
                    continue
        except OSError:
            continue
        out.append(f)
    return out


# ---------- running the cloud CLIs ----------------------------------------------------------------

# A .cmd or .bat file is run by cmd.exe, which parses the command line a second time and Python does not
# escape for it. So user-controlled text must never be an argument of such a child: it travels by stdin or a
# temp file, and the few arguments that remain are checked against this list (ASCII only: cmd's code-page
# conversion can turn a fullwidth '&' into a real one). We refuse instead of escaping.
BATCH_SAFE_ARG = re.compile(r"[A-Za-z0-9._:/\\ ~-]*\Z")
BATCH_EXTS = (".cmd", ".bat")


def is_batch(path):
    return is_windows() and str(path).lower().endswith(BATCH_EXTS)


def check_batch_args(exe, args):
    """Refuse (UserError) any argument of a .cmd/.bat child that is not plain. The executable path itself is
    the installer's, not the user's."""
    for a in args:
        if not isinstance(a, str) or not BATCH_SAFE_ARG.match(a):
            raise UserError("not starting %s with %s: on Windows a .cmd program may only be given letters, digits "
                            "and . _ : / \\ - ~ and spaces in a model name or path"
                            % (os.path.basename(str(exe)), repr(a)[:60]))


def launch_argv(cmd):
    """The argv to start. On Windows the program is resolved to its full path (CreateProcess does not look at
    PATHEXT, so a bare 'gemini' would not find gemini.cmd) and, for a .cmd/.bat file, every argument is checked."""
    cmd = [str(c) for c in cmd]
    if not is_windows():
        return cmd
    exe = which(cmd[0])
    if not exe:
        raise UserError("%s is not installed (or not on PATH)" % cmd[0])
    if is_batch(exe):
        check_batch_args(exe, cmd[1:])
    return [exe] + cmd[1:]


def _new_group_kwargs():
    if is_windows():
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def _taskkill():
    root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    return os.path.join(root, "System32", "taskkill.exe")


def _resume(p):
    """Let a process that was started CREATE_SUSPENDED run (NtResumeProcess). False when that did not work."""
    try:
        import ctypes
        from ctypes import wintypes
        nt = ctypes.windll.ntdll
        nt.NtResumeProcess.argtypes = [wintypes.HANDLE]
        nt.NtResumeProcess.restype = ctypes.c_long
        return nt.NtResumeProcess(wintypes.HANDLE(int(p._handle))) == 0
    except Exception:
        return False


class _Job:
    """A Windows job object. Everything the child starts joins it, so ending the job ends the whole tree even after
    the child itself has exited (taskkill /T on a PID cannot reach a grandchild whose parent is gone).
    KILL_ON_JOB_CLOSE: closing the handle also ends any straggler, like the process-group sweep on POSIX.
    If a job cannot be made or joined, `ok` is False and callers use kill_tree (taskkill by PID)."""

    def __init__(self):
        self.h = None
        self.ok = False
        try:
            import ctypes
            from ctypes import wintypes
            k = ctypes.windll.kernel32
            k.CreateJobObjectW.restype = wintypes.HANDLE
            k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
            k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
            k.TerminateJobObject.argtypes = [wintypes.HANDLE, ctypes.c_uint]
            k.CloseHandle.argtypes = [wintypes.HANDLE]

            class Basic(ctypes.Structure):
                _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                            ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                            ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                            ("SchedulingClass", wintypes.DWORD)]

            class IoCounters(ctypes.Structure):
                _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount",
                                                           "OtherOperationCount", "ReadTransferCount",
                                                           "WriteTransferCount", "OtherTransferCount")]

            class Extended(ctypes.Structure):
                _fields_ = [("Basic", Basic), ("Io", IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t),
                            ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                            ("PeakJobMemoryUsed", ctypes.c_size_t)]
            self._k = k
            h = k.CreateJobObjectW(None, None)
            if not h:
                return
            info = Extended()
            info.Basic.LimitFlags = 0x2000            # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k.SetInformationJobObject(h, 9, ctypes.byref(info), ctypes.sizeof(info)):   # ...ExtendedLimitInformation
                k.CloseHandle(h)
                return
            self.h = h
        except Exception:
            self.h = None

    def assign(self, p):
        if self.h is None:
            return False
        try:
            from ctypes import wintypes
            self.ok = bool(self._k.AssignProcessToJobObject(self.h, wintypes.HANDLE(int(p._handle))))
        except Exception:
            self.ok = False
        return self.ok

    def terminate(self):
        if self.h is not None and self.ok:
            try:
                self._k.TerminateJobObject(self.h, 1)
            except Exception:
                pass

    def close(self):
        if self.h is not None:
            try:
                self._k.CloseHandle(self.h)          # KILL_ON_JOB_CLOSE ends whatever is left in the job
            except Exception:
                pass
            self.h = None


def kill_tree(p):
    """Stop our own child and everything it started. Windows: taskkill /T /F on that one PID, and only while
    the child is still running (a finished child's PID may already belong to another program)."""
    if p.poll() is not None:
        return
    try:
        subprocess.run([_taskkill(), "/T", "/F", "/PID", str(p.pid)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        p.kill()
    except OSError:
        pass


def _kill_group(p):
    if is_windows():
        kill_tree(p)
        return
    try:
        os.killpg(p.pid, signal.SIGKILL)   # p.pid leads its own session/group: only our own children
    except (ProcessLookupError, PermissionError, OSError):
        pass


def run_command(cmd, stdin_text, cwd, timeout, extra_env=None):
    """Run cmd in its own process group; kill that group on timeout. Returns (stdout, stderr, rc|None).
    On Windows: its own console process group, the whole tree is stopped with taskkill on timeout, text is
    UTF-8 and travels as bytes (no newline translation)."""
    e = dict(os.environ)
    e.update(extra_env or {})
    win = is_windows()
    cmd = launch_argv(cmd)               # raises UserError for an unsafe .cmd argument
    job = _Job() if win else None
    group = _new_group_kwargs()
    suspended = bool(win and job is not None and job.h is not None and os.name == "nt")
    if suspended:                        # start frozen, join the job, then let it run: it cannot start a grandchild first
        group = {"creationflags": group["creationflags"] | 0x00000004}       # CREATE_SUSPENDED
    try:
        kw = {} if win else {"text": True}
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=e,
                             **group, **kw)
    except OSError as ex:
        if job is not None:
            job.close()
        return "", f"could not start {cmd[0]}: {ex}", 127
    data = stdin_text.encode("utf-8", "replace") if (win and stdin_text is not None) else stdin_text
    if job is not None:
        job.assign(p)
    if suspended:
        if not _resume(p):
            kill_tree(p)
            job.close()
            return "", f"could not start {cmd[0]}: the new process could not be resumed", 127

    def stop_all():
        """Timeout or Ctrl-C: end the child and everything it started."""
        if job is not None and job.ok:
            job.terminate()
        _kill_group(p)           # Windows: taskkill /T by PID while the child still runs; POSIX: killpg

    def done(out, err):
        if win:
            out = out.decode("utf-8", "replace").replace("\r\n", "\n") if isinstance(out, bytes) else out
            err = err.decode("utf-8", "replace").replace("\r\n", "\n") if isinstance(err, bytes) else err
        return out or "", err or ""
    try:
        out, err = p.communicate(data, timeout=timeout)
    except subprocess.TimeoutExpired:
        stop_all()
        try:
            p.communicate(timeout=5)
        except Exception:
            pass
        if job is not None:
            job.close()
        return "", f"timed out after {timeout:g}s", None
    except BrokenPipeError:
        out, err = "", "child closed its input early"
    except KeyboardInterrupt:
        if win:
            stop_all()
            job.close()
        raise
    if not win:
        _kill_group(p)   # sweep any stragglers that outlived the CLI
    else:
        job.close()      # Windows: closing the job ends stragglers (no PID is ever signalled after exit)
    out, err = done(out, err)
    return out, err, p.returncode


def oneshot(agent, prompt, cwd=None, timeout=600, live_title=None):
    """Read-only one-shot answer from a cloud CLI. Returns (text, error). The prompt travels on stdin
    or a 0600 file, never on the command line. live_title: shown in that agent's pane of a trio session."""
    log = live_begin(agent, live_title) if live_title else ""
    text, err = _oneshot(agent, prompt, cwd, timeout)
    live_finish(agent, log, text, err)
    return text, err


def _oneshot(agent, prompt, cwd, timeout):
    try:
        return _oneshot_inner(agent, prompt, cwd, timeout)
    except UserError as e:             # an argument a Windows .cmd program may not be given (see check_batch_args)
        return "", str(e)


def _oneshot_inner(agent, prompt, cwd, timeout):
    if agent not in CLOUD_CLIS:
        return "", f"unknown agent {agent}"
    if which(agent) is None:
        return "", f"{agent} is not installed"
    cwd = str(cwd) if cwd else None
    tmp = None
    try:
        if agent == "gemini":
            cmd = ["gemini", "--approval-mode", "plan", "--skip-trust", "-o", "text", "-p", STDIN_PROMPT]
            out, err, rc = run_command(cmd, prompt, cwd, timeout)
        elif agent == "grok":
            fd, tmp = tempfile.mkstemp(prefix="trio_", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(prompt)
            best_effort_chmod(tmp, 0o600)
            cmd = ["grok", "--permission-mode", "plan", "--output-format", "plain", "--prompt-file", tmp]
            out, err, rc = run_command(cmd, None, cwd, timeout)
        elif agent == "codex":
            fd, tmp = tempfile.mkstemp(prefix="trio_codex_", suffix=".txt")
            os.close(fd)
            best_effort_chmod(tmp, 0o600)
            cmd = ["codex", "exec", "-s", "read-only", "--skip-git-repo-check", "--ephemeral", "-o", tmp]
            if env("TEAM_CODEX_MODEL"):
                cmd += ["-m", checked_model(env("TEAM_CODEX_MODEL"), "TEAM_CODEX_MODEL")]
            cmd.append("-")                       # prompt on stdin; the answer is read from the -o file
            out, err, rc = run_command(cmd, prompt, cwd, timeout)
            try:
                out = read_text(tmp)              # stdout also carries a token footer: not the answer
            except OSError:
                out = ""
        else:
            cmd = ["claude", "--print", "--output-format", "text", "--model",
                   checked_model(env("TEAM_CLAUDE_MODEL", "sonnet"), "TEAM_CLAUDE_MODEL"), "--permission-mode", "plan"]
            out, err, rc = run_command(cmd, prompt, cwd, timeout)
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    out = out.strip()
    if rc is None:
        return "", err
    if rc != 0 and not out:
        return "", err.strip()[-600:] or f"exit {rc}"
    return (out, "") if out else ("", "empty answer")


def cap_output(text, cap=None):
    cap = OUTPUT_CAP if cap is None else cap
    if len(text) <= cap:
        return text
    return text[:cap] + f"\n\n[output truncated: {len(text) - cap} more characters]"


def read_piped(notice=None):
    """Piped input, if any. A file or a pipe that starts delivering within 3 s is read to the end;
    a terminal, /dev/null or a pipe nobody writes to is ignored instead of blocking forever.
    `notice` (a program name) says so on stderr when a pipe delivered nothing in time."""
    try:
        if sys.stdin is None or isatty(0):
            return ""
        mode = os.fstat(sys.stdin.fileno()).st_mode
        if stat.S_ISREG(mode):
            return sys.stdin.read()
        if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode):
            if is_windows():                   # select() cannot watch a pipe here: a reader thread does
                q = _start_reader(sys.stdin.fileno())
                try:
                    first = q.get(timeout=3)
                except queue.Empty:
                    if notice:
                        sys.stderr.write("%s: no piped input arrived within 3 s, going on without it\n" % notice)
                    return ""
                chunks = [first]
                while chunks[-1]:
                    chunks.append(q.get())
                return b"".join(chunks).decode("utf-8", "replace")
            import select
            ready, _, _ = select.select([sys.stdin], [], [], 3)
            if not ready and notice:
                sys.stderr.write("%s: no piped input arrived within 3 s, going on without it\n" % notice)
            return sys.stdin.read() if ready else ""
    except (OSError, ValueError):
        pass
    return ""


# ---------- detection (setup / doctor) ------------------------------------------------------------

INSTALL_HINTS = {
    "claude": "npm install -g @anthropic-ai/claude-code",
    "gemini": "npm install -g @google/gemini-cli",
    "codex": "brew install --cask codex  (or: npm i -g @openai/codex), then log in",
    "grok": "install xAI's Grok Build CLI (see x.ai), then log in",
    "ollama": "install from https://ollama.com, then `ollama pull <model>`",
    "tmux": "brew install tmux  (or: apt install tmux)",
    "wt": "install Windows Terminal from the Microsoft Store (or run trio inside WSL2 with tmux)",
    "git": "install from https://git-scm.com",
}


def install_hint(name):
    """How to install a tool; on Windows npm comes first (there is no brew)."""
    if is_windows() and name == "codex":
        return "npm i -g @openai/codex, then log in"
    if is_windows() and name == "claude":
        return "npm install -g @anthropic-ai/claude-code"
    return INSTALL_HINTS[name]


def detect():
    tools = {n: which(n) for n in ("claude", "grok", "gemini", "codex", "ollama", "tmux", "wt", "git")}
    return {"tools": tools, "models": local_models()}
