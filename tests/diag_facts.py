import os, sys, tempfile, locale, ctypes, subprocess
print("python", sys.version)
print("tempdir", tempfile.gettempdir(), "real", os.path.realpath(tempfile.gettempdir()))
print("preferred enc", locale.getpreferredencoding(), "stdout enc", sys.stdout.encoding, "PYTHONUTF8", os.environ.get("PYTHONUTF8"))
nul = os.open(os.devnull, os.O_RDONLY)
print("isatty(NUL)", os.isatty(nul))
r = subprocess.run([sys.executable, "-c", "import os,sys;print('child isatty0', os.isatty(0))"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
print(r.stdout.strip())
r = subprocess.run([sys.executable, "-c", "import os,sys,stat;print('child fstat0', stat.S_ISFIFO(os.fstat(0).st_mode), stat.S_ISCHR(os.fstat(0).st_mode), stat.S_ISREG(os.fstat(0).st_mode))"], input="x", capture_output=True, text=True)
print(r.stdout.strip())
print("home", os.path.expanduser("~"), os.environ.get("USERPROFILE"), os.environ.get("HOME"))
print("SystemRoot", os.environ.get("SystemRoot"))
import shutil
for n in ("wt","git","taskkill","cmd","py","python","claude","gemini","codex","grok","tmux","node","npm"):
    print("which", n, shutil.which(n))
