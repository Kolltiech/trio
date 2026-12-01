"""trio train [--tasks N] [--task-file PATH] [--replay RUN|last] [--teachers a,b,c] [--dry-run]

Teach your local model about the repo you are in. This is LESSON MEMORY, not weight training: nothing
about the model changes. Cloud CLIs act as teachers, and what they correct is saved as short lessons
that `lask`, `team`'s local agent and the MCP tool `ask_local` inject into every later prompt.

What a run does
  1. Tasks   N small self-contained practice tasks (default 3). A teacher writes them from a file list and
             a few excerpts that trio picks (git-tracked text files only; secret-looking files and anything
             git-ignored are never offered, and excerpts or tasks that look like they hold a secret are
             dropped). Or give your own with --task-file (one task per line, or a JSON list), or repeat an
             earlier run's tasks with --replay.
  2. Attempt the local model answers each task with its current lessons. No tools, no file writes, no shell.
  3. Grade   every available teacher (default: whichever of grok, gemini, codex, claude is installed) scores each
             attempt SCORE: n/10 with corrections and proposed lessons, in parallel. A teacher that is missing,
             times out or gives no parsable score is dropped for the rest of the run (one-line note).
  4. Learn   one teacher call merges all proposals with the current lessons into at most 5 new, general,
             non-duplicate lessons, appended with today's date to
             ${XDG_DATA_HOME:-~/.local/share}/trio/lessons/<project>.md
  5. Log     every task, attempt, grade and lesson goes to .../trio/train/runs/<time>-<project>.jsonl

--replay runs the same tasks again with the lessons you have now and prints the score change. It saves
no new lessons.
--dry-run does everything except saving lessons (the log is still written, so you can inspect it).
--auto is what a trio session runs in the background: it does nothing unless a run is due (see below).

Cost: N + N x (teachers) + 1 cloud calls on your own subscriptions (about 10 for the defaults with two
teachers), plus N local calls. Prompts that leave your machine go only to the teacher CLIs you installed.

Automatic training (OFF until you enable it with `trio setup --train`, which records that you agree short
excerpts of tracked files go to the teacher CLIs): when a trio session starts in a git repo, a local model and at
least one teacher are available, and the last run for that repo is older than TRIO_TRAIN_EVERY_HOURS (default 20), a run starts in
the background window `auto`. TRIO_TRAIN=0 turns it off. If you set TRIO_ON_START it is used instead.
Config keys (see `trio setup`): TEAM_LOCAL_URL, TEAM_LOCAL_MODEL, TRIO_TEACHERS, TRIO_TRAIN,
TRIO_TRAIN_EVERY_HOURS, TRIO_LESSONS_MAX_BYTES.
"""
import argparse
import json
import os
import random
import re
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import trio_common as tc

MAX_LESSONS = 5
MAX_LESSON_CHARS = 300
TEACHER_TIMEOUT = 600
LOCK_STALE_SECONDS = 6 * 3600
EXCERPT_FILES = 6
EXCERPT_LINES = 60
EXCERPT_CHARS = 2500
CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".kt", ".swift", ".rb", ".php", ".c",
            ".h", ".cc", ".cpp", ".cs", ".sh", ".zsh", ".sql", ".md", ".html", ".css", ".scala", ".lua"}


def note(msg):
    print(msg, file=sys.stderr, flush=True)


# ---------- paths ---------------------------------------------------------------------------------

def train_dir():
    return tc.data_home() / "train"


def runs_dir():
    return train_dir() / "runs"


def stamp_path(root):
    return train_dir() / "stamps" / tc.project_slug(root)


def lock_dir():
    return train_dir() / "lock.d"


# ---------- parsing teacher output ----------------------------------------------------------------

SCORE_RE = re.compile(r"SCORE\s*[:=]\s*(\d+(?:\.\d+)?)\s*(?:/\s*10)?", re.I)


