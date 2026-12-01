"""trio-mcp: an MCP server (stdio, JSON-RPC 2.0, standard library only) that lets any MCP-capable agent
ask the other agents installed on this machine.

Tools: ask_gemini, ask_grok, ask_codex, ask_claude, ask_local (local model with lessons), team_plan, team_run.
Add it to your agent, for example:   claude mcp add --scope user trio -- trio-mcp

Only protocol JSON goes to stdout; logs go to stderr. A tool whose CLI is not installed is not listed.
Env: TRIO_MCP_TIMEOUT (seconds per tool call, default 600), TRIO_MCP_TEAM_TIMEOUT (team_run, default 3000).
Folders: a `cwd` argument must be inside the folder the server was started in, or inside a folder listed in
TRIO_REPOS or TRIO_MCP_ROOTS (colon separated; semicolon on Windows); anything else is refused.
Privacy: prompts are sent to the cloud CLIs you installed; do not send secrets, credentials, health or
customer data through these tools.
"""
import json
import os
import shutil
import sys
from pathlib import Path

import trio_common as tc

SERVER_VERSION = "1.0.0"
SUPPORTED = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
PRIVACY = (" Read-only. Do not send secrets, credentials, health data or customer data: the question leaves "
           "this machine for the provider's cloud.")

ASK_SCHEMA = {
    "type": "object",
    "properties": {
        "question": {"type": "string", "description": "The question or task to answer."},
        "context": {"type": "string", "description": "Optional text the answer should consider (code, a diff, a log)."},
        "cwd": {"type": "string", "description": "Optional absolute folder to run in (the agent may read files there)."},
    },
    "required": ["question"],
}

TOOLS = {
    "ask_gemini": ("Ask Gemini (Google). Best for bulky reading across a whole repo or long files, and for web "
                   "lookups, when you want only the conclusion back in your context." + PRIVACY, ASK_SCHEMA),
    "ask_grok": ("Ask Grok (xAI). Best for a second opinion or an independent review from a different model "
                 "family than yours." + PRIVACY, ASK_SCHEMA),
    "ask_codex": ("Ask Codex (OpenAI). Best for a second opinion, code review or a build-minded read of a "
                  "repo from a different model family than yours." + PRIVACY, ASK_SCHEMA),
    "ask_claude": ("Ask Claude (Anthropic). Best for careful reasoning, design and security questions when you "
                   "are not Claude." + PRIVACY, ASK_SCHEMA),
    "ask_local": ("Ask the local model (Ollama) on this machine. Free and private to this machine, with this "
                  "project's learned lessons applied. Best for drafting text from supplied material, commit "
                  "messages, summaries and simple questions. It has no tools and cannot read files: put what "
                  "it needs in `context`. Do not send secrets, credentials, health data or customer data "
                  "anyway: keep them out of prompts you hand to any tool.", ASK_SCHEMA),
    "team_plan": ("Show how `team` would route a task (kind, lead agent, reviewer) without running anything. "
                  "Use before team_run to see who would do the work." + PRIVACY,
                  {"type": "object", "properties": {
                      "task": {"type": "string", "description": "The task, in plain words."},
                      "cwd": {"type": "string", "description": "Absolute folder of the repo (default: server's folder)."}},
                   "required": ["task"]}),
    "team_run": ("Hand a whole task to `team`: a router picks a lead agent, a reviewer from another model "
                 "family checks the result, and the lead revises once if needed. Builds happen only in a new git "
                 "worktree on a team/... branch and are never pushed, merged or deployed. Slow (minutes). "
                 "Do not send secrets, credentials, health data or customer data.",
                 {"type": "object", "properties": {
                     "task": {"type": "string", "description": "The task, in plain words."},
                     "cwd": {"type": "string", "description": "Absolute folder of the repo (default: server's folder)."},
                     "kind": {"type": "string", "enum": ["draft", "research", "answer", "review", "build"]},
                     "lead": {"type": "string", "enum": ["claude", "grok", "gemini", "codex", "local", "kai"]},
                     "reviewer": {"type": "string", "enum": ["claude", "grok", "gemini", "codex", "none"]}},
                  "required": ["task"]}),
}
CLI_FOR = {"ask_gemini": "gemini", "ask_grok": "grok", "ask_codex": "codex", "ask_claude": "claude"}


