"""trio-layout: arrangement parsing and saving, plus a run against a private tmux server when tmux exists."""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin"


def load():
    loader = importlib.machinery.SourceFileLoader("trio_layout_script", str(BIN / "trio-layout"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


tl = load()
ALL = ["claude", "grok", "codex", "gemini", "local"]


class SpecTests(unittest.TestCase):
    def test_default_with_and_without_codex(self):
        self.assertEqual(tl.structure(tl.default_spec(ALL)), [["claude"], ["grok", "codex"], ["gemini", "local"]])
        self.assertEqual(tl.structure(tl.default_spec(["claude", "grok", "gemini", "local"])),
                         [["claude"], ["grok", "gemini", "local"]])
        self.assertEqual(tl.default_spec(ALL)["columns"][0]["width"], 50.0)
        self.assertEqual(tl.default_spec([])["columns"], [])

    def test_parse_columns_and_widths(self):
        spec = tl.parse_spec("codex=40 | claude grok | gemini local", ALL)
        self.assertEqual(tl.structure(spec), [["codex"], ["claude", "grok"], ["gemini", "local"]])
        self.assertAlmostEqual(spec["columns"][0]["width"], 40.0, places=1)
        self.assertAlmostEqual(sum(c["width"] for c in spec["columns"]), 100.0, places=1)
        for c in spec["columns"]:
            self.assertAlmostEqual(sum(p["height"] for p in c["panes"]), 100.0, places=1)

    def test_parse_accepts_kai_and_adds_unlisted_panes(self):
        spec = tl.parse_spec("claude | kai", ALL)
        self.assertEqual(tl.structure(spec), [["claude"], ["local", "grok", "codex", "gemini"]])

    def test_parse_rejects_bad_input(self):
        for bad in ("claude | bogus", "claude claude", "claude=200 | grok", "claude=x | grok", " | "):
            with self.assertRaises(ValueError, msg=bad):
                tl.parse_spec(bad, ALL)

    def test_reconcile_drops_absent_panes(self):
        saved = tl.parse_spec("codex | claude grok | gemini local", ALL)
        got = tl.reconcile(saved, ["claude", "grok", "gemini", "local"])
        self.assertEqual(tl.structure(got), [["claude", "grok"], ["gemini", "local"]])
        self.assertAlmostEqual(sum(c["width"] for c in got["columns"]), 100.0, places=1)

    def test_observed_reads_columns_and_refuses_other_shapes(self):
        win = {"width": 200, "height": 50, "zoomed": False}
        panes = [
            {"id": "%1", "role": "claude", "left": 0, "top": 1, "width": 99, "height": 39, "active": True},
            {"id": "%2", "role": "grok", "left": 100, "top": 1, "width": 100, "height": 19, "active": False},
            {"id": "%3", "role": "local", "left": 100, "top": 21, "width": 100, "height": 19, "active": False},
            {"id": "%4", "role": "team", "left": 0, "top": 41, "width": 200, "height": 9, "active": False},
        ]
        spec = tl.observed(panes, win)
        self.assertEqual(tl.structure(spec), [["claude"], ["grok", "local"]])
        self.assertEqual(spec["team"], 9)
        panes[2]["width"] = 60                      # no longer a clean column
        self.assertIsNone(tl.observed(panes, win))
        panes[2]["width"] = 100
        panes[3]["width"] = 100                     # team strip not full width
        self.assertIsNone(tl.observed(panes, win))
        panes[3]["width"] = 200
        panes[1]["role"] = ""                       # a pane trio does not know
        self.assertIsNone(tl.observed(panes, win))

    def test_close_enough_ignores_rounding_only(self):
        a = tl.default_spec(ALL)
        b = json.loads(json.dumps(a))
        b["columns"][0]["width"] += 1.0
        self.assertTrue(tl.close_enough(a, b))
        b["columns"][0]["width"] += 10.0
        self.assertFalse(tl.close_enough(a, b))
        c = json.loads(json.dumps(a))
        c["team"] = 14
        self.assertFalse(tl.close_enough(a, c))


@unittest.skipUnless(shutil.which("tmux"), "tmux is not installed")
class LiveTmuxTests(unittest.TestCase):
    """Runs against a private tmux server (its own socket), never the user's sessions."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="trio-layout-"))
        self.sock = f"trio-test-{os.getpid()}-{self.tmp.name[-6:]}"   # one server per test: an old tmux can still be shutting down
        self.tmux_cmd = ["tmux", "-L", self.sock, "-f", "/dev/null"]
        self.env = dict(os.environ, TRIO_TMUX=" ".join(self.tmux_cmd), XDG_CONFIG_HOME=str(self.tmp / "cfg"))
        self.env.pop("TMUX", None)
        a = self.t("new-session", "-d", "-s", "s", "-n", "agents", "-x", "120", "-y", "30", "-P", "-F", "#{pane_id}")
        team = self.t("split-window", "-t", a, "-v", "-f", "-l", "9", "-P", "-F", "#{pane_id}")
        g = self.t("split-window", "-t", a, "-h", "-P", "-F", "#{pane_id}")
        ge = self.t("split-window", "-t", g, "-h", "-P", "-F", "#{pane_id}")
        c = self.t("split-window", "-t", g, "-v", "-P", "-F", "#{pane_id}")
        k = self.t("split-window", "-t", ge, "-v", "-P", "-F", "#{pane_id}")
        for pane, role in ((a, "claude"), (team, "team"), (g, "grok"), (ge, "gemini"), (c, "codex"), (k, "local")):
            self.t("set-option", "-p", "-t", pane, "@role", role)

    def tearDown(self):
        subprocess.run(self.tmux_cmd + ["kill-server"], capture_output=True)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def t(self, *args):
        return subprocess.run(self.tmux_cmd + list(args), capture_output=True, text=True).stdout.strip()

    def run_layout(self, *args):
        return subprocess.run([sys.executable, str(BIN / "trio-layout"), "-t", "s", *args],
                              capture_output=True, text=True, env=self.env)

    def panes(self):
        out = self.t("list-panes", "-t", "=s:agents", "-F",
                     "#{@role} #{pane_left} #{pane_top} #{pane_width} #{pane_height}")
        return {l.split()[0]: tuple(int(x) for x in l.split()[1:]) for l in out.splitlines()}

    def test_apply_restores_proportions_after_the_window_grows(self):
        self.t("resize-window", "-t", "s", "-x", "271", "-y", "69")
        self.assertNotEqual(self.panes()["team"][3], 9)          # tmux's own scaling stretched the strip
        self.assertEqual(self.run_layout("apply").returncode, 0)
        p = self.panes()
        self.assertEqual(p["team"][3], 9)
        self.assertEqual(p["team"][2], 271)
        self.assertAlmostEqual(p["claude"][2], 135, delta=3)
        self.assertAlmostEqual(p["grok"][3], p["codex"][3], delta=2)
        self.assertAlmostEqual(p["gemini"][3], p["local"][3], delta=2)
        self.assertEqual(p["grok"][0], p["codex"][0])

    def test_custom_arrangement_swap_save_and_reset(self):
        self.t("resize-window", "-t", "s", "-x", "240", "-y", "60")
        r = self.run_layout("codex=40 | claude grok | gemini local")
        self.assertEqual(r.returncode, 0, r.stderr)
        p = self.panes()
        self.assertEqual(p["codex"][0], 0)
        self.assertAlmostEqual(p["codex"][2], 96, delta=3)
        self.assertEqual(p["claude"][0], p["grok"][0])
        self.assertLess(p["claude"][1], p["grok"][1])
        self.assertEqual(p["team"][3], 9)
        saved = json.loads((self.tmp / "cfg" / "trio" / "layout").read_text())
        self.assertEqual([[x["role"] for x in c["panes"]] for c in saved["columns"]],
                         [["codex"], ["claude", "grok"], ["gemini", "local"]])

        self.assertEqual(self.run_layout("swap", "claude", "local").returncode, 0)
        p = self.panes()
        self.assertEqual(p["local"][0], p["grok"][0])
        self.assertEqual(p["claude"][0], p["gemini"][0])

        team_id = self.t("list-panes", "-t", "=s:agents", "-f", "#{==:#{@role},team}", "-F", "#{pane_id}")
        self.t("resize-pane", "-t", team_id, "-y", "14")
        self.assertEqual(self.run_layout("save").returncode, 0)
        self.assertEqual(json.loads((self.tmp / "cfg" / "trio" / "layout").read_text())["team"], 14)

        self.t("resize-window", "-t", "s", "-x", "200", "-y", "50")      # a later resize keeps the saved shape
        self.run_layout("apply", "-q")
        p = self.panes()
        self.assertEqual(p["team"][3], 14)
        self.assertEqual(p["codex"][0], 0)

        self.assertEqual(self.run_layout("reset").returncode, 0)
        self.assertFalse((self.tmp / "cfg" / "trio" / "layout").exists())
        p = self.panes()
        self.assertEqual(p["claude"][0], 0)
        self.assertEqual(p["team"][3], 9)

    def test_resize_hook_saves_a_dragged_border(self):
        self.assertEqual(self.run_layout("apply").returncode, 0)        # installs the hooks
        team_id = self.t("list-panes", "-t", "=s:agents", "-f", "#{==:#{@role},team}", "-F", "#{pane_id}")
        time.sleep(1.7)                                                 # a person drags a moment after the command, not within it
        self.t("resize-pane", "-t", team_id, "-y", "12")
        path = self.tmp / "cfg" / "trio" / "layout"
        for _ in range(40):
            if path.exists():
                break
            time.sleep(0.1)
        self.assertTrue(path.exists(), "the after-resize-pane hook did not save")
        self.assertEqual(json.loads(path.read_text())["team"], 12)

    def test_terminal_resize_is_not_saved_as_a_moved_border(self):
        self.assertEqual(self.run_layout("apply").returncode, 0)        # installs the hooks
        path = self.tmp / "cfg" / "trio" / "layout"
        for size in (("271", "69"), ("271", "67"), ("200", "50"), ("271", "69")):
            self.t("resize-window", "-t", "s", "-x", size[0], "-y", size[1])
            for _ in range(40):
                if self.panes()["team"][3] == 9:
                    break
                time.sleep(0.1)
            time.sleep(0.5)
            self.assertEqual(self.panes()["team"][3], 9, f"strip not put back at {size}")
            self.assertFalse(path.exists(), f"a terminal resize to {size} was saved as an arrangement")

    def test_auto_save_ignores_the_echo_of_a_command(self):
        # a layout command moves panes, tmux reports that to the auto-save hook, and those background saves
        # used to land late: after `trio layout reset` they re-created the file reset had just removed
        f = self.tmp / "cfg" / "trio" / "layout"
        self.assertEqual(self.run_layout("apply", "-q").returncode, 0)
        first = self.t("list-panes", "-t", "=s:agents", "-F", "#{pane_id}").splitlines()[0]
        self.t("resize-pane", "-t", first, "-x", "30")
        self.assertEqual(self.run_layout("save", "--auto", "-q").returncode, 0)
        self.assertFalse(f.exists())                          # still inside the quiet moment
        self.t("set-option", "-t", "=s:", "@trio_quiet", "0")  # ...and once it has passed, a moved border is saved
        self.assertEqual(self.run_layout("save", "--auto", "-q").returncode, 0)
        self.assertTrue(f.exists())

    def test_team_strip_height_command(self):
        self.t("resize-window", "-t", "s", "-x", "200", "-y", "50")
        self.run_layout("apply")
        r = self.run_layout("team", "5")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.panes()["team"][3], 5)
        path = self.tmp / "cfg" / "trio" / "layout"
        self.assertEqual(json.loads(path.read_text())["team"], 5)
        self.run_layout("team", "bigger")
        self.assertEqual(self.panes()["team"][3], 8)
        self.run_layout("team", "smaller")
        self.run_layout("team", "smaller")
        self.assertEqual(self.panes()["team"][3], 3)                     # never below three rows
        self.assertEqual(self.run_layout("team", "nonsense").returncode, 2)
        self.assertEqual(self.panes()["team"][3], 3)

    def test_zoomed_window_is_left_alone(self):
        self.run_layout("apply")
        before = self.panes()
        self.t("resize-pane", "-Z", "-t", "=s:agents.0")
        self.assertEqual(self.run_layout("apply", "-q").returncode, 0)
        self.assertEqual(self.t("display-message", "-p", "-t", "=s:agents", "#{window_zoomed_flag}"), "1")
        self.t("resize-pane", "-Z", "-t", "=s:agents.0")
        self.assertEqual(self.panes(), before)

    def test_unknown_names_are_refused(self):
        self.assertEqual(self.run_layout("claude | bogus").returncode, 2)
        self.assertEqual(self.run_layout("swap", "claude", "nope").returncode, 2)


if __name__ == "__main__":
    unittest.main()
