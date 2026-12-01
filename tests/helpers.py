"""Test helpers: isolated environment, stub cloud CLIs, a fake Ollama endpoint. Standard library only."""
import atexit
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

os.environ.pop("TMUX_PANE", None)   # tests run from inside a trio pane must not touch that session

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "bin"
sys.path.insert(0, str(BIN))

STUB = '''#!{py}
import os, sys, time
name = os.path.basename(sys.argv[0]).split(".")[0]      # "claude" (POSIX script) or "claude.stub.py" (behind claude.cmd)
mode = os.environ.get("STUB_" + name.upper(), "ok")
argv = sys.argv[1:]
if argv == ["--help"] and name == "claude" and os.environ.get("STUB_CLAUDE_NAMEFLAG"):
    print("  -n, --name <name>      Set a display name for this session"); sys.exit(0)
outfile = argv[argv.index("-o") + 1] if name == "codex" and "-o" in argv else None
if "--prompt-file" in argv:
    raw = open(argv[argv.index("--prompt-file") + 1], "rb").read()
else:
    raw = sys.stdin.buffer.read()
prompt = raw.decode("utf-8", "replace")
dump = os.environ.get("STUB_STDIN_DUMP")
if dump:
    with open(dump + "." + name, "wb") as fh:
        fh.write(raw)
log = os.environ.get("STUB_LOG")
if os.environ.get("STUB_CWD_LOG"):
    with open(os.environ["STUB_CWD_LOG"], "a", encoding="utf-8", newline="\\n") as fh:
        fh.write(name + " " + os.getcwd() + "\\n")
if log:
    with open(log, "a", encoding="utf-8", newline="\\n") as fh:
        fh.write(name + " " + " ".join(argv) + "\\n")
pl = os.environ.get("STUB_PROMPT_LOG")
if pl:
    with open(pl, "a", encoding="utf-8", newline="\\n") as fh:
        fh.write("=== " + name + "\\n" + prompt + "\\n")
ef = os.environ.get("STUB_ERRFILE")
if ef and log:
    seen = os.path.exists(ef) and "excerpts" in open(ef, encoding="utf-8", errors="replace").read()
    with open(log, "a", encoding="utf-8", newline="\\n") as fh:
        fh.write("NOTICE_BEFORE_CALL=%d\\n" % seen)
if mode == "flaky":
    cf = os.environ["STUB_COUNT"] + "." + name
    k = int(open(cf).read()) if os.path.exists(cf) else 0
    open(cf, "w").write(str(k + 1))
    mode = "ok" if k == 0 else "fail"
if mode == "fail":
    sys.stderr.write("boom"); sys.exit(3)
if mode == "sleep":
    time.sleep(60)
if mode == "garbage":
    print("I refuse to follow the format"); sys.exit(0)
def emit(text):
    if mode == "echo":
        sys.stdout.buffer.write(raw); sys.stdout.flush(); return
    if outfile:
        open(outfile, "w", encoding="utf-8", newline="\\n").write(text + "\\n")
        print("tokens used: 12")        # codex prints a footer on stdout; the answer is the -o file
    else:
        print(text)
if "practice tasks" in prompt:
    emit('["Write a function that adds two numbers.", "Explain what a null check is for."]')
elif "Reply in EXACTLY this format" in prompt:
    n = {{"gemini": 6, "grok": 8, "claude": 7, "codex": 9}}.get(name, 5)
    emit("SCORE: %d/10\\nCORRECTIONS: be more careful\\nLESSONS:\\n- Prefer small pure functions\\n- Always handle empty input (%s)" % (n, name))
elif "Merge the proposals" in prompt:
    if mode == "many":
        for i in range(9):
            print("LESSON: Distinct lesson number %d about naming things well" % i)
    else:
        emit("LESSON: Prefer small pure functions\\nLESSON: Always handle empty input before looping")
else:
    emit("stub answer from " + name)
'''


_SYSTEM_PATH = []


