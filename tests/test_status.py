import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from helpers import IsolatedCase, BIN, FakeOllama

import trio_common as tc
import trio_status as ts

try:
    import tomllib
except ImportError:      # Python < 3.11: the edits are still made; tests that re-parse the TOML are skipped
    tomllib = None
needs_toml = unittest.skipUnless(tomllib, "needs tomllib (Python 3.11+)")


def statusline(payload, env=None, raw=None):
    e = {k: v for k, v in os.environ.items() if k not in ("NO_COLOR", "TRIO_STATUS_WARN", "TRIO_STATUS_CRIT")}
    e.update(env or {})
    r = subprocess.run([sys.executable, str(BIN / "trio-statusline")], input=raw if raw is not None else json.dumps(payload),
                       capture_output=True, text=True, env=e, timeout=20)
    assert r.returncode == 0, r.stderr
    return r.stdout


FULL = {"context_window": {"context_window_size": 200000, "used_percentage": 42, "context_tokens": 84000},
        "model": {"display_name": "Sonnet"}, "workspace": {"current_dir": "/x/my-repo", "branch": "main"},
        "cost": {"total_cost_usd": 0.314}, "rate_limits": {"five_hour": {"used_percentage": 12}, "seven_day": {"used_percentage": 40}}}


class StatuslineTests(unittest.TestCase):
    def test_full_payload_plain(self):
        out = statusline(FULL, {"NO_COLOR": "1"})
        self.assertEqual(out, "Ctx:42% 84k/200k | Sonnet | my-repo | $0.31 | 5h:12% 7d:40% | main")

    def test_missing_fields_are_left_out(self):
        self.assertEqual(statusline({}, {"NO_COLOR": "1"}), "Ctx:?")
        out = statusline({"model": {"id": "m1"}}, {"NO_COLOR": "1"})
        self.assertEqual(out, "Ctx:? | m1")

    def test_junk_stdin_never_crashes(self):
        for raw in ("", "not json", "[1,2]", "null", '{"context_window": 5}', '{"context_window": {"used_percentage": "abc"}}'):
            out = statusline(None, {"NO_COLOR": "1"}, raw=raw)
            self.assertTrue(out.startswith("Ctx:?"), (raw, out))

    def test_percentage_derived_from_tokens(self):
        p = {"context_window": {"context_window_size": 100000, "total_input_tokens": 25000}}
        self.assertEqual(statusline(p, {"NO_COLOR": "1"}), "Ctx:25% 25k/100k")

    def test_thresholds_and_hints(self):
        def at(pct, env=None):
            return statusline({"context_window": {"context_window_size": 1000000, "used_percentage": pct}}, dict({"NO_COLOR": "1"}, **(env or {})))
        self.assertNotIn("compact", at(49))
        self.assertIn("compact at next break", at(50))
        self.assertIn("compact at next break", at(79))
        self.assertIn("compact now", at(80))
        self.assertIn("compact now", at(30, {"TRIO_STATUS_CRIT": "25"}))
        self.assertNotIn("compact", at(70, {"TRIO_STATUS_WARN": "90", "TRIO_STATUS_CRIT": "95"}))
        self.assertIn("1M", at(10))

    def test_colour_codes_and_no_color(self):
        coloured = statusline({"context_window": {"used_percentage": 85}})
        self.assertIn("\033[31m", coloured)
        self.assertIn("\033[32m", statusline({"context_window": {"used_percentage": 10}}))
        self.assertIn("\033[33m", statusline({"context_window": {"used_percentage": 60}}))
        self.assertNotIn("\033", statusline({"context_window": {"used_percentage": 85}}, {"NO_COLOR": "1"}))


