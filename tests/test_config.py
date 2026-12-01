import os
import subprocess
import unittest
from helpers import IsolatedCase, BIN, ROOT

import trio_common as tc


class ConfigTests(IsolatedCase):
    def write(self, text):
        (self.cfg / "trio").mkdir(exist_ok=True)
        (self.cfg / "trio" / "config").write_text(text)

    def test_parse_values_comments_quotes(self):
        got = tc.parse_config('# c\nTEAM_OWNER = "Ann Lee"\nTRIO_REPOS=/a:/b # not a comment\n\nbad line\nlower=1\n')
        self.assertEqual(got, {"TEAM_OWNER": "Ann Lee", "TRIO_REPOS": "/a:/b # not a comment"})

    def test_only_allowed_prefixes(self):
        got = tc.parse_config("PATH=/evil\nHOME=/x\nLD_PRELOAD=y\nTRIO_TRAIN=0\nTEAM_OWNER=a\nGASK_MODEL=m\nXASK_MODEL=n\nLASK_X=1\n")
        self.assertEqual(set(got), {"TRIO_TRAIN", "TEAM_OWNER", "GASK_MODEL", "XASK_MODEL", "LASK_X"})

    def test_env_wins_over_file(self):
        self.write("TEAM_OWNER=FromFile\nTRIO_REPOS=/file\n")
        os.environ["TEAM_OWNER"] = "FromEnv"
        tc.apply_config()
        self.assertEqual(os.environ["TEAM_OWNER"], "FromEnv")
        self.assertEqual(os.environ["TRIO_REPOS"], "/file")

    def test_config_is_never_executed_python(self):
        marker = self.tmp / "PWNED"
        self.write(f"TEAM_OWNER=$(touch {marker})\nTEAM_LOCAL_MODEL=`touch {marker}`\n")
        cfg = tc.apply_config()
        self.assertEqual(cfg["TEAM_OWNER"], f"$(touch {marker})")
        self.assertFalse(marker.exists())

    def test_config_is_never_executed_by_the_scripts(self):
        # the ask scripts load the same settings file: values are data, PATH cannot be set, the environment wins
        marker = self.tmp / "PWNED"
        self.write(f"TEAM_OWNER=$(touch {marker})\nPATH=/evil\nGASK_MODEL=fromfile\nXASK_MODEL=fromfile\n")
        r = self.run_script("gask", "hi", env={"GASK_MODEL": "fromenv"}, stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = (self.tmp / "stub.log").read_text().strip().splitlines()[-1]
        self.assertIn("-m fromenv", line)
        self.assertFalse(marker.exists())
        before = os.environ["PATH"]
        tc.apply_config()
        self.assertEqual(os.environ["PATH"], before)                  # PATH=/evil in the file is ignored
        self.assertNotEqual(os.environ["PATH"], "/evil")
        r = self.run_script("xask", "hi", stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-m fromfile", (self.tmp / "stub.log").read_text().strip().splitlines()[-1])
        self.assertFalse(marker.exists())

    def test_missing_file_is_fine(self):
        self.assertEqual(tc.load_config(), {})

    def test_xdg_paths_follow_environment(self):
        self.assertEqual(tc.config_file(), self.cfg / "trio" / "config")
        self.assertEqual(tc.data_home(), self.data / "trio")


class SyntaxTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "install.sh is a POSIX shell script")
    def test_shell_syntax(self):
        for cmd in (["sh", "-n", str(ROOT / "install.sh")], ["/bin/bash", "-n", str(ROOT / "install.sh")]):
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 0, cmd)

    def test_python_scripts_compile_and_no_zsh_is_needed(self):
        for name in ("agents", "gask", "xask", "cask"):
            src = (BIN / name).read_text(encoding="utf-8")
            compile(src, name, "exec")                                   # syntax check
            self.assertEqual(src.splitlines()[0], "#!/usr/bin/env python3", name)
            self.assertNotIn("zsh", src.splitlines()[0])


if __name__ == "__main__":
    unittest.main()
