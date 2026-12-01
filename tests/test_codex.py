import importlib.machinery
import importlib.util
import os
import sys
import subprocess
import unittest
from helpers import IsolatedCase, BIN, FakeOllama, make_stubs, needs_tmux_stub

import trio_common as tc
import trio_mcp
import trio_train as tt
from test_agents import TMUX_STUB


def load_team():
    loader = importlib.machinery.SourceFileLoader("team_mod", str(BIN / "team"))
    spec = importlib.util.spec_from_loader("team_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class CodexCase(IsolatedCase):
    stubs = ("claude", "grok", "gemini", "codex")

    def logged(self):
        return (self.tmp / "stub.log").read_text()


class CodexCommandTests(CodexCase):
    def test_oneshot_prompt_on_stdin_read_only_answer_from_file(self):
        text, err = tc.oneshot("codex", "SECRET-PROMPT-BODY please answer", self.tmp, 30)
        self.assertEqual((text, err), ("stub answer from codex", ""))   # the footer on stdout is not the answer
        line = self.logged().strip().splitlines()[-1]
        self.assertTrue(line.startswith("codex exec -s read-only --skip-git-repo-check --ephemeral -o "), line)
        self.assertTrue(line.endswith(" -"), line)
        self.assertNotIn("SECRET-PROMPT-BODY", line)               # never on argv
        for bad in ("danger", "bypass", "workspace-write"):
            self.assertNotIn(bad, line)

    def test_codex_failure_and_missing(self):
        os.environ["STUB_CODEX"] = "fail"
        text, err = tc.oneshot("codex", "q", self.tmp, 30)
        self.assertEqual(text, "")
        self.assertIn("boom", err)
        self.remove_stub("codex")
        self.assertIn("not installed", tc.oneshot("codex", "q", self.tmp, 30)[1])

    def test_cask_helper(self):
        r = subprocess.run([sys.executable, str(BIN / "cask"), "hello there"], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, env=dict(os.environ), timeout=30)
        self.assertEqual(r.stdout.strip(), "stub answer from codex", r.stderr)
        line = self.logged().strip().splitlines()[-1]
        self.assertIn("exec -s read-only --skip-git-repo-check --ephemeral", line)
        self.assertNotIn("hello there", line)
        h = subprocess.run([sys.executable, str(BIN / "cask"), "--help"], capture_output=True, text=True)
        self.assertIn("read-only", h.stdout)


class CodexMcpTests(CodexCase):
    def test_ask_codex_listed_and_works_and_omitted_when_missing(self):
        self.assertIn("ask_codex", {t["name"] for t in trio_mcp.list_tools()})
        text, err = trio_mcp.call_tool("ask_codex", {"question": "hi"})
        self.assertFalse(err)
        self.assertEqual(text, "stub answer from codex")
        self.remove_stub("codex")
        self.assertNotIn("ask_codex", {t["name"] for t in trio_mcp.list_tools()})
        text, err = trio_mcp.call_tool("ask_codex", {"question": "hi"})
        self.assertTrue(err)
        self.assertIn("not installed", text)

    def test_team_run_accepts_codex(self):
        enum = trio_mcp.TOOLS["team_run"][1]["properties"]["lead"]["enum"]
        self.assertIn("codex", enum)


class CodexTeamTests(CodexCase):
    def setUp(self):
        super().setUp()
        self.team = load_team()
        self.repo = self.git_repo()

    def args(self, **kw):
        import argparse
        d = dict(kind=None, lead=None, reviewer=None, no_review=False)
        d.update(kw)
        return argparse.Namespace(**d)

    def test_run_agent_sandbox_modes(self):
        self.team.run_agent("codex", "read this", self.repo, edit=False)
        self.team.run_agent("codex", "edit this", self.repo, edit=True)
        lines = [l for l in self.logged().splitlines() if l.startswith("codex")]
        self.assertIn("-s read-only", lines[0])
        self.assertIn("-s workspace-write", lines[1])
        for l in lines:
            self.assertNotIn("danger", l)
            self.assertNotIn("bypass", l)
            self.assertNotIn("read this", l)
            if os.name == "nt":      # the folder is the child's working directory only: a .cmd program gets no paths from us
                self.assertNotIn(" -C ", l)
            else:
                self.assertIn(f"-C {self.repo}", l)

    def test_guardrails_with_codex_as_lead_or_reviewer(self):
        t = self.team
        plan = t.enforce({"kind": "build", "lead": "codex", "reviewer": "codex"}, "add a flag", self.args(), False)
        self.assertEqual(plan["lead"], "codex")
        self.assertNotEqual(plan["reviewer"], "codex")            # reviewer is a different family
        plan = t.enforce({"kind": "review", "lead": "grok", "reviewer": "gemini"}, "review it", self.args(reviewer="codex"), False)
        self.assertEqual((plan["lead"], plan["reviewer"]), ("grok", "codex"))
        plan = t.enforce({"kind": "build", "lead": "codex", "reviewer": "grok"}, "change the auth login flow", self.args(), False)
        self.assertEqual((plan["lead"], plan["reviewer"]), ("claude", "grok"))   # sensitive stays Claude-led
        plan = t.enforce({"kind": "answer", "lead": "gemini", "reviewer": "none"}, "q", self.args(lead="codex", reviewer="codex"), False)
        self.assertNotEqual(plan["lead"], plan["reviewer"]) if plan["reviewer"] != "none" else None
        plan = t.enforce({"kind": "build", "lead": "codex", "reviewer": "none"}, "add x", self.args(), False)
        self.assertNotIn(plan["reviewer"], ("none", "codex"))

    def test_fallback_order_includes_codex_after_grok(self):
        self.remove_stub("grok")
        agent, text = self.team.run_with_fallback("grok", "q", self.repo, False, "x")
        self.assertEqual((agent, text), ("codex", "stub answer from codex"))

    def test_team_cli_with_codex_lead_and_reviewer(self):
        r = self.run_script("team", "-q", "--kind", "answer", "--lead", "codex", "--reviewer", "grok", "what is this?",
                            cwd=self.repo, env={"TEAM_HOME": str(self.tmp / "th")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("lead: codex", r.stdout)
        self.assertIn("checked by: grok", r.stdout)
        r = self.run_script("team", "-n", "--kind", "answer", "--lead", "codex", "--reviewer", "codex", "q?", cwd=self.repo,
                            env={"TEAM_HOME": str(self.tmp / "th")})
        self.assertIn("lead codex", r.stdout)
        self.assertNotIn("reviewer codex", r.stdout)


class CodexTeacherTests(CodexCase):
    def test_default_teachers_include_codex_when_installed(self):
        self.assertEqual(tt.default_teachers(), ["grok", "gemini", "codex", "claude"])
        self.remove_stub("codex")
        self.assertEqual(tt.default_teachers(), ["grok", "gemini", "claude"])

    def test_codex_can_grade(self):
        fake = FakeOllama(reply="attempt")
        self.addCleanup(fake.close)
        os.environ.update(TEAM_LOCAL_URL=fake.url, TEAM_LOCAL_MODEL="m")
        repo = self.git_repo()
        tasks = self.tmp / "t.txt"
        tasks.write_text("Task one.\n")
        r = self.run_script("trio-train", "--teachers", "codex", "--task-file", str(tasks), "--dry-run", cwd=repo, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("codex 9.00", r.stdout)

    def test_doctor_counts_codex_as_a_cloud_cli(self):
        for n in ("claude", "grok", "gemini"):
            self.remove_stub(n)
        self.add_pane_host()
        r = self.run_script("trio-setup", "--check", stdin="")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("codex", r.stdout)


@needs_tmux_stub
class CodexLayoutTests(CodexCase):
    def setUp(self):
        super().setUp()
        self.log = self.tmp / "tmux.log"
        (self.stubdir / "tmux").write_text(TMUX_STUB)
        (self.stubdir / "tmux").chmod(0o755)
        os.environ["TMUX_LOG"] = str(self.log)
        self.repo = self.git_repo()

    def start(self, *extra):
        e = dict(os.environ)
        e.pop("TMUX", None)
        r = subprocess.run([sys.executable, str(BIN / "agents"), *extra, str(self.repo)], capture_output=True,
                           text=True, env=e, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.log.read_text()

    def test_codex_pane_when_installed(self):
        log = self.start()
        self.assertEqual(log.count("split-window"), 5)             # team, grok, gemini, codex, local
        self.assertIn("CODEX", log)
        self.assertIn("send-keys -t %5 codex C-m", log)
        self.assertIn("@trio_layout 4c", log)

    def test_worktree_flag_for_codex(self):
        self.assertIn("send-keys -t %5 codex --worktree C-m", self.start("-w"))

    def test_classic_layout_without_codex(self):
        self.remove_stub("codex")
        log = self.start()
        self.assertEqual(log.count("split-window"), 4)
        self.assertNotIn("CODEX", log)
        self.assertNotIn("codex", log)
        self.assertIn("@trio_layout 4", log)
        self.assertNotIn("@trio_layout 4c", log)


if __name__ == "__main__":
    unittest.main()
