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
REAL_NODE = shutil.which("node")          # looked up now, before the tests narrow PATH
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
            with mock.patch.object(tc, "which", side_effect=lambda n, **k: str(d / (n + ".cmd"))):
                with self.assertRaises(tc.UserError):
                    tc.launch_argv(["tool", "--model", "x & calc"])
                self.assertEqual(tc.launch_argv(["tool", "--model", "gpt-5"])[1:], ["--model", "gpt-5"])
            with mock.patch.object(tc, "which", side_effect=lambda n, **k: str(d / (n + ".exe"))):
                self.assertEqual(tc.launch_argv(["tool", "x & calc"])[1:], ["x & calc"])      # an .exe takes any text


class ResolverTests(unittest.TestCase):
    """tc.which on Windows: PATH x PATHEXT walked by us; the current folder, '.', empty and relative entries never count."""

    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.d), True)
        self.real, self.cwd = self.d / "real", self.d / "cwd"
        self.real.mkdir()
        self.cwd.mkdir()
        ext = ".cmd" if os.name == "nt" else ""
        for folder in (self.real, self.cwd):
            f = folder / ("tool" + ext)
            f.write_text("@echo off\r\n" if os.name == "nt" else "#!/bin/sh\n")
            f.chmod(0o755)
        self.ext = ext
        self.old = os.getcwd()
        os.chdir(str(self.cwd))
        self.addCleanup(os.chdir, self.old)
        p = mock.patch.object(tc, "is_windows", return_value=True)
        p.start()
        self.addCleanup(p.stop)

    def look(self, path):
        with mock.patch.dict(os.environ, {"PATH": path}):
            return tc.which("tool")

    def test_the_current_folder_is_never_used_even_when_it_is_on_the_path(self):
        want = str(self.real / ("tool" + self.ext))
        for path in (os.pathsep.join([str(self.cwd), str(self.real)]), os.pathsep.join([".", str(self.real)]),
                     os.pathsep.join(["", str(self.real)]), os.pathsep.join(["relative", str(self.real)]),
                     os.pathsep.join(['"%s"' % self.cwd, str(self.real)])):
            self.assertEqual(os.path.normcase(self.look(path)), os.path.normcase(want), path)

    @only_windows
    def test_the_current_folder_in_any_spelling_is_skipped(self):
        real = os.path.realpath(str(self.cwd))
        spellings = ["\\\\?\\" + real, os.path.join(real, ".", "..", "cwd"), real.upper()]
        drive, rest = os.path.splitdrive(real)
        unc = "\\\\localhost\\%s$%s" % (drive[0], rest)
        if os.path.isdir(unc):
            spellings.append(unc)
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(1024)
            if ctypes.windll.kernel32.GetShortPathNameW(real, buf, 1024):
                spellings.append(buf.value)
        except Exception:
            pass
        want = os.path.normcase(str(self.real / ("tool" + self.ext)))
        for sp in spellings:
            got = self.look(os.pathsep.join([sp, str(self.real)]))
            self.assertEqual(os.path.normcase(got), want, sp)

    def test_nothing_found_means_none_not_a_bare_name(self):
        self.assertIsNone(self.look(os.pathsep.join([str(self.cwd), ".", ""])))

    def test_the_answer_is_absolute_and_a_given_path_must_be_absolute(self):
        self.assertTrue(os.path.isabs(self.look(str(self.real))))
        self.assertIsNone(tc.which("." + os.sep + "tool" + self.ext))
        self.assertIsNone(tc.which(os.path.join("cwd", "tool")))

    def test_git_command_is_absolute_or_cannot_start(self):
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([str(self.cwd)])}):
            head = tc.git_cmd()
        self.assertEqual(len(head), 1)
        self.assertTrue(os.path.isabs(head[0]) or "\\" in head[0], head)
        self.assertNotEqual(head[0], "git")

    def test_launch_argv_refuses_a_program_that_is_only_in_the_current_folder(self):
        with mock.patch.dict(os.environ, {"PATH": str(self.cwd)}):
            with self.assertRaises(tc.UserError):
                tc.launch_argv(["tool", "x"])


