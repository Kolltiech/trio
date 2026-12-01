"""Writes a real .exe launcher for every trio command, next to the scripts (used by install.ps1 on Windows).

    python trio_mkexe.py <folder with the scripts>

A .cmd launcher is parsed by cmd.exe, which runs `&` and `|` that sit after a stray quote in an argument; an .exe
launcher hands the arguments to Python untouched, cmd.exe never sees them. The launcher is the script launcher
that pip (or distlib) ships, taken from the Python that runs this file: nothing binary lives in this repo.
Exit 0 = done; 3 = no launcher code available here; 4 = something else went wrong (install.ps1 then falls back
to .cmd launchers and says so).
"""
import os
import sys

COMMANDS = {"trio": "agents", "agents": "agents", "team": "team", "gask": "gask", "xask": "xask", "cask": "cask",
            "lask": "lask", "trio-setup": "trio-setup", "trio-train": "trio-train", "trio-mcp": "trio-mcp",
            "trio-statusline": "trio-statusline", "trio-layout": "trio-layout", "trio-live": "trio-live"}

# The launcher runs `python.exe <name>.exe args`; this code then runs the script that sits beside the .exe.
TEMPLATE = """# -*- coding: utf-8 -*-
import os, runpy, sys
if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(sys.argv[0]))
    target = os.path.join(here, "%(module)s".replace("_", "-"))
    sys.argv[0] = target
    sys.path.insert(0, here)
    runpy.run_path(target, run_name="__main__")
"""


def main(argv):
    if len(argv) != 1 or not os.path.isdir(argv[0]):
        print("usage: trio_mkexe.py <folder>", file=sys.stderr)
        return 4
    try:
        from pip._vendor.distlib.scripts import ScriptMaker
    except Exception:
        try:
            from distlib.scripts import ScriptMaker
        except Exception:
            print("no script launcher code (pip or distlib) in this Python", file=sys.stderr)
            return 3
    try:
        sm = ScriptMaker(argv[0], argv[0])
        sm.variants = {""}
        sm.clobber = True
        sm.script_template = TEMPLATE
        sm.executable = sys.executable
        for name, script in COMMANDS.items():
            if not os.path.isfile(os.path.join(argv[0], script)):
                continue
            made = sm.make("%s = %s:main" % (name, script.replace("-", "_")))
            if not any(str(m).lower().endswith(".exe") for m in made):
                print("no .exe was made for %s" % name, file=sys.stderr)
                return 4
    except Exception as e:
        print("could not make the launchers: %s" % e, file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