def system_path():
    """PATH for the isolated tests: the system tools, but never a real tmux. Where tmux lives in /usr/bin
    (most Linux), a private folder of links to everything else in /usr/bin and /bin stands in for them,
    so a test that expects 'no tmux' sees none and tests that want tmux put a stub first.
    On Windows: Python's folder, git, and the system folders (cmd.exe, taskkill); none of the agent CLIs."""
    if not _SYSTEM_PATH:
        if os.name == "nt":
            root = os.environ.get("SystemRoot", r"C:\Windows")
            dirs = [os.path.dirname(sys.executable), os.path.join(root, "System32"), root,
                    os.path.join(root, "System32", "WindowsPowerShell", "v1.0")]
            git = shutil.which("git")
            if git:
                dirs.insert(1, os.path.dirname(git))
            _SYSTEM_PATH.append(os.pathsep.join(dict.fromkeys(dirs)))
            return _SYSTEM_PATH[0]
        plain = "/usr/bin:/bin"
        if not shutil.which("tmux", path=plain):
            _SYSTEM_PATH.append(plain)
        else:
            shadow = tempfile.mkdtemp(prefix="trio-syspath-")
            atexit.register(shutil.rmtree, shadow, True)
            seen = set()
            for d in plain.split(":"):
                try:
                    names = sorted(os.listdir(d))
                except OSError:
                    continue
                for n in names:
                    p = os.path.join(d, n)
                    if n == "tmux" or n in seen or not os.access(p, os.X_OK) or os.path.isdir(p):
                        continue
                    seen.add(n)
                    try:
                        os.symlink(p, os.path.join(shadow, n))
                    except OSError:
                        pass
            _SYSTEM_PATH.append(shadow)
    return _SYSTEM_PATH[0]


