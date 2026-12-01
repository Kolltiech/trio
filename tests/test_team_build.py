"""`team` build: the work happens in a new git worktree on a team/... branch, nothing is committed to the checkout
that was started in, and the stub lead is started inside that worktree. Runs on every platform (the worktree
paths git prints are `C:/x/y` on Windows)."""
import os
import subprocess
from pathlib import Path

from helpers import IsolatedCase


def same(a, b):
    return os.path.normcase(os.path.realpath(str(a))) == os.path.normcase(os.path.realpath(str(b)))


class TeamBuildTests(IsolatedCase):
    stubs = ("claude", "grok", "gemini")

    def git(self, repo, *a):
        return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, encoding="utf-8", errors="replace").stdout.strip()

    def test_build_runs_in_a_new_worktree_on_a_team_branch(self):
        repo = self.git_repo("proj")
        before = self.git(repo, "rev-parse", "HEAD")
        os.environ["STUB_CWD_LOG"] = str(self.tmp / "cwd.log")
        r = self.run_script("team", "-C", str(repo), "--kind", "build", "--lead", "grok", "--no-review", "-q",
                            "--", "add a helper", stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = {l.split(None, 1)[0]: l.split(None, 1)[1].strip() for l in r.stdout.splitlines()
                 if l.startswith(("branch ", "worktree "))}
        branch, work = lines["branch"], lines["worktree"]
        self.assertTrue(branch.startswith("team/"), branch)
        self.assertTrue(Path(work).is_dir(), work)
        self.assertIn(branch, self.git(repo, "branch", "--list", "team/*"))
        self.assertIn(os.path.basename(work), self.git(repo, "worktree", "list"))
        self.assertEqual(self.git(repo, "rev-parse", "HEAD"), before)                    # the checkout itself is untouched
        started_in = (self.tmp / "cwd.log").read_text().split(None, 1)[1].strip()
        self.assertTrue(same(started_in, work), (started_in, work))                       # the lead ran inside the worktree
        log = (self.tmp / "stub.log").read_text()
        self.assertIn("--permission-mode auto", log)                                      # build mode
        self.assertIn("## Where", r.stdout)
        self.git(repo, "worktree", "remove", "--force", work)

    def test_a_build_outside_a_git_repo_is_refused(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        r = self.run_script("team", "-C", str(plain), "--kind", "build", "--lead", "grok", "--no-review", "-q",
                            "--", "x", stdin="")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not a git repo", r.stderr)
