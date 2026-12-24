"""Build dist/s4mp_bridge.ts4script.

The Sims 4 loads compiled Python 3.7 bytecode (.pyc) from a zip renamed to
.ts4script, so this needs a Python 3.7 interpreter. It is found with
`py -3.7`, `uv python find 3.7`, or the S4MP_PY37 environment variable.

    py tools\\build_bridge.py            build
    py tools\\build_bridge.py --install  build and copy into the game's Mods\\S4MP
"""

import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist")
OUT = os.path.join(DIST, "s4mp_bridge.ts4script")

# (source file, path inside the .ts4script without extension)
SOURCES = [(os.path.join(ROOT, "common", "s4mp_protocol.py"), "s4mp_protocol")]
for n in sorted(os.listdir(os.path.join(ROOT, "bridge", "s4mp_bridge"))):
    if n.endswith(".py"):
        SOURCES.append((os.path.join(ROOT, "bridge", "s4mp_bridge", n), "s4mp_bridge/" + n[:-3]))

COMPILE_SNIPPET = r"""
import py_compile, sys
assert sys.version_info[:2] == (3, 7), sys.version
args = sys.argv[1:]
for src, dst in zip(args[0::2], args[1::2]):
    py_compile.compile(src, cfile=dst, doraise=True)
"""


def find_py37():
    env = os.environ.get("S4MP_PY37")
    if env and os.path.exists(env):
        return [env]
    for cmd in (["py", "-3.7"], ["python3.7"]):
        try:
            out = subprocess.run(cmd + ["-c", "import sys;print(sys.version_info[:2])"],
                                 capture_output=True, text=True, timeout=20)
            if out.returncode == 0 and "(3, 7)" in out.stdout:
                return cmd
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        out = subprocess.run(["uv", "python", "find", "3.7"], capture_output=True, text=True, timeout=30)
        path = out.stdout.strip()
        if out.returncode == 0 and path and os.path.exists(path):
            return [path]
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def build():
    py37 = find_py37()
    if not py37:
        sys.exit("Python 3.7 not found. Install it (for example: uv python install 3.7) "
                 "or set S4MP_PY37 to a python.exe 3.7.")
    tmp = tempfile.mkdtemp(prefix="s4mp_build_")
    try:
        args = []
        for src, arc in SOURCES:
            dst = os.path.join(tmp, arc.replace("/", os.sep) + ".pyc")
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            args += [src, dst]
        subprocess.run(py37 + ["-c", COMPILE_SNIPPET] + args, check=True)
        os.makedirs(DIST, exist_ok=True)
        with zipfile.ZipFile(OUT + ".tmp", "w", zipfile.ZIP_STORED) as z:
            for _src, arc in SOURCES:
                z.write(os.path.join(tmp, arc.replace("/", os.sep) + ".pyc"), arc + ".pyc")
        os.replace(OUT + ".tmp", OUT)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("built", OUT, "(%d modules)" % len(SOURCES))


def install():
    sys.path.insert(0, os.path.join(ROOT, "companion"))
    import sims4_paths
    user = sims4_paths.find_user_dir()
    if not user:
        sys.exit("Sims 4 user folder not found.")
    d = os.path.join(user, "Mods", "S4MP")
    os.makedirs(d, exist_ok=True)
    shutil.copy2(OUT, os.path.join(d, os.path.basename(OUT)))
    print("installed to", d)


if __name__ == "__main__":
    build()
    if "--install" in sys.argv:
        install()