def log(msg):
    print(f"trio-mcp: {msg}", file=sys.stderr, flush=True)


def team_exe():
    """The `team` script next to this file. Only that one on Windows: `which team` would find the .cmd shim, and
    a task must never be an argument of a .cmd program (cmd.exe would parse it); there it is run with Python."""
    here = Path(__file__).resolve().parent / "team"
    if here.is_file() and os.access(here, os.X_OK):
        return str(here)
    return None if tc.is_windows() else shutil.which("team")


def availability():
    """tool name -> None when usable, else a reason it is not."""
    out = {}
    for t, cli in CLI_FOR.items():
        out[t] = None if shutil.which(cli) else f"{cli} is not installed"
    out["ask_local"] = None if tc.local_models(timeout=1) is not None else f"no local model answering at {tc.local_url()}"
    te = team_exe()
    out["team_plan"] = out["team_run"] = None if te else "the `team` command is not installed"
    return out


def list_tools():
    av = availability()
    return [{"name": n, "description": d, "inputSchema": s} for n, (d, s) in TOOLS.items() if av[n] is None]


def _timeout(key="TRIO_MCP_TIMEOUT", default=600.0):
    t = tc.env_float(key, default)
    return t if t > 0 else default


START_DIR = None


def start_dir():
    return os.path.realpath(START_DIR or tc.getcwd())


def _norm(path):
    return os.path.normcase(os.path.realpath(os.path.expanduser(path)))


def _too_broad(path):
    """The folder where the server started is not allowed on its own when it is the filesystem root, a drive
    root or the home folder."""
    return os.path.dirname(path) == path or path == _norm("~")


def allowed_roots():
    """Folders a tool call may run in: where the server was started, plus any in TRIO_REPOS / TRIO_MCP_ROOTS."""
    roots = []
    start = os.path.normcase(start_dir())
    extra = [_norm(p) for p in tc.pathsep_split(os.environ.get("TRIO_MCP_ROOTS", ""))]
    if not _too_broad(start) or start in extra:
        roots.append(start)             # a start folder of / or $HOME is too broad unless TRIO_MCP_ROOTS names it
    for key in ("TRIO_REPOS", "TRIO_MCP_ROOTS"):
        for part in tc.pathsep_split(os.environ.get(key, "")):
            roots.append(_norm(part))
    return roots


def _inside(path, root):
    try:
        return os.path.commonpath([os.path.normcase(path), root]) == root
    except ValueError:
        return False


def _cwd(args):
    c = args.get("cwd")
    if c in (None, ""):
        c = start_dir()
    if not isinstance(c, str):
        return None, "`cwd` must be a string"
    real = os.path.realpath(os.path.expanduser(c))      # resolves symlinks and `..`
    if not os.path.isdir(real):
        return None, f"cwd is not a folder: {c}"
    if not any(_inside(real, r) for r in allowed_roots()):
        return None, (f"cwd {c} is outside the folders trio-mcp may work in (the folder it was started in, "
                      "TRIO_REPOS and TRIO_MCP_ROOTS)")
    return real, None


def _need(args, key):
    v = args.get(key)
    if not isinstance(v, str) or not v.strip():
        return None, f"`{key}` is required and must be a non-empty string"
    return v, None


