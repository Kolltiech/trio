# trio

[![tests](https://github.com/Kolltiech/trio/actions/workflows/tests.yml/badge.svg)](https://github.com/Kolltiech/trio/actions/workflows/tests.yml)

Run Claude Code, Grok Build, Gemini CLI and Codex side by side in one terminal, hand them a task with one
command, let them call each other as MCP tools, and teach a free local model about your repo.

You bring the CLIs (already logged in to your own accounts). trio is glue: a tmux layout, a task
router, an MCP server and a small lesson memory for a local Ollama model. It has no servers, no
accounts and no dependencies beyond Python 3 and tmux.

![A trio session: Claude on the left, Grok, Codex, Gemini and the local model on the right, the TEAM strip at the bottom](docs/img/session.png)

*One trio session. The screenshots on this page come from a demo project; the agent panes show placeholder
text where each real CLI starts.*

## Quick start

```
curl -fsSL https://raw.githubusercontent.com/Kolltiech/trio/main/install.sh | sh
trio setup
trio
```

`trio setup` checks what you have, asks at most four short questions (Enter accepts each default)
and writes the settings file. Setup is optional: `trio` works with nothing configured.

### Sessions and projects

`trio` always starts a new session, right where you are, the way opening a new chat does. Inside a repo
that is the project's session; anywhere else it is a plain session with no project yet.

```sh
trio                 # a new session here
trio project         # inside a session: pick a project from a list, every agent moves there
trio project my-app  # ...or name it
trio my-app          # open a project directly (re-joins its session if one is running)
trio resume          # running sessions: pick one to go back to
trio close           # end this session   ·   trio close <name>   ·   trio close --all
trio rename my-name  # give this session a name; `trio rename` shows it, `trio rename --clear` removes it
```

The project list shows the ones you used most recently first, then every git repo under `TRIO_REPOS`;
type part of a name to narrow it. Moving a session to another project restarts the agents in that folder
(their conversations end; a plain session moves without asking, a project session asks first). Sessions
keep running when you close the terminal or press `Ctrl-b d`, so `trio resume` brings one back and
`trio close` ends the ones you are done with.

`trio rename <name>` gives the session a display name: it appears in the `trio resume` and `trio close`
lists, in `trio welcome` and on the tmux status bar of that session only, and `trio resume <name>` /
`trio close <name>` accept it (an exact name, or a unique start of one). The tmux session itself keeps its
name, so re-joining with `trio <project>` still works. Without a name the project folder is shown, as before.
A name is at most 40 characters; control characters and `|` are removed.

When trio starts Claude Code in a project session (and when `trio project` moves it) it passes
`claude -n <folder name>`, so Claude's own prompt box and `/resume` list show the project. That happens only
if your Claude Code supports `-n/--name` (checked once with `claude --help`); `TRIO_NAME_AGENTS=0` switches it
off. Grok, Gemini CLI and Codex have no start-up option for a session name, so they stay unnamed (trio does
not type anything into their panes). `trio rename` does not rename a running Claude; type `/rename <name>` in
it to match.

Needs macOS, Linux or Windows (native with Windows Terminal, or WSL2; see [Windows](#windows)), `python3` (3.9+), `git`, [tmux](https://github.com/tmux/tmux) and at
least one of the `claude`, `grok`, `gemini` and `codex` CLIs. [Ollama](https://ollama.com) is optional and adds
a free local model. Missing CLIs are skipped.

Codex installs with `brew install --cask codex` or `npm i -g @openai/codex`; `trio setup` prints the install hint for anything missing.

Install from a checkout instead: `git clone https://github.com/Kolltiech/trio && cd trio && ./install.sh`.
Scripts go to `~/.local/bin` (set `TRIO_BIN_DIR` to change it); the installer says so if that folder is
not on your PATH. Running it again updates.

## Windows

trio runs natively on Windows (PowerShell or `cmd`, no WSL), and also inside WSL2 exactly as on Linux. **What was tested:**
every push runs the whole suite on a Windows Server runner (GitHub's `windows-latest`, Python 3.9 and 3.13, Windows PowerShell
5.1 and PowerShell 7) against stub agent CLIs, and again inside WSL2 Ubuntu. Nobody has yet run it on a Windows 10 or 11
desktop, with the real npm-installed agent CLIs, or in a real Windows Terminal window.

**Install (native).** You need Python 3.9 or newer (the `py` launcher or `python`), git, and
[Windows Terminal](https://aka.ms/terminal) (Microsoft Store) for sessions:

```
irm https://raw.githubusercontent.com/Kolltiech/trio/main/install.ps1 | iex
trio setup
trio
```

or from a checkout: `git clone https://github.com/Kolltiech/trio; cd trio; .\install.ps1`. Scripts go to
`%USERPROFILE%\.local\bin` (set `TRIO_BIN_DIR` to change it). Each command (`trio`, `team`, `gask` ...) gets a real `.exe`
launcher built from the script launcher that pip ships with your Python, so `cmd.exe` never parses what you pass. The
installer prints the one command that adds the folder to your PATH and leaves running it to you; it changes nothing else
(no registry, no PATH edit). Running it again updates. `TRIO_PYTHON` picks the Python the launchers use (a full path or plain
words such as `py -3.12`).

**Security limit if no `.exe` can be made.** If your Python has no pip (or `TRIO_LAUNCHERS=cmd` is set) the installer
writes `.cmd` launchers instead and prints a warning. `cmd.exe` parses a `.cmd` file's arguments, and an argument with a
stray quote such as `x" & echo hi & "` runs the part after it as a command. Then do not hand text you do not control to
`trio`, `team`, `gask`, `xask` or `cask`, or run the scripts directly: `py -3 %USERPROFILE%\.local\bin\team ...`.

**What works natively.** `trio setup`, `trio doctor`, `trio train`, `trio mcp` / `trio-mcp`, `trio help`, `team`, `gask`,
`xask`, `cask`, `lask`, `trio-statusline`, and **sessions in Windows Terminal**: `trio`, `trio <name>`, `trio <path>`,
`trio -w` open one new window with Claude on the left, the other agents stacked on the right (Grok over Codex, Gemini over
the local model when Codex is installed) and the TEAM strip along the bottom; a pane whose CLI is missing is a plain shell,
and every pane stays open as a shell when its agent exits. `trio project` outside a session opens the picker and starts a
session.

**What needs WSL2.** Everything that is built on tmux says so in one sentence and exits: `trio resume`, `close`,
`rename`, `layout`, `swap`, `save`, `live`, switching project inside a session (a new window opens instead), the live
view in the agent panes, the automatic training window and `TRIO_ON_START`. `trio help` marks them `[WSL2 only]`.
Status rows (context % and tokens) are supported for Gemini and Codex; for Claude Code and Grok they are not supported
on Windows yet, because the command they would run cannot be checked there.

**Honest limits.**
- The native session layout has been checked by tests of the generated `wt` command (exact arguments, against
  Windows Terminal's documented command-line syntax), **not on a real screen**: no Windows Terminal window could be
  opened where this was built or in CI. If a pane lands in the wrong place on your machine, please report it.
- The agent CLIs on Windows are usually `.cmd` files, and `cmd.exe` parses the command line of a `.cmd` file a second time.
  So trio never puts your question, task, folder or project name in the arguments of one: they travel on stdin or in
  a temp file, and the few values that must be arguments (a model name, a temp path) may only use letters, digits and
  `. _ : / \ - ~` and spaces (a model name must also start with a letter or digit, on every platform), otherwise trio
  refuses them. A folder whose path contains `;` cannot be opened in a session (Windows Terminal reads it as a command
  separator).
- trio finds programs by walking `PATH` itself and starts them by absolute path, so a file named `gemini.cmd` or `git.exe` in
  the folder you are standing in is not run instead of the real one (checked on a runner for `gask`, `xask`, `cask`, `team`,
  MCP, `trio train`, `trio doctor` and the session command). Every pane command line begins with
  `cmd.exe /d /k set NoDefaultCurrentDirectoryInExePath=1&& ...`, so a bare `node` inside an npm `.cmd` shim is not looked for in
  your project folder either; the plain-shell panes are `cmd` windows with the same setting. That was replayed on a runner
  with a planted `node` in the project folder (it did not run); it has not been seen in a real Windows Terminal pane. A pane whose
  program path has spaces or other special characters (for example `C:\Users\Jo Smith\...`) cannot be given to Windows Terminal
  safely, so that pane is a plain `cmd` shell and trio says so; install the CLI where the path is plain to get it back.
- If the Python an `.exe` launcher was made for is moved or uninstalled, the launcher exits with code 1 and prints nothing:
  run `install.ps1` again.
- A Windows user name with letters outside A-Z (for example `C:\Users\Zoë`) makes the temp folder unusable for the
  few values that must be arguments of a `.cmd` program, so `xask`, `cask` and a Grok or Codex lead in `team` refuse with a
  plain message; set `TEMP` to a plain folder such as `C:\Temp` to avoid it.
- Lists of folders (`TRIO_REPOS`, `TRIO_MCP_ROOTS`) are separated by `;` on Windows, `:` elsewhere.
- Settings and lessons live under `%USERPROFILE%\.config\trio`, `%USERPROFILE%\.local\share\trio` and `%USERPROFILE%\.team`
  (the `XDG_*` variables still win); files written by a Windows editor (CRLF, BOM) are read fine.

**Inside WSL2 instead** (what worked before native support): in an administrator PowerShell run `wsl --install -d Ubuntu`,
open Ubuntu, `sudo apt update && sudo apt install -y tmux git python3 curl`, install the CLIs inside Ubuntu, then the Linux
installer. Keep repos on the Linux side (`~/code`, not `/mnt/c/...`).

## Commands

`trio help` prints a one-screen cheat sheet of everything below. `trio help --install-commands` adds a
`/trio` command to each agent CLI you have (Claude Code, Gemini CLI, Codex; Grok reads the Claude one), so
you can ask for it from inside an agent. It never replaces a command file you already have.

![trio help: the one-screen cheat sheet](docs/img/help.png)

| Command | What it does |
|---|---|
| `trio [-w] [--fresh] [--new] [dir or name]` | Opens a tmux session with Claude, Grok, Gemini, Codex (only when `codex` is installed), a local-model pane and a command strip. A pane whose CLI is missing is a plain shell. With Codex the right half is two columns (Grok over Codex, Gemini over the local model); without it the layout is Claude | Grok / Gemini / local. Bare `trio` always starts a new session where you are. `trio name` finds a folder by name under `TRIO_REPOS` and re-joins its session if one is running; `--new` opens a second session beside it and `--fresh` replaces it. `-w` gives Grok, Gemini and Codex (`codex --worktree`) their own git worktrees so two agents never edit one checkout. |
| `trio setup [--yes] [--train] [--no-status]` | Detects your CLIs and local models, asks up to four questions (name, local model, background training, status rows), shows the change, writes the config, and prints the MCP add-commands. `--yes` takes every default but never turns on background training; `--train` is the explicit opt-in for that. With no terminal and no `--yes` it changes only the trio config, not your agents' settings. |
| `trio doctor` | Same detection, changes nothing. Exit 0 when at least one cloud CLI and tmux are usable. |
| `team "task"` | A router picks the kind of task, a lead and a reviewer. The lead works headlessly, a reviewer from another model family checks it, the lead revises once. `team -n "task"` shows the routing only. |
| `gask`, `xask`, `cask "question"` | One-shot, read-only answers from Gemini, Grok and Codex. Pipe a file in: `git diff | xask "review this"`. |
| `lask "question"` | One-shot answer from your local model with its lessons injected. `lask -i` chats, `lask --lessons` shows what would be injected. |
| `trio train` | Practice tasks, graded by the cloud CLIs, saved as lessons (see Training). |
| `trio mcp` / `trio-mcp` | The MCP server (see below). |

### How `team` routes

`team -n "task"` shows who would do what without running anything:

![team -n prints the plan: kind of task, lead and reviewer](docs/img/team-plan.png)

| Task | Lead | Checked by |
|---|---|---|
| Draft text from supplied material | local model (free) | none |
| Quick question | Gemini | none |
| Repo or web research | Gemini | Grok |
| Code or diff review | Grok | Gemini |
| Build or fix | Grok | Gemini |
| Anything, when you ask (`--lead codex`, `--reviewer codex`) | Codex | a different family |
| Auth, billing, access policies, security, migrations | Claude | Grok |

`--lead`, `--reviewer`, `--kind`, `--no-review` and `--rounds` override it. Every run is logged under
`~/.team/runs/`.

## Use trio from your other agents (MCP)

`trio-mcp` is a standard-library MCP server over stdio. It offers seven tools: `ask_gemini`, `ask_grok`, `ask_codex`,
`ask_claude`, `ask_local`, `team_plan` and `team_run`. A tool whose CLI is not installed is not listed.
Each call has a timeout (`TRIO_MCP_TIMEOUT`, default 600 s; `TRIO_MCP_TEAM_TIMEOUT` for `team_run`,
default 3000 s), the child process is killed when it runs out, and output is capped at 100,000
characters.

A tool call's `cwd` must be inside the folder where `trio-mcp` was started, or inside a folder listed in
`TRIO_REPOS` or `TRIO_MCP_ROOTS` (colon separated; semicolon on Windows). Paths are compared after resolving symlinks and
`..`; anything else is refused with an error. Without `cwd` the start folder is used. A start folder of
`/` or your home folder is treated as too broad and refused unless `TRIO_MCP_ROOTS` names it. This stops an
agent that talks to trio from pointing a cloud CLI at, say, `~/.ssh`.

Register it once with the agent you already use:

```
claude mcp add --scope user trio -- trio-mcp       # Claude Code
gemini mcp add --scope user trio trio-mcp          # Gemini CLI
```

Cursor, in `~/.cursor/mcp.json`:

```json
{ "mcpServers": { "trio": { "command": "trio-mcp" } } }
```

```
codex mcp add trio -- trio-mcp                     # Codex
grok mcp add trio trio-mcp                         # Grok
```

(The Claude Code, Gemini CLI, Codex and Grok commands were checked against each CLI's `mcp add --help`, and
`grok mcp list` shows the server afterwards; the Cursor snippet follows its documented format and was not run
here.) Restart the agent afterwards.

## Training your own local model

`trio train`, run inside a git repo, teaches a local Ollama model about that repo. **This is lesson
memory, not fine-tuning: no model weights change.** What changes is a short, dated lessons file that
is added to the model's prompt every time you use `lask`, `team`'s local agent or `ask_local`.

1. A teacher writes N practice tasks (default 3) from a list of your git-tracked text files and a few
   short excerpts. Secret-looking files (`.env*`, `*.pem`, `*.key`, `*.p8`, `*.p12`, `Secrets.plist`,
   `*credentials*`, `*.keystore`, `google-services.json`, `GoogleService-Info.plist`), binaries and
   git-ignored files are never offered, and an excerpt or task that looks like it contains a key or
   token is dropped. Or bring your own: `--task-file`.
2. The local model attempts each task with its current lessons. It has no tools, writes no files and
   runs no commands.
3. Each teacher (whichever of grok, gemini, codex, claude you have; change with `--teachers`) scores the
   attempt `SCORE: n/10`, with corrections and proposed lessons. A teacher that is missing, times out
   or does not return a score is dropped for that run.
4. One teacher call merges everything into at most 5 new, general, non-duplicate lessons, appended to
   `${XDG_DATA_HOME:-~/.local/share}/trio/lessons/<project>.md`. You can read and edit that file.
   Lessons in `lessons/global.md` apply to every project.
5. Every task, attempt, grade and lesson is logged as JSONL in `.../trio/train/runs/`.

```
trio train --dry-run              # everything except saving lessons
trio train                        # a real run
trio train --replay last          # same tasks again; prints the score change
trio train --tasks 5 --teachers grok,gemini
```

**Cost.** A run makes N + N x (teachers) + 1 calls to your own CLI subscriptions: about 10 with the
defaults and two teachers, plus N free local calls.

**Privacy.** The task prompts, the local model's answers and the excerpts leave your machine to the
teacher CLIs you installed. Teachers run in an empty folder and only see what trio sends.

**The secret filter is best-effort pattern matching, not a guarantee.** Whatever goes to a teacher (task
excerpts, the local model's answer, the merge request) passes one check. It skips secret-named files
(`.env*`, keys, `*secret*`, ...) and config-like files (`*.yaml`, `*.json`, `*.toml`, `*.ini`, anything named
config or settings), then removes every line where a name containing password, secret, token, api key,
private key, auth, credential, dsn and the like is followed by a quoted string or a literal value, and every
line holding a known token shape (GitHub, GitLab, npm, Slack, AWS, Google, SendGrid, ...), a URL with
`user:pass@`, or a bearer/basic header. Removed lines are replaced by `[line removed by trio: possible secret]`;
a task that would lose more than a third of its lines is dropped instead. The log records how many lines
were removed, never what they said. Some harmless lines are removed too. **Do not run training in a repo
whose tracked files contain live secrets**: a pattern filter will miss some.

**Automatic, only after you agree.** Background training is off until you run `trio setup --train` (or
answer yes to the setup question), which writes `TRIO_TRAIN=1` to the config after telling you that short
excerpts of the repo's tracked files go to your teacher CLIs. With that on, a `trio` session in a git
repo with a local model and at least one teacher starts a run in the background `auto` window, at most
once per `TRIO_TRAIN_EVERY_HOURS` (default 20) per repo, never two at once. `TRIO_TRAIN=0` in the
environment turns it off; an environment value of 1 cannot turn it on (the config file written by
`trio setup --train` is the only way to enable it, and only the value `1` counts). If you set `TRIO_ON_START` it is
used instead and the built-in run does not start. A manual `trio train` always works and prints the same
one-line notice about what is sent.

## See what the other agents are doing

The agent panes are interactive: you can type to Grok, Gemini, Codex or the local model directly. But most
work reaches them in the background, when the lead agent (or `team`) calls `gask`, `xask`, `cask` or `lask`.
Inside a trio session those calls are shown where they belong:

- the pane's title changes to `GROK · ▶ working: review this diff…`, then `GROK · last: ✓ review this diff… (48s)`
- unless you are typing in that pane, it switches to a live view of the call: who asked, the question, the
  output as it arrives, and how long it took. The interactive agent keeps running and returns a few seconds
  after the call ends. Press Enter in the live view, or run `trio live`, to bring it back at once.

The lead's own pane is never taken over. `TRIO_LIVE=0` keeps the titles but never switches a pane;
`TRIO_LIVE=off` turns it off; `TRIO_LIVE_LINGER=6` sets how long a result stays up. The call logs are plain
files under `~/.local/state/trio/live/` (they contain the prompts and answers).

## Arrange the panes your way

![The same session after trio layout "claude=40 | codex grok | gemini local"](docs/img/layout.png)

Type these in the TEAM strip at the bottom:

```sh
trio layout "claude | codex grok | gemini local"      # columns left to right; panes in a column top to bottom
trio layout "claude=40 | codex grok=35 | gemini local" # optional column widths in percent
trio swap claude codex                                 # exchange two panes
trio save                                              # remember the sizes after dragging a border with the mouse
trio layout                                            # show the current and the saved arrangement
trio layout team 6                                     # height of the TEAM strip in rows (or: team smaller / team bigger)
trio layout reset                                      # back to the built-in arrangement
```

Names are `claude`, `grok`, `codex`, `gemini` and `local`. The TEAM strip stays full width at the bottom;
drag its border to change its height. The arrangement is stored in `~/.config/trio/layout`, used for every
session, and re-applied whenever the terminal is resized or re-attached, so panes keep their proportions.
The agents keep running while panes move.

## Context % and tokens in every agent

`trio setup` asks (default yes; `--yes` accepts, `--no-status` skips) whether to show context use in
each installed agent's status row. For each CLI it finds it merges one setting into that CLI's own
config, after writing a timestamped backup (`<file>.trio-bak-<time>`) beside it, and never overrides a
status line you already set (it says "already set, left alone"). Running it again changes nothing.
The Grok and Codex files are TOML, which Python can only check from 3.11 on: with Python 3.9 or 3.10
trio leaves those two files alone and says so.

| CLI | File | What is added |
|---|---|---|
| Claude Code | `~/.claude/settings.json` | `statusLine` running `trio-statusline` |
| Grok | `~/.grok/config.toml` | `[ui.status_line]` running `trio-statusline` |
| Codex | `~/.codex/config.toml` | `status_line` items under `[tui]` (model, context used, tokens, limits, branch, folder) |
| Gemini CLI | `~/.gemini/settings.json` | `ui.footer.items` with context and token count, `hideContextPercentage = false` |

`trio-statusline` prints for example `Ctx:42% 84k/200k | Sonnet | my-repo | $0.31 | 5h:12% 7d:40% | main`.
The context figure is green below 50%, yellow from 50% ("compact at next break") and red from 80%
("compact now"); `TRIO_STATUS_WARN` / `TRIO_STATUS_CRIT` change the thresholds and `NO_COLOR=1` removes
colour. `lask -i` prints its own estimate after each answer. `trio doctor` shows which CLIs have a status
row on. If an edit to a TOML file does not parse afterwards, your file is restored from the backup.

## Settings

`${XDG_CONFIG_HOME:-~/.config}/trio/config`: plain `KEY=value` lines, `#` comments. The file is read
as data and never executed. **An environment variable of the same name always wins.**
`trio setup` writes it; you can also edit it by hand.

| Key | Default | Meaning |
|---|---|---|
| `TEAM_OWNER` | `the owner` | Your name, used in the rules given to agents ("Needs <name>") |
| `TEAM_LOCAL_URL` | `http://127.0.0.1:11434` | Ollama-compatible endpoint of the local model |
| `TEAM_LOCAL_MODEL` | `qwen2.5-coder` for `team`; first installed model for `lask`, `train`, MCP | Local model |
| `TEAM_CLAUDE_MODEL` | `sonnet` | Model alias for Claude steps |
| `TRIO_REPOS` | `~/Documents/GitHub:~/code:~/src:~/Developer` | Where `trio <name>` looks |
| `TRIO_TEACHERS` | installed ones of grok, gemini, codex, claude | Teachers for `trio train` |
| `TRIO_TRAIN` | unset (off) | `1` (written by `trio setup --train`) lets sessions train in the background; `0` in the environment forces it off |
| `TRIO_TRAIN_EVERY_HOURS` | `20` | Minimum gap between automatic runs per repo |
| `TRIO_LOCAL_CMD` | `lask -i` if a local model answers, else a shell | Command for the fourth (local) pane |
| `TRIO_STDIN_WAIT` | unset (wait for the end of the input) | Seconds `gask`, `xask` and `cask` wait for the *first byte* of piped input before going on without it (they say so on stderr). Unset or `0`: always read to the end, however slow the producer; after 5 s of silence they print one line saying they are waiting. Once data has started it is always read to the end |
| `TRIO_GEMINI_APPROVAL` | unset (Gemini asks before each edit or command) | `auto_edit` = the Gemini pane edits files without asking; `yolo` = it runs every tool, shell commands included, without asking. Only choose `yolo` if you are happy for Gemini to run any command your shell can |
| `TRIO_NAME_AGENTS` | `1` | `0` = do not start Claude Code with the project name. By default a project session starts Claude as `claude -n <folder name>` (only if your Claude Code has that flag), so its prompt box and `/resume` list show the project |
| `TRIO_ON_START` | unset | Command run once in a background `auto` window when a session is created (replaces auto-training) |
| `TRIO_STATUS` | `1` | `0` = `trio setup` leaves the agents' status rows alone |
| `TRIO_STATUS_WARN`, `TRIO_STATUS_CRIT` | `50`, `80` | Context % where the status row warns / says compact now |
| `TRIO_LESSONS_MAX_BYTES` | `6000` | Most lesson text injected into one prompt, newest first |
| `TRIO_MCP_ROOTS` | unset | Extra folders (besides the start folder and `TRIO_REPOS`) the MCP tools may run in |
| `TRIO_MCP_TIMEOUT`, `TRIO_MCP_TEAM_TIMEOUT` | `600`, `3000` | MCP tool timeouts in seconds |
| `TEAM_CODEX_MODEL` | CLI default | Model for Codex steps |
| `GASK_MODEL`, `XASK_MODEL`, `CASK_MODEL` | CLI default | Model for `gask` / `xask` / `cask` |
| `TEAM_HOME` | `~/.team` | Where `team` keeps its run logs |
| `TRIO_TEACHER_TIMEOUT` | `600` | Seconds one teacher call may take |
| `TRIO_MCP_TEAM_PLAN_TIMEOUT` | `300` | Seconds `team_plan` may take over MCP |

The installer reads `TRIO_BIN_DIR` (or `PREFIX`), `TRIO_REPO_URL` and `TRIO_REPO_REF` (a commit or tag to pin).

## Safety

- A `team` build never touches your checkout: it is made in a new git worktree on a `team/<time>-<slug>`
  branch, and `team` prints the commands to merge or discard it. Nothing is pushed, merged or deployed.
  `team_run` over MCP keeps all of this.
- Every agent gets the same standing rules: stay in the working folder; never push, merge, deploy,
  change a database, send messages or spend money.
- Read-only steps run in each CLI's plan mode (Codex: `-s read-only`). Codex builds use `-s workspace-write` inside the worktree, never full access. Build steps run in the CLI's `auto` permission mode,
  so the agent can edit files and run commands inside the worktree: read `bin/team` before trusting
  it with a repo you care about.
- `team`, `trio train` and the MCP tools send prompts by stdin or a 0600 temp file, never on the command line. The question you type after `gask` or `xask` is passed to that CLI as an argument (piped input is not), so other users on a shared machine could see it in the process list.
- Grok, Gemini, Codex and Claude are cloud services. Do not send secrets, credentials, health data or
  customer data through `team`, `gask`, `xask`, `cask`, `trio train` or the MCP tools.

## Keys inside trio (tmux defaults)

`Ctrl-b` then an arrow moves between panes, `Ctrl-b z` zooms one pane, `Ctrl-b d` detaches and leaves
the agents running, `Ctrl-b 1` shows the `auto` window. Mouse click and scroll work.

## Uninstall

On Windows delete the same names with `.exe` (or `.cmd`) added (and `trio_*.py`) from `%USERPROFILE%\.local\bin` (or your `TRIO_BIN_DIR`), plus
`%LOCALAPPDATA%\trio` (the clone made by the piped installer) and the settings folders listed below under `%USERPROFILE%`.
Elsewhere, remove the scripts from your bin folder (`agents trio team gask xask cask lask trio-setup trio-train
trio-mcp trio-statusline trio-layout trio-live` and the `trio_*.py` files), then `~/.config/trio`,
`~/.local/share/trio`, `~/.local/state/trio` and `~/.team` if you want the settings, lessons and logs gone too.
Unregister the MCP server with `claude mcp remove trio` or by deleting it from the other agent's config.

Two things trio added outside its own folders, if you used them: the status row in each agent's config
(restore the `<file>.trio-bak-<time>` backup beside it, or delete the `statusLine` / `status_line` /
`ui.footer.items` entry), and the `/trio` command files `~/.claude/commands/trio.md`,
`~/.gemini/commands/trio.toml` and `~/.codex/prompts/trio.md`.

## Status

Small tooling, shared as-is. The CLIs it drives change their flags often; if a step fails, check
`claude --help`, `grok --help`, `gemini --help` and `codex exec --help` against the commands in `bin/team` and
`bin/trio_common.py`. Run the tests with `python3 -m unittest discover -s tests` (standard library
only; the cloud CLIs and Ollama are stubbed).

MIT licence.