def parse_grade(text):
    """-> {"score": float|None, "corrections": str, "lessons": [str]}; score None when absent or out of range."""
    text = text or ""
    score = None
    m = SCORE_RE.search(text)
    if m:
        v = float(m.group(1))
        if 0 <= v <= 10:
            score = v
    corrections, lessons = "", []
    cm = re.search(r"CORRECTIONS\s*:\s*(.*?)(?=^\s*LESSONS\s*:|\Z)", text, re.S | re.I | re.M)
    if cm:
        corrections = cm.group(1).strip()
    lm = re.search(r"^\s*LESSONS\s*:\s*(.*)\Z", text, re.S | re.I | re.M)
    if lm:
        for line in lm.group(1).splitlines():
            b = re.match(r"^\s*(?:[-*]|\d+[.)])\s*(.+?)\s*$", line)
            if b:
                lessons.append(b.group(1))
    return {"score": score, "corrections": corrections[:2000], "lessons": lessons[:3]}


def parse_lessons(text, existing=()):
    """LESSON: lines -> at most MAX_LESSONS clean, non-duplicate lessons."""
    seen = {tc.norm_lesson(x) for x in existing}
    out = []
    for m in re.finditer(r"^\s*LESSON\s*:\s*(.+?)\s*$", text or "", re.M | re.I):
        t = " ".join(m.group(1).split())[:MAX_LESSON_CHARS]
        n = tc.norm_lesson(t)
        if len(n) < 8 or n in seen or tc.has_secret_shape(t):
            continue
        seen.add(n)
        out.append(t)
        if len(out) >= MAX_LESSONS:
            break
    return out


def parse_tasks(text, n):
    m = re.search(r"\[.*\]", text or "", re.S)
    if not m:
        return []
    try:
        items = json.loads(m.group(0))
    except ValueError:
        return []
    out = []
    for it in items if isinstance(items, list) else []:
        t = it.get("task") if isinstance(it, dict) else it
        if isinstance(t, str) and t.strip():
            clean, _ = clean_task(t.strip()[:4000])
            if clean is not None:
                out.append(clean)
        if len(out) >= n:
            break
    return out


def load_task_file(path):
    text = tc.read_text(path)
    stripped = text.strip()
    if stripped.startswith("["):
        try:
            items = json.loads(stripped)
            return [(i["task"] if isinstance(i, dict) else str(i)).strip() for i in items if i]
        except (ValueError, KeyError, TypeError):
            pass
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


# ---------- tasks from the repo -------------------------------------------------------------------

def clean_task(text):
    """-> (cleaned text, removed line count) or (None, removed) when too much of it looked secret."""
    clean, removed, total = tc.sanitize(text)
    return (None if tc.too_redacted(removed, total) else clean), removed


