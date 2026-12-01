"""Native Windows (no tmux, no process groups, .cmd shims for the agent CLIs).

Tests that need Windows itself (a real cmd.exe, taskkill, install.ps1) run only there (CI: the native Windows job).
The rest run everywhere with `trio_common.is_windows` switched on, so a regression shows on macOS and Linux too.
The security rule (A3): text that a user controls never becomes an argument of a .cmd/.bat child, because cmd.exe
parses the command line again and Python does not escape for it."""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

from helpers import IsolatedCase, BIN, ROOT, FakeOllama, make_stub

import trio_common as tc
import trio_status
import trio_train

WIN = os.name == "nt"
only_windows = unittest.skipUnless(WIN, "needs native Windows (cmd.exe, taskkill, PowerShell)")

HOSTILE = [
    "x & echo PWNED > {marker}",
    '"x" | calc',
    "%COMSPEC%",
    "^& echo PWNED > {marker}",
    "line one\nline two & echo PWNED > {marker}",
    "\uff06 echo PWNED > {marker}",                    # a fullwidth ampersand: cmd's code-page conversion can turn it into '&'
    "a\r\nb",
    "100% !x! ^ (y)",
]


class CheckArgsTests(unittest.TestCase):
    """The guard itself (every platform)."""

    def test_plain_arguments_pass(self):
        for a in ("gpt-5.1", "models/gemini-2.5-pro", "C:\\Users\\RUNNER~1\\AppData\\Local\\Temp\\trio_x.txt", "a b",
                  "qwen2.5-coder:7b", "", "-p"):
            tc.check_batch_args("gemini.cmd", [a])

    def test_anything_else_is_refused_with_one_plain_error(self):
        for a in ("x & y", "x|y", "%PATH%", "a^b", 'a"b', "a;b", "a\nb", "a>b", "a<b", "a(b)", "!x!", "`x`", "$x",
                  "caf\u00e9", "\uff06", "a,b", "a=b", "a'b"):
            with self.assertRaises(tc.UserError, msg=a) as cm:
                tc.check_batch_args("gemini.cmd", [a])
            self.assertEqual(len(str(cm.exception).splitlines()), 1)

    def test_only_batch_files_on_windows_are_checked(self):
        with mock.patch.object(tc, "is_windows", return_value=True):
            self.assertTrue(tc.is_batch("C:\\x\\gemini.CMD"))
            self.assertTrue(tc.is_batch("c:\\x\\a.bat"))
            self.assertFalse(tc.is_batch("C:\\x\\grok.exe"))
        with mock.patch.object(tc, "is_windows", return_value=False):
            self.assertFalse(tc.is_batch("/x/gemini.cmd"))
            self.assertEqual(tc.launch_argv(["gemini", "-p", "x & y"]), ["gemini", "-p", "x & y"])      # POSIX: untouched

    def test_launch_argv_refuses_for_a_cmd_and_resolves_the_path(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(d), True)
        (d / "tool.cmd").write_text("@echo off\r\n")
        (d / "tool.exe").write_bytes(b"MZ")
        env = {"PATH": str(d), "PATHEXT": ".COM;.EXE;.BAT;.CMD"}
        with mock.patch.object(tc, "is_windows", return_value=True), mock.patch.dict(os.environ, env):
            with mock.patch.object(shutil, "which", side_effect=lambda n, **k: str(d / (n + ".cmd"))):
                with self.assertRaises(tc.UserError):
                    tc.launch_argv(["tool", "--model", "x & calc"])
                self.assertEqual(tc.launch_argv(["tool", "--model", "gpt-5"])[1:], ["--model", "gpt-5"])
            with mock.patch.object(shutil, "which", side_effect=lambda n, **k: str(d / (n + ".exe"))):
                self.assertEqual(tc.launch_argv(["tool", "x & calc"])[1:], ["x & calc"])      # an .exe takes any text