def make_stub(dirpath, name, program=None):
    """A stub CLI called `name`. POSIX: a #! script. Windows: <name>.stub.py behind a <name>.cmd wrapper, so the
    real .cmd code path (cmd.exe parses the command line) is what the tests exercise."""
    d = Path(dirpath)
    if os.name == "nt":
        with open(str(d / (name + ".stub.py")), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(STUB.format(py=sys.executable))
        (d / (name + ".cmd")).write_bytes(('@echo off\r\n"%s" "%%~dp0%s.stub.py" %%*\r\nexit /b %%ERRORLEVEL%%\r\n'
                                           % (sys.executable, name)).encode("ascii"))
    else:
        p = d / name
        p.write_text(STUB.format(py=sys.executable))
        p.chmod(0o755)


def make_custom_stub(dirpath, name, body):
    """A stub CLI whose behaviour is the Python code `body` (it can read sys.stdin)."""
    d = Path(dirpath)
    code = "#!%s\n%s\n" % (sys.executable, body)
    if os.name == "nt":
        with open(str(d / (name + ".stub.py")), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(code)
        (d / (name + ".cmd")).write_bytes(('@echo off\r\n"%s" "%%~dp0%s.stub.py" %%*\r\nexit /b %%ERRORLEVEL%%\r\n'
                                           % (sys.executable, name)).encode("ascii"))
    else:
        (d / name).write_text(code)
        (d / name).chmod(0o755)


def make_stubs(dirpath, names=("claude", "grok", "gemini")):
    for n in names:
        make_stub(dirpath, n)


WT_STUB = '''#!{py}
import json, os, sys
def main():
    with open(os.environ["WT_LOG"], "a", encoding="utf-8", newline="\\n") as fh:
        fh.write(json.dumps(sys.argv[1:], ensure_ascii=False) + "\\n")
    return int(os.environ.get("WT_STUB_RC", "0"))
if __name__ == "__main__":
    sys.exit(main())
'''


def make_wt_stub(dirpath):
    """A stub `wt` that records its arguments (one JSON list per call) in $WT_LOG. On Windows it must be a real
    wt.exe (the real one is an .exe, and a .cmd would, rightly, be refused unusual arguments): a launcher built
    with the copy of distlib that pip vendors. Returns the path, or None when that cannot be built here."""
    d = Path(dirpath)
    if os.name != "nt":
        p = d / "wt"
        p.write_text(WT_STUB.format(py=sys.executable))
        p.chmod(0o755)
        return p
    try:
        from pip._vendor.distlib.scripts import ScriptMaker
    except Exception:
        return None
    with open(str(d / "wtstub.py"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(WT_STUB.format(py=sys.executable))
    sm = ScriptMaker(str(d), str(d))
    sm.variants = {""}
    sm.clobber = True
    sm.make("wt = wtstub:main")
    exe = d / "wt.exe"
    os.environ["PYTHONPATH"] = str(d) + os.pathsep + os.environ.get("PYTHONPATH", "")
    return exe if exe.exists() else None


class FakeOllama:
    """Serves /api/tags and /api/chat on 127.0.0.1:<free port>."""

    def __init__(self, models=("fake-model:latest",), reply="local answer"):
        self.models, self.reply, self.requests = list(models), reply, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, obj):
                b = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                self._send({"models": [{"name": m} for m in outer.models]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                self._send({"message": {"role": "assistant", "content": outer.reply}})

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def needs_tmux_stub(cls):
    """Tests that drive trio through a POSIX `#!/bin/sh` stub tmux (or a real tmux): not runnable on native Windows,
    where trio has no tmux at all. Windows sessions are covered by tests/test_wt.py."""
    return unittest.skipIf(os.name == "nt", "needs tmux (and a POSIX shell), which native Windows does not have")(cls)


class IsolatedCase(unittest.TestCase):
    """Fresh XDG dirs, a PATH holding only stub CLIs (+ system tools), no inherited trio settings."""
    stubs = ("claude", "grok", "gemini")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.cfg, self.data, self.stubdir = self.tmp / "cfg", self.tmp / "data", self.tmp / "stubs"
        for d in (self.cfg, self.data, self.stubdir):
            d.mkdir()
        make_stubs(self.stubdir, self.stubs)
        self._saved = dict(os.environ)
        for k in list(os.environ):
            if k.startswith(("TRIO_", "TEAM_", "GASK_", "XASK_", "LASK_", "STUB_")):
                del os.environ[k]
        os.environ["XDG_CONFIG_HOME"] = str(self.cfg)
        os.environ["XDG_DATA_HOME"] = str(self.data)
        os.environ["PATH"] = f"{self.stubdir}{os.pathsep}{system_path()}"
        self._home = tempfile.TemporaryDirectory()          # outside self.tmp: the MCP roots are self.tmp
        self.home = Path(self._home.name).resolve()
        os.environ["HOME"] = os.environ["USERPROFILE"] = str(self.home)     # nothing may reach the real profile
        os.environ["TRIO_MCP_ROOTS"] = str(self.tmp)       # tool calls may use the temp repos
        os.environ["STUB_LOG"] = str(self.tmp / "stub.log")
        # status-row edits must never reach a real ~/.claude, ~/.grok, ~/.codex or ~/.gemini
        self.agentcfg = self.tmp / "agentcfg"
        self.agentcfg.mkdir()
        os.environ["TRIO_CLAUDE_SETTINGS"] = str(self.agentcfg / "claude-settings.json")
        os.environ["TRIO_GROK_CONFIG"] = str(self.agentcfg / "grok-config.toml")
        os.environ["TRIO_CODEX_CONFIG"] = str(self.agentcfg / "codex-config.toml")
        os.environ["TRIO_GEMINI_SETTINGS"] = str(self.agentcfg / "gemini-settings.json")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._saved)
        self._tmp.cleanup()
        self._home.cleanup()

    def remove_stub(self, name):
        """Take a stub CLI off the PATH (all the files it is made of)."""
        for f in (name, name + ".cmd", name + ".stub.py", name + ".exe"):
            try:
                (self.stubdir / f).unlink()
            except OSError:
                pass

    def add_pane_host(self):
        """What `trio doctor` needs besides a cloud CLI: tmux, or `wt` on Windows."""
        if os.name == "nt":
            (self.stubdir / "wt.cmd").write_text("@exit /b 0\r\n")
        else:
            (self.stubdir / "tmux").write_text("#!/bin/sh\nexit 0\n")
            (self.stubdir / "tmux").chmod(0o755)

    def git_repo(self, name="proj", files=None):
        d = self.tmp / name
        d.mkdir()
        files = files or {"main.py": "def add(a, b):\n    return a + b\n", "README.md": "# demo\n"}
        for f, c in files.items():
            (d / f).parent.mkdir(parents=True, exist_ok=True)
            (d / f).write_text(c, encoding="utf-8")
        g = lambda *a: subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True)
        g("init", "-q")
        g("add", "-f", ".")
        g("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init")
        return d

    def run_script(self, script, *args, cwd=None, stdin="", env=None, timeout=60):
        e = dict(os.environ)
        e.update(env or {})
        return subprocess.run([sys.executable, str(BIN / script), *args], capture_output=True, encoding="utf-8",
                              errors="replace", input=stdin, cwd=cwd, env=e, timeout=timeout)
