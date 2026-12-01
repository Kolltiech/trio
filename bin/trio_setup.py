"""trio setup [--yes]     detect your CLIs and local models, ask up to 4 short questions, write the config
trio doctor            the same detection, read-only (also: trio setup --check)

  --yes     take every default, ask nothing (does not turn on background training)
  --train   agree to background training (sends short excerpts of tracked files to your cloud CLIs)
  --no-status  do not touch the agents' status-row settings
  --check   change nothing; exit 0 if at least one cloud CLI (claude, grok, gemini, codex) and tmux are usable (on native Windows: Windows Terminal, `wt`)

Config: ${XDG_CONFIG_HOME:-~/.config}/trio/config, plain KEY=value lines. An environment variable of
the same name always wins over the file. Re-running keeps your existing values as the defaults and
shows every change before it writes.
"""
import difflib
import os
import subprocess
import sys
from pathlib import Path

import trio_common as tc
import trio_status

STD_REPO_DIRS = ("~/Documents/GitHub", "~/code", "~/src", "~/Developer")

MCP_HELP = """To let your other agents call trio as tools (MCP server `trio-mcp`):
  Claude Code   claude mcp add --scope user trio -- trio-mcp
  Gemini CLI    gemini mcp add --scope user trio trio-mcp
  Cursor        add to ~/.cursor/mcp.json:  {"mcpServers": {"trio": {"command": "trio-mcp"}}}
  Codex         codex mcp add trio -- trio-mcp
  Grok          grok mcp add trio trio-mcp"""


def existing_train_value():
    return tc.load_config().get("TRIO_TRAIN")


def report(d, out=sys.stdout):
    t, models = d["tools"], d["models"]
    ok_cloud = [c for c in tc.CLOUD_CLIS if t[c]]
    for c in tc.CLOUD_CLIS:
        print(f"  {'ok     ' if t[c] else 'missing'}  {c:<7} {t[c] or tc.install_hint(c)}", file=out)
    if tc.is_windows():
        print(f"  {'ok     ' if t['wt'] else 'missing'}  wt      {t['wt'] or tc.install_hint('wt')}", file=out)
    else:
        print(f"  {'ok     ' if t['tmux'] else 'missing'}  tmux    {t['tmux'] or tc.install_hint('tmux')}", file=out)
    print(f"  {'ok     ' if t['git'] else 'missing'}  git     {t['git'] or tc.install_hint('git')}", file=out)
    tt = existing_train_value()
    if tt not in (None, "0", "1"):
        print(f"  warning: TRIO_TRAIN={tt} in the config is ignored; use 1 (agree) or 0", file=out)
    for cli, (state, detail) in trio_status.report_all().items():
        if state != "not installed":
            label = {"on": "on", "off": "off", "left alone": "own setting"}.get(state, state)
            print(f"  status row  {cli:<7} {label}{' (' + detail + ')' if detail else ''}", file=out)
    if models is None:
        why = "ollama is installed but not answering (start it)" if t["ollama"] else tc.install_hint("ollama")
        print(f"  optional local model: none reachable at {tc.local_url()}; {why}", file=out)
    else:
        print(f"  ok       local model endpoint {tc.local_url()}: {', '.join(models) or '(no models pulled)'}", file=out)
    return ok_cloud


def is_ok(d):
    host = d["tools"]["wt"] if tc.is_windows() else d["tools"]["tmux"]      # the program that holds the panes
    return any(d["tools"][c] for c in tc.CLOUD_CLIS) and bool(host)


def ask(question, default, interactive):
    if not interactive:
        return default
    try:
        ans = input(f"{question} [{default}] ").strip()
    except EOFError:
        return default
    return ans or default


def render(values, extra):
    lines = ["# trio config: plain KEY=value lines, never executed. An environment variable of the same",
             "# name always wins. Edit freely or re-run `trio setup`.", ""]
    for key, desc in tc.CONFIG_KEYS:
        if key in values:
            lines += [f"# {desc}", f"{key}={values[key]}"]
    for key in sorted(extra):
        lines.append(f"{key}={extra[key]}")
    return "\n".join(lines) + "\n"