class StdinReaderTests(unittest.TestCase):
    """The reader thread used where select() cannot watch a pipe (Windows); forced on here so it runs everywhere."""

    def run_reader(self, delay, payload, env=None, second_delay=0.0):
        code = ("import sys; sys.path.insert(0, %r); import trio_common as tc; "
                "sys.stdout.buffer.write(tc.read_stdin_all('p', threaded=True).encode())" % str(BIN))
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        data_file = os.path.join(d, "payload")
        with open(data_file, "w", encoding="utf-8", newline="") as fh:
            fh.write(payload)
        producer = ("import sys, time; time.sleep(%r); sys.stdout.buffer.write(open(%r, 'rb').read()); "
                    "sys.stdout.flush(); sys.stdout.buffer.flush(); time.sleep(%r); sys.stdout.buffer.write(b'TAIL')" % (delay, data_file, second_delay))
        prod = subprocess.Popen([sys.executable, "-c", producer], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        r = subprocess.run([sys.executable, "-c", code], stdin=prod.stdout, capture_output=True,
                           env=dict(os.environ, **(env or {})), timeout=60)
        r.stdout = r.stdout.decode("utf-8")
        r.stderr = r.stderr.decode("utf-8", "replace")
        prod.stdout.close()
        prod.wait()
        return r

    def test_data_arrives_after_a_pause_and_nothing_is_cut(self):
        r = self.run_reader(0.5, "HEAD-", second_delay=1.0)
        self.assertEqual(r.stdout, "HEAD-TAIL")
        self.assertEqual(r.stderr, "")

    def test_one_waiting_line_after_five_seconds(self):
        r = self.run_reader(6.0, "LATE")
        self.assertEqual(r.stdout, "LATE" + "TAIL")
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertIn("waiting for piped input", r.stderr)

    def test_stdin_wait_gives_up_on_the_first_byte(self):
        r = self.run_reader(5.0, "LATE", env={"TRIO_STDIN_WAIT": "1"})
        self.assertEqual(r.stdout, "")
        self.assertIn("going on without it", r.stderr)

    def test_big_input_is_complete(self):
        data = "".join("line %06d\n" % i for i in range(60000))
        r = self.run_reader(0, data)
        self.assertEqual(r.stdout, data + "TAIL")


class ProcessTests(unittest.TestCase):
    """Timeouts stop the whole child tree and nothing else."""

    CHILD = textwrap.dedent('''
        import os, subprocess, sys, time
        d = sys.argv[1]
        gc = subprocess.Popen([sys.executable, "-c", "import os,time,sys; open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(120)",
                               os.path.join(d, "grandchild.pid")])
        open(os.path.join(d, "child.pid"), "w").write(str(os.getpid()))
        try:
            import signal
            signal.signal(signal.SIGTERM, signal.SIG_IGN)       # ignores termination (POSIX); Windows has no SIGTERM handler
        except Exception:
            pass
        time.sleep(120)
    ''')

    def wait_pid(self, path):
        for _ in range(100):
            try:
                return int(Path(path).read_text())
            except (OSError, ValueError):
                time.sleep(0.1)
        self.fail("no pid file " + str(path))

    def test_timeout_kills_the_child_and_the_grandchild(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(d), True)
        script = d / "child.py"
        script.write_text(self.CHILD)
        t0 = time.time()
        out, err, rc = tc.run_command([sys.executable, str(script), str(d)], None, str(d), 3)
        self.assertIsNone(rc)
        self.assertIn("timed out", err)
        self.assertLess(time.time() - t0, 30)
        pids = [self.wait_pid(d / "child.pid"), self.wait_pid(d / "grandchild.pid")]
        deadline = time.time() + 10
        while time.time() < deadline and any(trio_train.pid_alive(p) for p in pids):
            time.sleep(0.2)
        self.assertEqual([trio_train.pid_alive(p) for p in pids], [False, False], pids)

    def test_no_kill_after_the_child_has_exited(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        with mock.patch.object(subprocess, "run") as run:
            tc.kill_tree(p)
        run.assert_not_called()                           # its PID may already belong to somebody else

    def test_kill_tree_uses_taskkill_on_our_own_pid_only(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: p.poll() is None and p.kill())
        calls = []
        with mock.patch.object(subprocess, "run", side_effect=lambda argv, **k: calls.append(argv)):
            tc.kill_tree(p)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1:], ["/T", "/F", "/PID", str(p.pid)])
        self.assertTrue(calls[0][0].lower().endswith("taskkill.exe"))
        import ntpath
        self.assertTrue(ntpath.isabs(calls[0][0]) or os.path.isabs(calls[0][0]))                  # not looked up by name on a PATH the user controls
        p.kill()
        p.wait()

    def test_pid_alive_is_a_probe_not_a_signal(self):
        self.assertTrue(trio_train.pid_alive(os.getpid()))
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.assertFalse(trio_train.pid_alive(p.pid))

    def test_windows_branches_use_no_posix_only_calls(self):
        # the Windows branch of run_command must not touch os.killpg / start_new_session / signal.SIGKILL
        src = (BIN / "trio_common.py").read_text(encoding="utf-8")
        body = src[src.index("def _new_group_kwargs"):src.index("def run_command")]
        self.assertIn("CREATE_NEW_PROCESS_GROUP", body)
        self.assertIn("taskkill", body)

    @only_windows
    def test_isatty_is_false_for_nul(self):
        fd = os.open(os.devnull, os.O_RDONLY)
        try:
            self.assertFalse(tc.isatty(fd))               # os.isatty() says True here
        finally:
            os.close(fd)