class StatusEditTests(IsolatedCase):
    stubs = ("claude", "grok", "codex", "gemini")

    def path(self, cli):
        return ts.config_path(cli)

    def baks(self, cli):
        p = self.path(cli)
        return sorted(p.parent.glob(p.name + ".trio-bak-*"))

    def test_paths_are_overridable_and_default_to_real_dirs_otherwise(self):
        self.assertEqual(self.path("claude"), self.agentcfg / "claude-settings.json")
        for k in ("TRIO_CLAUDE_SETTINGS", "TRIO_GROK_CONFIG", "TRIO_CODEX_CONFIG", "TRIO_GEMINI_SETTINGS"):
            del os.environ[k]
        self.assertEqual(ts.config_path("claude"), Path.home() / ".claude" / "settings.json")
        self.assertEqual(ts.config_path("codex"), Path.home() / ".codex" / "config.toml")

    @needs_toml
    def test_all_four_enabled_on_empty_and_idempotent(self):
        res = ts.apply_all()
        self.assertEqual({c: s for c, (s, _) in res.items()}, dict.fromkeys(ts.CLIS, "enabled"))
        cmd = ts.statusline_command()
        self.assertEqual(json.loads(self.path("claude").read_text())["statusLine"], {"type": "command", "command": cmd})
        g = tomllib.loads(self.path("grok").read_text())
        self.assertEqual(g["ui"]["status_line"], {"type": "command", "command": cmd})
        self.assertEqual(tomllib.loads(self.path("codex").read_text())["tui"]["status_line"], ts.CODEX_ITEMS)
        gem = json.loads(self.path("gemini").read_text())["ui"]["footer"]
        self.assertEqual(gem, {"items": ts.GEMINI_ITEMS, "hideContextPercentage": False})
        before = {c: self.path(c).read_text() for c in ts.CLIS}
        res = ts.apply_all()
        self.assertEqual({c: s for c, (s, _) in res.items()}, dict.fromkeys(ts.CLIS, "on"))
        self.assertEqual(before, {c: self.path(c).read_text() for c in ts.CLIS})
        self.assertEqual([self.baks(c) for c in ts.CLIS], [[]] * 4)       # nothing existed to back up, nothing rewritten

    @needs_toml
    def test_merge_keeps_everything_else_and_writes_backup(self):
        self.path("claude").write_text('{"theme": "dark", "permissions": {"allow": ["Bash(ls)"]}}')
        self.path("gemini").write_text('{"general": {"vimMode": true}, "ui": {"theme": "x"}}')
        self.path("grok").write_text('[model]\nname = "g"\n\n[ui]\ntheme = "dark"\n')
        self.path("codex").write_text('model = "gpt"\n\n[projects."/a"]\ntrust = "trusted"\n')
        originals = {c: self.path(c).read_text() for c in ts.CLIS}
        ts.apply_all()
        c = json.loads(self.path("claude").read_text())
        self.assertEqual((c["theme"], c["permissions"]["allow"]), ("dark", ["Bash(ls)"]))
        g = json.loads(self.path("gemini").read_text())
        self.assertTrue(g["general"]["vimMode"] and g["ui"]["theme"] == "x" and g["ui"]["footer"]["items"])
        gk = tomllib.loads(self.path("grok").read_text())
        self.assertEqual((gk["model"]["name"], gk["ui"]["theme"]), ("g", "dark"))
        self.assertIn("command", gk["ui"]["status_line"])
        cx = tomllib.loads(self.path("codex").read_text())
        self.assertEqual((cx["model"], cx["projects"]["/a"]["trust"]), ("gpt", "trusted"))
        for cli in ts.CLIS:
            baks = self.baks(cli)
            self.assertEqual(len(baks), 1, cli)
            self.assertEqual(baks[0].read_text(), originals[cli])

    def test_existing_status_lines_are_left_alone(self):
        self.path("claude").write_text('{"statusLine": {"type": "command", "command": "my-own"}}')
        self.path("gemini").write_text('{"ui": {"footer": {"items": ["workspace"]}}}')
        self.path("grok").write_text('[ui.status_line]\ntype = "command"\ncommand = "mine"\n')
        self.path("codex").write_text('[tui]\nstatus_line = ["current-dir"]\n')
        before = {c: self.path(c).read_text() for c in ts.CLIS}
        res = ts.apply_all()
        for cli in ts.CLIS:
            self.assertEqual(res[cli][0], "left alone", cli)
            self.assertIn("already set", res[cli][1])
            self.assertEqual(self.path(cli).read_text(), before[cli])
            self.assertEqual(self.baks(cli), [])

    @needs_toml
    def test_codex_tui_table_gets_key_inside_only_when_absent(self):
        self.path("codex").write_text('[tui]\ntheme = "dark"\n\n[other]\nx = 1\n')
        self.assertEqual(ts.status_for("codex", apply=True)[0], "enabled")
        t = tomllib.loads(self.path("codex").read_text())
        self.assertEqual((t["tui"]["theme"], t["tui"]["status_line"], t["other"]["x"]), ("dark", ts.CODEX_ITEMS, 1))

    @needs_toml
    def test_inline_tui_table_is_not_guessed(self):
        self.path("codex").write_text('tui = { theme = "dark" }\n')
        before = self.path("codex").read_text()
        state, detail = ts.status_for("codex", apply=True)
        self.assertEqual(state, "left alone")
        self.assertEqual(self.path("codex").read_text(), before)

    @needs_toml
    def test_unparsable_files_are_left_alone(self):
        self.path("claude").write_text("{ // comment\n}")
        self.path("grok").write_text("this = = not toml")
        self.path("codex").write_text("[tui\n")
        self.path("gemini").write_text("[1, 2]")
        before = {c: self.path(c).read_text() for c in ts.CLIS}
        res = ts.apply_all()
        for cli in ts.CLIS:
            self.assertEqual(res[cli][0], "left alone", cli)
            self.assertEqual(self.path(cli).read_text(), before[cli])

    @needs_toml
    def test_broken_edit_is_rolled_back(self):
        self.path("grok").write_text('[ui]\ntheme = "dark"\n')
        original = self.path("grok").read_text()
        real = ts._grok
        # an edit that produces TOML which does not contain the expected key must be undone
        def bad_make(parsed, text):
            return text + "\n[ui.status_line\nbroken", lambda p: False
        orig = ts._toml_edit
        state = ts._toml_edit(self.path("grok"), True, lambda p, t: None, bad_make)
        self.assertEqual(state[0], "left alone")
        self.assertIn("restored", state[1])
        self.assertEqual(self.path("grok").read_text(), original)

    def test_without_a_toml_parser_toml_configs_are_reported_but_never_edited(self):
        # Python 3.9 / 3.10 have no tomllib: an edit could not be re-parsed or rolled back, so none is made
        self.path("codex").write_text('model = "x"\n')
        before = {c: (self.path(c).read_bytes() if self.path(c).exists() else None) for c in ("grok", "codex")}
        saved, ts.tomllib = ts.tomllib, None
        try:
            res = ts.apply_all()
            self.assertEqual(res["grok"][0], "left alone")
            self.assertEqual(res["codex"][0], "left alone")
            self.assertIn("3.11", res["codex"][1])
            self.assertEqual(res["claude"][0], "enabled")       # JSON configs do not need it
            self.assertEqual(res["gemini"][0], "enabled")
            after = {c: (self.path(c).read_bytes() if self.path(c).exists() else None) for c in ("grok", "codex")}
            self.assertEqual(before, after)
            self.assertEqual(list(self.path("codex").parent.glob("*trio-bak*")), [])
            # a status_line trio wrote earlier (on a newer Python) is still recognised as ours
            items = "[" + ", ".join(json.dumps(i) for i in ts.CODEX_ITEMS) + "]"
            self.path("codex").write_text(f"[tui]\nstatus_line = {items}\n")
            self.assertEqual(ts.status_for("codex")[0], "on")
        finally:
            ts.tomllib = saved

    def test_not_installed_cli_is_skipped(self):
        (self.stubdir / "codex").unlink()
        self.assertEqual(ts.status_for("codex", apply=True)[0], "not installed")
        self.assertFalse(self.path("codex").exists())


