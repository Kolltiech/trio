import json
import os
import unittest
from helpers import IsolatedCase, FakeOllama

import trio_common as tc


class LessonTests(IsolatedCase):
    def test_none_means_empty_context(self):
        repo = self.git_repo()
        self.assertEqual(tc.lessons_context(repo), "")

    def test_newest_first_and_cap(self):
        repo = self.git_repo()
        tc.append_lessons(repo, ["old lesson " + "x" * 50], date="2026-01-01")
        tc.append_lessons(repo, ["middle lesson " + "y" * 50], date="2026-06-01")
        tc.append_lessons(repo, ["newest lesson " + "z" * 50], date="2026-11-01")
        ctx = tc.lessons_context(repo, cap=2000)
        self.assertLess(ctx.index("newest"), ctx.index("middle"))
        self.assertLess(ctx.index("middle"), ctx.index("old"))
        small = tc.lessons_context(repo, cap=len(tc.HEADER) + 90)
        self.assertIn("newest", small)
        self.assertNotIn("old lesson", small)
        self.assertLessEqual(len(small.encode()), len(tc.HEADER) + 90)

    def test_cap_from_environment(self):
        repo = self.git_repo()
        for i in range(60):
            tc.append_lessons(repo, [f"lesson number {i:02d} " + "w" * 80], date="2026-11-01")
        os.environ["TRIO_LESSONS_MAX_BYTES"] = "1000"
        self.assertLessEqual(len(tc.lessons_context(repo).encode()), 1000)
        os.environ["TRIO_LESSONS_MAX_BYTES"] = "6000"
        self.assertLessEqual(len(tc.lessons_context(repo).encode()), 6000)
        self.assertGreater(len(tc.lessons_context(repo).encode()), 1000)

    def test_global_lessons_apply_to_every_project(self):
        repo = self.git_repo()
        tc.lessons_dir().mkdir(parents=True)
        (tc.lessons_dir() / "global.md").write_text("- [2026-02-02] be brief everywhere\n")
        self.assertIn("be brief everywhere", tc.lessons_context(repo))

    def test_lask_injects_lessons_and_lessons_flag(self):
        repo = self.git_repo()
        tc.append_lessons(repo, ["Always return early on empty input"], date="2026-11-01")
        fake = FakeOllama(reply="hello")
        self.addCleanup(fake.close)
        os.environ["TEAM_LOCAL_URL"] = fake.url
        os.environ["TEAM_LOCAL_MODEL"] = "fake-model:latest"
        r = self.run_script("lask", "--lessons", cwd=repo)
        self.assertIn("Always return early", r.stdout)
        r = self.run_script("lask", "what is 1+1", cwd=repo, stdin="")
        self.assertEqual(r.stdout.strip(), "hello", r.stderr)
        sys_msg = fake.requests[-1]["messages"][0]
        self.assertEqual(sys_msg["role"], "system")
        self.assertIn("Always return early", sys_msg["content"])
        self.assertEqual(fake.requests[-1]["model"], "fake-model:latest")

    def test_lask_reads_piped_file(self):
        repo = self.git_repo()
        fake = FakeOllama(reply="ok")
        self.addCleanup(fake.close)
        os.environ["TEAM_LOCAL_URL"] = fake.url
        (self.tmp / "in.txt").write_text("FILE BODY")
        import subprocess, sys
        from helpers import BIN
        with open(self.tmp / "in.txt") as fh:
            subprocess.run([sys.executable, str(BIN / "lask"), "summarize"], stdin=fh, cwd=repo,
                           capture_output=True, text=True, env=dict(os.environ), timeout=30)
        self.assertIn("FILE BODY", fake.requests[-1]["messages"][-1]["content"])

    def test_team_local_agent_uses_same_injection(self):
        repo = self.git_repo()
        tc.append_lessons(repo, ["Use tabs never spaces"], date="2026-11-01")
        from helpers import BIN
        self.assertIn("Use tabs", tc.lessons_context(tc.project_root(repo)))
        self.assertIn("trio_common.lessons_context", (BIN / "team").read_text())

    def test_lask_unreachable_model_is_a_clear_error(self):
        os.environ["TEAM_LOCAL_URL"] = "http://127.0.0.1:9"
        r = self.run_script("lask", "hi", stdin="")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no local model", r.stderr)


if __name__ == "__main__":
    unittest.main()