class EntryPointTests(IsolatedCase):
    """Every command, started with no input at all (stdin from NUL), ends without a traceback; the tmux-only helper
    scripts say so in one line on Windows."""
    ENTRY = (("agents", ["welcome"]), ("agents", ["help"]), ("gask", ["q"]), ("xask", ["q"]), ("cask", ["q"]),
             ("lask", ["q"]), ("team", ["-n", "--kind", "answer", "--lead", "gemini", "--", "hi"]),
             ("trio-mcp", []), ("trio-train", ["--auto-check"]), ("trio-setup", ["--check"]),
             ("trio-statusline", []), ("trio-layout", []), ("trio-live", ["reset"]))

    def test_no_traceback_from_any_entry_point(self):
        for script, args in self.ENTRY:
            r = subprocess.run([sys.executable, str(BIN / script), *args], capture_output=True, encoding="utf-8",
                               errors="replace", stdin=subprocess.DEVNULL, env=dict(os.environ), timeout=120)
            self.assertNotIn("Traceback", r.stderr, (script, r.stderr))
            self.assertNotIn("Traceback", r.stdout, (script, r.stdout))
            if script == "trio-statusline":
                self.assertEqual((r.returncode, r.stderr), (0, ""))
            if WIN and script in ("trio-layout", "trio-live"):
                self.assertEqual(r.returncode, 1, script)
                self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
                self.assertIn("needs tmux", r.stderr)
                self.assertIn("WSL2", r.stderr)


