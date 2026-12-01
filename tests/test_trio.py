"""trio (bin/agents): folder lookup, session naming, recent list, resume, close, welcome, help, the Windows message.
Driven with a stub tmux on PATH; no real tmux server or agent CLI is touched."""
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import time
import unittest
from helpers import IsolatedCase, BIN, FakeOllama

WIN = os.name == "nt"
needs_tmux = unittest.skipIf(WIN, "needs tmux (and a POSIX shell stub), which native Windows does not have; the Windows session is tested in test_wt.py")

STUB = r'''#!/bin/sh
echo "$*" >> "$TMUX_LOG"
n=0; [ -f "$TMUX_LOG.n" ] && n=$(cat "$TMUX_LOG.n")
case "$1" in
  has-session) t="${3#=}"; grep -qx "$t" "$TMUX_HAS" 2>/dev/null && exit 0; exit 1 ;;
  list-sessions) cat "$TMUX_LIST" 2>/dev/null ;;
  display-message)
    case "$*" in
      *session_name*) echo "$TMUX_HERE" ;;
      *pane_current_path*) echo /elsewhere ;;
    esac ;;
  new-session|split-window|new-window) n=$((n+1)); echo $n > "$TMUX_LOG.n"; echo "%$n" ;;
  show-options)
    case "$*" in
      *@trio_layout*) echo "$TMUX_LAYOUT" ;;
      *@trio_name*) echo "$TMUX_NAME" ;;
    esac ;;
  list-panes) case "$*" in *@role*) cat "$TMUX_PANES" 2>/dev/null ;; esac ;;
esac
exit 0
'''


