import os, sys, subprocess, tempfile, textwrap
d = tempfile.mkdtemp()
dump = os.path.join(d, "dump.py")
open(dump, "w").write("import sys, json\nsys.stdout.write(json.dumps(sys.argv[1:]) + '\\n')\n")
shim = os.path.join(d, "dumpy.cmd")
with open(shim, "w", newline="") as f:
    f.write('@echo off\r\n"%s" "%s" %%*\r\n' % (sys.executable, dump))
tests = ["a b", "x&y", '"x" | calc', "%PATH%", "a^b", 'say "hi"', "a&echo PWNED>marker", "100%", "!x!", "\u00fcn\u00ef", "line1\nline2", "%NOPE_NOT_SET%"]
for t in tests:
    r = subprocess.run([shim, t], capture_output=True, text=True, cwd=d)
    print("LIST", repr(t), "->", r.returncode, repr(r.stdout.strip()[:200]), repr(r.stderr.strip()[:150]))
print("marker exists:", os.path.exists(os.path.join(d, "marker")), os.listdir(d))
# user-typed style quoting through cmd /c
for t in ["a b", "x&y", "x | y", "%PATH%", "a^b", "%NOPE_NOT_SET%"]:
    r = subprocess.run('cmd /c ""%s" "%s""' % (shim, t), capture_output=True, text=True, cwd=d)
    print("CMD", repr(t), "->", r.returncode, repr(r.stdout.strip()[:200]))
# pwsh
for t in ["a b", "x&y", "%PATH%", "a^b", "%NOPE_NOT_SET%", 'say "hi"']:
    for ps in ("powershell", "pwsh"):
        r = subprocess.run([ps, "-NoProfile", "-Command", "& '%s' '%s'" % (shim, t.replace("'", "''"))], capture_output=True, text=True, cwd=d)
        print(ps.upper(), repr(t), "->", r.returncode, repr(r.stdout.strip()[:200]), repr(r.stderr.strip()[:100]))
# exit code and stdin through cmd shim
echo = os.path.join(d, "ex.py")
open(echo, "w").write("import sys; sys.stdout.buffer.write(sys.stdin.buffer.read()); sys.exit(3)\n")
shim2 = os.path.join(d, "ex.cmd")
with open(shim2, "w", newline="") as f:
    f.write('@"%s" "%s" %%*\r\n' % (sys.executable, echo))
r = subprocess.run([shim2], input=b"a\nb\r\n\xc3\xbc", capture_output=True)
print("EXITCODE", r.returncode, r.stdout)
# LF-only shim file works?
shim3 = os.path.join(d, "lf.cmd")
with open(shim3, "w", newline="") as f:
    f.write('@echo off\n"%s" "%s" %%*\n' % (sys.executable, dump))
r = subprocess.run([shim3, "a b"], capture_output=True, text=True)
print("LF shim", r.returncode, r.stdout.strip(), r.stderr.strip()[:100])
# taskkill tree test
import time
gc = os.path.join(d, "gc.py")
open(gc, "w").write("import time, sys\ntime.sleep(60)\n")
par = os.path.join(d, "par.py")
open(par, "w").write("import subprocess, sys, time\nsubprocess.Popen([sys.executable, %r])\nopen(%r,'w').write('up')\ntime.sleep(60)\n" % (gc, os.path.join(d, "up")))
p = subprocess.Popen([sys.executable, par], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
for _ in range(50):
    if os.path.exists(os.path.join(d, "up")): break
    time.sleep(0.1)
time.sleep(0.5)
tk = os.path.join(os.environ["SystemRoot"], "System32", "taskkill.exe")
r = subprocess.run([tk, "/T", "/F", "/PID", str(p.pid)], capture_output=True, text=True)
print("taskkill", r.returncode, r.stdout.strip(), r.stderr.strip())
print("poll", p.wait(5))