class PathsAndFilesTests(IsolatedCase):
    def test_default_locations_follow_the_home_folder(self):
        for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
            os.environ.pop(k)
        with mock.patch.object(tc, "is_windows", return_value=True):
            self.assertEqual(tc.config_file(), self.home / ".config" / "trio" / "config")
            self.assertEqual(tc.data_home(), self.home / ".local" / "share" / "trio")
            self.assertEqual(tc.lessons_dir(), self.home / ".local" / "share" / "trio" / "lessons")

    def test_xdg_variables_still_win(self):
        with mock.patch.object(tc, "is_windows", return_value=True):
            self.assertEqual(tc.config_file(), self.cfg / "trio" / "config")
            self.assertEqual(tc.data_home(), self.data / "trio")

    def test_config_written_by_a_windows_editor_parses(self):
        (self.cfg / "trio").mkdir()
        raw = b"\xef\xbb\xbf# comment\r\nTEAM_OWNER=\"Zo\xc3\xab Lee\"\r\nTRIO_REPOS=C:\\code;D:\\src\r\n\r\nTRIO_TRAIN=1\r\n"
        (self.cfg / "trio" / "config").write_bytes(raw)
        cfg = tc.load_config()
        self.assertEqual(cfg, {"TEAM_OWNER": "Zo\u00eb Lee", "TRIO_REPOS": "C:\\code;D:\\src", "TRIO_TRAIN": "1"})
        self.assertEqual(tc.parse_config(raw.decode("utf-8")), cfg)          # a BOM left in the text is ignored too

    def test_lessons_written_by_a_windows_editor_parse(self):
        root = self.tmp / "proj"
        root.mkdir()
        path = tc.lessons_path(root)
        path.parent.mkdir(parents=True)
        path.write_bytes("\ufeff# trio lessons\r\n\r\n- [2026-11-01] Prefer small functions \u2713\r\n- plain lesson\r\n".encode("utf-8"))
        got = tc.read_lessons(root)
        self.assertEqual([t for _, t in got], ["Prefer small functions \u2713", "plain lesson"])
        self.assertIn("Prefer small functions \u2713", tc.lessons_context(root))

    def test_new_files_are_utf8_with_lf_and_modes_never_raise(self):
        root = self.tmp / "proj2"
        root.mkdir()
        path = tc.append_lessons(root, ["Caf\u00e9 \u2713 lesson"], date="2026-12-01")
        data = path.read_bytes()
        self.assertNotIn(b"\r", data)
        self.assertIn("Caf\u00e9 \u2713".encode("utf-8"), data)
        tc.best_effort_chmod(self.tmp / "does-not-exist", 0o600)                # no exception
        target = self.tmp / "f.txt"
        tc.write_text(target, "a\nb\n", 0o600)
        self.assertEqual(target.read_bytes(), b"a\nb\n")

    def test_the_folder_lists_use_the_platform_separator(self):
        from trio_mcp import allowed_roots
        os.environ["TRIO_MCP_ROOTS"] = os.pathsep.join([str(self.tmp), str(self.home)])
        roots = allowed_roots()
        self.assertIn(os.path.normcase(os.path.realpath(str(self.tmp))), roots)
        self.assertEqual(tc.pathsep_split("a%sb%s" % (os.pathsep, os.pathsep)), ["a", "b"])


class StatusRowTests(IsolatedCase):
    stubs = ("claude", "grok", "gemini", "codex")

    def setUp(self):
        super().setUp()
        for k in ("TRIO_CLAUDE_SETTINGS", "TRIO_GROK_CONFIG", "TRIO_CODEX_CONFIG", "TRIO_GEMINI_SETTINGS"):
            os.environ.pop(k)                       # use the default locations: they must be right or refused
        self.p = mock.patch.object(tc, "is_windows", return_value=True)
        self.p.start()
        self.addCleanup(self.p.stop)

    def test_locations_are_under_the_user_profile(self):
        self.assertEqual(trio_status.config_path("codex"), self.home / ".codex" / "config.toml")
        self.assertEqual(trio_status.config_path("gemini"), self.home / ".gemini" / "settings.json")
        self.assertEqual(trio_status.config_path("claude"), self.home / ".claude" / "settings.json")

    def test_claude_and_grok_are_not_supported_on_windows_and_nothing_is_written(self):
        for cli in ("claude", "grok"):
            self.assertEqual(trio_status.status_for(cli, apply=True)[0], "not supported", cli)
        self.assertEqual(list(self.home.iterdir()), [])             # no file at a guessed location

    def test_gemini_and_codex_still_work(self):
        self.assertEqual(trio_status.status_for("gemini", apply=True)[0], "enabled")
        self.assertTrue((self.home / ".gemini" / "settings.json").exists())
        self.assertEqual(trio_status.status_for("gemini")[0], "on")

    def test_a_path_given_in_the_environment_is_honoured_for_claude(self):
        os.environ["TRIO_CLAUDE_SETTINGS"] = str(self.agentcfg / "claude-settings.json")
        self.assertEqual(trio_status.status_for("claude", apply=True)[0], "enabled")
        self.assertIn("trio-statusline", (self.agentcfg / "claude-settings.json").read_text())


