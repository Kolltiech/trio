"""trio (bin/agents): folder lookup, session naming, recent list, resume, close, welcome, help, the Windows message.
Driven with a stub tmux on PATH; no real tmux server or agent CLI is touched."""
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import unittest
from helpers import IsolatedCase, BIN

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
  show-options) ;;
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
        os.environ["HOME"] = str(self.tmp)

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

    def test_a_path_is_used_as_given_and_odd_characters_become_dashes(self):
        d = self.tmp / "my project.v2"
        d.mkdir()
        r = self.trio(str(d))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-s ai-my-project-v2 ", self.tlog())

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

    def test_a_second_session_gets_a_numbered_name(self):
        r = self.git_repo("twice")
        self.has.write_text("ai-twice\nai-twice-2\n")
        self.assertEqual(self.trio(cwd=r).returncode, 0)             # bare trio always starts a new one
        self.assertIn("-s ai-twice-3 ", self.tlog())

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

    def test_worktree_flag_and_unknown_option(self):
        d = self.repo("w")
        self.assertEqual(self.trio("-w", "w").returncode, 0)          # not a git repo (only a .git dir): warning only
        r = self.trio("--bogus")
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown option --bogus", r.stderr)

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


class SessionCommandTests(TrioCase):
    def setUp(self):
        super().setUp()
        # name|attached|created|layout|dir
        self.listing.write_text("ai-alpha|0|1000|4|/w/alpha\nai-beta|1|1000|4c|/w/beta\nunrelated|0|1000||\n")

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


class DispatchTests(TrioCase):
    def test_layout_and_live_go_to_their_scripts(self):
        r = self.trio("layout", "--help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("layout", r.stdout.lower())
        r = self.trio("doctor")
        self.assertIn("trio doctor", r.stdout)


class WindowsTests(TrioCase):
    def test_native_windows_message(self):
        import contextlib
        import io
        mod = load_agents()
        mod.native_windows = lambda: True
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            mod.need_wsl()
        self.assertEqual(cm.exception.code, 1)

    def test_every_session_form_says_wsl2_on_windows(self):
        mod = load_agents()
        mod.native_windows = lambda: True
        import io
        import contextlib
        for args in ([], ["my-repo"], ["-w", "x"], ["project"], ["resume"], ["close"], ["layout"], ["swap"], ["live"]):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
                mod.main(list(args))
            self.assertEqual(cm.exception.code, 1, args)
            self.assertIn("WSL2", err.getvalue())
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
        self.assertEqual(line, "gemini --approval-mode plan --skip-trust -o text -m m1 -p where is it")
        h = self.run_script("gask")
        self.assertEqual(h.returncode, 0)
        self.assertIn("one-shot, read-only Gemini answer", h.stdout)

    def test_exit_code_is_the_agents_exit_code(self):
        r = self.run_script("gask", "q", env={"STUB_GEMINI": "fail"}, stdin="")
        self.assertEqual(r.returncode, 3)
        r = self.run_script("xask", "q", env={"STUB_GROK": "fail"}, stdin="")
        self.assertEqual(r.returncode, 3)

    def test_an_open_silent_stdin_does_not_block(self):
        p = subprocess.Popen([sys.executable, str(BIN / "xask"), "q"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=dict(os.environ))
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


if __name__ == "__main__":
    unittest.main()
