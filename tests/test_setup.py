import os
import unittest
from helpers import IsolatedCase, FakeOllama

import trio_common as tc


class SetupTests(IsolatedCase):
    def cfg_text(self):
        p = self.cfg / "trio" / "config"
        return p.read_text() if p.exists() else None

    def setUp(self):
        super().setUp()
        self.ollama = FakeOllama(models=("m1:latest", "m2:latest"))
        os.environ["TEAM_LOCAL_URL"] = self.ollama.url   # env, as the doctor/setup see it
        os.environ["PATH"] += ""                         # stubs only: no tmux unless added
        self.addCleanup(self.ollama.close)

    def test_yes_on_empty_writes_defaults_without_tty(self):
        r = self.run_script("trio-setup", "--yes", stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.cfg_text()
        self.assertIn("TEAM_LOCAL_MODEL=m1:latest", text)
        self.assertIn("TRIO_TEACHERS=grok,gemini,claude", text)
        self.assertNotIn("TRIO_TRAIN=", text)               # --yes never turns on uploads by itself
        self.assertIn("trio setup --train", r.stdout)
        self.assertIn("claude mcp add --scope user trio -- trio-mcp", r.stdout)
        self.assertIn("gemini mcp add --scope user trio trio-mcp", r.stdout)

    def test_train_flag_records_consent(self):
        r = self.run_script("trio-setup", "--yes", "--train", stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("TRIO_TRAIN=1", self.cfg_text())
        r = self.run_script("trio-setup", "--yes", stdin="")           # a later --yes keeps it
        self.assertIn("TRIO_TRAIN=1", self.cfg_text())

    def test_train_flag_prints_the_notice_before_saving(self):
        r = self.run_script("trio-setup", "--yes", "--train", stdin="")
        self.assertIn("best-effort", r.stdout)
        self.assertIn("excerpts", r.stdout)
        self.assertLess(r.stdout.index("excerpts"), r.stdout.index("saved "))

    def test_doctor_warns_about_a_train_value_that_is_not_0_or_1(self):
        (self.cfg / "trio").mkdir()
        (self.cfg / "trio" / "config").write_text("TRIO_TRAIN=yes\n")
        r = self.run_script("trio-setup", "--check", stdin="")
        self.assertIn("TRIO_TRAIN=yes", r.stdout)

    def test_at_most_four_questions(self):
        r = self.run_script("trio-setup", "--yes", stdin="")
        import re
        self.assertEqual(set(re.findall(r"(\d)/4", r.stdout)) - {"1", "2", "3", "4"}, set())
        self.assertNotIn("/5", r.stdout)

    def test_no_tty_without_yes_skips_status_edits(self):
        r = self.run_script("trio-setup", stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(list(self.agentcfg.iterdir()), [])
        self.assertIn("trio setup --yes", r.stdout)

    def test_no_tty_does_not_prompt(self):
        r = self.run_script("trio-setup", stdin="")        # no --yes, stdin is a pipe
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNotNone(self.cfg_text())

    def test_yes_on_existing_keeps_values_and_shows_change(self):
        (self.cfg / "trio").mkdir()
        (self.cfg / "trio" / "config").write_text("TEAM_OWNER=Pat\nTEAM_LOCAL_MODEL=m2:latest\nTRIO_TRAIN=0\nTRIO_CUSTOM_X=keep\n")
        r = self.run_script("trio-setup", "--yes", stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.cfg_text()
        self.assertIn("TEAM_OWNER=Pat", text)
        self.assertIn("TEAM_LOCAL_MODEL=m2:latest", text)
        self.assertIn("TRIO_TRAIN=0", text)
        self.assertIn("TRIO_CUSTOM_X=keep", text)
        self.assertIn("change to", r.stdout)                # the change is shown before it is written

    def test_second_run_is_unchanged(self):
        self.run_script("trio-setup", "--yes", stdin="")
        before = self.cfg_text()
        r = self.run_script("trio-setup", "--yes", stdin="")
        self.assertEqual(self.cfg_text(), before)
        self.assertIn("config unchanged", r.stdout)

    def test_doctor_exit_codes_and_read_only(self):
        r = self.run_script("trio-setup", "--check", stdin="")
        self.assertEqual(r.returncode, 1)                  # stubs exist but there is no tmux
        self.assertIn("tmux", r.stdout)
        self.assertIsNone(self.cfg_text())                 # read-only
        (self.stubdir / "tmux").write_text("#!/bin/sh\nexit 0\n")
        (self.stubdir / "tmux").chmod(0o755)
        r = self.run_script("trio-setup", "--check", stdin="")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_doctor_fails_without_cloud_cli(self):
        for n in ("claude", "grok", "gemini"):
            (self.stubdir / n).unlink()
        (self.stubdir / "tmux").write_text("#!/bin/sh\nexit 0\n")
        (self.stubdir / "tmux").chmod(0o755)
        self.assertEqual(self.run_script("trio-setup", "--check", stdin="").returncode, 1)

    def test_setup_without_ollama_still_works(self):
        os.environ["TEAM_LOCAL_URL"] = "http://127.0.0.1:9"
        r = self.run_script("trio-setup", "--yes", stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("TEAM_LOCAL_MODEL", self.cfg_text())


if __name__ == "__main__":
    unittest.main()
