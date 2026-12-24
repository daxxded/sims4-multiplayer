"""Build the release: installer, portable zip and checksums in release/.

    py tools\\build_release.py

Steps: in-game mod (Python 3.7) -> tests -> app folder (PyInstaller, in
.venv-build) -> installer (Inno Setup) -> portable zip -> SHA256SUMS.txt
-> Microsoft Defender scan of everything that ships.
"""

import hashlib
import os
import shutil
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "common"))
import s4mp_protocol as P  # noqa: E402

VERSION = P.APP_VERSION
PKG = os.path.join(ROOT, "packaging")
BUILD = os.path.join(ROOT, "build")
RELEASE = os.path.join(ROOT, "release")
APP_DIR = os.path.join(BUILD, "app", "Sims4Multiplayer")
VENV_PY = os.path.join(ROOT, ".venv-build", "Scripts", "python.exe")
ISCC_CANDIDATES = [os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Inno Setup 6", "ISCC.exe"),
                   r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"]

VERSION_INFO = """VSVersionInfo(
  ffi=FixedFileInfo(filevers=({v}, 0), prodvers=({v}, 0), mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'S4MP fan project'),
      StringStruct('FileDescription', 'Sims 4 Multiplayer companion app'),
      StringStruct('FileVersion', '{s}'),
      StringStruct('InternalName', 'Sims4Multiplayer'),
      StringStruct('LegalCopyright', 'Fan project. Not affiliated with Electronic Arts or Maxis.'),
      StringStruct('OriginalFilename', 'Sims4Multiplayer.exe'),
      StringStruct('ProductName', 'Sims 4 Multiplayer'),
      StringStruct('ProductVersion', '{s}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""


def run(cmd, **kw):
    print(">", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=ROOT, **kw)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    if not os.path.exists(VENV_PY):
        sys.exit("Missing .venv-build. Create it: py -m venv .venv-build && "
                 ".venv-build\\Scripts\\python -m pip install pyinstaller pillow")
    iscc = next((p for p in ISCC_CANDIDATES if os.path.exists(p)), None)
    if not iscc:
        sys.exit("Inno Setup 6 not found (winget install JRSoftware.InnoSetup).")

    # 1. in-game mod and tests
    run([sys.executable, os.path.join("tools", "build_bridge.py")])
    run([sys.executable, "-m", "unittest", "discover", "-q", "tests"])

    # 2. icon and version resource
    run([VENV_PY, os.path.join(PKG, "make_icon.py")])
    parts = [int(x) for x in VERSION.split(".")] + [0] * 4
    os.makedirs(BUILD, exist_ok=True)
    vfile = os.path.join(BUILD, "version_info.txt")
    with open(vfile, "w", encoding="utf-8") as f:
        f.write(VERSION_INFO.format(v=", ".join(str(x) for x in parts[:3]), s=VERSION))

    # 3. the app as a folder (not one-file: unpacking exes look suspicious to antivirus)
    shutil.rmtree(os.path.join(BUILD, "app"), ignore_errors=True)
    run([VENV_PY, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--onedir",
         "--name", "Sims4Multiplayer", "--icon", os.path.join(PKG, "s4mp.ico"),
         "--version-file", vfile, "--paths", os.path.join(ROOT, "common"),
         "--paths", os.path.join(ROOT, "companion"),
         "--add-data", "%s;." % os.path.join(ROOT, "dist", "s4mp_bridge.ts4script"),
         "--distpath", os.path.join(BUILD, "app"), "--workpath", os.path.join(BUILD, "work"),
         "--specpath", BUILD, os.path.join(ROOT, "companion", "s4mp_app.py")])
    for doc in ("README.md",):
        shutil.copy2(os.path.join(ROOT, doc), APP_DIR)
    shutil.copy2(os.path.join(PKG, "installer_info.txt"), os.path.join(APP_DIR, "WHAT_THIS_DOES.txt"))

    # 4. installer
    os.makedirs(RELEASE, exist_ok=True)
    run([iscc, "/Q", "/DAppVersion=%s" % VERSION, "/DSourceDir=%s" % APP_DIR, os.path.join(PKG, "installer.iss")])
    setup = os.path.join(RELEASE, "Sims4Multiplayer-Setup-%s.exe" % VERSION)

    # 5. portable zip for people who prefer no installer
    portable = os.path.join(RELEASE, "Sims4Multiplayer-%s-portable.zip" % VERSION)
    with zipfile.ZipFile(portable, "w", zipfile.ZIP_DEFLATED) as z:
        for root, _dirs, files in os.walk(APP_DIR):
            for n in files:
                p = os.path.join(root, n)
                z.write(p, os.path.join("Sims4Multiplayer", os.path.relpath(p, APP_DIR)))

    # 6. names without a version, so .../releases/latest/download/<name> always works
    stable_setup = os.path.join(RELEASE, "Sims4Multiplayer-Setup.exe")
    stable_zip = os.path.join(RELEASE, "Sims4Multiplayer-portable.zip")
    shutil.copy2(setup, stable_setup)
    shutil.copy2(portable, stable_zip)

    # 7. checksums
    sums = os.path.join(RELEASE, "SHA256SUMS.txt")
    with open(sums, "w", encoding="utf-8") as f:
        for p in (setup, portable, stable_setup, stable_zip, os.path.join(ROOT, "dist", "s4mp_bridge.ts4script")):
            f.write("%s  %s\n" % (sha256(p), os.path.basename(p)))
    shutil.copy2(os.path.join(ROOT, "dist", "s4mp_bridge.ts4script"), RELEASE)

    # 8. antivirus scan of what ships
    mp = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Windows Defender", "MpCmdRun.exe")
    if os.path.exists(mp):
        for target in (RELEASE, APP_DIR):
            r = subprocess.run([mp, "-Scan", "-ScanType", "3", "-File", target, "-DisableRemediation"],
                               capture_output=True, text=True)
            print("Defender scan of %s: %s" % (os.path.basename(target),
                                               "no threats found" if r.returncode == 0 else "CHECK: " + r.stdout[-300:]))
    print("\nRelease ready in", RELEASE)
    for n in sorted(os.listdir(RELEASE)):
        print("  %-45s %8.1f MB" % (n, os.path.getsize(os.path.join(RELEASE, n)) / 1e6))


if __name__ == "__main__":
    main()