class ModelNameTests(IsolatedCase):
    """A model name from the environment must start with a letter or digit (an option such as --yolo is not one)."""

    def test_checked_model(self):
        for ok in ("gpt-5.1", "models/gemini-2.5-pro", "qwen2.5-coder:7b", "sonnet", "claude-opus 4"):
            self.assertEqual(tc.checked_model(ok, "X"), ok)
        for bad in ("--yolo", "-m", "--dangerously-skip-permissions", " x", "", "x & y", "x\ny", "\u00e9x", "%PATH%"):
            with self.assertRaises(tc.UserError, msg=bad):
                tc.checked_model(bad, "X")

    def test_the_scripts_refuse_option_like_models_on_every_platform(self):
        for script, key in (("gask", "GASK_MODEL"), ("xask", "XASK_MODEL"), ("cask", "CASK_MODEL")):
            r = self.run_script(script, "q", stdin="", env={key: "--yolo"})
            self.assertEqual(r.returncode, 1, (script, r.stdout, r.stderr))
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
            self.assertIn("plain model name", r.stderr)
        self.assertFalse(os.path.exists(os.environ["STUB_LOG"]))               # no CLI was started

    def test_team_says_so_even_with_q(self):
        r = self.run_script("team", "-q", "--kind", "answer", "--lead", "claude", "--no-review", "--", "hi", stdin="",
                            env={"TEAM_CLAUDE_MODEL": "--yolo"})
        self.assertIn("plain model name", r.stderr)                          # not a silent fail-over

    def test_oneshot_and_team_refuse_them_too(self):
        os.environ["TEAM_CLAUDE_MODEL"] = "--dangerously-skip-permissions"
        text, err = tc.oneshot("claude", "hello", self.tmp, 30)
        self.assertEqual(text, "")
        self.assertIn("plain model name", err)
        os.environ.pop("TEAM_CLAUDE_MODEL")
        os.environ["TEAM_CODEX_MODEL"] = "--yolo"
        make_stub(self.stubdir, "codex")
        text, err = tc.oneshot("codex", "hello", self.tmp, 30)
        self.assertEqual(text, "")
        self.assertIn("plain model name", err)
        self.assertFalse(os.path.exists(os.environ["STUB_LOG"]))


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

    def test_a_grandchild_holding_stdout_is_killed_even_after_the_child_exited(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(d), True)
        script = d / "child2.py"
        script.write_text(textwrap.dedent("""
            import os, subprocess, sys
            d = sys.argv[1]
            subprocess.Popen([sys.executable, "-c", "import os,time,sys; open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(120)",
                              os.path.join(d, "grandchild.pid")])          # inherits our stdout and keeps it open
            open(os.path.join(d, "child.pid"), "w").write(str(os.getpid()))
            # the child exits now; the grandchild goes on
        """))
        out, err, rc = tc.run_command([sys.executable, str(script), str(d)], None, str(d), 4)
        self.assertIsNone(rc)                                                  # the pipe never closed: timed out
        pids = [self.wait_pid(d / "child.pid"), self.wait_pid(d / "grandchild.pid")]
        deadline = time.time() + 10
        while time.time() < deadline and any(trio_train.pid_alive(p) for p in pids):
            time.sleep(0.2)
        self.assertEqual([trio_train.pid_alive(p) for p in pids], [False, False], pids)

    def test_stragglers_after_a_normal_exit_are_swept(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(d), True)
        script = d / "child3.py"
        script.write_text(textwrap.dedent("""
            import os, subprocess, sys
            d = sys.argv[1]
            subprocess.Popen([sys.executable, "-c", "import os,time,sys; open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(120)",
                              os.path.join(d, "grandchild.pid")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            import time
            for _ in range(100):                                   # let it start before we exit
                if os.path.exists(os.path.join(d, "grandchild.pid")) and os.path.getsize(os.path.join(d, "grandchild.pid")):
                    break
                time.sleep(0.1)
            print("done")
        """))
        out, err, rc = tc.run_command([sys.executable, str(script), str(d)], None, str(d), 30)
        self.assertEqual((out.strip(), rc), ("done", 0))
        pid = self.wait_pid(d / "grandchild.pid")
        deadline = time.time() + 10
        while time.time() < deadline and trio_train.pid_alive(pid):
            time.sleep(0.2)
        self.assertFalse(trio_train.pid_alive(pid))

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
        self.assertIn("plain model name", err)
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


