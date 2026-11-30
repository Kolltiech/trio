"""lask "question" [< file]  - one-shot answer from your local model (Ollama-compatible), no cloud, no quota.

  lask "what does this function do?" < src/util.py
  git diff | lask "write a commit message"
  lask -i                 minimal interactive chat
  lask -i shows an estimated context use (tokens / window, %) after each answer; /clear resets it
  lask --lessons          print the lessons that would be injected for this repo, then exit
  lask --available        exit 0 if the local model endpoint answers (used by trio)

The lessons that `trio train` collected for the repo you are in are added as system context
(newest first, at most TRIO_LESSONS_MAX_BYTES, default 6000). The model gets no tools and no file access.
Endpoint and model: TEAM_LOCAL_URL / TEAM_LOCAL_MODEL (environment or `trio setup`).
"""
import sys

import trio_common as tc


def system_prompt(root):
    base = "You are a concise, careful coding assistant. Say so when you are unsure."
    lessons = tc.lessons_context(root)
    return base + ("\n\n" + lessons if lessons else "")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    tc.apply_config()
    if argv and argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if argv and argv[0] == "--available":
        return 0 if tc.local_models() is not None else 1
    root = tc.project_root()
    if argv and argv[0] == "--lessons":
        text = tc.lessons_context(root)
        print(text if text else f"(no lessons yet for {root.name}; run `trio train`)", end="" if text else "\n")
        return 0
    if tc.local_models() is None:
        print(f"lask: no local model answering at {tc.local_url()} (start Ollama, or set TEAM_LOCAL_URL)",
              file=sys.stderr)
        return 1
    system = [{"role": "system", "content": system_prompt(root)}]
    if argv and argv[0] in ("-i", "--interactive"):
        history = list(system)
        print(f"lask: {tc.local_model()} (lessons: {len(tc.read_lessons(root))}). /exit or Ctrl-D to quit.")
        while True:
            try:
                line = input("lask> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return 0
            if not line:
                continue
            if line in ("/exit", "/quit"):
                return 0
            if line == "/clear":
                history = list(system)
                print("[conversation cleared]")
                continue
            history.append({"role": "user", "content": line})
            text, err = tc.local_chat(history)
            if err:
                history.pop()
                print(f"lask: {err}", file=sys.stderr)
                continue
            history.append({"role": "assistant", "content": text})
            print(text)
            print(f"[{tc.context_line(tc.estimate_tokens(history), tc.LOCAL_CTX)}; estimate. /clear starts over]")
    question = " ".join(argv).strip()
    piped = tc.read_piped()
    if not question and not piped.strip():
        print(__doc__)
        return 0
    prompt = question + (f"\n\n{piped}" if piped.strip() else "")
    text, err = tc.local_chat(system + [{"role": "user", "content": prompt}], live_title=question or "piped input")
    if err:
        print(f"lask: {err}", file=sys.stderr)
        return 1
    print(text)
    return 0
