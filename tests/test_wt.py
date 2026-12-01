"""trio on native Windows: the `wt` (Windows Terminal) command it builds. A real Windows Terminal window cannot be
opened here or in CI, so these tests check the command construction only: the pure builder (every platform) and
the whole `trio` flow run in-process with `native Windows` switched on and a stub `wt` that records its arguments
(a real wt.exe launcher on Windows, a script elsewhere).

Syntax reference: https://learn.microsoft.com/en-us/windows/terminal/command-line-arguments (2025-11-10)."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from helpers import IsolatedCase, BIN, make_wt_stub, make_stub

import trio_common as tc
import trio_wt

D = "C:\\work\\my app"
PANES = {"claude": ("CLAUDE", ["claude", "-n", "proj"]), "grok": ("GROK", ["grok"]),
         "gemini": ("GEMINI", ["gemini"]), "codex": ("CODEX", ["codex"]), "local": ("LOCAL", ["lask", "-i"]),
         "team": ("TEAM", ["trio", "welcome"])}


CMD = "C:\\Windows\\System32\\cmd.exe" if os.name != "nt" else os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "System32", "cmd.exe")


def W(name):
    """The absolute path trio puts in a pane for this stub CLI (never a bare name)."""
    return tc.which(name)


HARD = "NoDefaultCurrentDirectoryInExePath=1"
PRE = ["/d", "/k", "set", HARD + "&&"]          # what every pane command starts with after cmd.exe


def split(tokens):
    """The commands of a wt command line: lists between the ';' arguments."""
    out, cur = [], []
    for t in tokens:
        if t == ";":
            out.append(cur)
            cur = []
        else:
            cur.append(t)
    out.append(cur)
    return out


def load_agents():
    loader = importlib.machinery.SourceFileLoader("agents_wt", str(BIN / "agents"))
    spec = importlib.util.spec_from_loader("agents_wt", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class BuilderTests(unittest.TestCase):
    def test_a_pane_word_with_a_space_or_quote_is_refused(self):
        # Windows Terminal quotes a token that holds a space; a quoted word after `cmd /k` would change meaning
        for bad in ("a b", 'a"b', "a\tb", ""):
            with self.assertRaises(ValueError):
                trio_wt.shell_pane(["claude", bad])
        self.assertEqual(trio_wt.shell_pane(["claude", "-n", "proj"])[-3:], ["claude", "-n", "proj"])

    def test_layout_with_codex(self):
        cmds = split(trio_wt.build(D, "trio \u00b7 proj", PANES, True))
        common = lambda title: ["-d", D, "--title", title, "--suppressApplicationTitle"]
        self.assertEqual(cmds, [
            ["-w", "new", "new-tab"] + common("CLAUDE") + ["cmd", "/d", "/k", "set", HARD + "&&", "claude", "-n", "proj"],
            ["split-pane", "-H", "-s", "0.2"] + common("trio \u00b7 proj") + ["cmd", "/d", "/k", "set", HARD + "&&", "trio", "welcome"],
            ["move-focus", "up"],
            ["split-pane", "-V", "-s", "0.5"] + common("GROK") + ["cmd", "/d", "/k", "set", HARD + "&&", "grok"],
            ["split-pane", "-V", "-s", "0.5"] + common("GEMINI") + ["cmd", "/d", "/k", "set", HARD + "&&", "gemini"],
            ["split-pane", "-H", "-s", "0.5"] + common("LOCAL") + ["cmd", "/d", "/k", "set", HARD + "&&", "lask", "-i"],
            ["move-focus", "left"],
            ["split-pane", "-H", "-s", "0.5"] + common("CODEX") + ["cmd", "/d", "/k", "set", HARD + "&&", "codex"],
            ["move-focus", "down"]])

    def test_layout_without_codex_is_claude_then_a_stack(self):
        cmds = split(trio_wt.build(D, "trio", PANES, False))
        verbs = [c[0] + (" " + c[1] if c[0] == "move-focus" else "") for c in cmds]
        self.assertEqual(verbs, ["-w", "split-pane", "move-focus up", "split-pane", "split-pane", "split-pane", "move-focus down"])
        sizes = [c[c.index("-s") + 1] for c in cmds if "-s" in c]
        self.assertEqual(sizes, ["0.2", "0.5", "0.67", "0.5"])
        self.assertNotIn("CODEX", " ".join(sum(cmds, [])))

    def test_a_pane_without_a_cli_is_a_plain_shell(self):
        panes = dict(PANES, grok=("GROK", []))
        cmds = split(trio_wt.build(D, "trio", panes, False))
        grok = [c for c in cmds if "GROK" in c][0]
        self.assertEqual(grok[-5:], ["cmd", "/d", "/k", "set", HARD])        # no program: a shell that still has the variable set

    def test_every_pane_has_a_title_and_starts_in_the_folder(self):
        for c in split(trio_wt.build(D, "trio", PANES, True)):
            if c[0] in ("new-tab", "split-pane") or c[:2] == ["-w", "new"]:
                self.assertIn("--title", c)
                self.assertEqual(c[c.index("-d") + 1], D)
                self.assertIn("--suppressApplicationTitle", c)

    def test_separators_are_their_own_arguments_and_nothing_else_has_a_semicolon(self):
        tokens = trio_wt.build(D, "trio", PANES, True)
        self.assertGreater(tokens.count(";"), 5)
        self.assertTrue(all(";" not in t for t in tokens if t != ";"))

    def test_a_folder_with_a_semicolon_is_refused(self):
        for bad in ("C:\\a;b", "C:\\x;new-tab", "C:\\a\nb", "-rf"):
            with self.assertRaises(tc.UserError, msg=bad):
                trio_wt.build(bad, "trio", PANES, False)

    def test_hostile_but_harmless_folder_names_pass_as_one_argument(self):
        for name in ("C:\\a & b", "C:\\50% off", "C:\\a ^ b", "C:\\(x86) 'q' !x!", "C:\\a=b,c", "C:\\caf\u00e9 \u2713"):
            tokens = trio_wt.build(name, "trio", PANES, False)
            self.assertEqual(tokens.count(name), tokens.count("-d"))       # the folder is each pane's -d value, whole
            self.assertTrue(all(t == name or name not in t for t in tokens))

    def test_titles_are_cleaned_not_refused(self):
        self.assertEqual(trio_wt.pane_title('a;b"c\nd'), "a-b-c-d")
        self.assertEqual(trio_wt.pane_title(";;;"), "trio")
        self.assertNotIn(";", trio_wt.pane_title("x" * 200 + ";"))
        tokens = trio_wt.build(D, 'trio \u00b7 a;b "c"', PANES, False)
        self.assertTrue(all(";" not in t for t in tokens if t != ";"))

    def test_pane_command_words_are_checked(self):
        self.assertEqual(trio_wt.safe_words("lask -i"), ["lask", "-i"])
        self.assertEqual(trio_wt.safe_words("ollama run qwen2.5-coder:7b"), ["ollama", "run", "qwen2.5-coder:7b"])
        for bad in ("a & b", "a | b", "%COMSPEC%", "a ^& b", '"x"', "x;y", "a>b", "a\nb", "", "$(x)", "a `b`", "!x!"):
            self.assertIsNone(trio_wt.safe_words(bad), bad)


class WtCase(IsolatedCase):
    """trio run in-process as if on native Windows, with a stub wt.exe and stub agent CLIs."""

    def setUp(self):
        super().setUp()
        self.wt = make_wt_stub(self.stubdir)
        if self.wt is None:
            self.skipTest("could not build a stub wt.exe here (pip's launcher is not available)")
        self.wtlog = self.tmp / "wt.log"
        os.environ["WT_LOG"] = str(self.wtlog)
        os.environ["STUB_CLAUDE_NAMEFLAG"] = "1"
        self.repos = self.tmp / "repos"
        self.repos.mkdir()
        os.environ["TRIO_REPOS"] = str(self.repos)
        self.patches = [mock.patch.object(tc, "is_windows", return_value=True)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.mod = load_agents()
        self.mod.native_windows = lambda: True

    def repo(self, name):
        d = self.repos / name
        d.mkdir()
        (d / ".git").mkdir()
        return d

    def trio(self, *args, cwd=None):
        """-> (exit code, stderr text)."""
        err = io.StringIO()
        old = os.getcwd()
        if cwd:
            os.chdir(str(cwd))
        try:
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                try:
                    rc = self.mod.main(list(args))
                except SystemExit as e:
                    rc = e.code
        finally:
            os.chdir(old)
        return rc, err.getvalue()

    def calls(self):
        if not self.wtlog.exists():
            return []
        return [json.loads(l) for l in self.wtlog.read_text(encoding="utf-8").splitlines()]

    def one_call(self):
        c = self.calls()
        self.assertEqual(len(c), 1, c)
        return split(c[0])

    def pane(self, cmds, title):
        found = [c for c in cmds if title in c]
        self.assertEqual(len(found), 1, (title, cmds))
        return found[0]


class SessionTests(WtCase):
    stubs = ("claude", "grok", "gemini", "codex")

    def test_a_project_session_opens_one_window_with_every_pane(self):
        d = self.repo("proj")
        rc, err = self.trio("proj")
        self.assertEqual(rc, 0, err)
        cmds = self.one_call()
        self.assertEqual(cmds[0][:3], ["-w", "new", "new-tab"])
        self.assertEqual(cmds[0][cmds[0].index("-d") + 1], str(d))
        titles = [c[c.index("--title") + 1] for c in cmds if "--title" in c]
        self.assertEqual(len(titles), 6)
        self.assertIn("trio \u00b7 proj", titles)
        self.assertEqual(self.pane(cmds, "CODEX \u00b7 builder / independent reviewer")[-6:], [CMD, *PRE, W("codex")])
        self.assertEqual(self.pane(cmds, "GROK \u00b7 builder / independent reviewer")[-6:], [CMD, *PRE, W("grok")])
        self.assertEqual(cmds[0][-8:], [CMD, *PRE, W("claude"), "-n", "proj"])       # the stub claude has --name

    def test_the_team_strip_runs_trio_welcome_when_trio_is_installed(self):
        make_stub(self.stubdir, "trio")                  # a `trio` on PATH (a launcher or a link)
        self.repo("proj")
        self.assertEqual(self.trio("proj")[0], 0)
        team = self.pane(self.one_call(), "trio \u00b7 proj")
        self.assertEqual(team[-7:], [CMD, *PRE, W("trio"), "welcome"])

    def test_without_codex_the_classic_stack(self):
        for f in list(self.stubdir.glob("codex*")):
            f.unlink()
        self.repo("proj")
        rc, err = self.trio("proj")
        self.assertEqual(rc, 0, err)
        cmds = self.one_call()
        self.assertEqual([c[c.index("-s") + 1] for c in cmds if "-s" in c], ["0.2", "0.5", "0.67", "0.5"])
        self.assertFalse(any("CODEX" in " ".join(c) for c in cmds))

    def test_a_missing_cli_is_a_plain_shell(self):
        for f in list(self.stubdir.glob("grok*")):
            f.unlink()
        self.repo("proj")
        self.assertEqual(self.trio("proj")[0], 0)
        grok = self.pane(self.one_call(), "GROK \u00b7 builder / independent reviewer")
        self.assertNotIn("cmd", grok)

    def test_worktree_flag_only_in_a_git_work_tree(self):
        d = self.git_repo("real")
        os.environ["TRIO_REPOS"] = str(self.tmp)
        self.assertEqual(self.trio("-w", "real")[0], 0)
        cmds = self.one_call()
        self.assertEqual(self.pane(cmds, "GROK \u00b7 builder / independent reviewer")[-7:], [CMD, *PRE, W("grok"), "-w"])
        self.assertEqual(self.pane(cmds, "GEMINI \u00b7 bulk reading / research")[-7:], [CMD, *PRE, W("gemini"), "-w"])
        self.assertEqual(self.pane(cmds, "CODEX \u00b7 builder / independent reviewer")[-7:], [CMD, *PRE, W("codex"), "--worktree"])
        self.assertEqual(cmds[0][-8:], [CMD, *PRE, W("claude"), "-n", "real"])       # Claude is not given a worktree
        self.wtlog.unlink()
        (self.tmp / "notgit").mkdir()
        (self.tmp / "notgit" / ".git").mkdir()
        rc, err = self.trio("-w", "notgit")                                          # only a .git folder: not a work tree
        self.assertEqual(rc, 0, err)
        self.assertIn("not a git repo, ignoring -w", err)
        self.assertNotIn("-w", self.pane(self.one_call(), "GROK \u00b7 builder / independent reviewer")[-2:])

    def test_plain_session_outside_a_repo(self):
        plain = self.tmp / "nogit"
        plain.mkdir()
        rc, err = self.trio(cwd=plain)
        self.assertEqual(rc, 0, err)
        cmds = self.one_call()
        titles = [c[c.index("--title") + 1] for c in cmds if "--title" in c]
        self.assertIn("trio", titles)
        self.assertEqual(cmds[0][-1], W("claude"))                                       # no project name in a plain session

    def test_bare_trio_in_a_repo_is_that_project(self):
        r = self.git_repo("inrepo")
        rc, err = self.trio(cwd=r)
        self.assertEqual(rc, 0, err)
        cmds = self.one_call()
        self.assertIn("trio \u00b7 inrepo", [c[c.index("--title") + 1] for c in cmds if "--title" in c])

    def test_a_folder_with_spaces_is_one_argument(self):
        d = self.repos / "my project v2"
        d.mkdir()
        (d / ".git").mkdir()
        self.assertEqual(self.trio("my project v2")[0], 0)
        cmds = self.one_call()
        self.assertTrue(all(c[c.index("-d") + 1] == str(d) for c in cmds if "-d" in c))
        self.assertEqual(cmds[0][-6:], [CMD, *PRE, W("claude")])                       # a name with spaces is not given to claude -n

    def test_hostile_folder_and_project_names(self):
        # ';' in the folder: refused with a plain sentence, wt never called
        bad = self.repos / "a;b"
        bad.mkdir()
        rc, err = self.trio(str(bad))
        self.assertEqual(rc, 1)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertIn("';'", err)
        self.assertEqual(self.calls(), [])
        # & % ^ quotes in the name: passed to wt as data (-d), kept out of every pane command
        names = ["a & echo PWNED", "50%PATH%", "x^y", "it's (x86) !v!", "q,r=s"]
        for n in names:
            d = self.repos / n
            d.mkdir()
            (d / ".git").mkdir()
            self.wtlog.unlink() if self.wtlog.exists() else None
            rc, err = self.trio(str(d))
            self.assertEqual(rc, 0, (n, err))
            tokens = self.calls()[0]
            self.assertIn(str(d), tokens)
            panes_text = [t for t in tokens if t not in (str(d),) and n in t]
            self.assertEqual([t for t in panes_text if not t.startswith("trio \u00b7")], [], n)   # only a title may carry it
            cmds = split(tokens)
            for c in cmds:                                   # what runs in a pane holds only plain words
                if CMD in c:
                    for w in c[c.index(CMD) + 1:]:
                        self.assertTrue(trio_wt.SAFE_WORD.match(w) or w in ("/d", "/k", HARD + "&&"), (n, w))

    def test_a_folder_with_non_ascii_letters(self):
        d = self.repos / "\u00fcber \u65e5"
        d.mkdir()
        (d / ".git").mkdir()
        rc, err = self.trio(str(d))
        self.assertEqual(rc, 0, err)
        self.assertIn(str(d), self.calls()[0])
        recent = (Path(os.environ["XDG_CONFIG_HOME"]) / "trio" / "recent").read_bytes().decode("utf-8")
        self.assertIn("\u00fcber \u65e5", recent)                                  # written and read back as UTF-8
        self.assertEqual(self.trio("\u00fcber")[0], 0)                              # name lookup finds it again

    def test_gemini_approval_modes(self):
        self.repo("proj")
        os.environ["TRIO_GEMINI_APPROVAL"] = "auto_edit"
        self.assertEqual(self.trio("proj")[0], 0)
        self.assertEqual(self.pane(self.one_call(), "GEMINI \u00b7 bulk reading / research")[-8:],
                         [CMD, *PRE, W("gemini"), "--approval-mode", "auto_edit"])
        self.wtlog.unlink()
        os.environ["TRIO_GEMINI_APPROVAL"] = "rm -rf; yolo"                          # anything else keeps Gemini's prompts
        self.assertEqual(self.trio("proj")[0], 0)
        self.assertEqual(self.pane(self.one_call(), "GEMINI \u00b7 bulk reading / research")[-6:], [CMD, *PRE, W("gemini")])

    def test_name_agents_switch(self):
        self.repo("proj")
        os.environ["TRIO_NAME_AGENTS"] = "0"
        self.assertEqual(self.trio("proj")[0], 0)
        self.assertEqual(self.one_call()[0][-6:], [CMD, *PRE, W("claude")])

    def test_a_claude_without_the_name_flag_is_started_plain(self):
        os.environ.pop("STUB_CLAUDE_NAMEFLAG")
        self.repo("proj")
        self.assertEqual(self.trio("proj")[0], 0)
        self.assertEqual(self.one_call()[0][-6:], [CMD, *PRE, W("claude")])

    def test_a_project_name_that_is_not_plain_gets_no_name_flag(self):
        for n in ("my app", "a&b", "caf\u00e9"):
            d = self.repos / n
            d.mkdir()
            (d / ".git").mkdir()
            if self.wtlog.exists():
                self.wtlog.unlink()
            self.assertEqual(self.trio(str(d))[0], 0, n)
            first = self.one_call()[0]
            self.assertEqual(first[-6:], [CMD, *PRE, W("claude")], n)
            self.assertNotIn("-n", first[first.index(CMD):], n)

    def test_local_model_pane(self):
        self.repo("proj")
        os.environ["TRIO_LOCAL_CMD"] = "ollama run qwen2.5-coder:7b"
        self.assertEqual(self.trio("proj")[0], 0)                                  # ollama is not installed: a plain shell
        self.assertNotIn(HARD + "&&", self.pane(self.one_call(), "LOCAL \u00b7 free local model"))
        self.wtlog.unlink()
        make_stub(self.stubdir, "ollama")
        self.assertEqual(self.trio("proj")[0], 0)
        self.assertEqual(self.pane(self.one_call(), "LOCAL \u00b7 free local model")[-8:],
                         [CMD, *PRE, W("ollama"), "run", "qwen2.5-coder:7b"])
        self.wtlog.unlink()
        os.environ["TRIO_LOCAL_CMD"] = "echo hi & calc"
        rc, err = self.trio("proj")
        self.assertEqual(rc, 0)
        self.assertIn("TRIO_LOCAL_CMD", err)
        self.assertNotIn(HARD + "&&", self.pane(self.one_call(), "LOCAL \u00b7 free local model"))     # a plain shell instead

    def test_the_recent_list_and_name_lookup(self):
        for i in range(3):
            self.repo("p%d" % i)
        for i in range(3):
            self.assertEqual(self.trio("p%d" % i)[0], 0)
        recent = (Path(os.environ["XDG_CONFIG_HOME"]) / "trio" / "recent").read_text().splitlines()
        self.assertEqual([os.path.basename(r) for r in recent], ["p2", "p1", "p0"])
        rc, err = self.trio("nothing-here")
        self.assertEqual(rc, 1)
        self.assertIn("no folder called 'nothing-here'", err)

    def test_trio_project_outside_a_session_opens_the_picker_and_starts_a_session(self):
        self.repo("alpha")
        self.mod.ask = lambda prompt: "1"

        def fake_run_self(*a):                 # the real one replaces this process by `trio <folder>`
            raise SystemExit(self.mod.main(list(a)))
        # the picker lists recent projects first, then repos under TRIO_REPOS; choosing 1 opens a window
        with mock.patch.object(self.mod, "run_self", side_effect=fake_run_self):
            rc, err = self.trio("project")
        self.assertEqual(rc, 0, err)
        self.assertEqual(len(self.calls()), 1)

    def test_wt_missing_is_one_plain_sentence(self):
        self.repo("proj")
        for f in list(self.stubdir.glob("wt*")):
            f.unlink()
        rc, err = self.trio("proj")
        self.assertEqual(rc, 1)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertIn("Windows Terminal", err)
        self.assertIn("Microsoft Store", err)
        self.assertIn("WSL2", err)

    def test_trio_on_start_is_not_run_and_says_so(self):
        self.repo("proj")
        os.environ["TRIO_ON_START"] = "echo hi"
        rc, err = self.trio("proj")
        self.assertEqual(rc, 0)
        self.assertIn("TRIO_ON_START needs tmux", err)

    def test_help_marks_what_needs_wsl2(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.mod.print_help()
        text = buf.getvalue()
        for needle in ("trio resume", "trio close", "trio layout", "KEYS (tmux)"):
            line = [l for l in text.splitlines() if needle in l][0]
            self.assertIn("WSL2 only", line, needle)
        self.assertNotIn("WSL2 only", [l for l in text.splitlines() if l.startswith("  trio setup")][0])
        self.assertNotIn("WSL2 only", [l for l in text.splitlines() if l.startswith("  team ")][0])


@unittest.skipUnless(os.name == "nt", "runs the real script on native Windows")
class RealWindowsRunTests(WtCase):
    def test_the_script_itself_opens_a_session(self):
        self.repo("proj")
        env = dict(os.environ)
        env.pop("TMUX", None)
        r = subprocess.run([sys.executable, str(BIN / "agents"), "proj"], capture_output=True, text=True, env=env,
                           stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(split(self.calls()[0])[0][:3], ["-w", "new", "new-tab"])

    def test_a_non_ascii_folder_in_the_real_script(self):
        d = self.repo("\u00fcber \u65e5")
        env = dict(os.environ)
        env.pop("TMUX", None)
        r = subprocess.run([sys.executable, str(BIN / "agents"), str(d)], capture_output=True, text=True, env=env,
                           stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(str(d), json.loads(self.wtlog.read_text(encoding="utf-8").splitlines()[0]))

    def test_tmux_commands_say_so(self):
        for args in (["resume"], ["close"], ["layout"], ["live"], ["rename", "x"]):
            r = subprocess.run([sys.executable, str(BIN / "agents"), *args], capture_output=True, text=True,
                               stdin=subprocess.DEVNULL, timeout=60)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("needs tmux", r.stderr)
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)


if __name__ == "__main__":
    unittest.main()
