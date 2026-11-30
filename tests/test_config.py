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

    def test_config_is_never_executed_zsh(self):
        marker = self.tmp / "PWNED"
        self.write(f"TEAM_OWNER=$(touch {marker})\nPATH=/evil\nGASK_MODEL=fromfile\nXASK_MODEL=fromfile\n")
        loader = subprocess.run(["sed", "-n", "/^trio_load_config() {/,/^}/p", str(BIN / "gask")],
                                capture_output=True, text=True).stdout
        script = loader + '\ntrio_load_config\nprint -r -- "[$TEAM_OWNER][$GASK_MODEL][${PATH[1,5]}]"\n'
        env = dict(os.environ, GASK_MODEL="fromenv")
        r = subprocess.run(["zsh", "-c", script], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"[$(touch {marker})][fromenv][{os.environ['PATH'][:5]}]", r.stdout)
        self.assertFalse(marker.exists())

    def test_missing_file_is_fine(self):
        self.assertEqual(tc.load_config(), {})

    def test_xdg_paths_follow_environment(self):
        self.assertEqual(tc.config_file(), self.cfg / "trio" / "config")
        self.assertEqual(tc.data_home(), self.data / "trio")


class SyntaxTests(unittest.TestCase):
    def test_shell_syntax(self):
        for cmd in (["sh", "-n", str(ROOT / "install.sh")], ["/bin/bash", "-n", str(ROOT / "install.sh")],
                    ["zsh", "-n", str(BIN / "agents")], ["zsh", "-n", str(BIN / "gask")],
                    ["zsh", "-n", str(BIN / "xask")]):
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 0, cmd)


if __name__ == "__main__":
    unittest.main()