def call_tool(name, args):
    """-> (text, is_error)."""
    if not isinstance(args, dict):
        return "arguments must be an object", True
    reason = availability().get(name)
    if reason:
        return reason, True
    cwd, err = _cwd(args)
    if err:
        return err, True
    if name in CLI_FOR or name == "ask_local":
        q, err = _need(args, "question")
        if err:
            return err, True
        ctx = args.get("context")
        if ctx is not None and not isinstance(ctx, str):
            return "`context` must be a string", True
        prompt = ("Answer this question for another AI agent. Read-only: do not change files or run "
                  "anything that changes state. Be concrete and concise.\n\n## Question\n" + q +
                  (f"\n\n## Context\n{ctx[:300_000]}" if ctx else ""))
        if name == "ask_local":
            system = "You are a concise, careful coding assistant."
            lessons = tc.lessons_context(tc.project_root(cwd))
            msgs = [{"role": "system", "content": system + ("\n\n" + lessons if lessons else "")},
                    {"role": "user", "content": prompt}]
            text, err = tc.local_chat(msgs, timeout=_timeout(), live_title=prompt)
        else:
            text, err = tc.oneshot(CLI_FOR[name], prompt, cwd, _timeout(), live_title=prompt)
        return (tc.cap_output(text), False) if text else (err or "no answer", True)
    task, err = _need(args, "task")
    if err:
        return err, True
    cmd = ([sys.executable] if tc.is_windows() else []) + [team_exe(), "-q"]
    if name == "team_plan":
        cmd.append("-n")
    else:
        for opt in ("kind", "lead", "reviewer"):
            v = args.get(opt)
            if v:
                if v not in TOOLS["team_run"][1]["properties"][opt]["enum"]:
                    return f"`{opt}` must be one of {TOOLS['team_run'][1]['properties'][opt]['enum']}", True
                cmd += [f"--{opt}", v]
    cmd += ["--", task]
    timeout = _timeout("TRIO_MCP_TEAM_TIMEOUT", 3000.0) if name == "team_run" else _timeout("TRIO_MCP_TEAM_PLAN_TIMEOUT", 300.0)
    out, errtxt, rc = tc.run_command(cmd, None, cwd, timeout)
    if rc is None:
        return f"{errtxt} (a build may have left a worktree; see `git worktree list`)", True
    out = out.strip()
    if rc != 0:
        return tc.cap_output((out + "\n" + errtxt.strip()).strip() or f"team exited {rc}"), True
    return tc.cap_output(out or "(no output)"), False


def _error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def handle(msg):
    """One decoded JSON-RPC message -> response dict, or None for notifications."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
    method, rid, params = msg["method"], msg.get("id"), msg.get("params") or {}
    if "id" not in msg:
        return None                      # notifications (initialized, cancelled, ...) get no reply
    if not isinstance(params, dict):
        return _error(rid, -32602, "params must be an object")
    if method == "initialize":
        want = params.get("protocolVersion")
        ver = want if want in SUPPORTED else SUPPORTED[0]
        return {"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": ver, "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "trio", "version": SERVER_VERSION},
            "instructions": "Ask other AI agents installed on this machine. Never send secrets or private data."}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": list_tools()}}
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or name not in TOOLS:
            return _error(rid, -32602, f"unknown tool: {name}")
        try:
            text, is_err = call_tool(name, params.get("arguments") or {})
        except Exception as e:           # a tool bug must not take the server down
            log(f"tool {name} crashed: {e!r}")
            text, is_err = f"internal error: {e}", True
        return {"jsonrpc": "2.0", "id": rid, "result": {"content": [{"type": "text", "text": text}], "isError": is_err}}
    return _error(rid, -32601, f"method not found: {method}")


def serve(inp, out):
    for line in inp:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            resp = _error(None, -32700, "parse error")
        else:
            try:
                resp = handle(msg)
            except Exception as e:
                log(f"handler crashed: {e!r}")
                resp = _error(msg.get("id") if isinstance(msg, dict) else None, -32603, "internal error")
        if resp is not None:
            out.write(json.dumps(resp, separators=(",", ":")) + "\n")
            out.flush()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    tc.apply_config()
    global START_DIR
    START_DIR = tc.getcwd()
    if sys.stdin is None:
        raise tc.UserError("no standard input (it was closed)")
    real_out = sys.stdout
    if tc.is_windows():                  # one JSON message per line, LF only, UTF-8 (not the console code page)
        try:
            real_out.reconfigure(encoding="utf-8", newline="\n")
        except (AttributeError, ValueError, OSError):
            pass
    sys.stdout = sys.stderr              # nothing but protocol JSON may reach the real stdout
    serve(sys.stdin, real_out)
    return 0