def load_agents():
    loader = importlib.machinery.SourceFileLoader("agents_mod", str(BIN / "agents"))
    spec = importlib.util.spec_from_loader("agents_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TrioCase(IsolatedCase):
    stubs = ("claude", "grok", "gemini")

    def setUp(self):
        super().setUp()
        self.log = self.tmp / "tmux.log"
        self.has = self.tmp / "has.txt"
        self.listing = self.tmp / "list.txt"
        p = self.stubdir / "tmux"
        p.write_text(STUB)
        p.chmod(0o755)
        os.environ.update(TMUX_LOG=str(self.log), TMUX_HAS=str(self.has), TMUX_LIST=str(self.listing))
        for k in ("TMUX", "TMUX_PANE"):
            os.environ.pop(k, None)
        self.repos = self.tmp / "repos"
        self.repos.mkdir()
        os.environ["TRIO_REPOS"] = str(self.repos)
        os.environ["HOME"] = os.environ["USERPROFILE"] = str(self.tmp)

    def repo(self, name):
        d = self.repos / name
        d.mkdir()
        (d / ".git").mkdir()
        return d

    def trio(self, *args, stdin="", env=None, cwd=None):
        return self.run_script("agents", *args, stdin=stdin, env=env, cwd=cwd or self.tmp)

    def tlog(self):
        return self.log.read_text() if self.log.exists() else ""

    def recent(self):
        f = self.cfg / "trio" / "recent"
        return f.read_text().splitlines() if f.exists() else []


class ResolveTests(TrioCase):
    @needs_tmux
    def test_exact_name_prefix_and_session_naming(self):
        d = self.repo("My-App")
        self.repo("other")
        r = self.trio("my-a")                                   # unique case-insensitive prefix
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("new-session -d -s ai-My-App -n agents -c %s " % d, self.tlog())
        self.log.unlink()
        (self.tmp / "tmux.log.n").unlink()
        self.assertEqual(self.trio("other").returncode, 0)
        self.assertIn("-s ai-other ", self.tlog())

    @needs_tmux
    def test_exact_name_beats_a_longer_prefix_match(self):
        self.repo("app")
        self.repo("app-two")
        self.assertEqual(self.trio("app").returncode, 0)
        self.assertIn("-s ai-app -n", self.tlog())

    def test_ambiguous_and_missing_names(self):
        self.repo("api-one")
        self.repo("api-two")
        r = self.trio("api")
        self.assertEqual(r.returncode, 1)
        self.assertIn("'api' matches several folders", r.stderr)
        self.assertIn("api-one", r.stderr)
        self.assertIn("api-two", r.stderr)
        self.assertEqual(self.tlog(), "")
        r = self.trio("nothing-here")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no folder called 'nothing-here'", r.stderr)

    @needs_tmux
    def test_a_path_is_used_as_given_and_odd_characters_become_dashes(self):
        d = self.tmp / "my project.v2"
        d.mkdir()
        r = self.trio(str(d))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-s ai-my-project-v2 ", self.tlog())

    @needs_tmux
    def test_bare_trio_is_plain_outside_a_repo_and_named_inside_one(self):
        plain = self.tmp / "nogit"
        plain.mkdir()
        self.assertEqual(self.trio(cwd=plain).returncode, 0)
        log = self.tlog()
        self.assertIn("-s ai-plain ", log)
        self.assertIn("@trio_plain 1", log)
        self.log.unlink()
        (self.tmp / "tmux.log.n").unlink()
        r = self.git_repo("inrepo")
        self.assertEqual(self.trio(cwd=r).returncode, 0)
        self.assertIn("-s ai-inrepo ", self.tlog())
        self.assertIn("@trio_plain 0", self.tlog())

    @needs_tmux
    def test_a_second_session_gets_a_numbered_name(self):
        r = self.git_repo("twice")
        self.has.write_text("ai-twice\nai-twice-2\n")
        self.assertEqual(self.trio(cwd=r).returncode, 0)             # bare trio always starts a new one
        self.assertIn("-s ai-twice-3 ", self.tlog())

    @needs_tmux
    def test_fresh_replaces_and_a_running_session_is_rejoined(self):
        d = self.repo("proj")
        self.has.write_text("ai-proj\n")
        self.assertEqual(self.trio("proj").returncode, 0)             # no terminal: just attaches
        log = self.tlog()
        self.assertIn("attach-session -t =ai-proj", log)
        self.assertNotIn("new-session", log)
        self.log.unlink()
        self.assertEqual(self.trio("--fresh", "proj").returncode, 0)
        log = self.tlog()
        self.assertIn("kill-session -t =ai-proj", log)
        self.assertIn("new-session -d -s ai-proj", log)
        self.assertLess(log.index("kill-session"), log.index("new-session"))

    @needs_tmux
    def test_worktree_flag_and_unknown_option(self):
        d = self.repo("w")
        self.assertEqual(self.trio("-w", "w").returncode, 0)          # not a git repo (only a .git dir): warning only
        r = self.trio("--bogus")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown option --bogus", r.stderr)

    @needs_tmux
    def test_recent_list_is_newest_first_and_capped_at_30(self):
        for i in range(32):
            self.repo("p%02d" % i)
        for i in range(32):
            self.trio("p%02d" % i)
        recent = self.recent()
        self.assertEqual(len(recent), 30)
        self.assertTrue(recent[0].endswith("/p31"))
        self.assertTrue(recent[-1].endswith("/p02"))
        self.trio("p10")
        recent = self.recent()
        self.assertTrue(recent[0].endswith("/p10"))
        self.assertEqual(len(recent), 30)
        self.assertEqual(len(set(recent)), 30)


@needs_tmux
class SessionCommandTests(TrioCase):
    def setUp(self):
        super().setUp()
        # name|attached|created|layout|dir
        self.listing.write_text("ai-alpha|0|1000|4||/w/alpha\nai-beta|1|1000|4c||/w/beta\nunrelated|0|1000|||\n")

    def test_resume_by_number_name_and_prefix(self):
        r = self.trio("resume", "2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("alpha", r.stdout)
        self.assertIn("beta", r.stdout)
        self.assertIn("on screen", r.stdout)                       # beta has a client attached
        self.assertNotIn("unrelated", r.stdout)
        self.assertIn("attach-session -t =ai-beta", self.tlog())
        self.log.unlink()
        self.trio("sessions", "alp")
        self.assertIn("attach-session -t =ai-alpha", self.tlog())
        self.log.unlink()
        self.trio("resume", "ai-beta")
        self.assertIn("attach-session -t =ai-beta", self.tlog())

    def test_resume_asks_when_no_argument_and_reports_unknown(self):
        r = self.trio("resume", stdin="1\n")
        self.assertIn("attach-session -t =ai-alpha", self.tlog())
        r = self.trio("resume", "zzz")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no session 'zzz'", r.stderr)
        r = self.trio("resume", stdin="\n")                         # Enter cancels
        self.assertEqual(r.returncode, 0)

    def test_resume_inside_tmux_switches_the_client(self):
        self.trio("resume", "1", env={"TMUX": "/tmp/x,1,0", "TMUX_HERE": "ai-beta"})
        self.assertIn("switch-client -t =ai-alpha", self.tlog())

    def test_resume_with_nothing_running(self):
        self.listing.write_text("")
        r = self.trio("resume")
        self.assertEqual(r.returncode, 0)
        self.assertIn("no trio sessions are running", r.stdout)

    def test_close_by_name_number_all_and_here(self):
        r = self.trio("close", "alpha")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("closed alpha", r.stdout)
        self.assertIn("kill-session -t =ai-alpha", self.tlog())
        self.log.unlink()
        self.trio("close", "2")
        self.assertIn("kill-session -t =ai-beta", self.tlog())
        self.log.unlink()
        r = self.trio("close", "--all")
        log = self.tlog()
        self.assertIn("kill-session -t =ai-alpha", log)
        self.assertIn("kill-session -t =ai-beta", log)
        self.log.unlink()
        r = self.trio("close", "nope")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no session 'nope'", r.stderr)
        self.assertNotIn("kill-session", self.tlog())
        self.log.unlink()
        self.trio("close", env={"TMUX": "/tmp/x,1,0", "TMUX_HERE": "ai-alpha"})   # inside a session: this one
        self.assertIn("kill-session -t =ai-alpha", self.tlog())

    def test_close_asks_which_when_outside_a_session(self):
        self.trio("close", stdin="beta\n")
        self.assertIn("kill-session -t =ai-beta", self.tlog())

    def test_welcome_plain_and_project(self):
        r = self.trio("welcome", cwd=self.tmp)
        self.assertEqual(r.returncode, 0)
        self.assertIn("trio · %s" % self.tmp.name, r.stdout)
        self.assertIn("2 other session(s) running", r.stdout)
        self.assertIn('team "task"', r.stdout)


class HelpTests(TrioCase):
    def test_help_and_install_commands(self):
        r = self.trio("help")
        self.assertEqual(r.returncode, 0)
        for word in ("START", "IN THE TEAM STRIP", "PANES", "KEYS (tmux)", "trio resume", "cask"):
            self.assertIn(word, r.stdout)
        (self.tmp / ".claude").mkdir()
        (self.tmp / ".gemini").mkdir()
        r = self.trio("help", "--install-commands")
        self.assertEqual(r.returncode, 0, r.stderr)
        md = (self.tmp / ".claude" / "commands" / "trio.md").read_text()
        self.assertIn("trio help", md)
        self.assertTrue(md.rstrip().endswith("$ARGUMENTS"))
        self.assertIn('prompt = """', (self.tmp / ".gemini" / "commands" / "trio.toml").read_text())
        self.assertFalse((self.tmp / ".codex").exists())
        (self.tmp / ".claude" / "commands" / "trio.md").write_text("mine")
        r = self.trio("help", "--install-commands")
        self.assertIn("left alone", r.stdout)
        self.assertEqual((self.tmp / ".claude" / "commands" / "trio.md").read_text(), "mine")


@needs_tmux
class DispatchTests(TrioCase):
    def test_layout_and_live_go_to_their_scripts(self):
        r = self.trio("layout", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("layout", r.stdout.lower())
        r = self.trio("doctor")
        self.assertIn("trio doctor", r.stdout)


class WindowsTests(TrioCase):
    """The tmux-only commands say so in one sentence on native Windows (`native_windows` is switched on here, so
    this runs on every platform). Sessions on Windows are tested in test_wt.py."""

    def test_native_windows_message(self):
        import contextlib
        import io
        mod = load_agents()
        mod.native_windows = lambda: True
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            mod.need_tmux("trio resume")
        self.assertEqual(cm.exception.code, 1)
        self.assertIn("needs tmux", err.getvalue())
        self.assertIn("WSL2", err.getvalue())

    def test_every_tmux_only_command_says_so_on_windows(self):
        mod = load_agents()
        mod.native_windows = lambda: True
        import io
        import contextlib
        for args in (["resume"], ["sessions"], ["close"], ["rename", "x"], ["layout"], ["swap"], ["save"], ["live"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
                mod.main(list(args))
            self.assertEqual(cm.exception.code, 1, args)
            self.assertIn("WSL2", err.getvalue())
            self.assertIn("needs tmux", err.getvalue())
            self.assertEqual(len(err.getvalue().strip().splitlines()), 1)
        self.assertEqual(self.tlog(), "")                               # nothing ever reached tmux


class AskScriptTests(TrioCase):
    def test_xask_piped_input_goes_in_a_prompt_file(self):
        pl = self.tmp / "prompts.log"
        r = self.run_script("xask", "review this", stdin="diff body\n", env={"STUB_PROMPT_LOG": str(pl)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "stub answer from grok")
        line = (self.tmp / "stub.log").read_text().strip().splitlines()[-1]
        self.assertIn("--permission-mode plan --output-format plain --prompt-file", line)
        self.assertNotIn("review this", line)
        self.assertEqual(pl.read_text().strip(), "=== grok\nreview this\n\ndiff body")

    def test_gask_passes_the_question_to_gemini_in_plan_mode(self):
        r = self.run_script("gask", "where", "is it", env={"GASK_MODEL": "m1"}, stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = (self.tmp / "stub.log").read_text().strip().splitlines()[-1]
        if WIN:       # gemini is a .cmd here: the question travels on stdin, never in the arguments (see test_windows.py)
            self.assertEqual(line, "gemini --approval-mode plan --skip-trust -o text -m m1 -p Carry out the instructions given above on stdin.")
        else:
            self.assertEqual(line, "gemini --approval-mode plan --skip-trust -o text -m m1 -p where is it")
        h = self.run_script("gask")
        self.assertEqual(h.returncode, 0)
        self.assertIn("one-shot, read-only Gemini answer", h.stdout)

    def test_exit_code_is_the_agents_exit_code(self):
        r = self.run_script("gask", "q", env={"STUB_GEMINI": "fail"}, stdin="")
        self.assertEqual(r.returncode, 3)
        r = self.run_script("xask", "q", env={"STUB_GROK": "fail"}, stdin="")
        self.assertEqual(r.returncode, 3)

    def test_an_open_silent_stdin_does_not_block_when_trio_stdin_wait_is_set(self):
        p = subprocess.Popen([sys.executable, str(BIN / "xask"), "q"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=dict(os.environ, TRIO_STDIN_WAIT="1"))
        try:
            p.wait(timeout=15)                                # stdin stays open and silent
            out, err = p.stdout.read(), p.stderr.read()
        finally:
            p.kill()
            p.stdin.close()
            p.stdout.close()
            p.stderr.close()
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual(out.strip(), "stub answer from grok")


class SlowPipeTests(TrioCase):
    """Piped input is never dropped by default, however slow the producer is."""
    stubs = ("claude", "grok", "gemini", "codex")

    def slow(self, script, delay, data, env=None, timeout=60):
        pl = self.tmp / "prompts.log"
        e = dict(os.environ, STUB_PROMPT_LOG=str(pl), **(env or {}))
        feed = self.tmp / "feed.dat"
        feed.write_bytes(data.encode())
        producer = subprocess.Popen([sys.executable, "-c", "import os,sys,time\ntime.sleep(%s)\ntry:\n sys.stdout.buffer.write(open(sys.argv[1], 'rb').read()); sys.stdout.flush()\nexcept OSError:\n pass\nos._exit(0)" % delay, str(feed)],
                                    stdout=subprocess.PIPE)
        t0 = time.time()
        r = subprocess.run([sys.executable, str(BIN / script), "q"], stdin=producer.stdout, capture_output=True,
                           text=True, env=e, timeout=timeout)
        took = time.time() - t0
        producer.stdout.close()
        producer.wait()
        return r, (pl.read_text() if pl.exists() else ""), took

    def test_xask_waits_for_a_producer_that_is_slow(self):
        r, prompt, _ = self.slow("xask", 4, "SLOW-DATA\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("SLOW-DATA", prompt)
        self.assertEqual(r.stderr, "")                                    # nothing to say before 5 s

    def test_cask_waits_for_a_producer_that_is_slow(self):
        r, prompt, _ = self.slow("cask", 4, "SLOW-DATA\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("SLOW-DATA", prompt)

    def test_after_5_seconds_one_line_says_it_is_waiting_and_the_data_still_arrives(self):
        r, prompt, _ = self.slow("xask", 6.5, "SLOW-DATA\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("SLOW-DATA", prompt)
        lines = r.stderr.strip().splitlines()
        self.assertEqual(len(lines), 1, r.stderr)
        self.assertIn("waiting for piped input", lines[0])
        self.assertIn("< NUL" if WIN else "</dev/null", lines[0])

    def test_stdin_wait_gives_up_on_the_first_byte_with_one_line(self):
        r, prompt, took = self.slow("xask", 6, "LATE-DATA\n", env={"TRIO_STDIN_WAIT": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("LATE-DATA", prompt)
        self.assertTrue(prompt.startswith("=== grok\nq\n"), prompt)         # the question itself still went out
        lines = r.stderr.strip().splitlines()
        self.assertEqual(len(lines), 1, r.stderr)
        self.assertIn("going on without it", lines[0])
        self.assertLess(took, 5.5)

    def test_stdin_wait_never_cuts_data_that_has_started(self):
        code = "import sys,time; sys.stdout.write('FIRST\\n'); sys.stdout.flush(); time.sleep(2.5); sys.stdout.write('SECOND\\n')"
        pl = self.tmp / "prompts.log"
        producer = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
        r = subprocess.run([sys.executable, str(BIN / "xask"), "q"], stdin=producer.stdout, capture_output=True, text=True,
                           env=dict(os.environ, STUB_PROMPT_LOG=str(pl), TRIO_STDIN_WAIT="1"), timeout=60)
        producer.stdout.close()
        producer.wait()
        self.assertIn("FIRST\nSECOND", pl.read_text())
        self.assertEqual(r.stderr, "")

    def test_gask_hands_slow_piped_input_to_gemini_on_stdin(self):
        r, prompt, _ = self.slow("gask", 4, "SLOW-DATA\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "")
        line = (self.tmp / "stub.log").read_text().strip().splitlines()[-1]
        if WIN:     # gemini is a .cmd shim: question and data both travel on stdin, argv holds one fixed sentence
            self.assertEqual(prompt, "=== gemini\nq\n\nSLOW-DATA\n\n")
            self.assertEqual(line, "gemini --approval-mode plan --skip-trust -o text -p Carry out the instructions given above on stdin.")
        else:
            self.assertEqual(prompt, "=== gemini\nSLOW-DATA\n\n")
            self.assertEqual(line, "gemini --approval-mode plan --skip-trust -o text -p q")   # the question is still on argv, the data is not

    def test_gask_says_it_is_waiting_after_5_seconds(self):
        r, prompt, _ = self.slow("gask", 6.5, "SLOW-DATA\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("SLOW-DATA", prompt)
        lines = r.stderr.strip().splitlines()
        self.assertEqual(len(lines), 1, r.stderr)
        self.assertTrue(lines[0].startswith("gask: waiting for piped input"), lines[0])

    def test_gask_stdin_wait_gives_up_with_one_line(self):
        r, prompt, took = self.slow("gask", 6, "LATE-DATA\n", env={"TRIO_STDIN_WAIT": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("LATE-DATA", prompt)
        self.assertTrue(prompt.startswith("=== gemini\n"), prompt)         # gemini still ran, with nothing on stdin
        lines = r.stderr.strip().splitlines()
        self.assertEqual(len(lines), 1, r.stderr)
        self.assertIn("going on without it", lines[0])
        self.assertLess(took, 5.5)

    def test_gask_with_a_big_input_gets_all_of_it(self):
        data = "".join("line %06d of the diff\n" % i for i in range(45000))      # about 1 MB
        self.assertGreater(len(data), 1000000)
        r, prompt, _ = self.slow("gask", 0, data)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(prompt, ("=== gemini\nq\n\n" if WIN else "=== gemini\n") + data + "\n")

    def test_gask_without_input_does_not_leave_gemini_waiting(self):
        t0 = time.time()
        r = subprocess.run([sys.executable, str(BIN / "gask"), "q"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, env=dict(os.environ), timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "stub answer from gemini")
        self.assertLess(time.time() - t0, 2.5)
        self.assertEqual(r.stderr, "")

    def test_dev_null_returns_at_once(self):
        for script in ("xask", "cask"):
            t0 = time.time()
            r = subprocess.run([sys.executable, str(BIN / script), "q"], stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, env=dict(os.environ), timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertLess(time.time() - t0, 2.5, script)
            self.assertEqual(r.stderr, "")

    def test_team_says_so_when_it_skips_silent_input(self):
        p = subprocess.Popen([sys.executable, str(BIN / "team"), "-n", "--kind", "answer", "--lead", "gemini", "--", "hi"],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             env=dict(os.environ))
        try:
            p.wait(timeout=30)                                            # stdin stays open and silent
            err = p.stderr.read()
        finally:
            p.kill()
            p.stdin.close(); p.stdout.close(); p.stderr.close()
        self.assertIn("no piped input arrived within 3 s", err)
        self.assertEqual(p.returncode, 0)


@unittest.skipIf(WIN, "drives trio on a pseudo-terminal (pty), which Windows does not have")
class PromptTests(TrioCase):
    def pty_run(self, args, keys, env=None, cwd=None, wait=6):
        """Run trio on a pseudo-terminal, send keys once it has printed its prompt; returns (output, tmux log)."""
        import pty
        import select
        e = dict(os.environ, **(env or {}))
        e.pop("TMUX", None)
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(str(cwd or self.tmp))
            os.execve(sys.executable, [sys.executable, str(BIN / "agents")] + list(args), e)
        out, sent, t0, t1 = b"", False, time.time(), 0
        while time.time() - t0 < wait:
            r, _, _ = select.select([fd], [], [], 0.2)
            if r:
                try:
                    d = os.read(fd, 4096)
                except OSError:
                    break
                if not d:
                    break
                out += d
            elif not sent and out:
                os.write(fd, keys.encode())
                sent, t1 = True, time.time()
            if sent and time.time() - t1 > 1.5:
                break
        try:
            os.kill(pid, 9)
        except OSError:
            pass
        os.waitpid(pid, 0)
        os.close(fd)
        return out.decode("utf-8", "replace"), self.tlog()

    def test_a_single_y_confirms_without_enter(self):
        self.repo("alpha")
        self.has.write_text("ai-alpha\n")                                # show-options is empty: an "older" layout
        out, log = self.pty_run(["alpha"], "y")
        self.assertIn("Rebuild it with the current layout?", out)
        self.assertIn("[y/N] y\r\n", out)                                # the key is echoed, then a newline
        self.assertIn("kill-session -t =ai-alpha", log)

    def test_any_other_key_declines(self):
        self.repo("alpha")
        self.has.write_text("ai-alpha\n")
        out, log = self.pty_run(["alpha"], "x")
        self.assertIn("[y/N] x\r\n", out)
        self.assertNotIn("kill-session", log)
        self.assertIn("attach-session -t =ai-alpha", log)

    def test_prompts_are_silent_when_stdin_is_not_a_terminal(self):
        self.listing.write_text("ai-a|0|1000|4||/w/a\n")
        r = self.trio("resume", stdin="1\n")
        self.assertNotIn("session number or name", r.stdout + r.stderr)
        r = self.trio("close", stdin="a\n")
        self.assertNotIn("close which session", r.stdout + r.stderr)
        self.assertIn("closed a", r.stdout)

    def test_project_picker_sorts_like_zsh_globbing(self):
        for n in ("Gamma", "alpha", "Beta"):
            self.repo(n)
        r = self.trio("project", stdin="1\n")
        self.assertLess(r.stdout.index("alpha"), r.stdout.index("Beta"))
        self.assertLess(r.stdout.index("Beta"), r.stdout.index("Gamma"))
        self.assertIn("-s ai-alpha ", self.tlog())                        # 1 = alpha


class NoTracebackTests(TrioCase):
    @unittest.skipIf(WIN, "uses POSIX shell syntax (<&-, </dev/null) or deletes the current folder, or needs a pty; see the Windows tests in test_windows.py")
    def test_closed_stdin(self):
        self.listing.write_text("ai-x|0|1|4||/x\n")
        for sub in ("resume", "close"):
            r = subprocess.run("%s %s %s <&-" % (sys.executable, BIN / "agents", sub), shell=True, capture_output=True,
                               text=True, env=dict(os.environ))
            self.assertNotIn("Traceback", r.stderr, sub)
            self.assertNotIn("Traceback", r.stdout, sub)

    @unittest.skipIf(WIN, "uses POSIX shell syntax (<&-, </dev/null) or deletes the current folder, or needs a pty; see the Windows tests in test_windows.py")
    def test_deleted_current_folder(self):
        gone = self.tmp / "gone"
        gone.mkdir()
        r = subprocess.run("cd %s && rmdir %s && %s %s" % (gone, gone, sys.executable, BIN / "agents"), shell=True,
                           capture_output=True, text=True, env=dict(os.environ, PWD=str(gone)))
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertIn("no longer exists", r.stderr)

    ENTRY_POINTS = (("agents", ["welcome"]), ("agents", ["resume"]), ("gask", ["q"]), ("xask", ["q"]), ("cask", ["q"]),
                    ("lask", ["q"]), ("team", ["-n", "--kind", "answer", "--lead", "gemini", "--", "hi"]),
                    ("trio-mcp", []), ("trio-train", ["--auto-check"]), ("trio-setup", ["--check"]),
                    ("trio-layout", []), ("trio-live", ["reset"]), ("trio-statusline", []))

    @unittest.skipIf(WIN, "uses POSIX shell syntax (<&-, </dev/null) or deletes the current folder, or needs a pty; see the Windows tests in test_windows.py")
    def test_every_entry_point_survives_closed_stdin_and_a_deleted_folder(self):
        gone = self.tmp / "gone"
        for script, args in self.ENTRY_POINTS:
            argv = " ".join([str(sys.executable), str(BIN / script)] + [("'%s'" % a) for a in args])
            for label, cmd in (("closed stdin", "%s <&-" % argv),
                               ("deleted folder", "mkdir %s && cd %s && rmdir %s && %s </dev/null" % (gone, gone, gone, argv))):
                r = subprocess.run(cmd, shell=True, capture_output=True, text=True, env=dict(os.environ, PWD=str(gone)),
                                   timeout=60)
                self.assertNotIn("Traceback", r.stderr, (script, label, r.stderr))
                if script == "trio-statusline":
                    self.assertEqual((r.returncode, r.stderr), (0, ""), (label, r.stderr))   # never loud inside an agent's status row
                if script in ("trio-mcp", "trio-train") and label == "deleted folder":
                    self.assertNotEqual(r.returncode, 0, script)
                    self.assertEqual(len(r.stderr.strip().splitlines()), 1, (script, r.stderr))

    @unittest.skipIf(WIN, "uses POSIX shell syntax (<&-, </dev/null) or deletes the current folder, or needs a pty; see the Windows tests in test_windows.py")
    def test_enter_at_a_yes_no_prompt_prints_one_newline(self):
        self.repo("alpha")
        self.has.write_text("ai-alpha\n")
        out, _ = PromptTests.pty_run(self, ["alpha"], "\n")
        self.assertTrue(out.endswith("[y/N] \r\n"), repr(out[-40:]))

    def test_the_ask_scripts_never_end_in_a_traceback(self):
        os.environ["TMPDIR"] = str(self.tmp / "no-such-dir")              # mkstemp fails: an OSError
        for script in ("xask", "cask"):
            r = self.run_script(script, "q", stdin="data\n")
            self.assertNotEqual(r.returncode, 0)
            self.assertNotIn("Traceback", r.stderr)


class LocalNameTests(TrioCase):
    def test_kai_is_still_accepted_as_an_old_name_for_local(self):
        ollama = FakeOllama()
        try:
            for name in ("local", "kai"):
                r = self.run_script("team", "-n", "--kind", "draft", "--lead", name, "--", "hi", stdin="",
                                    env={"TEAM_LOCAL_URL": ollama.url})
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("draft: lead local, reviewer none", r.stdout)
                self.assertNotIn("kai", r.stdout.lower())
        finally:
            ollama.close()

    def test_router_answers_naming_kai_are_understood(self):
        import importlib.machinery
        import importlib.util
        loader = importlib.machinery.SourceFileLoader("team_mod2", str(BIN / "team"))
        spec = importlib.util.spec_from_loader("team_mod2", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.norm_agent("KAI"), "local")
        self.assertEqual(mod.norm_agent("grok"), "grok")
        plan = mod.enforce({"kind": "draft", "lead": "kai", "reviewer": "none"}, "commit msg",
                           type("A", (), {"kind": None, "lead": None, "reviewer": None, "no_review": True})(), True)
        self.assertIn(plan["lead"], ("local", "gemini"))                  # local, or gemini when no model answers
        self.assertNotEqual(plan["lead"], "kai")
        self.assertNotIn("kai", mod.ROUTER_PROMPT.lower())
        self.assertNotIn("kai", " ".join(mod.AGENTS))

    def test_help_text_does_not_use_the_old_name(self):
        r = self.run_script("team", "--help", stdin="")
        self.assertNotIn("KAI", r.stdout)
        self.assertNotIn('"kai"', r.stdout)


@needs_tmux
class RenameTests(TrioCase):
    inside = {"TMUX": "/tmp/x,1,0", "TMUX_HERE": "ai-alpha", "TMUX_LAYOUT": "4", "TMUX_PANE": "%9"}

    def test_rename_sets_a_display_name_for_this_session_only(self):
        r = self.trio("rename", "My", "big | project", env=self.inside)
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self.tlog()
        self.assertIn("set-option -t =ai-alpha: @trio_name My big - project\n", log)
        self.assertIn("set-option -t =ai-alpha: status-left-length 60", log)
        self.assertIn("set-option -t =ai-alpha: status-left [My big - project] ", log)
        self.assertNotIn(" -g ", log)                                 # never a global option
        self.assertNotIn("rename-session", log)                       # the tmux session keeps its name
        self.assertIn("/rename My big - project", r.stdout)            # the hint for Claude

    def test_rename_cleans_the_name(self):
        self.trio("rename", "a\x07b#c" + "x" * 60, env=self.inside)
        line = [l for l in self.tlog().splitlines() if "@trio_name" in l][0]
        name = line.split("@trio_name ", 1)[1]
        self.assertEqual(len(name), 40)
        self.assertNotIn("\x07", name)
        self.assertTrue(name.startswith("a b#c"))
        self.assertIn("status-left [a b##c", self.tlog())              # '#' is escaped for the status bar

    def test_rename_without_a_name_shows_the_current_one_and_clear_removes_it(self):
        r = self.trio("rename", env=dict(self.inside, TMUX_NAME="Shiny"))
        self.assertEqual(r.stdout.strip(), "Shiny")
        r = self.trio("rename", env=self.inside)
        self.assertEqual(r.stdout.strip(), "alpha")                    # default: the project
        r = self.trio("rename", "--clear", env=self.inside)
        self.assertEqual(r.returncode, 0)
        self.assertIn("set-option -u -t =ai-alpha: @trio_name", self.tlog())
        self.assertIn("set-option -u -t =ai-alpha: status-left", self.tlog())

    def test_rename_outside_a_trio_session(self):
        r = self.trio("rename", "x")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1)
        self.assertNotIn("Traceback", r.stderr)
        r = self.trio("rename", "x", env={"TMUX": "/tmp/x,1,0", "TMUX_HERE": "ai-alpha"})   # tmux, but not a trio session
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("@trio_name", self.tlog())

    def test_resume_and_close_list_and_accept_the_display_name(self):
        self.listing.write_text("ai-alpha|0|1000|4|Shiny|/w/alpha\nai-beta|0|1000|4||/w/beta\n")
        r = self.trio("resume", "Shiny")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Shiny", r.stdout)
        self.assertIn("beta", r.stdout)
        self.assertNotIn("alpha ", r.stdout.split("Shiny")[0])
        self.assertIn("attach-session -t =ai-alpha", self.tlog())
        self.log.unlink()
        self.trio("resume", "Shi")                                    # unique prefix
        self.assertIn("attach-session -t =ai-alpha", self.tlog())
        self.log.unlink()
        r = self.trio("close", "Shiny")
        self.assertIn("closed Shiny", r.stdout)
        self.assertIn("kill-session -t =ai-alpha", self.tlog())
        self.assertNotIn("ai-beta", self.tlog())

    def test_an_ambiguous_name_is_an_error_not_a_guess(self):
        self.listing.write_text("ai-a|0|1000|4|Shiny|/w/a\nai-b|0|1000|4|Shine|/w/b\n")
        for sub in ("resume", "close"):
            r = self.trio(sub, "Shi")
            self.assertEqual(r.returncode, 1, sub)
            self.assertIn("matches several sessions", r.stderr)
        self.assertNotIn("attach-session", self.tlog())
        self.assertNotIn("kill-session", self.tlog())

    def test_welcome_shows_the_name(self):
        r = self.trio("welcome", env=dict(self.inside, TMUX_NAME="Shiny"))
        self.assertIn("trio \u00b7 Shiny", r.stdout)

    def test_help_and_header_mention_rename(self):
        self.assertIn("trio rename", self.trio("help").stdout)
        self.assertIn("trio rename", self.trio("-h").stdout)


@needs_tmux
class AgentNameTests(TrioCase):
    def claude_with_name(self):
        p = self.stubdir / "claude"
        p.write_text('#!/bin/sh\necho "  -n, --name <name>      Set a display name for this session"\n')
        p.chmod(0o755)

    def start(self, *args, env=None, cwd=None):
        r = self.trio(*args, env=env, cwd=cwd)
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.tlog()

    def test_a_project_session_starts_claude_with_the_folder_name(self):
        self.claude_with_name()
        self.repo("proj")
        self.assertIn("send-keys -t %1 claude -n proj C-m", self.start("proj"))

    def test_a_folder_name_with_a_space_is_quoted(self):
        self.claude_with_name()
        self.repo("my app")
        self.assertIn("send-keys -t %1 claude -n 'my app' C-m", self.start("my app"))

    def test_a_plain_session_gets_no_name(self):
        self.claude_with_name()
        plain = self.tmp / "nogit"
        plain.mkdir()
        self.assertIn("send-keys -t %1 claude C-m", self.start(cwd=plain))

    def test_the_switch_turns_it_off(self):
        self.claude_with_name()
        self.repo("proj")
        log = self.start("proj", env={"TRIO_NAME_AGENTS": "0"})
        self.assertIn("send-keys -t %1 claude C-m", log)
        self.assertNotIn("-n proj", log)

    def test_a_claude_without_the_flag_is_started_plain(self):
        self.repo("proj")                                              # the default stub does not mention --name
        self.assertIn("send-keys -t %1 claude C-m", self.start("proj"))

    def test_project_respawn_names_claude_after_the_new_project(self):
        self.claude_with_name()
        self.repo("newproj")
        (self.tmp / "panes.txt").write_text("%7 claude\n%8 team\n")
        env = {"TMUX": "/tmp/x,1,0", "TMUX_HERE": "ai-old", "TMUX_LAYOUT": "4", "TMUX_PANE": "%8",
               "TMUX_PANES": str(self.tmp / "panes.txt")}
        r = self.trio("project", "-y", "newproj", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        log = self.tlog()
        self.assertIn("respawn-pane -k -c %s -t %%7" % (self.repos / "newproj"), log)
        self.assertIn("send-keys -t %7 claude -n newproj C-m", log)


if __name__ == "__main__":
    unittest.main()