@only_windows
class StubCmdInjectionTests(IsolatedCase):
    """The real thing: stub CLIs are .cmd files, so cmd.exe parses whatever argument we give them."""
    stubs = ("claude", "grok", "gemini", "codex")

    def setUp(self):
        super().setUp()
        self.marker = self.tmp / "PWNED.txt"
        self.dump = self.tmp / "stdin"
        os.environ["STUB_STDIN_DUMP"] = str(self.dump)
        self.assertTrue(shutil.which("gemini").lower().endswith(".cmd"))

    def received(self, name):
        return Path(str(self.dump) + "." + name).read_bytes().decode("utf-8")

    def hostile(self):
        for h in HOSTILE:
            yield h.replace("{marker}", str(self.marker))

    def check_clean(self, text):
        self.assertFalse(self.marker.exists(), "an injected command ran: " + repr(text))

    def test_gask_question_travels_on_stdin(self):
        for q in self.hostile():
            r = self.run_script("gask", q, stdin="")
            self.assertEqual(r.returncode, 0, (q, r.stderr))
            self.check_clean(q)
            self.assertEqual(self.received("gemini"), q + "\n", q)
        line = (self.tmp / "stub.log").read_text().splitlines()[-1]
        self.assertEqual(line, "gemini --approval-mode plan --skip-trust -o text -p Carry out the instructions given above on stdin.")

    def test_gask_with_piped_data_keeps_question_and_data(self):
        r = subprocess.run([sys.executable, str(BIN / "gask"), "x & echo PWNED > %s" % self.marker], capture_output=True,
                           input="data \u2713\r\nmore\n".encode("utf-8"), env=dict(os.environ), timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.check_clean("")
        self.assertEqual(self.received("gemini"), "x & echo PWNED > %s\n\ndata \u2713\r\nmore\n" % self.marker)

    def test_xask_question_travels_in_a_prompt_file(self):
        for q in self.hostile():
            r = self.run_script("xask", q, stdin="")
            self.assertEqual(r.returncode, 0, (q, r.stderr))
            self.check_clean(q)
            self.assertEqual(self.received("grok"), q + "\n\n", q)

    def test_cask_question_travels_on_stdin(self):
        for q in self.hostile():
            r = self.run_script("cask", q, stdin="")
            self.assertEqual(r.returncode, 0, (q, r.stderr))
            self.check_clean(q)
            self.assertEqual(self.received("codex"), q + "\n\n", q)

    def test_team_task_travels_on_stdin_for_every_lead(self):
        for lead in ("gemini", "grok", "codex", "claude"):
            q = "x & echo PWNED > %s" % self.marker
            r = self.run_script("team", "--kind", "answer", "--lead", lead, "--no-review", "-q", "--", q, stdin="")
            self.assertEqual(r.returncode, 0, (lead, r.stderr))
            self.check_clean(q)
            self.assertIn(q, self.received(lead), lead)

    def test_bad_model_names_are_refused_and_nothing_runs(self):
        cases = (("gask", "GASK_MODEL", "gemini"), ("xask", "XASK_MODEL", "grok"), ("cask", "CASK_MODEL", "codex"))
        for script, key, name in cases:
            for bad in ("x & echo PWNED > %s" % self.marker, "%COMSPEC%", '"m" | calc', "m\nn", "caf\u00e9"):
                r = self.run_script(script, "q", stdin="", env={key: bad})
                self.assertEqual(r.returncode, 1, (script, bad, r.stdout, r.stderr))
                self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.check_clean(bad)
            self.assertFalse(Path(str(self.dump) + "." + name).exists(), script)       # the stub never ran
        r = self.run_script("gask", "q", stdin="", env={"GASK_MODEL": "gemini-2.5-pro"})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_bad_claude_or_codex_model_is_refused_by_team_and_oneshot(self):
        bad = "x & echo PWNED > %s" % self.marker
        os.environ["TEAM_CLAUDE_MODEL"] = bad
        text, err = tc.oneshot("claude", "hello", self.tmp, 30)
        self.assertEqual(text, "")
        self.assertIn("not starting claude", err)
        self.check_clean(bad)
        os.environ["TEAM_CODEX_MODEL"] = bad
        text, err = tc.oneshot("codex", "hello", self.tmp, 30)
        self.assertEqual(text, "")
        self.check_clean(bad)
        self.assertFalse(Path(str(self.dump) + ".claude").exists())
        self.assertFalse(Path(str(self.dump) + ".codex").exists())

    def test_oneshot_prompts_travel_by_stdin_or_file_for_every_cli(self):
        q = "x & echo PWNED > %s\n\"y\" | calc %%COMSPEC%% ^&" % self.marker
        for agent in ("gemini", "grok", "codex", "claude"):
            text, err = tc.oneshot(agent, q, self.tmp, 60)
            self.assertEqual((text, err), ("stub answer from " + agent, ""), agent)
            self.check_clean(q)
            self.assertEqual(self.received(agent), q, agent)

    def test_a_working_folder_with_shell_characters_is_not_an_argument(self):
        d = self.tmp / "a & echo PWNED & x^y %PATH%"
        d.mkdir()
        r = self.run_script("team", "-C", str(d), "--kind", "answer", "--lead", "codex", "--no-review", "-q", "--", "hello", stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.tmp / "PWNED").exists())
        self.assertNotIn("-C", (self.tmp / "stub.log").read_text())          # on Windows the folder is the child's cwd only

    def test_non_ascii_text_goes_through_unharmed(self):
        q = "\u00fcn\u00ef \u2713 \u4e2d"
        for script, name in (("gask", "gemini"), ("xask", "grok"), ("cask", "codex")):
            r = self.run_script(script, q, stdin="")
            self.assertEqual(r.returncode, 0, (script, r.stderr))
            self.assertIn(q, self.received(name))
        os.environ["STUB_GEMINI"] = "echo"
        r = subprocess.run([sys.executable, str(BIN / "gask"), q], capture_output=True, stdin=subprocess.DEVNULL, env=dict(os.environ))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(q.encode("utf-8"), r.stdout)

    def test_mcp_tools_keep_text_out_of_arguments(self):
        import trio_mcp
        q = "x & echo PWNED > %s" % self.marker
        text, is_err = trio_mcp.call_tool("ask_gemini", {"question": q, "context": "%PATH% ^ \"z\""})
        self.assertFalse(is_err, text)
        self.check_clean(q)
        self.assertIn(q, self.received("gemini"))
        text, is_err = trio_mcp.call_tool("team_plan", {"task": q})
        self.assertFalse(is_err, text)
        self.check_clean(q)

    def test_the_team_exe_is_never_the_cmd_shim(self):
        import trio_mcp
        self.assertTrue(trio_mcp.team_exe().endswith("team"))
        self.assertFalse(trio_mcp.team_exe().lower().endswith(".cmd"))


