# trio

Run Claude Code, Grok Build and Gemini CLI (plus an optional local Ollama model) side by side in one
terminal, and hand them a task with one command.

```
trio                         # the repo you are in, else the folder you used last time
trio my-repo                 # a folder of that name under ~/Documents/GitHub, ~/code, ~/src, ~/Developer
                             # -> one tmux window: Claude | Grok / Gemini / local model | TEAM strip
team "why does the sync job retry forever?"
team "add a --json flag to the export command"
git diff main... | team "review this"
```

## What you get

| Command | What it does |
|---|---|
| `trio [-w] [--fresh] [dir]` | Opens (or re-attaches to) a tmux session for `dir` with a pane per agent and a command strip. `-w` starts Grok and Gemini in their own git worktrees so two agents never edit the same checkout. |
| `team "task"` | A router picks the kind of task, a lead and a reviewer. The lead does the work headlessly, a reviewer from a different model family checks it, the lead revises once if needed, and the result is printed. |
| `gask "question" [< file]` | One-shot, read-only answer from Gemini. |
| `xask "question" [< file]` | One-shot, read-only answer from Grok. |

### How `team` routes

| Task | Lead | Checked by |
|---|---|---|
| Draft text from supplied material | local model (free) | none |
| Quick question | Gemini | none |
| Repo or web research | Gemini | Grok |
| Code or diff review | Grok | Gemini |
| Build or fix | Grok | Gemini |
| Auth, billing, access policies, security, migrations | Claude | Grok |

`team -n "task"` shows the routing and runs nothing. `--lead`, `--reviewer`, `--kind`, `--no-review`
and `--rounds` override it. Every run is logged under `~/.team/runs/`.

### Safety

- A build never touches your checkout: it is made in a new git worktree on a `team/<time>-<slug>`
  branch. `team` prints the commands to merge or discard it. Nothing is pushed, merged or deployed.
- Every agent gets the same standing rules: stay in the working folder; never push, merge, deploy,
  change a database, send messages or spend money; list such steps for the owner instead.
- Read-only steps run in each CLI's plan mode. Build steps run in the CLI's `auto` permission mode,
  so the agent can edit files and run commands inside the worktree: read `bin/team` before trusting
  it with a repo you care about.
- Prompts travel by stdin or a 0600 temp file, never on the command line.
- Grok, Gemini and Claude are cloud services. Do not pipe secrets, credentials, health data or
  customer data into `team`, `gask` or `xask`.

## Install

Needs macOS or Linux, `zsh`, `python3`, [tmux](https://github.com/tmux/tmux), and whichever of the
`claude`, `grok` and `gemini` CLIs you use, each already logged in. Missing ones are skipped.

```
git clone https://github.com/Kolltiech/trio && cd trio && ./install.sh
```

Optional environment:

| Variable | Default | Meaning |
|---|---|---|
| `TEAM_OWNER` | `the owner` | Your name, used in the rules given to agents ("Needs <name>") |
| `TEAM_CLAUDE_MODEL` | `sonnet` | Model alias for Claude steps |
| `TEAM_LOCAL_URL` | `http://127.0.0.1:11434` | Ollama endpoint for the free "kai" drafter |
| `TEAM_LOCAL_MODEL` | `qwen2.5-coder` | Ollama model for it |
| `TRIO_LOCAL_CMD` | `kai`, else `ollama run …` | Command for the fourth pane |
| `TRIO_REPOS` | `~/Documents/GitHub:~/code:~/src:~/Developer` | Where `trio <name>` looks for a folder |
| `TRIO_ON_START` | unset | Command run once in a background `auto` window when a session is created (start tunnels, warm a model, kick off a job) |
| `GASK_MODEL`, `XASK_MODEL` | CLI default | Model for `gask` / `xask` |

## Keys inside trio (tmux defaults)

`Ctrl-b` then an arrow moves between panes, `Ctrl-b z` zooms one pane, `Ctrl-b d` detaches and
leaves the agents running. Mouse click and scroll work.

## Status

Small personal tooling, shared as-is. The CLIs it drives change their flags often; if a step fails,
check `claude --help`, `grok --help` and `gemini --help` against the commands in `bin/team`.

MIT licence.