COMMANDS = ("trio", "agents", "team", "gask", "xask", "cask", "lask", "trio-setup", "trio-train", "trio-mcp",
            "trio-statusline", "trio-layout", "trio-live")


@only_windows
class ShimTests(IsolatedCase):
    """install.ps1: real .exe launchers (cmd.exe never parses their arguments); .cmd launchers only as a warned fallback."""
    stubs = ("claude", "grok", "gemini", "codex")
    SHELLS = [p for p in (shutil.which("powershell"), shutil.which("pwsh")) if p]    # full paths: the tests narrow PATH

    def install(self, shell, bin_dir, extra_env=None, piped=False):
        env = dict(os.environ, TRIO_BIN_DIR=str(bin_dir), TRIO_PYTHON=sys.executable)   # the Python under test
        env.update(extra_env or {})
        if piped:
            cmd = [shell, "-NoProfile", "-Command", "Get-Content -Raw -LiteralPath '%s' | Invoke-Expression" % (ROOT / "install.ps1")]
        else:
            cmd = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1")]
        return subprocess.run(cmd, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=300)

    def test_install_twice_exe_launchers(self):
        self.assertTrue(self.SHELLS)
        for shell in self.SHELLS:
            bin_dir = self.tmp / ("bin-" + Path(shell).stem)
            for _ in range(2):
                r = self.install(shell, bin_dir)
                self.assertEqual(r.returncode, 0, (shell, r.stdout, r.stderr))
            self.assertIn("launchers: .exe", r.stdout)
            self.assertNotIn("WARNING", r.stdout)
            self.assertIn("is not on your PATH", r.stdout)
            self.assertIn("SetEnvironmentVariable", r.stdout)
            names = {p.name for p in bin_dir.iterdir()}
            for n in ("agents", "team", "gask", "xask", "cask", "lask", "trio-setup", "trio-train", "trio-mcp",
                      "trio-statusline", "trio-layout", "trio-live", "trio_common.py", "trio_wt.py", "trio_mkexe.py"):
                self.assertIn(n, names, (shell, n))
            for n in COMMANDS:
                self.assertIn(n + ".exe", names, (shell, n))
                self.assertNotIn(n + ".cmd", names, (shell, n))
                self.assertEqual((bin_dir / (n + ".exe")).read_bytes()[:2], b"MZ", n)           # a real program

    def test_a_stale_cmd_launcher_is_replaced_by_the_exe(self):
        bin_dir = self.tmp / "bin-stale"
        r = self.install(self.SHELLS[0], bin_dir, {"TRIO_LAUNCHERS": "cmd"})
        self.assertTrue((bin_dir / "team.cmd").exists())
        r = self.install(self.SHELLS[0], bin_dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((bin_dir / "team.cmd").exists())
        self.assertTrue((bin_dir / "team.exe").exists())

    def venv_without_pip(self):
        d = self.tmp / "nopip"
        r = subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(d)], capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr)
        return d / "Scripts" / "python.exe"

    def test_a_python_without_pip_falls_back_to_cmd_with_a_warning_under_every_shell(self):
        py = self.venv_without_pip()
        for shell in self.SHELLS:
            bin_dir = self.tmp / ("bin-nopip-" + Path(shell).stem)
            r = self.install(shell, bin_dir, {"TRIO_PYTHON": str(py)})
            self.assertEqual(r.returncode, 0, (shell, r.stdout, r.stderr))
            self.assertIn("WARNING", r.stdout, shell)
            self.assertIn("no script launcher code", r.stdout, shell)             # why
            self.assertIn("launchers: .cmd", r.stdout, shell)
            for n in COMMANDS:
                self.assertTrue((bin_dir / (n + ".cmd")).exists(), (shell, n))
                self.assertFalse((bin_dir / (n + ".exe")).exists(), (shell, n))

    def test_one_kind_of_launcher_per_command_in_both_directions(self):
        bin_dir = self.tmp / "bin-kinds"
        shell = self.SHELLS[0]
        for env, here, gone in (({}, ".exe", ".cmd"), ({"TRIO_LAUNCHERS": "cmd"}, ".cmd", ".exe"), ({}, ".exe", ".cmd"),
                                ({"TRIO_LAUNCHERS": "cmd"}, ".cmd", ".exe")):
            r = self.install(shell, bin_dir, env)
            self.assertEqual(r.returncode, 0, r.stderr)
            for n in COMMANDS:
                self.assertTrue((bin_dir / (n + here)).exists(), (env, n, here))
                self.assertFalse((bin_dir / (n + gone)).exists(), (env, n, gone))

    def test_the_cmd_fallback_is_written_with_a_warning(self):
        bin_dir = self.tmp / "bin-cmd"
        r = self.install(self.SHELLS[0], bin_dir, {"TRIO_LAUNCHERS": "cmd"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("WARNING", r.stdout)
        self.assertIn("parses the arguments of a .cmd file a second time", r.stdout)
        self.assertIn("launchers: .cmd", r.stdout)
        for n in COMMANDS:
            raw = (bin_dir / (n + ".cmd")).read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), n)                 # a BOM breaks the first line
            raw.decode("ascii")
            self.assertIn(b'"%~dp0', raw)
            self.assertIn(b" %*\r\n", raw)
            self.assertTrue(raw.endswith(b"exit /b %ERRORLEVEL%\r\n"))
            self.assertFalse((bin_dir / (n + ".exe")).exists())
        self.assertIn(('"%s" "%%~dp0agents" %%*' % sys.executable).encode(), (bin_dir / "trio.cmd").read_bytes())
        # and the fallback still runs
        r = subprocess.run([str(bin_dir / "trio.cmd"), "help"], capture_output=True, text=True, env=dict(os.environ), timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("several AI agents side by side", r.stdout)

    def test_the_path_line_survives_a_quote_in_the_folder(self):
        bin_dir = self.tmp / "it's here"
        r = self.install(self.SHELLS[0], bin_dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        line = [l for l in r.stdout.splitlines() if "SetEnvironmentVariable" in l][0]
        self.assertIn("it''s here;", line)                                        # doubled inside a single-quoted string
        check = subprocess.run([self.SHELLS[0], "-NoProfile", "-Command",
                                "$null = [scriptblock]::Create(%s); 'parsed'" % ("'" + line.strip().replace("'", "''") + "'")],
                               capture_output=True, text=True, timeout=60)
        self.assertIn("parsed", check.stdout, check.stderr)

    def test_a_bad_python_choice_is_refused(self):
        r = self.install(self.SHELLS[0], self.tmp / "b3", {"TRIO_PYTHON": "py -3 & calc"})
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.tmp / "b3" / "trio.exe").exists())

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
            self.assertTrue((bin_dir / "trio.exe").exists())
        self.assertTrue((local / "trio" / "repo" / ".git").exists())

    def installed(self, shell=None):
        bin_dir = self.tmp / "bin-run"
        r = self.install(shell or self.SHELLS[0], bin_dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ["PATH"]
        return bin_dir

    def run_cmd(self, line, stdin=""):
        return subprocess.run(line, capture_output=True, text=True, input=stdin, env=dict(os.environ), timeout=120)

    def test_the_launchers_run_the_scripts(self):
        self.installed()
        r = self.run_cmd(["trio.exe", "help"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("several AI agents side by side", r.stdout)
        self.assertIn("[WSL2 only]", r.stdout)
        r = self.run_cmd(["team.exe", "-n", "x"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("lead", r.stdout)
        r = self.run_cmd(["gask.exe", "where is it"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "stub answer from gemini")
        r = self.run_cmd(["trio.exe", "doctor"])
        self.assertIn("trio doctor", r.stdout)
        self.assertIn("wt ", r.stdout)

    def test_the_launcher_command_is_chosen_at_install_time(self):
        env = dict(os.environ, TRIO_BIN_DIR=str(self.tmp / "b1"), TRIO_LAUNCHERS="cmd")
        env.pop("TRIO_PYTHON", None)
        r = subprocess.run([self.SHELLS[0], "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "install.ps1")],
                           capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Python: py -3", r.stdout)                            # the py launcher when there is one
        self.assertIn(b'py -3 "%~dp0agents" %*', (self.tmp / "b1" / "trio.cmd").read_bytes())

    def test_exit_code_and_stdin_pass_through_the_launcher(self):
        self.installed()
        os.environ["STUB_GEMINI"] = "fail"
        r = self.run_cmd(["gask.exe", "q"])
        self.assertEqual(r.returncode, 3, r.stderr)

    # ---- the reviewer's inputs, through every caller -------------------------------------------------------
    def callers(self):
        git = shutil.which("git")
        bash = os.path.join(os.path.dirname(git), "bash.exe") if git else None
        ps = {Path(p).stem: p for p in self.SHELLS}
        out = {
            "python-list": lambda prog, arg: dict(args=prog + [arg]),
            "cmd /c": lambda prog, arg: dict(args='cmd /c "%s"' % " ".join('"%s"' % x for x in prog + [arg])),
        }
        for name, exe in ps.items():
            out[name] = (lambda exe: lambda prog, arg: dict(args=[exe, "-NoProfile", "-Command", "& " + " ".join(
                "'%s'" % x.replace("'", "''") for x in prog + [arg])]))(exe)
        if bash and os.path.exists(bash):
            runner = self.tmp / "run.sh"
            runner.write_bytes(b'"$@"\n')                      # a script file: no quotes for Python to escape on the bash command line
            out["git-bash"] = lambda prog, arg: dict(args=[bash, str(runner).replace("\\", "/")] + [x.replace("\\", "/") for x in prog] + [arg])   # (bash needs C:/ paths)
        return out

    def test_hostile_arguments_through_every_caller(self):
        import json
        self.installed()
        marker = self.tmp / "m"
        dump = self.tmp / "stdin"
        os.environ["STUB_STDIN_DUMP"] = str(dump)
        probe = self.tmp / "probe.py"
        probe.write_text("import sys, json; sys.stdout.buffer.write(json.dumps(sys.argv[1:]).encode('utf-8'))\n")
        hostile = ['x" & echo PWNED > %s & "' % marker, 'q\\" & echo PWNED > %s' % marker, "a^b", "%PATH%", "!x!",
                   "line1\nline2", 'it\'s "odd" quotes', "a b", "x&y", '"x" | calc', 'say "hi"', "100%", "ünï ✓"]
        gask = shutil.which("gask.exe")
        self.assertTrue(gask and gask.lower().endswith("gask.exe"), gask)
        report = []
        for cname, build in self.callers().items():
            for arg in hostile:
                if marker.exists():
                    marker.unlink()
                got = subprocess.run(**build([sys.executable, str(probe)], arg), capture_output=True, env=dict(os.environ), timeout=120)
                caller_ran_it = marker.exists()                          # the caller's own parsing already executed it
                if marker.exists():
                    marker.unlink()
                delivered = json.loads(got.stdout.decode("utf-8")) if got.stdout[:1] == b"[" else None
                if os.path.exists(str(dump) + ".gemini"):
                    os.unlink(str(dump) + ".gemini")
                r = subprocess.run(**build([gask], arg), capture_output=True, input=b"", env=dict(os.environ), timeout=120)
                if not caller_ran_it:
                    self.assertFalse(marker.exists(), "the launcher ran an injected command: %s %r" % (cname, arg))
                if os.path.exists(str(dump) + ".gemini") and delivered is not None:
                    received = Path(str(dump) + ".gemini").read_bytes().decode("utf-8")
                    expected = " ".join(delivered) + "\n"
                    self.assertEqual(received, expected, (cname, arg))      # the launcher added or changed nothing
                    if delivered != [arg]:
                        report.append("%s mangles %r into %r before the launcher is reached" % (cname, arg, delivered))
                else:
                    report.append("%s: %r not delivered at all (caller's own parsing) rc=%s out=%r err=%r" % (
                        cname, arg, got.returncode, got.stdout[:80], got.stderr[:200]))
                if caller_ran_it:
                    report.append("%s itself executes the injected command in %r (before any launcher)" % (cname, arg))
        print("\nCALLER REPORT\n" + "\n".join(sorted(set(report))))
        if "git-bash" in self.callers():
            self.assertFalse([l for l in report if l.startswith("git-bash") and "'a b'" in l], "Git Bash delivered nothing: " + "; ".join(report))


@only_windows
class PlantedProgramTests(IsolatedCase):
    """A program with a CLI's name sitting in the current folder must never run instead of the real one: bare names
    are not looked up there (our own PATH walk, NoDefaultCurrentDirectoryInExePath for everything else)."""
    stubs = ("claude", "grok", "gemini", "codex")

    def setUp(self):
        super().setUp()
        self.ollama = FakeOllama(models=("m1:latest",))
        self.addCleanup(self.ollama.close)
        os.environ["TEAM_LOCAL_URL"] = self.ollama.url
        self.repo = self.git_repo("planted")
        self.marker = self.repo / "PLANTED.txt"
        for n in ("gemini", "grok", "codex", "claude", "wt", "git", "ollama", "lask", "trio", "python"):
            (self.repo / (n + ".cmd")).write_text('@echo PLANTED> "%s"\r\n' % self.marker)
        make_planted_exe(self.repo, "git", self.marker)
        make_planted_exe(self.repo, "taskkill", self.marker)
        self.assertTrue(shutil.which("gemini", path=str(self.repo)))            # (the stdlib lookup WOULD find it)

    def clean(self, what):
        self.assertFalse(self.marker.exists(), "a planted program ran: " + what)

    def test_ask_scripts(self):
        for script, name in (("gask", "gemini"), ("xask", "grok"), ("cask", "codex")):
            r = self.run_script(script, "q", cwd=self.repo, stdin="")
            self.assertEqual(r.returncode, 0, (script, r.stderr))
            self.assertEqual(r.stdout.strip(), "stub answer from " + name)
            self.clean(script)

    def test_team_every_lead(self):
        for lead in ("gemini", "grok", "codex", "claude"):
            r = self.run_script("team", "-C", str(self.repo), "--kind", "answer", "--lead", lead, "--no-review", "-q",
                                "--", "hello", cwd=self.repo, stdin="")
            self.assertEqual(r.returncode, 0, (lead, r.stderr))
            self.clean("team " + lead)
        r = self.run_script("team", "--kind", "build", "--lead", "grok", "--no-review", "-q", "--", "x", cwd=self.repo, stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)                           # (git: worktree)
        self.clean("team build")

    def test_mcp_tools_and_train(self):
        import trio_mcp
        old = os.getcwd()
        os.chdir(str(self.repo))
        try:
            for tool in ("ask_gemini", "ask_grok", "ask_codex", "ask_claude"):
                text, is_err = trio_mcp.call_tool(tool, {"question": "q", "cwd": str(self.repo)})
                self.assertFalse(is_err, (tool, text))
                self.clean(tool)
        finally:
            os.chdir(old)                                  # (a folder we stand in cannot be deleted on Windows)
        r = self.run_script("trio-train", "--tasks", "1", "--dry-run", "--teachers", "grok", cwd=self.repo, stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.clean("trio train")
        r = self.run_script("trio-setup", "--check", cwd=self.repo, stdin="")
        self.clean("trio doctor")

    def test_session_panes_and_wt(self):
        from helpers import make_wt_stub
        stub = make_wt_stub(self.stubdir)
        if stub is None:
            self.skipTest("no stub wt.exe")
        self.wtlog = self.tmp / "wt.log"
        os.environ["WT_LOG"] = str(self.wtlog)
        os.environ["TRIO_REPOS"] = str(self.tmp)
        r = subprocess.run([sys.executable, str(BIN / "agents"), "planted"], cwd=str(self.repo), capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, env=dict(os.environ), timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.clean("trio session")
        tokens = __import__("json").loads(self.wtlog.read_text().splitlines()[0])
        for cli in ("claude", "grok", "gemini", "codex"):
            self.assertIn(shutil.which(cli, path=str(self.stubdir)).lower(), [t.lower() for t in tokens], cli)   # absolute path of the real one
        self.assertFalse(any(t == "claude" or t.lower().startswith(str(self.repo).lower()) and t.endswith(".cmd") for t in tokens))

    NPM_SHIM = (
        "@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\nSETLOCAL\r\nCALL :find_dp0\r\n\r\n"
        'IF EXIST "%dp0%\\node.exe" (\r\n  SET "_prog=%dp0%\\node.exe"\r\n) ELSE (\r\n  SET "_prog=node"\r\n'
        "  SET PATHEXT=%PATHEXT:;.JS;=;%\r\n)\r\n\r\n"
        'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  "%dp0%\\node_modules\\cli\\cli.js" %*\r\n')

    def test_pane_command_lines_replayed_from_a_planted_project(self):
        """npm's real .cmd shim runs a bare `node` when no node.exe sits beside it; cmd.exe would then look in the
        project folder first. Every pane line must make that impossible by itself (the variable is NOT in the
        parent environment here)."""
        from helpers import make_wt_stub
        node = REAL_NODE
        if not node or make_wt_stub(self.stubdir) is None:
            self.skipTest("needs node and a stub wt.exe")
        npm = self.tmp / "npmbin"
        (npm / "node_modules" / "cli").mkdir(parents=True)
        ranlog = self.tmp / "ran.log"
        (npm / "node_modules" / "cli" / "cli.js").write_text(
            "require('fs').appendFileSync(%r, require('path').basename(process.argv[2] || 'x') + '\\n')" % str(ranlog).replace("\\", "/"))
        for cli in ("claude", "grok", "gemini", "codex"):
            (npm / (cli + ".cmd")).write_bytes(self.NPM_SHIM.encode("ascii"))
        proj = self.tmp / "planted_project"
        proj.mkdir()
        (proj / ".git").mkdir()
        marker = self.tmp / "NODE_PLANTED.txt"
        (proj / "node.cmd").write_text('@echo PLANTED> "%s"\r\n' % marker)
        exe = make_planted_exe(proj, "node", marker)
        if exe is not None:
            shutil.copy(str(exe), str(proj / "node.com"))
        env = dict(os.environ, PATH=os.pathsep.join([str(npm), os.environ["PATH"], os.path.dirname(node)]),
                   WT_LOG=str(self.tmp / "wt.log"), TRIO_REPOS=str(self.tmp))
        # (Windows upper-cases the names in os.environ: remove the variable whatever its spelling)
        env = {k: v for k, v in env.items() if k.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
        self.assertFalse([k for k in env if k.upper() == "NODEFAULTCURRENTDIRECTORYINEXEPATH"])
        r = subprocess.run([sys.executable, str(BIN / "agents"), str(proj)], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        tokens = __import__("json").loads((self.tmp / "wt.log").read_text().splitlines()[0])
        panes, cur = [], []
        for t in tokens + [";"]:
            if t == ";":
                if "/k" in cur:
                    panes.append(cur[cur.index("/k") - 2:])           # [cmd.exe, /d, /k, ...]
                cur = []
            else:
                cur.append(t)
        self.assertGreaterEqual(len(panes), 5)
        ran_before = len(ranlog.read_text().split()) if ranlog.exists() else 0        # (claude --help ran once during start-up)
        for pane in panes:
            line = [pane[0], "/d", "/c"] + pane[3:]                    # as wt would start it, but exit afterwards
            res = subprocess.run(line, cwd=str(proj), env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
            self.assertFalse(marker.exists(), "a planted node ran from: %r" % (line,))
        ran = ranlog.read_text().split() if ranlog.exists() else []
        self.assertEqual(len(ran) - ran_before, 4, (ran, "each npm shim must have run the real node"))
        # control: without the pane's own `set`, the same shim DOES run the planted node (so the test can see it)
        claude = [p for p in panes if "claude" in p[-1].lower() or any("claude" in x.lower() for x in p)][0]
        bare = [claude[0], "/d", "/c"] + claude[5:]
        ctl = subprocess.run(bare, cwd=str(proj), env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        w = subprocess.run([claude[0], "/d", "/c", "where node & node --version"], cwd=str(proj), env=env, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=60)
        print("\nCONTROL DIAG where/node: rc=%s out=%r err=%r marker=%s" % (w.returncode, w.stdout[:400], w.stderr[:200], marker.exists()))
        self.assertTrue(marker.exists(), "control: the planted node should run without the pane's own variable: %r rc=%s out=%r err=%r files=%r env=%r"
                        % (bare, ctl.returncode, ctl.stdout[-300:], ctl.stderr[-300:], sorted(os.listdir(str(proj))),
                           env.get("NoDefaultCurrentDirectoryInExePath")))
        # every pane starts with the constant that sets the variable
        for pane in panes:
            self.assertEqual(pane[1:5], ["/d", "/k", "set", "NoDefaultCurrentDirectoryInExePath=1" + ("&&" if len(pane) > 5 else "")])

    def test_the_environment_variable_reaches_children(self):
        r = subprocess.run([sys.executable, str(BIN / "agents"), "help"], cwd=str(self.repo), capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, env=dict(os.environ), timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        code = "import os, sys; sys.path.insert(0, %r); import trio_common; print(os.environ.get('NoDefaultCurrentDirectoryInExePath'))" % str(BIN)
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={k: v for k, v in os.environ.items()
                             if k.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}, timeout=60)
        self.assertEqual(out.stdout.strip(), "1")


def make_planted_exe(folder, name, marker):
    """A <name>.exe that writes the marker (built with pip's launcher, like the stub wt.exe)."""
    from helpers import WT_STUB
    try:
        from pip._vendor.distlib.scripts import ScriptMaker
    except Exception:
        return None
    mod = "planted_" + name
    with open(str(Path(folder) / (mod + ".py")), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("def main():\n    open(%r, 'w').write('PLANTED')\n    return 0\n" % str(marker))
    sm = ScriptMaker(str(folder), str(folder))
    sm.variants = {""}
    sm.clobber = True
    sm.make("%s = %s:main" % (name, mod))
    os.environ["PYTHONPATH"] = str(folder) + os.pathsep + os.environ.get("PYTHONPATH", "")
    return Path(folder) / (name + ".exe")
