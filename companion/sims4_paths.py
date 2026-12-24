"""Finds The Sims 4 on this PC, for both the EA app and Steam.

The user folder (Mods, Saves, Options.ini) lives under
Documents\\Electronic Arts\\<localized name> for both stores. The folder name
depends on the game language ("The Sims 4", "Die Sims 4", "Les Sims 4", ...),
and Documents may be redirected (OneDrive), so we ask Windows for the real
Documents path and then look for the folder by its contents.
"""

import os
import re
import subprocess
import sys

STEAM_APP_ID = "1222670"
GAME_EXE = "TS4_x64.exe"
PACK_RE = re.compile(r"^(EP|GP|SP|FP)\d\d$", re.IGNORECASE)
VERSION_RE = re.compile(rb"\d+\.\d+\.\d+\.\d+")


def documents_dir():
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                            ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

            # FOLDERID_Documents {FDD39AD0-238F-46AF-ADB4-6C85480369C7}
            fid = GUID(0xFDD39AD0, 0x238F, 0x46AF,
                       (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7))
            out = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(out)) == 0:
                path = out.value
                ctypes.windll.ole32.CoTaskMemFree(out)
                if path:
                    return path
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Documents")


def _looks_like_user_dir(path):
    return any(os.path.exists(os.path.join(path, n)) for n in ("Options.ini", "Mods", "Saves", "GameVersion.txt"))


def find_user_dir(override=None):
    """Return the Sims 4 user folder, or None."""
    if override and os.path.isdir(override):
        return override
    ea = os.path.join(documents_dir(), "Electronic Arts")
    if not os.path.isdir(ea):
        return None
    candidates = []
    for name in os.listdir(ea):
        path = os.path.join(ea, name)
        if os.path.isdir(path) and "4" in name and _looks_like_user_dir(path):
            candidates.append(path)
    if not candidates:
        return None
    # Prefer the English name, then the one with Options.ini (the active one).
    candidates.sort(key=lambda p: (os.path.basename(p) != "The Sims 4",
                                   not os.path.exists(os.path.join(p, "Options.ini"))))
    return candidates[0]


def game_version(user_dir):
    """Read GameVersion.txt (a few binary bytes then e.g. 1.110.311.1020)."""
    if not user_dir:
        return None
    path = os.path.join(user_dir, "GameVersion.txt")
    try:
        with open(path, "rb") as f:
            m = VERSION_RE.search(f.read())
        return m.group(0).decode("ascii") if m else None
    except OSError:
        return None


# ---- install folder and store ----------------------------------------------

def _reg_value(root, key, value):
    try:
        import winreg
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(root, key, 0, winreg.KEY_READ | view) as k:
                    return winreg.QueryValueEx(k, value)[0]
            except OSError:
                continue
    except ImportError:
        pass
    return None


def steam_libraries():
    try:
        import winreg
    except ImportError:
        return []
    steam = _reg_value(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath") or \
        _reg_value(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath")
    if not steam:
        return []
    libs = [os.path.normpath(steam)]
    vdf = os.path.join(steam, "steamapps", "libraryfolders.vdf")
    try:
        with open(vdf, "r", encoding="utf-8", errors="replace") as f:
            for m in re.finditer(r'"path"\s+"([^"]+)"', f.read()):
                p = os.path.normpath(m.group(1).replace("\\\\", "\\"))
                if p not in libs:
                    libs.append(p)
    except OSError:
        pass
    return libs


def find_steam_install():
    for lib in steam_libraries():
        acf = os.path.join(lib, "steamapps", "appmanifest_%s.acf" % STEAM_APP_ID)
        if os.path.exists(acf):
            try:
                with open(acf, "r", encoding="utf-8", errors="replace") as f:
                    m = re.search(r'"installdir"\s+"([^"]+)"', f.read())
                name = m.group(1) if m else "The Sims 4"
            except OSError:
                name = "The Sims 4"
            path = os.path.join(lib, "steamapps", "common", name)
            if os.path.isdir(path):
                return path
    return None


