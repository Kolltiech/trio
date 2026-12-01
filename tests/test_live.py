"""trio-live: a background call shows up in that agent's pane. Runs on a private tmux server only."""
import os
import shlex
import shutil
import sys
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin"


@unittest.skipUnless(shutil.which("tmux"), "tmux is needed")
class LiveViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="trio-live-"))
        self.sock = f"trio-live-test-{os.getpid()}-{self.tmp.name[-6:]}"   # one server per test
        self.tmux_cmd = ["tmux", "-L", self.sock, "-f", "/dev/null"]
        stubs = self.tmp / "stubs"
        stubs.mkdir()
        (stubs / "grok").write_text("#!/bin/sh\necho thinking >&2\nsleep 2\necho STUB-GROK-ANSWER\n")
        (stubs / "grok").chmod(0o755)
        # set on the command itself: a pane's shell start-up files may reset PATH
        q = shlex.quote                                    # a PATH with spaces or brackets (WSL inherits Windows') must survive the pane's shell
        self.env = (f"env PATH={q(f'{stubs}:{BIN}:' + os.environ.get('PATH', ''))} XDG_STATE_HOME={q(str(self.tmp / 'state'))} "
                    f"XDG_CONFIG_HOME={q(str(self.tmp / 'cfg'))} TRIO_LIVE_LINGER=1")
        self.claude = self.t("new-session", "-d", "-s", "s", "-n", "agents", "-x", "160", "-y", "40",
                             "-P", "-F", "#{pane_id}", "sh")
        self.grok = self.t("split-window", "-t", self.claude, "-h", "-P", "-F", "#{pane_id}",
                           "sh -c 'echo INTERACTIVE-GROK; exec cat'")
        self.t("set-option", "-p", "-t", self.claude, "@role", "claude")
        self.t("set-option", "-p", "-t", self.grok, "@role", "grok")
        self.t("set-option", "-p", "-t", self.grok, "@label", "GROK · builder / independent reviewer")
        self.t("select-pane", "-t", self.claude)
        self.out = self.tmp / "answer.txt"

    def tearDown(self):
        subprocess.run(self.tmux_cmd + ["kill-server"], capture_output=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def t(self, *args):
        return subprocess.run(self.tmux_cmd + list(args), capture_output=True, text=True).stdout.strip()

    def grok_slot(self):
        """(pane id, is live view, label) of whatever sits in the Grok position."""
        row = self.t("list-panes", "-t", "=s:agents", "-f", "#{==:#{@role},grok}", "-F",
                     "#{pane_id}\t#{@live}\t#{@label}")
        pid, live, label = (row.split("\t") + ["", "", ""])[:3]
        return pid, live == "1", label

    def dump(self):
        """Screen of the caller's pane, added to a failure message so a CI log shows why a call never started."""
        return "caller pane:\n" + self.t("capture-pane", "-p", "-t", self.claude)

    def wait(self, cond, seconds=10):
        end = time.time() + seconds
        while time.time() < end:
            if cond():
                return True
            time.sleep(0.15)
        return False

    def ask(self):
        self.t("send-keys", "-t", self.claude,
               f"{self.env} {shlex.quote(sys.executable)} {BIN / 'xask'} 'review this diff' > {self.out} 2>/dev/null", "C-m")

    def test_call_is_shown_then_the_agent_comes_back(self):
        self.ask()
        self.assertTrue(self.wait(lambda: self.grok_slot()[1]), "the live view never took the Grok position\n" + self.dump())
        pid, _, label = self.grok_slot()
        self.assertNotEqual(pid, self.grok)
        self.assertIn("working: review this diff", label)
        self.assertTrue(self.wait(lambda: "STUB-GROK-ANSWER" in self.t("capture-pane", "-p", "-t", self.grok_slot()[0])))
        screen = self.t("capture-pane", "-p", "-t", pid)
        self.assertIn("asked from the claude pane", screen)
        self.assertTrue(self.wait(lambda: self.grok_slot()[0] == self.grok), "the interactive agent did not return")
        # the "last: ..." label is written a moment after the pane is back: wait for it instead of racing it
        self.wait(lambda: "last: ✓" in self.grok_slot()[2], 5)
        _, live, label = self.grok_slot()
        self.assertFalse(live)
        self.assertIn("last: ✓ review this diff", label)
        self.assertIn("INTERACTIVE-GROK", self.t("capture-pane", "-p", "-t", self.grok))
        self.assertEqual(self.out.read_text().strip(), "STUB-GROK-ANSWER")     # the caller still gets the answer
        # the helper window is removed a moment after the agent is back: wait for it instead of racing it
        self.wait(lambda: self.t("list-windows", "-t", "=s:", "-F", "#{window_name}") == "agents", 5)
        self.assertEqual(self.t("list-windows", "-t", "=s:", "-F", "#{window_name}"), "agents")

    def test_a_pane_you_are_typing_in_is_not_taken_over(self):
        self.t("select-pane", "-t", self.grok)
        self.ask()
        self.assertTrue(self.wait(lambda: "working" in self.grok_slot()[2]), self.dump())
        self.assertEqual(self.grok_slot()[0], self.grok)
        self.assertTrue(self.wait(lambda: "last: ✓" in self.grok_slot()[2]))
        self.assertEqual(self.out.read_text().strip(), "STUB-GROK-ANSWER")

    def test_enter_brings_the_agent_back_early(self):
        stub = self.tmp / "stubs" / "grok"
        stub.write_text("#!/bin/sh\necho thinking >&2\nsleep 15\necho STUB-GROK-ANSWER\n")   # far longer than the wait below
        self.ask()
        self.assertTrue(self.wait(lambda: self.grok_slot()[1]), self.dump())
        # like a person pressing Enter again if the view was not listening yet on a slow machine
        def press():
            if self.grok_slot()[0] != self.grok:
                self.t("send-keys", "-t", self.grok_slot()[0], "Enter")
            return self.grok_slot()[0] == self.grok
        self.assertTrue(self.wait(press, 8))

    def test_outside_tmux_the_helper_is_unchanged(self):
        env = dict(os.environ, PATH=f"{self.tmp / 'stubs'}:{BIN}:{os.environ.get('PATH', '')}",
                   XDG_CONFIG_HOME=str(self.tmp / "cfg"))
        env.pop("TMUX_PANE", None)
        env.pop("TMUX", None)
        r = subprocess.run([sys.executable, str(BIN / "xask"), "hello"], capture_output=True, text=True, env=env,
                           stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(r.stdout.strip(), "STUB-GROK-ANSWER")


if __name__ == "__main__":
    unittest.main()