class StatusHardeningTests(IsolatedCase):
    stubs = ("claude", "grok", "codex", "gemini")

    @needs_toml
    def test_symlinked_config_is_edited_in_place_not_replaced(self):
        real = self.tmp / "dotfiles"
        real.mkdir()
        (real / "claude.json").write_text('{"model": "opus"}')
        link = self.agentcfg / "claude-settings.json"
        link.symlink_to(real / "claude.json")
        (real / "codex.toml").write_text('model = "x"\n')
        os.symlink(real / "codex.toml", self.agentcfg / "codex-config.toml")
        ts.apply_all()
        self.assertTrue(link.is_symlink())
        self.assertTrue((self.agentcfg / "codex-config.toml").is_symlink())
        self.assertIn("statusLine", json.loads((real / "claude.json").read_text()))
        self.assertEqual(json.loads((real / "claude.json").read_text())["model"], "opus")
        self.assertIn("status_line", (real / "codex.toml").read_text())

    def test_command_path_with_spaces_is_quoted_for_claude(self):
        ts.status_for("claude", apply=True)
        cmd = json.loads(ts.config_path("claude").read_text())["statusLine"]["command"]
        import shlex
        self.assertEqual(len(shlex.split(cmd)), 1)

    @needs_toml
    def test_crlf_toml_keeps_its_line_endings(self):
        ts.config_path("codex").write_bytes(b'model = "x"\r\n[tui]\r\ntheme = "d"\r\n')
        self.assertEqual(ts.status_for("codex", apply=True)[0], "enabled")
        raw = ts.config_path("codex").read_bytes()
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertEqual(tomllib.loads(raw.decode())["tui"]["status_line"], ts.CODEX_ITEMS)

    @needs_toml
    def test_failed_toml_edit_leaves_no_stray_backup(self):
        ts.config_path("grok").write_text("ui = { theme = 'x' }\n")
        for _ in range(3):
            self.assertEqual(ts.status_for("grok", apply=True)[0], "left alone")
        self.assertEqual(list(self.agentcfg.glob("grok-config.toml.trio-bak-*")), [])
        self.assertEqual(ts.config_path("grok").read_text(), "ui = { theme = 'x' }\n")

    def test_statusline_survives_inf_and_nan(self):
        for raw in ('{"context_window":{"context_window_size":1e999,"context_tokens":5}}',
                    '{"context_window":{"used_percentage":NaN}}'):
            out = statusline(None, {"NO_COLOR": "1"}, raw=raw)
            self.assertTrue(out.startswith("Ctx:"), out)
            self.assertNotIn("nan", out.lower())