def find_install(override=None):
    """Return (install_dir, store) where store is 'steam', 'ea' or None."""
    if override and os.path.isdir(override):
        return override, _store_of(override)
    steam = find_steam_install()
    if steam:
        return steam, "steam"
    try:
        import winreg
        reg = _reg_value(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Maxis\The Sims 4", "Install Dir")
    except ImportError:
        reg = None
    if reg and os.path.isdir(reg):
        return os.path.normpath(reg), _store_of(reg)
    for guess in (r"C:\Program Files\EA Games\The Sims 4",
                  r"C:\Program Files (x86)\Origin Games\The Sims 4"):
        if os.path.isdir(guess):
            return guess, "ea"
    return None, None


def _store_of(path):
    norm = os.path.normcase(os.path.normpath(path))
    for lib in steam_libraries():
        if norm.startswith(os.path.normcase(lib)):
            return "steam"
    return "ea"


def installed_packs(install_dir):
    if not install_dir or not os.path.isdir(install_dir):
        return []
    return sorted(n.upper() for n in os.listdir(install_dir)
                  if PACK_RE.match(n) and os.path.isdir(os.path.join(install_dir, n)))


def game_exe(install_dir):
    if not install_dir:
        return None
    for sub in (("Game", "Bin"), ("Game", "Bin_LE")):
        p = os.path.join(install_dir, *sub, GAME_EXE)
        if os.path.exists(p):
            return p
    return None


def launch_game(install_dir, store):
    """Start the game the way its store expects. Returns an error string or None."""
    try:
        if store == "steam":
            os.startfile("steam://rungameid/%s" % STEAM_APP_ID)
            return None
        exe = game_exe(install_dir)
        if not exe:
            return "Could not find %s in the install folder." % GAME_EXE
        # The EA app notices the launch and signs the game in by itself.
        subprocess.Popen([exe], cwd=os.path.dirname(exe))
        return None
    except Exception as e:  # noqa: BLE001 - shown to the user
        return str(e)


def game_running():
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq %s" % GAME_EXE, "/NH"],
                             capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return GAME_EXE.lower() in out.lower()
    except Exception:
        return False


# ---- Options.ini: script mods must be enabled ------------------------------

def read_mod_options(user_dir):
    """Return dict with 'modsdisabled' and 'scriptmodsenabled' as ints, or {}."""
    path = os.path.join(user_dir or "", "Options.ini")
    out = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r"\s*(modsdisabled|scriptmodsenabled)\s*=\s*(\d+)", line, re.IGNORECASE)
                if m:
                    out[m.group(1).lower()] = int(m.group(2))
    except OSError:
        pass
    return out


def mods_ready(user_dir):
    opts = read_mod_options(user_dir)
    return opts.get("modsdisabled", 0) == 0 and opts.get("scriptmodsenabled", 0) == 1


def enable_script_mods(user_dir):
    """Turn on custom content and script mods in Options.ini (game must be closed)."""
    path = os.path.join(user_dir, "Options.ini")
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    seen = set()
    for i, line in enumerate(lines):
        m = re.match(r"(\s*)(modsdisabled|scriptmodsenabled)\s*=", line, re.IGNORECASE)
        if m:
            key = m.group(2).lower()
            seen.add(key)
            lines[i] = "%s%s = %d\n" % (m.group(1), key, 0 if key == "modsdisabled" else 1)
    missing = [k for k in ("modsdisabled", "scriptmodsenabled") if k not in seen]
    if missing:
        idx = next((i + 1 for i, l in enumerate(lines) if l.strip().lower() == "[options]"), len(lines))
        for k in missing:
            lines.insert(idx, "%s = %d\n" % (k, 0 if k == "modsdisabled" else 1))
    with open(path + ".s4mp_tmp", "w", encoding="utf-8") as f:
        f.writelines(lines)
    os.replace(path + ".s4mp_tmp", path)


def saves(user_dir):
    """List save slots: [(filename, size, mtime)] newest first."""
    d = os.path.join(user_dir or "", "Saves")
    if not os.path.isdir(d):
        return []
    out = []
    for n in os.listdir(d):
        if re.match(r"^Slot_[0-9a-fA-F]{8}\.save$", n):
            st = os.stat(os.path.join(d, n))
            out.append((n, st.st_size, st.st_mtime))
    out.sort(key=lambda x: -x[2])
    return out


class Sims4Info(object):
    """Snapshot of everything we know about the local game."""

    def __init__(self, user_override=None, install_override=None):
        self.user_dir = find_user_dir(user_override)
        self.install_dir, self.store = find_install(install_override)
        self.version = game_version(self.user_dir)
        self.packs = installed_packs(self.install_dir)

    @property
    def mods_dir(self):
        return os.path.join(self.user_dir, "Mods") if self.user_dir else None

    def summary(self):
        store = {"steam": "Steam", "ea": "EA app"}.get(self.store, "not found")
        return {
            "user_dir": self.user_dir or "not found",
            "install_dir": self.install_dir or "not found",
            "store": store,
            "version": self.version or "unknown",
            "packs": len(self.packs),
        }