def pick_excerpts(root, files, stats=None):
    """A few short excerpts of source files, spread across the repo, with suspect lines removed."""
    cands = [f for f in files if Path(f).suffix.lower() in CODE_EXT and not tc.is_config_like(f)]
    if not cands:
        cands = files
    step = max(1, len(cands) // EXCERPT_FILES)
    out = []
    for f in cands[::step]:
        try:
            lines = (Path(root) / f).read_text(errors="replace").splitlines()[:EXCERPT_LINES]
        except OSError:
            continue
        body = "\n".join(lines)[:EXCERPT_CHARS]
        if not body.strip():
            continue
        body, removed, total = tc.sanitize(body)
        if stats is not None:
            stats["removed"] = stats.get("removed", 0) + removed
        if tc.too_redacted(removed, total):
            continue
        out.append((f, body))
        if len(out) >= EXCERPT_FILES:
            break
    return out


def task_prompt(root, files, n, stats=None):
    ex = pick_excerpts(root, files, stats)
    listing = "\n".join(files[:300])
    excerpts = "\n\n".join(f"### {f}\n```\n{b}\n```" for f, b in ex)
    return (f"You write practice tasks for a small local coding model that works on the repository "
            f"'{Path(root).name}'. Below are its file names and a few excerpts. Write {n} small, "
            f"self-contained tasks (a short question about the code's conventions, a tiny bug to spot, or a "
            f"small function to write in this repo's style). Each task must include every snippet the model "
            f"needs inside its own text, because the model cannot read files. Do not include secrets.\n"
            f"Reply with ONLY a JSON array of {n} strings.\n\n## Files\n{listing}\n\n## Excerpts\n{excerpts}\n")


# ---------- grading -------------------------------------------------------------------------------

def grade_prompt(task, attempt, lessons_text):
    return ("You are a strict but fair teacher grading a small local coding model's answer. Judge correctness "
            "and fit for the task.\nReply in EXACTLY this format:\nSCORE: <n>/10\nCORRECTIONS: <what was wrong "
            "or missing, brief>\nLESSONS:\n- <up to 3 short, general rules the model should follow next time, "
            "not specific to this one task>\n\n"
            f"## Task\n{task}\n\n## Model's answer\n{attempt}\n"
            + (f"\n## Lessons the model already had\n{lessons_text}\n" if lessons_text else ""))


def consolidate_prompt(proposals, current):
    return ("You maintain a short list of lessons that a small local coding model reads before every task. "
            f"Merge the proposals below into AT MOST {MAX_LESSONS} NEW lessons: general (useful beyond one "
            "task), concrete, one short sentence each (under 200 characters), not duplicating the current lessons, no secrets. Fewer is "
            "fine. Reply with ONLY lines of the form\nLESSON: <text>\n\n"
            f"## Current lessons\n{current or '(none)'}\n\n## Proposals from teachers\n"
            + "\n".join(f"- ({who}) {t}" for who, t in proposals) + "\n")


class Teachers:
    """Tracks which teachers are still usable in this run."""

    def __init__(self, names, timeout=TEACHER_TIMEOUT):
        self.names, self.dropped, self.timeout, self.calls, self.redacted = list(names), {}, timeout, 0, 0

    @property
    def active(self):
        return [t for t in self.names if t not in self.dropped]

    def drop(self, name, why):
        if name not in self.dropped:
            self.dropped[name] = why
            note(f"  teacher {name} dropped for this run: {why}")

    def call(self, name, prompt):
        """Every prompt bound for a cloud CLI goes through here: refused when it looks like it holds a secret."""
        clean, removed, total = tc.sanitize(prompt)
        if tc.too_redacted(removed, total):
            return "", f"blocked: not sent, {removed} of {total} lines looked like secrets"
        self.redacted += removed
        prompt = clean
        self.calls += 1
        with tempfile.TemporaryDirectory(prefix="trio_teach_") as empty:   # teachers see only what we send
            return tc.oneshot(name, prompt, empty, self.timeout, live_title="training: teacher call")


# ---------- logging -------------------------------------------------------------------------------

class Log:
    def __init__(self, path, run_id):
        self.path, self.run_id = path, run_id
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.fh = open(os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8", newline="\n")

    def write(self, type_, **kw):
        rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "run": self.run_id, "type": type_}
        rec.update(kw)
        self.fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.fh.flush()

    def close(self):
        self.fh.close()


def read_log(path):
    out = []
    for line in tc.read_text(path).splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def find_run(root, ref):
    d = runs_dir()
    slug = tc.project_slug(root)
    if ref == "last":
        runs = sorted(d.glob(f"*-{slug}.jsonl")) if d.is_dir() else []
        if not runs:
            return None
        return runs[-1]
    p = Path(ref)
    if p.is_file():
        return p
    if d.is_dir():
        hits = sorted(d.glob(f"{ref}*.jsonl"))
        if hits:
            return hits[-1]
    return None


def mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else None


def fmt(x):
    return "n/a" if x is None else f"{x:.2f}"


# ---------- the run -------------------------------------------------------------------------------

def run_train(root, tasks, teachers, log, dry_run, save_lessons=True):
    """Attempt + grade + (optionally) consolidate. Returns a summary dict."""
    current = tc.lessons_context(root)
    all_lessons_text = [t for _, t in tc.read_lessons(root)]
    system = "You are a concise, careful coding assistant."
    sysmsg = system + ("\n\n" + current if current else "")
    scores = {t: [] for t in teachers.names}
    proposals = []
    for i, task in enumerate(tasks):
        text, err = tc.local_chat([{"role": "system", "content": sysmsg}, {"role": "user", "content": task}],
                                  live_title=f"training task {i + 1} of {len(tasks)}")
        if not text:
            log.write("attempt", i=i, ok=False, error=err)
            note(f"  task {i + 1}: local model failed ({err})")
            continue
        both, removed, total = tc.sanitize(task + "\n" + text)
        if tc.too_redacted(removed, total):
            note(f"  task {i + 1}: not sent to teachers (more than a third of it looked like secrets)")
            log.write("attempt", i=i, ok=True, redacted_lines=removed, blocked=True)
            log.write("blocked", i=i, reason="too many suspect lines", redacted_lines=removed)
            continue
        task_c, r1, _ = tc.sanitize(task)
        text, r2, _ = tc.sanitize(text)
        log.write("attempt", i=i, ok=True, attempt=text, redacted_lines=r1 + r2)
        task = task_c
        act = teachers.active
        if not act:
            break
        with ThreadPoolExecutor(max_workers=len(act)) as ex:
            futs = {t: ex.submit(teachers.call, t, grade_prompt(task, text, current)) for t in act}
            results = {t: f.result() for t, f in futs.items()}
        for t, (out, e) in results.items():
            if not out and (e or "").startswith("blocked:"):
                log.write("blocked", i=i, teacher=t, reason=e)
                continue
            if not out:
                teachers.drop(t, e or "no answer")
                log.write("grade", i=i, teacher=t, score=None, error=e or "no answer")
                continue
            g = parse_grade(out)
            if g["score"] is None:
                teachers.drop(t, "no parsable SCORE: n/10 line")
                log.write("grade", i=i, teacher=t, score=None, error="unparsable", raw=out[:2000])
                continue
            scores[t].append(g["score"])
            proposals += [(t, x) for x in g["lessons"] if not tc.has_secret_shape(x)]   # lines with secrets never become lessons
            log.write("grade", i=i, teacher=t, score=g["score"], corrections=g["corrections"], lessons=g["lessons"])
    used = {t: v for t, v in scores.items() if v}
    overall = mean(s for v in used.values() for s in v)
    summary = {"teacher_means": {t: mean(v) for t, v in used.items()}, "overall": overall,
               "dropped": dict(teachers.dropped), "redacted_lines": teachers.redacted, "proposals": len(proposals), "lessons": [], "saved": 0}
    if not used:
        return summary
    if save_lessons and proposals:
        prompt = consolidate_prompt(proposals, "\n".join(f"- {t}" for t in all_lessons_text[:50]))
        for t in teachers.active:                    # first teacher that still answers does the merge
            out, e = teachers.call(t, prompt)
            if out:
                summary["lessons"] = parse_lessons(out, all_lessons_text)
                break
            note(f"  consolidation by {t} failed: {e}")
        for text in summary["lessons"]:
            log.write("lesson", text=text, saved=not dry_run)
        if summary["lessons"] and not dry_run:
            path = tc.append_lessons(root, summary["lessons"])
            summary["saved"], summary["lessons_path"] = len(summary["lessons"]), str(path)
    return summary


def print_summary(root, summary, log_path, dry_run, replay_of=None, before=None):
    tm = summary["teacher_means"]
    print(f"trio train: {Path(root).name}  (local model {tc.local_model()})")
    if tm:
        print("mean score  " + "  ".join(f"{t} {fmt(v)}" for t, v in tm.items()) + f"  overall {fmt(summary['overall'])}")
    else:
        print("mean score  none (no teacher returned a usable score)")
    for t, why in summary["dropped"].items():
        print(f"dropped     {t}: {why}")
    if replay_of:
        b, a = before.get("overall"), summary["overall"]
        delta = f"{a - b:+.2f}" if a is not None and b is not None else "n/a"
        print(f"replay of {replay_of}: overall {fmt(b)} -> {fmt(a)}  ({delta})")
        for t, v in tm.items():
            bt = before.get("teacher_means", {}).get(t)
            if bt is not None:
                print(f"            {t}: {fmt(bt)} -> {fmt(v)} ({v - bt:+.2f})")
    elif dry_run:
        print(f"lessons     {len(summary['lessons'])} proposed, NOT saved (--dry-run)")
        for t in summary["lessons"]:
            print(f"  - {t}")
    else:
        print(f"lessons     {summary['saved']} saved" + (f" -> {summary['lessons_path']}" if summary['saved'] else ""))
        for t in summary["lessons"]:
            print(f"  - {t}")
    print(f"log         {log_path}")


# ---------- automatic runs ------------------------------------------------------------------------

def auto_enabled():
    """Automatic runs need consent: only an explicit TRIO_TRAIN=1 in the config file written by `trio setup`
    turns them on. The environment can only switch them off."""
    if tc.truthy_off(os.environ.get("TRIO_TRAIN", "1")):
        return False
    return tc.load_config().get("TRIO_TRAIN", "").strip() == "1"


def interval_seconds():
    return max(0.0, tc.env_float("TRIO_TRAIN_EVERY_HOURS", 20.0)) * 3600


def auto_due(root, now=None):
    now = time.time() if now is None else now
    try:
        last = float(tc.read_text(stamp_path(root)).strip())
    except (OSError, ValueError):
        return True
    return now - last >= interval_seconds()


def _pid_alive_windows(pid):
    """os.kill(pid, 0) would send Ctrl-C to that process on Windows, so ask the process table instead."""
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = ctypes.c_void_p
    handle = k32.OpenProcess(0x1000, False, int(pid))        # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return k32.GetLastError() == 5                         # access denied: it exists, it is not ours
    try:
        code = ctypes.c_uint32()
        if not k32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
            return True
        return code.value == 259                               # STILL_ACTIVE
    finally:
        k32.CloseHandle(ctypes.c_void_p(handle))


def pid_alive(pid):
    if tc.is_windows():
        return _pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def acquire_lock(now=None):
    """One training run at a time on this machine. Returns True when we hold the lock."""
    now = time.time() if now is None else now
    d = lock_dir()
    d.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            d.mkdir()
            tc.write_text(d / "pid", str(os.getpid()))
            return True
        except FileExistsError:
            try:
                pid = int(tc.read_text(d / "pid").strip())
            except (OSError, ValueError):
                pid = 0
            try:
                age = now - d.stat().st_mtime
            except OSError:
                age = 0
            if pid and pid_alive(pid) and age < LOCK_STALE_SECONDS:
                return False
            shutil.rmtree(d, ignore_errors=True)   # stale: its owner is gone
    return False


def release_lock():
    shutil.rmtree(lock_dir(), ignore_errors=True)


def default_teachers(arg=None):
    wanted = [x.strip() for x in (arg or os.environ.get("TRIO_TEACHERS", "")).split(",") if x.strip()]
    wanted = [w for w in wanted if w in tc.CLOUD_CLIS] or list(tc.TEACHER_ORDER)
    return [w for w in wanted if shutil.which(w)]


def auto_ready(root):
    """Why an automatic run would not start now, or None when it should."""
    if not auto_enabled():
        return "background training is off (enable it with `trio setup --train`)"
    if os.environ.get("TRIO_ON_START"):
        return "TRIO_ON_START is set and used instead"
    if not tc.is_git_repo(root):
        return "not a git repo"
    if not default_teachers():
        return "no teacher CLI installed"
    if tc.local_models(timeout=1) is None:
        return "no local model answering"
    if not auto_due(root):
        return "ran recently"
    return None


# ---------- main ----------------------------------------------------------------------------------

def build_parser():
    ap = argparse.ArgumentParser(prog="trio train", add_help=False)
    ap.add_argument("-h", "--help", action="store_true")
    ap.add_argument("--tasks", type=int, default=None)
    ap.add_argument("--task-file")
    ap.add_argument("--replay", metavar="RUN|last")
    ap.add_argument("--teachers")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--auto", action="store_true")
    ap.add_argument("--auto-check", action="store_true")
    return ap


def main(argv=None):
    tc.apply_config()
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    if args.help:
        print(__doc__)
        return 0
    root = tc.project_root()
    if args.auto_check:
        why = auto_ready(root)
        if why:
            note(f"trio train: no automatic run ({why})")
        return 1 if why else 0
    if args.auto:
        why = auto_ready(root)
        if why:
            note(f"trio train: skipped ({why})")
            return 0
        if not acquire_lock():
            note("trio train: another run is in progress")
            return 0
        try:
            stamp_path(root).parent.mkdir(parents=True, exist_ok=True)
            tc.write_text(stamp_path(root), str(time.time()))     # stamp first: a failing run is not retried hot
            return do_train(root, args, auto=True)
        finally:
            release_lock()
    if not acquire_lock():
        note("trio train: another training run is in progress; try again later")
        return 1
    try:
        return do_train(root, args)
    finally:
        release_lock()


def do_train(root, args, auto=False):
    names = default_teachers(args.teachers)
    if not names:
        note("trio train: no teacher available (install and log in to at least one of grok, gemini, codex, claude)")
        return 1
    if tc.local_models() is None:
        note(f"trio train: no local model answering at {tc.local_url()} (start Ollama, or set TEAM_LOCAL_URL)")
        return 1
    note("trio train: " + tc.TRAIN_NOTICE.format(teachers=", ".join(names)))     # before any cloud call
    teachers = Teachers(names, tc_timeout())
    run_id = time.strftime("%Y%m%d-%H%M%S") + f"{int(time.time() * 1000) % 1000:03d}"
    slug = tc.project_slug(root)
    replay_of, before = None, None
    excerpt_stats, task_removed = {}, []
    tasks = []
    if args.replay:
        prev = find_run(root, args.replay)
        if prev is None:
            note(f"trio train: no earlier run matches '{args.replay}'")
            return 1
        recs = read_log(prev)
        tasks = [r["task"] for r in recs if r.get("type") == "task" and r.get("task")]
        summ = [r for r in recs if r.get("type") == "summary"]
        before = summ[-1] if summ else {}
        if before.get("overall") is None:
            sc = [r["score"] for r in recs if r.get("type") == "grade" and r.get("score") is not None]
            before = {"overall": mean(sc), "teacher_means": {}}
        if not tasks:
            note(f"trio train: {prev.name} holds no tasks")
            return 1
        replay_of = prev.name
    elif args.task_file:
        try:
            tasks = load_task_file(args.task_file)
        except OSError as e:
            note(f"trio train: cannot read {args.task_file}: {e}")
            return 1
        tasks = tasks[:args.tasks or 50]
    else:
        if not tc.is_git_repo(root):
            note("trio train: run it inside a git repo (or pass --task-file)")
            return 1
        n = max(1, min(10, args.tasks or 3))
        files = tc.shareable_files(root)
        if not files:
            note("trio train: no shareable text files in this repo")
            return 1
        prompt = task_prompt(root, files, n, excerpt_stats)
        for t in names:
            out, e = teachers.call(t, prompt)
            tasks = parse_tasks(out, n) if out else []
            if tasks:
                break
            teachers.drop(t, e or "returned no usable tasks")
    cleaned = []
    for t in tasks:                       # every task source (teacher, file, replay) gets the same treatment
        c, removed = clean_task(t)
        if c is None:
            note("  one task dropped: more than a third of it looked like secrets")
        else:
            cleaned.append(c)
            task_removed.append(removed)
    tasks = cleaned
    if not tasks:
        note("trio train: no tasks to practise on")
        return 1
    log_path = runs_dir() / f"{run_id}-{slug}.jsonl"
    log = Log(log_path, run_id)
    try:
        log.write("start", project=Path(root).name, model=tc.local_model(), teachers=names,
                  dry_run=args.dry_run, replay=replay_of,
                  excerpt_lines_removed=excerpt_stats.get("removed", 0))
        for i, t in enumerate(tasks):
            log.write("task", i=i, task=t, redacted_lines=task_removed[i])
        note(f"trio train: {len(tasks)} task(s), teachers {', '.join(names)}"
             + ("  [dry run]" if args.dry_run else ""))
        summary = run_train(root, tasks, teachers, log, args.dry_run, save_lessons=not replay_of)
        log.write("summary", **summary)
    finally:
        log.close()
    print_summary(root, summary, log_path, args.dry_run, replay_of, before)
    if summary["overall"] is None:
        note("trio train: no teacher produced a usable grade")
        return 1
    return 0


def tc_timeout():
    return tc.env_float("TRIO_TEACHER_TIMEOUT", TEACHER_TIMEOUT)