class SetupStatusTests(IsolatedCase):
    stubs = ("claude", "grok", "codex", "gemini")

    @needs_toml
    def test_setup_yes_enables_and_doctor_reports(self):
        r = self.run_script("trio-setup", "--yes", stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("status rows", r.stdout)
        self.assertIn("TRIO_STATUS=1", (self.cfg / "trio" / "config").read_text())
        for c in ("claude-settings.json", "grok-config.toml", "codex-config.toml", "gemini-settings.json"):
            self.assertTrue((self.agentcfg / c).exists(), c)
        r = self.run_script("trio-setup", "--check", stdin="")
        for cli in ts.CLIS:
            self.assertRegex(r.stdout, rf"status row\s+{cli}\s+on")

    def test_no_status_flag_touches_nothing(self):
        r = self.run_script("trio-setup", "--yes", "--no-status", stdin="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(list(self.agentcfg.iterdir()), [])

    def test_doctor_is_read_only_for_status(self):
        r = self.run_script("trio-setup", "--check", stdin="")
        self.assertEqual(list(self.agentcfg.iterdir()), [])
        self.assertRegex(r.stdout, r"status row\s+claude\s+off")

    def test_rerun_after_user_declined_keeps_declined(self):
        (self.cfg / "trio").mkdir()
        (self.cfg / "trio" / "config").write_text("TRIO_STATUS=0\n")
        # --yes keeps existing values, but the question itself is the user's choice: default follows the file
        r = self.run_script("trio-setup", "--yes", stdin="")
        self.assertEqual(r.returncode, 0)
        self.assertEqual(list(self.agentcfg.iterdir()), [])


class LaskContextTests(IsolatedCase):
    def test_context_line_thresholds(self):
        self.assertEqual(tc.context_line(1000, 10000), "ctx ~10% 1k/10k")
        self.assertIn("compact at next break", tc.context_line(5000, 10000))
        self.assertIn("compact now", tc.context_line(9000, 10000))
        self.assertGreater(tc.estimate_tokens([{"content": "x" * 400}]), 100)

    def test_interactive_prints_estimate_after_answer(self):
        fake = FakeOllama(reply="an answer")
        self.addCleanup(fake.close)
        os.environ["TEAM_LOCAL_URL"] = fake.url
        r = self.run_script("lask", "-i", stdin="hello\n/exit\n", cwd=self.git_repo())
        self.assertIn("an answer", r.stdout)
        self.assertRegex(r.stdout, r"\[ctx ~\d+% [\d.]+k?/16\.4k")


if __name__ == "__main__":
    unittest.main()
