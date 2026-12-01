import os
import shutil
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from helpers import IsolatedCase, ROOT, BIN

EXPECTED = ["agents", "team", "gask", "xask", "cask", "lask", "trio-statusline", "trio-layout", "trio-live", "trio_status.py", "trio-setup", "trio-train", "trio-mcp",
            "trio_common.py", "trio_setup.py", "trio_train.py", "trio_mcp.py", "trio_lask.py", "trio_wt.py", "trio_mkexe.py"]


@unittest.skipIf(os.name == "nt", "install.sh is a POSIX shell script; install.ps1 is tested in test_windows.py")
class InstallTests(IsolatedCase):
    def source_repo(self):
        """A throwaway git repo holding the working tree's bin/ and install.sh (what a clone would fetch)."""
        d = self.tmp / "origin"
        (d / "bin").mkdir(parents=True)
        for f in BIN.iterdir():
            if f.is_file():
                shutil.copy2(f, d / "bin" / f.name)
        shutil.copy2(ROOT / "install.sh", d / "install.sh")
        g = lambda *a: subprocess.run(["git", "-C", str(d), *a], check=True, capture_output=True)
        g("init", "-q", "-b", "main")
        g("add", "-f", ".")
        g("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x")
        return d

    def check_installed(self, prefix):
        for n in EXPECTED:
            self.assertTrue((prefix / n).is_file(), n)
        self.assertEqual(os.readlink(prefix / "trio"), "agents")
        for n in ("agents", "team", "lask", "trio-mcp"):
            self.assertTrue(os.access(prefix / n, os.X_OK), n)
        # the installed copy finds its shared module and works on its own
        r = subprocess.run([sys.executable, str(prefix / "trio-mcp")], input='{"jsonrpc":"2.0","id":1,"method":"ping"}\n',
                           capture_output=True, text=True, env=dict(os.environ), cwd=self.tmp, timeout=30)
        self.assertIn('"result":{}', r.stdout, r.stderr)
        r = subprocess.run([str(prefix / "lask"), "--help"], capture_output=True, text=True, cwd=self.tmp, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_install_from_checkout_is_idempotent_and_warns_about_path(self):
        prefix = self.tmp / "prefix" / "bin"
        env = dict(os.environ, TRIO_BIN_DIR=str(prefix))
        for _ in range(2):
            r = subprocess.run(["sh", str(ROOT / "install.sh")], capture_output=True, text=True, env=env, cwd=self.tmp)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("is not on your PATH", r.stdout)
        self.check_installed(prefix)

    def test_prefix_override_and_no_warning_when_on_path(self):
        prefix = self.tmp / "p2"
        env = dict(os.environ, PREFIX=str(prefix), PATH=f"{prefix}:{os.environ['PATH']}")
        r = subprocess.run(["sh", str(ROOT / "install.sh")], capture_output=True, text=True, env=env, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("not on your PATH", r.stdout)
        self.check_installed(prefix)

    def test_piped_install_clones_then_updates(self):
        origin = self.source_repo()
        prefix = self.tmp / "piped" / "bin"
        env = dict(os.environ, TRIO_BIN_DIR=str(prefix), TRIO_REPO_URL=str(origin))
        script = (ROOT / "install.sh").read_text()
        run = lambda: subprocess.run(["sh"], input=script, capture_output=True, text=True, env=env,
                                     cwd=self.tmp, timeout=60)
        r = run()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertTrue((self.data / "trio" / "repo" / ".git").is_dir())
        self.check_installed(prefix)
        (origin / "bin" / "gask").write_text((origin / "bin" / "gask").read_text() + "\n# updated\n")
        g = lambda *a: subprocess.run(["git", "-C", str(origin), *a], check=True, capture_output=True)
        g("add", "bin/gask")
        g("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "y")
        r = run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("updating", r.stdout)
        self.assertIn("# updated", (prefix / "gask").read_text())

    def test_pinned_ref_survives_a_second_piped_run(self):
        origin = self.source_repo()
        subprocess.run(["git", "-C", str(origin), "tag", "v1"], check=True)
        prefix = self.tmp / "pin" / "bin"
        env = dict(os.environ, TRIO_BIN_DIR=str(prefix), TRIO_REPO_URL=str(origin), TRIO_REPO_REF="v1")
        script = (ROOT / "install.sh").read_text()
        for _ in range(2):                                   # the clone is detached after the first run
            r = subprocess.run(["sh"], input=script, capture_output=True, text=True, env=env, cwd=self.tmp, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.check_installed(prefix)

    def test_installed_trio_subcommands_dispatch(self):
        prefix = self.tmp / "d" / "bin"
        env = dict(os.environ, TRIO_BIN_DIR=str(prefix))
        subprocess.run(["sh", str(ROOT / "install.sh")], capture_output=True, env=env, cwd=self.tmp, check=True)
        e = dict(os.environ, PATH=f"{prefix}:{os.environ['PATH']}")
        r = subprocess.run([str(prefix / "trio"), "doctor"], capture_output=True, text=True, env=e, cwd=self.tmp, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 1)                      # no tmux in the stub PATH
        self.assertIn("trio doctor", r.stdout)
        r = subprocess.run([str(prefix / "trio"), "setup", "--yes"], capture_output=True, text=True, env=e, cwd=self.tmp, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.cfg / "trio" / "config").exists())
        r = subprocess.run([str(prefix / "trio"), "mcp", "--help"], capture_output=True, text=True, env=e, cwd=self.tmp)
        self.assertIn("MCP server", r.stdout)


if __name__ == "__main__":
    unittest.main()
