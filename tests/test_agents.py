"""Session logic of bin/agents, driven with a stub tmux so no real session is ever created."""
import os
import sys
import subprocess
import unittest
from helpers import IsolatedCase, BIN, needs_tmux_stub

TMUX_STUB = r'''#!/bin/sh
echo "$*" >> "$TMUX_LOG"
n=0; [ -f "$TMUX_LOG.n" ] && n=$(cat "$TMUX_LOG.n")
case "$1" in
  has-session) exit 1 ;;
  new-session|split-window|new-window) n=$((n+1)); echo $n > "$TMUX_LOG.n"; echo "%$n" ;;
  show-options) ;;
esac
exit 0
'''


@needs_tmux_stub
class AgentsSessionTests(IsolatedCase):
    stubs = ("claude", "grok", "gemini")

    def setUp(self):
        super().setUp()
        self.zsh = sys.executable
        self.log = self.tmp / "tmux.log"
        self.add("tmux", TMUX_STUB)
        os.environ["TMUX_LOG"] = str(self.log)
        self.repo = self.git_repo()

    def add(self, name, body):
        p = self.stubdir / name
        p.write_text(body)
        p.chmod(0o755)

    def start(self, **env):
        e = dict(os.environ, **env)
        e.pop("TMUX", None)
        r = subprocess.run([self.zsh, str(BIN / "agents"), str(self.repo)], capture_output=True, text=True,
                           env=e, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.log.read_text()

    def test_on_start_wins_and_builtin_training_does_not_run(self):
        self.add("trio-train", "#!/bin/sh\nexit 0\n")
        log = self.start(TRIO_ON_START="echo my-own-chore")
        self.assertIn("echo my-own-chore", log)
        self.assertIn("new-window", log)
        self.assertNotIn("trio-train", log)

    def test_auto_train_window_when_due(self):
        self.add("trio-train", '#!/bin/sh\n[ "$1" = "--auto-check" ] && exit 0\nexit 0\n')
        log = self.start()
        self.assertIn("new-window", log)
        self.assertIn("send-keys -t %6 trio-train --auto C-m", log)

    def test_no_window_when_not_due(self):
        self.add("trio-train", "#!/bin/sh\nexit 1\n")
        log = self.start()
        self.assertNotIn("new-window", log)

    def test_no_window_without_trio_train(self):
        self.assertNotIn("new-window", self.start())

    def test_fourth_pane_choice(self):
        # nothing local available -> plain shell (no send-keys for the fourth pane %5)
        self.assertNotIn("send-keys -t %5", self.start())
        self.log.unlink(); (self.tmp / "tmux.log.n").unlink()
        self.add("lask", '#!/bin/sh\n[ "$1" = "--available" ] && exit 0\nexit 0\n')
        self.assertIn("send-keys -t %5 lask -i C-m", self.start())
        self.log.unlink(); (self.tmp / "tmux.log.n").unlink()
        self.add("kai", "#!/bin/sh\nexit 0\n")             # a binary called kai is no longer picked up by default
        self.assertIn("send-keys -t %5 lask -i C-m", self.start())
        self.log.unlink(); (self.tmp / "tmux.log.n").unlink()
        self.assertIn("send-keys -t %5 my-cmd C-m", self.start(TRIO_LOCAL_CMD="my-cmd"))

    def test_gemini_approval_mode_is_opt_in(self):
        self.add("gemini", "#!/bin/sh\nexit 0\n")
        self.assertNotIn("--approval-mode", self.start())
        self.log.unlink(); (self.tmp / "tmux.log.n").unlink()
        self.assertIn("gemini --approval-mode yolo C-m", self.start(TRIO_GEMINI_APPROVAL="yolo"))
        self.log.unlink(); (self.tmp / "tmux.log.n").unlink()
        self.assertIn("gemini --approval-mode auto_edit C-m", self.start(TRIO_GEMINI_APPROVAL="auto_edit"))
        self.log.unlink(); (self.tmp / "tmux.log.n").unlink()
        # a typo or an unknown value never switches prompts off
        self.assertNotIn("--approval-mode", self.start(TRIO_GEMINI_APPROVAL="yes; rm -rf x"))
        self.log.unlink(); (self.tmp / "tmux.log.n").unlink()
        (self.cfg / "trio").mkdir(exist_ok=True)
        (self.cfg / "trio" / "config").write_text("TRIO_GEMINI_APPROVAL=yolo\n")
        self.assertIn("gemini --approval-mode yolo C-m", self.start())

    def test_lask_unavailable_means_plain_shell(self):
        self.add("lask", "#!/bin/sh\nexit 1\n")
        self.assertNotIn("send-keys -t %5", self.start())

    def test_config_file_supplies_settings_and_env_wins(self):
        (self.cfg / "trio").mkdir()
        (self.cfg / "trio" / "config").write_text("TRIO_LOCAL_CMD=from-config\nTRIO_ON_START=echo cfg-chore\n")
        log = self.start()
        self.assertIn("send-keys -t %5 from-config C-m", log)
        self.assertIn("echo cfg-chore", log)
        self.log.unlink(); (self.tmp / "tmux.log.n").unlink()
        self.assertIn("send-keys -t %5 from-env C-m", self.start(TRIO_LOCAL_CMD="from-env"))

    def test_help_and_unknown_option(self):
        r = subprocess.run([self.zsh, str(BIN / "agents"), "-h"], capture_output=True, text=True, env=dict(os.environ))
        self.assertEqual(r.returncode, 0)
        self.assertIn("trio setup | doctor | train | mcp", r.stdout)
        self.assertIn("TRIO_ON_START", r.stdout)


if __name__ == "__main__":
    unittest.main()
