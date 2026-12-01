"""Turn on a context-% / tokens status row in each installed agent CLI (used by `trio setup`, reported by
`trio doctor`). Every edit merges into the CLI's own config (never replaces the file), writes a timestamped
backup beside it first, is idempotent, and never overrides a status line the user already configured.

Config locations are overridable (tests use fixtures): TRIO_CLAUDE_SETTINGS, TRIO_GROK_CONFIG,
TRIO_CODEX_CONFIG, TRIO_GEMINI_SETTINGS.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import trio_common as tc

try:
    import tomllib
except ImportError:          # Python < 3.11: no TOML parser, so TOML configs (grok, codex) are reported but never edited
    tomllib = None

CODEX_ITEMS = ["model-with-reasoning", "context-used", "used-tokens", "five-hour-limit", "weekly-limit",
               "git-branch", "current-dir"]
GEMINI_ITEMS = ["workspace", "git-branch", "model-name", "context-used", "token-count", "quota"]
CLIS = ("claude", "grok", "codex", "gemini")


ENV_KEYS = {"claude": "TRIO_CLAUDE_SETTINGS", "grok": "TRIO_GROK_CONFIG", "codex": "TRIO_CODEX_CONFIG",
            "gemini": "TRIO_GEMINI_SETTINGS"}
# On native Windows the status row command of Claude Code and Grok would be run by a shell we cannot check
# (and by a program that is not a script it can start), and Grok's config location there is not documented:
# those two are reported as not supported there rather than written to a guessed place. Codex and Gemini keep a
# plain list of items in their own config file (same place on Windows), no command involved. A config path
# given in the environment (the TRIO_*_SETTINGS variables above) is always honoured.
WINDOWS_UNSUPPORTED = ("claude", "grok")


def windows_unsupported(cli):
    return tc.is_windows() and cli in WINDOWS_UNSUPPORTED and not os.environ.get(ENV_KEYS[cli])


def config_path(cli):
    env_key = ENV_KEYS[cli]
    if os.environ.get(env_key):
        return Path(os.environ[env_key])
    home = tc.home_dir()
    return {"claude": home / ".claude" / "settings.json", "grok": home / ".grok" / "config.toml",
            "codex": home / ".codex" / "config.toml", "gemini": home / ".gemini" / "settings.json"}[cli]


def statusline_command():
    here = Path(__file__).resolve().parent / "trio-statusline"
    if tc.is_windows():                       # a program Windows can start: the launcher next to the script (.exe, else .cmd)
        for ext in (".exe", ".cmd"):
            shim = here.with_name("trio-statusline" + ext)
            if shim.exists():
                return str(shim)
        return str(here.with_name("trio-statusline.exe"))
    return str(here) if here.exists() else (tc.which("trio-statusline") or "trio-statusline")


def backup(path):
    if not path.exists():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = path.with_name(f"{path.name}.trio-bak-{stamp}")
    n = 1
    while dest.exists():
        dest = path.with_name(f"{path.name}.trio-bak-{stamp}-{n}")
        n += 1
    shutil.copy2(path, dest)
    return dest


# ---------- JSON (claude, gemini) -----------------------------------------------------------------

def _load_json(path):
    if not path.exists() or not tc.read_text(path).strip():
        return {}, None
    try:
        data = json.loads(tc.read_text(path))
    except ValueError:
        return None, "is not plain JSON"
    return (data, None) if isinstance(data, dict) else (None, "is not a JSON object")


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".trio-tmp")
    tc.write_text(tmp, json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


def _claude(path, cmd, apply):
    data, err = _load_json(path)
    if data is None:
        return "left alone", f"{path.name} {err}"
    cur = data.get("statusLine")
    if cur is not None:
        ours = isinstance(cur, dict) and "trio-statusline" in str(cur.get("command", ""))
        return ("on", "trio-statusline") if ours else ("left alone", "already set, left alone")
    if not apply:
        return "off", ""
    backup(path)
    data["statusLine"] = {"type": "command", "command": subprocess.list2cmdline([cmd]) if tc.is_windows() else shlex.quote(cmd)}
    _write_json(path, data)
    return "enabled", str(path)


def _gemini(path, cmd, apply):
    data, err = _load_json(path)
    if data is None:
        return "left alone", f"{path.name} {err}"
    ui = data.get("ui")
    footer = ui.get("footer") if isinstance(ui, dict) else None
    if isinstance(footer, dict) and footer.get("items") is not None:
        return ("on", "trio items") if footer.get("items") == GEMINI_ITEMS else ("left alone", "already set, left alone")
    if (ui is not None and not isinstance(ui, dict)) or (isinstance(ui, dict) and footer is not None
                                                          and not isinstance(footer, dict)):
        return "left alone", "ui settings have an unexpected shape"
    if not apply:
        return "off", ""
    backup(path)
    ui = data.setdefault("ui", {})
    footer = ui.setdefault("footer", {})
    footer["items"] = list(GEMINI_ITEMS)
    footer["hideContextPercentage"] = False
    _write_json(path, data)
    return "enabled", str(path)


# ---------- TOML (grok, codex): text-level edits, re-parsed afterwards ----------------------------

def _parse_toml(text):
    if tomllib is None:
        return {}
    return tomllib.loads(text)


def _toml_edit(path, apply, find_existing, make_new):
    text = path.read_bytes().decode("utf-8-sig") if path.exists() else ""
    crlf = "\r\n" in text
    text = text.replace("\r\n", "\n")
    try:
        parsed = _parse_toml(text)
    except Exception:
        return "left alone", f"{path.name} does not parse as TOML"
    state = find_existing(parsed, text)
    if state is not None:
        return state
    if not apply:
        return "off", ""
    if tomllib is None:      # an edit that cannot be re-parsed cannot be checked or rolled back: do not make it
        return "left alone", "needs Python 3.11+ to edit this file safely"
    new_text, check = make_new(parsed, text)
    if new_text is None:
        return "left alone", "could not edit safely (unusual layout)"
    bak = backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((new_text.replace("\n", "\r\n") if crlf else new_text).encode())
    try:
        ok = check(_parse_toml(new_text))
    except Exception:
        ok = False
    if not ok:
        if bak:
            shutil.copy2(bak, path)
            bak.unlink()                                 # nothing changed, so no stray backup
        else:
            path.unlink()
        return "left alone", "edit did not re-parse; restored your file"
    return "enabled", str(path)


def _grok(path, cmd, apply):
    def existing(parsed, text):
        sl = (parsed.get("ui") or {}).get("status_line") if isinstance(parsed.get("ui"), dict) else None
        if sl is None and not re.search(r"^\s*\[ui\.status_line\]", text, re.M):
            return None
        ours = "trio-statusline" in str(sl.get("command", "")) if isinstance(sl, dict) else "trio-statusline" in text
        return ("on", "trio-statusline") if ours else ("left alone", "already set, left alone")

    def make(parsed, text):
        add = f'[ui.status_line]\ntype = "command"\ncommand = {json.dumps(cmd)}\n'
        new = text + ("" if not text or text.endswith("\n") else "\n") + ("\n" if text.strip() else "") + add
        return new, lambda p: p.get("ui", {}).get("status_line", {}).get("command") == cmd
    return _toml_edit(path, apply, existing, make)


def _codex(path, cmd, apply):
    items = "[" + ", ".join(json.dumps(i) for i in CODEX_ITEMS) + "]"

    def existing(parsed, text):
        tui = parsed.get("tui")
        if isinstance(tui, dict) and "status_line" in tui:
            return ("on", "trio items") if tui["status_line"] == CODEX_ITEMS else ("left alone", "already set, left alone")
        if tomllib is None and re.search(r"^\s*status_line\s*=", text, re.M):
            return ("on", "trio items") if f"status_line = {items}" in text else ("left alone", "already set, left alone")
        return None

    def make(parsed, text):
        check = lambda p: p.get("tui", {}).get("status_line") == CODEX_ITEMS
        m = re.search(r"^\[tui\][ \t]*(?:#.*)?$", text, re.M)
        if m:                                           # a [tui] table exists: add the key inside it
            end = m.end()
            return text[:end] + f"\nstatus_line = {items}" + text[end:], check
        if isinstance(parsed.get("tui"), dict) and not any(
                re.match(r"^\s*\[tui\.", ln) for ln in text.splitlines()):
            return None, check                           # tui defined as an inline table: do not guess
        add = f"[tui]\nstatus_line = {items}\n"
        return text + ("" if not text or text.endswith("\n") else "\n") + ("\n" if text.strip() else "") + add, check
    return _toml_edit(path, apply, existing, make)


HANDLERS = {"claude": _claude, "grok": _grok, "codex": _codex, "gemini": _gemini}


def status_for(cli, apply=False):
    """-> (state, detail). state: on | off | enabled | left alone | not installed."""
    if tc.which(cli) is None:
        return "not installed", ""
    if windows_unsupported(cli):
        return "not supported", "on Windows"
    try:
        # a symlinked config (stow, chezmoi, dotfiles repo) is edited where it really lives, never replaced
        return HANDLERS[cli](Path(os.path.realpath(config_path(cli))), statusline_command(), apply)
    except OSError as e:
        return "left alone", f"could not write: {e}"


def apply_all():
    return {cli: status_for(cli, apply=True) for cli in CLIS}


def report_all():
    return {cli: status_for(cli, apply=False) for cli in CLIS}
