"""Builds the `wt` (Windows Terminal) command line that opens a trio session on native Windows.

Pure functions, no I/O, so the exact command can be tested on every platform. Syntax checked against
https://learn.microsoft.com/en-us/windows/terminal/command-line-arguments (page dated 2025-11-10):
`wt [options] [command ; ]`, `new-tab`, `split-pane -H|-V -s <fraction> -d <dir> --title <text>`,
`move-focus <direction>`, `-w new`, `--suppressApplicationTitle`; `;` as its own argument separates commands.

wt splits its command line on ';' and the page documents no way to quote one inside a value, so a folder
whose path holds ';' is refused (a title is only a label: it is cleaned instead). What runs inside a pane is
`cmd /k <program and plain words>`: the words are checked against a short allow-list because cmd.exe parses
them again (see trio_common.check_batch_args). The agent CLIs on Windows are usually .cmd files.
"""
import re

import trio_common as tc

SEP = ";"
TEAM_ROWS_FRACTION = "0.2"          # height of the TEAM strip (the new pane's share of the window)
# a word of a pane command: program names, flags, plain values; no quotes, no & | ^ % ! ; < > ( ) or spaces
SAFE_WORD = re.compile(r"[A-Za-z0-9._:/\\~=+@-]+\Z")
SAFE_PROJECT = re.compile(r"[A-Za-z0-9._-]{1,60}\Z")


def check_dir(path):
    """The folder as wt needs it, or UserError saying why it cannot be passed."""
    p = str(path)
    if ";" in p:
        raise tc.UserError("this folder's path contains ';', which Windows Terminal reads as a command separator, "
                           "so a session cannot be opened there; rename the folder or open it from another path")
    if any(ord(c) < 32 or ord(c) == 127 for c in p) or '"' in p:
        raise tc.UserError("this folder's path contains a control character or a quote, so a session cannot be opened there")
    if p.startswith("-"):
        raise tc.UserError("a folder path may not start with '-'")
    if len(p) > 3 and p.endswith(("\\", "/")):
        p = p.rstrip("\\/")
    return p


def pane_title(text, limit=80):
    """A label for a pane: control characters, quotes and ';' become '-'."""
    t = "".join("-" if (ord(c) < 32 or ord(c) == 127 or c in ';"') else c for c in str(text))
    t = " ".join(t.split())[:limit].strip()
    return t.lstrip("-") or "trio"


def safe_words(command):
    """The words of a command string (for example TRIO_LOCAL_CMD), or None when any of them is not plain."""
    if re.search(r"[^\S ]", str(command)):          # a tab or newline is not a plain separator
        return None
    words = str(command).split()
    if not words or not all(SAFE_WORD.match(w) for w in words):
        return None
    return words


HARDEN_VAR = "NoDefaultCurrentDirectoryInExePath=1"      # constant, no user text


def shell_pane(words, shell="cmd"):
    """The pane's command line. Always `cmd /d /k set NoDefaultCurrentDirectoryInExePath=1[&& <words>]`: the pane
    itself sets the variable (nothing proves that one set in trio's own process reaches a Windows Terminal pane),
    so a bare `node` inside an npm .cmd shim is never looked for in the project folder. /k keeps the pane open as
    a shell when the program exits. `shell` is cmd.exe by its absolute path when it is known. The constants hold no
    user text; `&&` is cmd's own and wt only splits on ';'."""
    # Windows Terminal joins these tokens with spaces and quotes only a token that contains a space; a quoted
    # `set` would be looked up as a program. So no word after the shell may hold a space or a quote.
    for w in words:
        if not w or any(c in w for c in ' \t"'):
            raise ValueError("a pane word with a space or a quote: %r" % (w,))
    if not words:
        return [shell, "/d", "/k", "set", HARDEN_VAR]
    return [shell, "/d", "/k", "set", HARDEN_VAR + "&&"] + list(words)


def _pane(kind, directory, title, words, extra=(), shell="cmd"):
    return [kind] + list(extra) + ["-d", directory, "--title", pane_title(title), "--suppressApplicationTitle"] \
        + shell_pane(words, shell)


def build(directory, window_title, panes, have_codex, shell="cmd"):
    """Everything after `wt`. `panes` maps role -> (label, words); words [] = a plain shell. The layout:
    Claude on the left half, the others stacked on the right (with Codex: Grok over Codex, Gemini over the local
    model, in two columns), the TEAM strip across the bottom, the window title on the TEAM pane (it has focus)."""
    d = check_dir(directory)

    def mk(kind, directory, title, words, extra=()):               # every pane uses the same cmd.exe
        return _pane(kind, directory, title, words, extra, shell)

    def p(role):
        return panes.get(role, ("", []))

    cmds = [
        ["-w", "new"] + mk("new-tab", d, p("claude")[0], p("claude")[1]),
        mk("split-pane", d, window_title, p("team")[1], ["-H", "-s", TEAM_ROWS_FRACTION]),
        ["move-focus", "up"],
        mk("split-pane", d, p("grok")[0], p("grok")[1], ["-V", "-s", "0.5"]),
    ]
    if have_codex:
        cmds += [
            mk("split-pane", d, p("gemini")[0], p("gemini")[1], ["-V", "-s", "0.5"]),
            mk("split-pane", d, p("local")[0], p("local")[1], ["-H", "-s", "0.5"]),
            ["move-focus", "left"],
            mk("split-pane", d, p("codex")[0], p("codex")[1], ["-H", "-s", "0.5"]),
        ]
    else:
        cmds += [
            mk("split-pane", d, p("gemini")[0], p("gemini")[1], ["-H", "-s", "0.67"]),
            mk("split-pane", d, p("local")[0], p("local")[1], ["-H", "-s", "0.5"]),
        ]
    cmds.append(["move-focus", "down"])          # back to the TEAM strip
    out = []
    for i, c in enumerate(cmds):
        if i:
            out.append(SEP)
        out += c
    for tok in out:
        if tok != SEP and ";" in tok:             # defence in depth: nothing but the separators may hold one
            raise tc.UserError("an argument for Windows Terminal contains ';'")
    return out