def git_user_name():
    try:
        r = subprocess.run(tc.git_cmd() + ["config", "user.name"], capture_output=True, text=True, timeout=5,
                           stdin=subprocess.DEVNULL)
        return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "-h" in argv or "--help" in argv:
        print(__doc__)
        return 0
    check = "--check" in argv
    yes = "--yes" in argv or "-y" in argv
    cfg_path = tc.config_file()
    existing = tc.load_config()
    for k, v in existing.items():       # existing config can point detection at a non-default endpoint
        os.environ.setdefault(k, v)
    d = tc.detect()
    print("trio doctor" if check else "trio setup")
    ok_cloud = report(d)
    if check:
        good = is_ok(d)
        host = "Windows Terminal (wt)" if tc.is_windows() else "tmux"
        print(f"\nok: at least one cloud CLI and {host} are usable" if good else
              f"\nnot ready: need at least one of claude/grok/gemini/codex plus {host}")
        return 0 if good else 1

    interactive = not yes and sys.stdin is not None and tc.isatty(0)
    new = dict(existing)
    new_default = lambda k, v: new.setdefault(k, v)   # keep what the user has, else fill the default

    owner_default = existing.get("TEAM_OWNER") or git_user_name() or "the owner"
    new["TEAM_OWNER"] = ask("1/4  Your name (agents are told what needs you)", owner_default, interactive)

    models = d["models"]
    if models:
        cur = existing.get("TEAM_LOCAL_MODEL")
        model_default = cur if cur else models[0]
        print(f"     local models found: {', '.join(models)}")
        new["TEAM_LOCAL_MODEL"] = ask("2/4  Local model for lask, drafts and training", model_default, interactive)
        new_default("TEAM_LOCAL_URL", tc.local_url())
    elif "TEAM_LOCAL_MODEL" in existing:
        pass
    else:
        print("2/4  No local model found (optional). Install Ollama and `ollama pull` a model, then re-run.")

    teachers_default = existing.get("TRIO_TEACHERS") or ",".join(c for c in tc.TEACHER_ORDER if d["tools"][c])
    if teachers_default:
        new_default("TRIO_TEACHERS", teachers_default)
    if models or "TEAM_LOCAL_MODEL" in existing:
        if "--train" in argv:
            print("     " + tc.TRAIN_NOTICE.format(teachers=teachers_default or "your cloud CLIs"))
            new["TRIO_TRAIN"] = "1"
        elif interactive:
            print("     " + tc.TRAIN_NOTICE.format(teachers=teachers_default or "your cloud CLIs"))
            ans = ask("3/4  Let trio train the local model in the background when a session starts?",
                      "y" if existing.get("TRIO_TRAIN") == "1" else "n", True)
            new["TRIO_TRAIN"] = "1" if ans.lower().startswith("y") else "0"
        elif existing.get("TRIO_TRAIN") != "1":
            print("3/4  Background training stays OFF: it sends short excerpts of a repo's tracked files to "
                  f"{teachers_default or 'your cloud CLIs'}. To agree to that, run `trio setup --train`.")
    status_default = "n" if tc.truthy_off(existing.get("TRIO_STATUS", "1")) else "y"
    status_on = False
    if "--no-status" in argv:
        pass
    elif interactive or yes:
        ans = ask("4/4  Show context % and tokens in each agent's status row? (edits each agent's own settings, "
                  "with a backup)", status_default, interactive)
        status_on = not ans.lower().startswith("n")
        new["TRIO_STATUS"] = "1" if status_on else "0"
    else:
        print("4/4  Status rows not changed (no terminal). To add them: trio setup --yes")
    new_default("TRIO_TRAIN_EVERY_HOURS", "20")
    new_default("TEAM_CLAUDE_MODEL", "sonnet")

    keys = {k for k, _ in tc.CONFIG_KEYS}
    text = render({k: v for k, v in new.items() if k in keys},
                  {k: v for k, v in new.items() if k not in keys})
    old_text = tc.read_text(cfg_path) if cfg_path.exists() else ""
    if text == old_text or (existing and new == existing):
        print(f"\nconfig unchanged: {cfg_path}")
    else:
        print(f"\nchange to {cfg_path}:")
        if old_text:
            for line in difflib.unified_diff(old_text.splitlines(), text.splitlines(), "current", "new", lineterm="", n=0):
                print("  " + line)
        else:
            for line in text.splitlines():
                print("  + " + line)
        write = True
        if interactive and old_text:
            write = ask("Write it? (y/n)", "y", True).lower().startswith("y")
        if write:
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            tc.write_text(cfg_path, text)
            print(f"saved {cfg_path}")
        else:
            print("not saved")
    if status_on:
        print("\nstatus rows (context %, tokens, when to compact):")
        for cli, (state, detail) in trio_status.apply_all().items():
            if state == "not installed":
                continue
            print(f"  {cli:<7} {state}{' - ' + detail if detail else ''}")
    print("\nNext:  trio   (opens your agents in this repo)    trio doctor   (check again)\n")
    print(MCP_HELP)
    if not ok_cloud:
        print("\nNote: no cloud CLI found yet. Install at least one of claude, grok, gemini, codex and log in.")
    return 0