@only_windows
class ShimTests(IsolatedCase):
    """install.ps1 and the .cmd launchers it writes."""
    stubs = ("claude", "grok", "gemini", "codex")
    SHELLS = [p for p in (shutil.which("powershell"), shutil.which("pwsh")) if p]    # full paths: the tests narrow PATH

    def install(self, shell, bin_dir, extra_env=None, piped=False):
        env = dict(os.environ, TRIO_BIN_DIR=str(bin_dir), TRIO_PYTHON=sys.executable, **(extra_env or {}))   # the Python under test
        if piped:
            cmd = [shell, "-NoProfile", "-Command", "Get-Content -Raw -LiteralPath '%s' | Invoke-Expression" % (ROOT / "install.ps1")]
        else:
            cmd = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1")]
        return subprocess.run(cmd, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=300)

    def test_install_twice_and_the_files(self):
        self.assertTrue(self.SHELLS)
        for shell in self.SHELLS:
            bin_dir = self.tmp / ("bin-" + Path(shell).stem)
            for _ in range(2):
                r = self.install(shell, bin_dir)
                self.assertEqual(r.returncode, 0, (shell, r.stdout, r.stderr))
            self.assertIn("is not on your PATH", r.stdout)
            self.assertIn("SetEnvironmentVariable", r.stdout)
            names = {p.name for p in bin_dir.iterdir()}
            for n in ("agents", "team", "gask", "xask", "cask", "lask", "trio-setup", "trio-train", "trio-mcp",
                      "trio-statusline", "trio-layout", "trio-live", "trio_common.py", "trio_wt.py"):
                self.assertIn(n, names, (shell, n))
            for n in ("trio", "agents", "team", "gask", "xask", "cask", "lask", "trio-setup", "trio-train", "trio-mcp",
                      "trio-statusline", "trio-layout", "trio-live"):
                raw = (bin_dir / (n + ".cmd")).read_bytes()
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), n)                 # a BOM breaks the first line
                raw.decode("ascii")
                self.assertIn(b"\r\n", raw)
                self.assertIn(b'"%~dp0', raw)
                self.assertIn(b" %*\r\n", raw)
                self.assertTrue(raw.endswith(b"exit /b %ERRORLEVEL%\r\n"))
            self.assertIn(b"agents", (bin_dir / "trio.cmd").read_bytes())

    def test_nothing_outside_the_two_folders_changes(self):
        reg = subprocess.run(["reg", "query", "HKCU\\Environment", "/v", "Path"], capture_output=True, text=True).stdout
        bin_dir = self.tmp / "bin-reg"
        self.assertEqual(self.install(self.SHELLS[0], bin_dir).returncode, 0)
        after = subprocess.run(["reg", "query", "HKCU\\Environment", "/v", "Path"], capture_output=True, text=True).stdout
        self.assertEqual(reg, after)

    def test_piped_install_clones_then_updates(self):
        origin = self.tmp / "origin"
        (origin / "bin").mkdir(parents=True)
        for f in BIN.iterdir():
            if f.is_file():
                shutil.copy2(f, origin / "bin" / f.name)
        shutil.copy2(ROOT / "install.ps1", origin / "install.ps1")
        g = lambda *a: subprocess.run(["git", "-C", str(origin), *a], check=True, capture_output=True)
        g("init", "-q")
        g("add", "-f", ".")
        g("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init")
        local = self.tmp / "localappdata"
        for shell in self.SHELLS:
            bin_dir = self.tmp / ("pbin-" + Path(shell).stem)
            env = {"LOCALAPPDATA": str(local), "TRIO_REPO_URL": str(origin)}
            r = self.install(shell, bin_dir, env, piped=True)
            self.assertEqual(r.returncode, 0, (shell, r.stdout, r.stderr))
            r = self.install(shell, bin_dir, env, piped=True)
            self.assertEqual(r.returncode, 0, (shell, r.stdout, r.stderr))
            self.assertIn("updating", r.stdout)
            self.assertTrue((bin_dir / "trio.cmd").exists())
        self.assertTrue((local / "trio" / "repo" / ".git").exists())

    def installed(self, shell=None):
        bin_dir = self.tmp / "bin-run"
        r = self.install(shell or self.SHELLS[0], bin_dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ["PATH"]
        return bin_dir

    def run_cmd(self, line, stdin=""):
        return subprocess.run(line, capture_output=True, text=True, input=stdin, env=dict(os.environ), timeout=120)

    def test_the_shims_run_the_scripts(self):
        self.installed()
        r = self.run_cmd(["trio.cmd", "help"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("several AI agents side by side", r.stdout)
        self.assertIn("[WSL2 only]", r.stdout)
        r = self.run_cmd(["team.cmd", "-n", "x"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("lead", r.stdout)
        r = self.run_cmd(["gask.cmd", "where is it"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "stub answer from gemini")
        r = self.run_cmd(["trio.cmd", "doctor"])
        self.assertIn("trio doctor", r.stdout)
        self.assertIn("wt ", r.stdout)

    def test_the_launcher_command_is_chosen_at_install_time(self):
        env = dict(os.environ, TRIO_BIN_DIR=str(self.tmp / "b1"))
        env.pop("TRIO_PYTHON", None)
        r = subprocess.run([self.SHELLS[0], "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1")],
                           capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("(launchers: py -3)", r.stdout)                       # the py launcher when there is one
        self.assertIn(b'py -3 "%~dp0agents" %*', (self.tmp / "b1" / "trio.cmd").read_bytes())
        env["TRIO_PYTHON"] = sys.executable
        r = subprocess.run([self.SHELLS[0], "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1")],
                           capture_output=True, text=True, env=dict(env, TRIO_BIN_DIR=str(self.tmp / "b2")), stdin=subprocess.DEVNULL, timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(('"%s" "%%~dp0agents" %%*' % sys.executable).encode(), (self.tmp / "b2" / "trio.cmd").read_bytes())
        env["TRIO_PYTHON"] = "py -3 & calc"                                  # not plain words: refused
        r = subprocess.run([self.SHELLS[0], "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1")],
                           capture_output=True, text=True, env=dict(env, TRIO_BIN_DIR=str(self.tmp / "b3")), stdin=subprocess.DEVNULL, timeout=300)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.tmp / "b3" / "trio.cmd").exists())

    def test_exit_code_and_stdin_pass_through_the_shim(self):
        self.installed()
        os.environ["STUB_GEMINI"] = "fail"
        r = self.run_cmd(["gask.cmd", "q"])
        self.assertEqual(r.returncode, 3, r.stderr)

    def test_arguments_arrive_byte_for_byte(self):
        """Arguments quoted the way a user types them (or the way Python's subprocess quotes them) reach the script
        unchanged. NOT covered, and not coverable from inside a .cmd file: %VAR% of an existing variable is
        expanded by cmd.exe before the launcher runs (see test_percent_variables_are_expanded_by_cmd_itself)."""
        self.installed()
        dump = self.tmp / "stdin"
        os.environ["STUB_STDIN_DUMP"] = str(dump)
        typed = ["a b", "x&y", "x | y", "a^b", "100%", "!x!", "one (two) three", "\u00fcn\u00ef \u2713", "it's", "a,b;c=d"]
        for q in typed:                                   # as typed at a prompt: "..." around the argument
            r = subprocess.run('cmd /c ""%s" "%s""' % (shutil.which("gask.cmd"), q), capture_output=True, input=b"",
                               env=dict(os.environ), timeout=120)
            self.assertEqual(r.returncode, 0, (q, r.stderr))
            self.assertEqual(Path(str(dump) + ".gemini").read_bytes().decode("utf-8"), q + "\n", q)
        for q in ["a b", 'say "hi"', '"x" | calc', "x & y", "plain", "tail\\"]:      # as Python quotes a list
            r = subprocess.run(["gask.cmd", q], capture_output=True, input=b"", env=dict(os.environ), timeout=120)
            self.assertEqual(r.returncode, 0, (q, r.stderr))
            self.assertEqual(Path(str(dump) + ".gemini").read_bytes().decode("utf-8"), q + "\n", q)

    def test_percent_variables_are_expanded_by_cmd_itself(self):
        """Documents a limit of every .cmd launcher: cmd.exe replaces %PATH% before the batch file runs, so the
        script cannot receive that text literally. (An unset %NAME% stays as typed.)"""
        self.installed()
        dump = self.tmp / "stdin"
        os.environ["STUB_STDIN_DUMP"] = str(dump)
        r = subprocess.run(["gask.cmd", "%TRIO_TEST_VAR%"], capture_output=True, input=b"", env=dict(os.environ, TRIO_TEST_VAR="expanded"))
        self.assertEqual(Path(str(dump) + ".gemini").read_bytes().decode(), "expanded\n")


if __name__ == "__main__":
    unittest.main()
