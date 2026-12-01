"""Native Windows (no tmux): trio says plainly that sessions need WSL2, exits 1 and prints no traceback, and
`trio help` still works. Runs on every platform; the real-Windows checks run only on Windows (CI job B)."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin"


def trio(*args):
    env = dict(os.environ)
    for k in ("TMUX", "TMUX_PANE"):
        env.pop(k, None)
    return subprocess.run([sys.executable, str(BIN / "agents"), *args], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, env=env, timeout=60)


@unittest.skipUnless(os.name == "nt", "checks the real native Windows behaviour")
class NativeWindowsTests(unittest.TestCase):
    def test_session_forms_say_wsl2(self):
        for args in ([], ["."], ["-w", "."], ["--new"], ["project"], ["resume"], ["close"], ["layout"], ["live"]):
            r = trio(*args)
            self.assertEqual(r.returncode, 1, (args, r.stdout, r.stderr))
            self.assertIn("WSL2", r.stderr)
            self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_help_still_works(self):
        r = trio("help")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("trio", r.stdout)
        r = trio("-h")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_ask_helpers_show_their_help(self):
        for name in ("gask", "xask", "cask"):
            r = subprocess.run([sys.executable, str(BIN / name), "--help"], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, (name, r.stderr))
            self.assertNotIn("Traceback", r.stderr)


if __name__ == "__main__":
    unittest.main()
