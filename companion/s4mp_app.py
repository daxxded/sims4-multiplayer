"""Sims 4 Multiplayer companion app.

Run:  py companion\\s4mp_app.py
"""

import hashlib
import json
import logging
import logging.handlers
import os
import queue
import shutil
import sys
import threading
import tkinter as tk
import traceback
from tkinter import messagebox, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for p in (os.path.join(ROOT, "common"), HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import s4mp_protocol as P  # noqa: E402
import sims4_paths  # noqa: E402
from game_link import GameLink  # noqa: E402
from lobby import WORLDS, LobbyClient, LobbyHost, LocalInfo, local_ips, parse_address  # noqa: E402
from modcheck import scan_mods  # noqa: E402
import netutil  # noqa: E402

APP_TITLE = "Sims 4 Multiplayer"
BRIDGE_FILE = "s4mp_bridge.ts4script"
ACTION_CHOICES = {"allow": "Allow", "ask": "Ask the other player first", "block": "Block"}
NO_SAVE = "(none: everyone uses their own save)"

# ---- look ----
BG = "#0e1621"
PANEL = "#152130"
PANEL2 = "#1c2b3e"
LINE = "#2a3d54"
TEXT = "#e8eef5"
MUTED = "#8ea2b7"
ACCENT = "#2fd16a"
ACCENT_D = "#25a957"
BLUE = "#4aa8ff"
WARN = "#ffb547"
BAD = "#ff5d5d"
FONT = "Segoe UI"

log = logging.getLogger("s4mp.app")


# ---------------------------------------------------------------------------
# config, logging, single instance
# ---------------------------------------------------------------------------

def data_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "S4MP")
    os.makedirs(d, exist_ok=True)
    return d


def setup_logging():
    d = os.path.join(data_dir(), "logs")
    os.makedirs(d, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(os.path.join(d, "app.log"), maxBytes=1_000_000,
                                             backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(h)

    def hook(exc_type, exc, tb):
        logging.getLogger("s4mp.crash").error("uncaught: %s", "".join(traceback.format_exception(exc_type, exc, tb)))
    sys.excepthook = hook
    threading.excepthook = lambda a: hook(a.exc_type, a.exc_value, a.exc_traceback)
    return d


def load_config():
    try:
        with open(os.path.join(data_dir(), "config.json"), "r", encoding="utf-8") as f:
            cfg = json.load(f)
            return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    path = os.path.join(data_dir(), "config.json")
    try:
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        os.replace(path + ".tmp", path)
    except OSError:
        log.exception("could not save config")


_mutex = None


def already_running():
    """True if another copy of the app is open (Windows named mutex)."""
    global _mutex
    if os.name != "nt":
        return False
    try:
        import ctypes
        _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\S4MP_Companion_App")
        return ctypes.windll.kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return False


def bundled_bridge():
    """The built bridge: inside the exe when frozen, else dist/ in the repo."""
    for d in (getattr(sys, "_MEIPASS", None),
              os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else None,
              os.path.join(ROOT, "dist")):
        if d:
            p = os.path.join(d, BRIDGE_FILE)
            if os.path.exists(p):
                return p
    return None


def file_hash(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


# ---------------------------------------------------------------------------
# widgets
# ---------------------------------------------------------------------------

def style_ttk(root):
    s = ttk.Style(root)
    s.theme_use("clam")
    s.configure(".", background=PANEL, foreground=TEXT, fieldbackground=PANEL2, bordercolor=LINE,
                lightcolor=LINE, darkcolor=LINE, font=(FONT, 10))
    s.configure("TEntry", fieldbackground=PANEL2, foreground=TEXT, insertcolor=TEXT, padding=6)
    s.configure("TCombobox", fieldbackground=PANEL2, foreground=TEXT, background=PANEL2, arrowcolor=TEXT, padding=4)
    s.map("TCombobox", fieldbackground=[("readonly", PANEL2), ("disabled", PANEL)],
          foreground=[("disabled", MUTED)], selectbackground=[("readonly", PANEL2)])
    s.configure("TSpinbox", fieldbackground=PANEL2, foreground=TEXT, arrowcolor=TEXT, padding=4)
    s.configure("TCheckbutton", background=PANEL, foreground=TEXT)
    s.map("TCheckbutton", background=[("active", PANEL)], foreground=[("disabled", MUTED)])
    s.configure("Treeview", background=PANEL2, fieldbackground=PANEL2, foreground=TEXT, rowheight=30,
                bordercolor=LINE, font=(FONT, 10))
    s.configure("Treeview.Heading", background=PANEL, foreground=MUTED, relief="flat", font=(FONT, 9, "bold"))
    s.map("Treeview", background=[("selected", "#24405f")])
    s.configure("Vertical.TScrollbar", background=PANEL2, troughcolor=PANEL, arrowcolor=MUTED)
    root.option_add("*TCombobox*Listbox.background", PANEL2)
    root.option_add("*TCombobox*Listbox.foreground", TEXT)
    root.option_add("*TCombobox*Listbox.selectBackground", "#24405f")


class Btn(tk.Button):
    KINDS = {
        "primary": (ACCENT, "#062111", ACCENT_D),
        "secondary": (PANEL2, TEXT, LINE),
        "danger": ("#3a1c22", "#ffb3b3", "#552630"),
        "ghost": (PANEL, MUTED, PANEL2),
    }

    def __init__(self, master, text, command, kind="secondary", **kw):
        bg, fg, active = self.KINDS[kind]
        tk.Button.__init__(self, master, text=text, command=command, bg=bg, fg=fg, activebackground=active,
                           activeforeground=fg, relief="flat", bd=0, cursor="hand2", padx=14, pady=7,
                           font=(FONT, 10, "bold" if kind == "primary" else "normal"),
                           disabledforeground="#5f7286", highlightthickness=0, **kw)
        self._bg, self._active = bg, active
        self.bind("<Enter>", lambda _e: self.configure(bg=self._active) if str(self["state"]) != "disabled" else None)
        self.bind("<Leave>", lambda _e: self.configure(bg=self._bg))


def label(master, text="", size=10, color=TEXT, bold=False, bg=PANEL, **kw):
    return tk.Label(master, text=text, fg=color, bg=bg, font=(FONT, size, "bold" if bold else "normal"),
                    justify="left", anchor="w", **kw)


def card(master, bg=PANEL, pad=14):
    outer = tk.Frame(master, bg=LINE)
    inner = tk.Frame(outer, bg=bg, padx=pad, pady=pad)
    inner.pack(fill="both", expand=True, padx=1, pady=1)
    return outer, inner


class Pill(tk.Frame):
    """Status light: colored dot and text."""

    def __init__(self, master, title):
        tk.Frame.__init__(self, master, bg=BG)
        self.dot = tk.Canvas(self, width=12, height=12, bg=BG, highlightthickness=0)
        self.dot.pack(side="left", padx=(0, 5))
        self.oval = self.dot.create_oval(2, 2, 11, 11, fill=MUTED, outline="")
        self.text = label(self, title, 9, MUTED, bg=BG)
        self.text.pack(side="left")
        self.title = title

    def set(self, color, detail):
        self.dot.itemconfigure(self.oval, fill=color)
        self.text.configure(text="%s: %s" % (self.title, detail))


def draw_plumbob(canvas, x, y, s=1.0):
    pts_top = [x, y, x + 13 * s, y + 20 * s, x - 13 * s, y + 20 * s]
    pts_bot = [x - 13 * s, y + 20 * s, x + 13 * s, y + 20 * s, x, y + 46 * s]
    canvas.create_polygon(pts_top, fill="#5ef08e", outline="")
    canvas.create_polygon(pts_bot, fill=ACCENT_D, outline="")
    canvas.create_polygon([x, y, x + 13 * s, y + 20 * s, x, y + 46 * s], fill=ACCENT, outline="")


# ---------------------------------------------------------------------------
# the app
# ---------------------------------------------------------------------------

class App(object):

    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.events = queue.Queue()
        self.session = None
        self.info = None
        self.mods = []
        self.link = None
        self.mapper = None
        self.invite = {}
        self._updating_settings = False
        self._check_items = []
        self.fw_ok = None

        root.title(APP_TITLE)
        root.configure(bg=BG)
        root.geometry("1080x760")
        root.minsize(940, 640)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.report_callback_exception = self._tk_error
        style_ttk(root)

        self._build_header()
        self.body = tk.Frame(root, bg=BG)
        self.body.pack(fill="both", expand=True, padx=18, pady=(4, 0))
        self.status = label(root, "", 9, MUTED, bg=BG)
        self.status.pack(fill="x", padx=20, pady=(4, 8))
        self.screens = {}
        for name in ("home", "host", "join", "setup", "lobby", "help"):
            f = tk.Frame(self.body, bg=BG)
            self.screens[name] = f
            getattr(self, "_build_" + name)(f)
        self.refresh_game()
        self.show("home")
        self.root.after(50, self._pump)
        self.root.after(1500, self._status_loop)

    # ----------------------------------------------------------- basics --
    def _tk_error(self, exc, val, tb):
        log.error("UI error: %s", "".join(traceback.format_exception(exc, val, tb)))
        messagebox.showerror(APP_TITLE, "Something went wrong: %s\n\nThe app keeps running. Details are in "
                                        "%s" % (val, os.path.join(data_dir(), "logs", "app.log")))

    def toast(self, text, color=MUTED):
        self.status.configure(text=text, fg=color)

    def show(self, name):
        for f in self.screens.values():
            f.pack_forget()
        self.screens[name].pack(fill="both", expand=True)
        self.current = name
        if name == "setup":
            self.refresh_game()

    def _build_header(self):
        top = tk.Frame(self.root, bg=BG)
        top.pack(fill="x", padx=18, pady=(14, 6))
        c = tk.Canvas(top, width=34, height=50, bg=BG, highlightthickness=0)
        c.pack(side="left")
        draw_plumbob(c, 17, 2)
        t = tk.Frame(top, bg=BG)
        t.pack(side="left", padx=10)
        label(t, APP_TITLE, 17, TEXT, True, bg=BG).pack(anchor="w")
        label(t, "Play The Sims 4 together  ·  v%s" % P.APP_VERSION, 9, MUTED, bg=BG).pack(anchor="w")
        pills = tk.Frame(top, bg=BG)
        pills.pack(side="right")
        self.pill_game = Pill(pills, "Game")
        self.pill_mod = Pill(pills, "Mod")
        self.pill_link = Pill(pills, "In game")
        for p in (self.pill_game, self.pill_mod, self.pill_link):
            p.pack(anchor="e", pady=1)

    # ------------------------------------------------------------- home --
    def _build_home(self, f):
        o, c = card(f)
        o.pack(fill="x", pady=(6, 12))
        label(c, "Your name", 9, MUTED).pack(anchor="w")
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x", pady=(2, 0))
        self.name_var = tk.StringVar(value=self.cfg.get("name") or os.environ.get("USERNAME", "Player"))
        ttk.Entry(row, textvariable=self.name_var, width=28, font=(FONT, 11)).pack(side="left")
        label(row, "  Other players see this name in the lobby.", 9, MUTED).pack(side="left")

        grid = tk.Frame(f, bg=BG)
        grid.pack(fill="both", expand=True)
        items = [
            ("Host a game", "Open a lobby on this PC. Friends join with your invite code or address. "
                            "Up to 4 players.", "host", "primary"),
            ("Join a game", "Enter a friend's invite code or address and join their lobby.", "join", "primary"),
            ("Setup check", "Make sure the game, the in-game mod and script mods are ready.", "setup", "secondary"),
            ("Help", "How hosting works: router, playit.gg, Tailscale, ZeroTier.", "help", "secondary"),
        ]
        for i, (title, desc, target, kind) in enumerate(items):
            o, c = card(grid, pad=18)
            o.grid(row=i // 2, column=i % 2, sticky="nsew", padx=(0 if i % 2 == 0 else 6, 6 if i % 2 == 0 else 0),
                   pady=6)
            label(c, title, 14, TEXT, True).pack(anchor="w")
            label(c, desc, 10, MUTED, wraplength=400).pack(anchor="w", pady=(4, 12))
            b = Btn(c, "Open" if target in ("setup", "help") else title, lambda t=target: self.show(t), kind)
            b.pack(anchor="w")
            if target == "setup":
                self.setup_badge = label(c, "", 9, WARN)
                self.setup_badge.pack(anchor="w", pady=(8, 0))
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)

    def _name(self):
        name = P.clean_name(self.name_var.get())
        self.name_var.set(name)
        self.cfg["name"] = name
        save_config(self.cfg)
        return name

    # ------------------------------------------------------------- host --
    def _build_host(self, f):
        self._back(f)
        o, c = card(f, pad=20)
        o.pack(fill="x")
        label(c, "Host a game", 15, TEXT, True).pack(anchor="w")
        label(c, "Your PC runs the lobby, like a Minecraft server. Keep the app open while you play.",
              10, MUTED).pack(anchor="w", pady=(2, 14))
        form = tk.Frame(c, bg=PANEL)
        form.pack(anchor="w")
        self.host_port = tk.StringVar(value=str(self.cfg.get("port", P.DEFAULT_LOBBY_PORT)))
        self.host_pw = tk.StringVar()
        self.host_max = tk.StringVar(value="4")
        self.host_upnp = tk.BooleanVar(value=self.cfg.get("upnp", True))
        rows = [("Port", ttk.Entry(form, textvariable=self.host_port, width=10)),
                ("Password (optional)", ttk.Entry(form, textvariable=self.host_pw, width=24, show="•")),
                ("Max players", ttk.Spinbox(form, from_=2, to=P.MAX_PLAYERS_LIMIT, width=6,
                                            textvariable=self.host_max, state="readonly"))]
        for i, (t, w) in enumerate(rows):
            label(form, t, 10, MUTED).grid(row=i, column=0, sticky="w", pady=5, padx=(0, 16))
            w.grid(row=i, column=1, sticky="w", pady=5)
        ttk.Checkbutton(form, text="Open the port on my router automatically (UPnP)",
                        variable=self.host_upnp).grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 2))
        label(c, "A password keeps strangers out if your invite code gets shared. It is never sent in clear.",
              9, MUTED).pack(anchor="w", pady=(10, 0))
        Btn(c, "Create lobby", self.create_lobby, "primary").pack(anchor="w", pady=(16, 0))

    def _back(self, f, target="home"):
        Btn(f, "‹  Back", lambda: self.show(target), "ghost").pack(anchor="w", pady=(0, 8))

    # ------------------------------------------------------------- join --
    def _build_join(self, f):
        self._back(f)
        o, c = card(f, pad=20)
        o.pack(fill="x")
        label(c, "Join a game", 15, TEXT, True).pack(anchor="w")
        label(c, "Paste the invite code or address your friend sent you.", 10, MUTED).pack(anchor="w", pady=(2, 14))
        form = tk.Frame(c, bg=PANEL)
        form.pack(anchor="w")
        self.join_addr = tk.StringVar(value=self.cfg.get("last_address", ""))
        self.join_pw = tk.StringVar()
        label(form, "Invite code or address", 10, MUTED).grid(row=0, column=0, sticky="w", pady=5, padx=(0, 16))
        e = ttk.Entry(form, textvariable=self.join_addr, width=40, font=(FONT, 11))
        e.grid(row=0, column=1, sticky="w", pady=5)
        e.bind("<Return>", lambda _e: self.join_lobby())
        label(form, "Password (if any)", 10, MUTED).grid(row=1, column=0, sticky="w", pady=5, padx=(0, 16))
        ttk.Entry(form, textvariable=self.join_pw, width=24, show="•").grid(row=1, column=1, sticky="w", pady=5)
        label(c, "Examples:  S4MP-ABCD-EFGH-IJKL   ·   192.168.1.20   ·   82.10.5.7:47200   ·   name.joinmc.link:12345",
              9, MUTED).pack(anchor="w", pady=(8, 0))
        btns = tk.Frame(c, bg=PANEL)
        btns.pack(anchor="w", pady=(16, 0))
        Btn(btns, "Test connection", self.test_connection, "secondary").pack(side="left", padx=(0, 8))
        Btn(btns, "Join lobby", self.join_lobby, "primary").pack(side="left")
        self.preview = label(c, "", 10, MUTED, wraplength=700)
        self.preview.pack(anchor="w", pady=(14, 0))
        self.recent_frame = tk.Frame(c, bg=PANEL)
        self.recent_frame.pack(anchor="w", pady=(12, 0))
        self._show_recent()

    def _show_recent(self):
        for w in self.recent_frame.winfo_children():
            w.destroy()
        recent = [r for r in self.cfg.get("recent", []) if isinstance(r, str)][:5]
        if recent:
            label(self.recent_frame, "Recent:", 9, MUTED).pack(side="left", padx=(0, 6))
            for r in recent:
                Btn(self.recent_frame, r, lambda a=r: self.join_addr.set(a), "ghost").pack(side="left", padx=2)

    # ------------------------------------------------------------ setup --
    def _build_setup(self, f):
        self._back(f)
        o, c = card(f, pad=20)
        o.pack(fill="both", expand=True)
        head = tk.Frame(c, bg=PANEL)
        head.pack(fill="x")
        label(head, "Setup check", 15, TEXT, True).pack(side="left")
        Btn(head, "Refresh", self.refresh_game, "ghost").pack(side="right")
        self.check_frame = tk.Frame(c, bg=PANEL)
        self.check_frame.pack(fill="both", expand=True, pady=(12, 0))

    def _render_checks(self, items):
        for w in self.check_frame.winfo_children():
            w.destroy()
        for ok, title, detail, fix_text, fix in items:
            row = tk.Frame(self.check_frame, bg=PANEL2, padx=12, pady=10)
            row.pack(fill="x", pady=4)
            icon = {True: ("✔", ACCENT), False: ("✖", BAD), None: ("•", WARN)}[ok]
            label(row, icon[0], 14, icon[1], True, bg=PANEL2, width=2).pack(side="left")
            txt = tk.Frame(row, bg=PANEL2)
            txt.pack(side="left", fill="x", expand=True)
            label(txt, title, 11, TEXT, True, bg=PANEL2).pack(anchor="w")
            label(txt, detail, 9, MUTED, bg=PANEL2, wraplength=640).pack(anchor="w")
            if fix:
                Btn(row, fix_text, fix, "primary" if ok is False else "secondary").pack(side="right")

    # ------------------------------------------------------------- help --
    def _build_help(self, f):
        self._back(f)
        o, c = card(f, pad=20)
        o.pack(fill="both", expand=True)
        label(c, "How to play together", 15, TEXT, True).pack(anchor="w", pady=(0, 10))
        text = [
            ("1. Everyone", "Install the app, run Setup check, use the same game version and the same mods. "
                            "Steam and EA app players can play together."),
            ("2. The host", "Clicks Host a game and sends the invite code to friends. The app tries to open the "
                            "port on the router by itself (UPnP)."),
            ("If friends cannot connect", "Forward TCP port 47200 on the router to the host PC by hand, or use "
                                          "playit.gg (make a TCP tunnel to port 47200 and share its address), "
                                          "or put everyone on Tailscale, ZeroTier or Radmin VPN and use the "
                                          "host's address there."),
            ("3. Friends", "Click Join a game, paste the code, Test connection, then Join. Tick I'm ready."),
            ("4. Start", "The host picks the save and world and clicks Start game. The save is copied to every "
                         "player as a NEW slot (nothing is overwritten). Load it from Load Game."),
            ("In game", "Open the cheat console with Ctrl+Shift+C. Type  mp  for the multiplayer menu, or "
                        "mp hello  to chat."),
            ("Safety", "Only the host can change settings. Nobody can speak or act for another player. "
                       "Kick or ban players with a right-click in the lobby."),
        ]
        for title, body in text:
            label(c, title, 11, TEXT, True).pack(anchor="w", pady=(6, 0))
            label(c, body, 10, MUTED, wraplength=900).pack(anchor="w")
        label(c, "Logs: %s" % os.path.join(data_dir(), "logs"), 9, MUTED).pack(anchor="w", pady=(14, 0))

    # ------------------------------------------------------------ lobby --
    def _build_lobby(self, f):
        top = tk.Frame(f, bg=BG)
        top.pack(fill="x")
        self.lobby_title = label(top, "", 15, TEXT, True, bg=BG)
        self.lobby_title.pack(side="left")
        self.leave_btn = Btn(top, "Leave lobby", self.leave, "danger")
        self.leave_btn.pack(side="right")

        main = tk.Frame(f, bg=BG)
        main.pack(fill="both", expand=True, pady=(8, 0))
        left = tk.Frame(main, bg=BG)
        left.pack(side="left", fill="both", expand=True)
        right = tk.Frame(main, bg=BG, width=360)
        right.pack(side="right", fill="y", padx=(12, 0))
        right.pack_propagate(False)

        self.invite_outer, self.invite_box = card(left, PANEL, 12)
        self.invite_outer.pack(fill="x", pady=(0, 10))

        o, c = card(left, PANEL, 10)
        o.pack(fill="x")
        label(c, "Players", 11, TEXT, True).pack(anchor="w", pady=(0, 6))
        cols = ("name", "status", "store", "version", "ping", "notes")
        self.tree = ttk.Treeview(c, columns=cols, show="headings", height=4)
        for col, w in zip(cols, (150, 110, 80, 115, 60, 240)):
            self.tree.heading(col, text=col.capitalize())
            self.tree.column(col, width=w, anchor="w")
        self.tree.pack(fill="x")
        self.tree.tag_configure("off", foreground=WARN)
        self.tree.tag_configure("warn", foreground=WARN)
        self.tree.bind("<Button-3>", self._player_menu)

        o, c = card(left, PANEL, 10)
        o.pack(fill="both", expand=True, pady=(10, 0))
        label(c, "Chat", 11, TEXT, True).pack(anchor="w")
        row = tk.Frame(c, bg=PANEL)
        row.pack(fill="x", side="bottom")  # the input row stays visible however small the window is
        self.chat = tk.Text(c, height=4, state="disabled", wrap="word", bg=PANEL2, fg=TEXT, relief="flat",
                            insertbackground=TEXT, font=(FONT, 10), padx=8, pady=6, highlightthickness=0)
        self.chat.pack(fill="both", expand=True, pady=(6, 6))
        self.chat.tag_configure("sys", foreground=MUTED, font=(FONT, 9, "italic"))
        self.chat.tag_configure("who", foreground=ACCENT, font=(FONT, 10, "bold"))
        self.chat_var = tk.StringVar()
        e = ttk.Entry(row, textvariable=self.chat_var)
        e.pack(side="left", fill="x", expand=True)
        e.bind("<Return>", lambda _e: self.send_chat())
        Btn(row, "Send", self.send_chat, "secondary").pack(side="left", padx=(6, 0))

        o, c = card(right, PANEL, 12)
        o.pack(fill="x")
        label(c, "Game settings", 11, TEXT, True).pack(anchor="w")
        self.settings_note = label(c, "", 9, MUTED)
        self.settings_note.pack(anchor="w", pady=(0, 6))
        self.set_vars = {
            "save": tk.StringVar(value=NO_SAVE),
            "world": tk.StringVar(value=WORLDS[0]),
            "player_actions": tk.StringVar(value=ACTION_CHOICES["ask"]),
            "strict_mods": tk.BooleanVar(value=True),
            "max_players": tk.StringVar(value="4"),
        }
        self.set_widgets = []
        for key, title, values in (("save", "Save", []), ("world", "World", WORLDS),
                                   ("player_actions", "When a player acts on your sim", list(ACTION_CHOICES.values()))):
            label(c, title, 9, MUTED).pack(anchor="w", pady=(6, 1))
            w = ttk.Combobox(c, textvariable=self.set_vars[key], values=values, state="readonly", width=36)
            w.pack(anchor="w", fill="x")
            w.bind("<<ComboboxSelected>>", lambda _e: self.push_settings())
            self.set_widgets.append(w)
            if key == "save":
                self.save_combo = w
        w = ttk.Checkbutton(c, text="Refuse players with other mods", variable=self.set_vars["strict_mods"],
                            command=self.push_settings)
        w.pack(anchor="w", pady=(10, 0))
        self.set_widgets.append(w)

        o, c = card(right, PANEL, 12)
        o.pack(fill="x", pady=(10, 0))
        self.ready_var = tk.BooleanVar(value=False)
        self.ready_btn = Btn(c, "I'm ready", self.toggle_ready, "primary")
        self.start_btn = Btn(c, "Start game", self.start_game, "primary")
        self.launch_btn = Btn(c, "Launch The Sims 4", self.launch_game, "secondary")
        self.start_note = label(c, "", 9, MUTED, wraplength=290)
        self.save_status = label(c, "", 9, BLUE, wraplength=290)

    def _layout_actions(self):
        for w in (self.ready_btn, self.start_btn, self.launch_btn, self.start_note, self.save_status):
            w.pack_forget()
        if self.session and self.session.is_host:
            self.start_btn.pack(fill="x")
        else:
            self.ready_btn.pack(fill="x")
        self.start_note.pack(anchor="w", pady=(6, 0))
        self.launch_btn.pack(fill="x", pady=(8, 0))
        self.save_status.pack(anchor="w", pady=(6, 0))

    def _render_invite(self):
        for w in self.invite_box.winfo_children():
            w.destroy()
        s = self.session
        if not s:
            return
        if not s.is_host:
            label(self.invite_box, "Connected to %s" % self.invite.get("host", "the host"), 11, TEXT, True).pack(anchor="w")
            label(self.invite_box, self.invite.get("note", "Tick I'm ready when you are set."), 9, MUTED).pack(anchor="w")
            return
        label(self.invite_box, "Invite friends", 11, TEXT, True).pack(anchor="w", pady=(0, 6))

        def line(title, value, color=TEXT, copy=True):
            r = tk.Frame(self.invite_box, bg=PANEL)
            r.pack(fill="x", pady=2)
            label(r, title, 9, MUTED, width=18).pack(side="left")
            label(r, value, 11, color, True).pack(side="left")
            if copy and value:
                Btn(r, "Copy", lambda v=value: self.copy(v), "ghost").pack(side="left", padx=8)

        port = s.port
        lan = [ip for ip in local_ips() if netutil.is_private_ip(ip)]
        if lan:
            line("Same network", "%s:%d" % (lan[0], port))
        up = self.invite.get("upnp")
        if up == "working":
            label(self.invite_box, "Opening the port on your router...", 9, MUTED).pack(anchor="w", pady=(4, 0))
        elif up == "ok":
            line("Over the internet", self.invite["code"], ACCENT)
            line("or address", "%s:%d" % (self.invite["external_ip"], port), TEXT)
            if self.invite.get("cgnat"):
                label(self.invite_box, self.invite["cgnat"], 9, WARN, wraplength=640).pack(anchor="w", pady=(4, 0))
        elif up == "failed":
            label(self.invite_box, "Router port not opened automatically: %s" % self.invite.get("error"),
                  9, WARN, wraplength=640).pack(anchor="w", pady=(4, 0))
            label(self.invite_box, "Friends outside your home: forward TCP port %d by hand, or use playit.gg / "
                                   "Tailscale / ZeroTier (see Help)." % port, 9, MUTED, wraplength=640).pack(anchor="w")
        elif up == "off":
            label(self.invite_box, "Friends outside your home: forward TCP port %d, or use playit.gg / Tailscale / "
                                   "ZeroTier (see Help)." % port, 9, MUTED, wraplength=640).pack(anchor="w", pady=(4, 0))
        if s.password:
            label(self.invite_box, "Password protected", 9, ACCENT).pack(anchor="w", pady=(4, 0))
        if self.fw_ok is False:
            r = tk.Frame(self.invite_box, bg=PANEL)
            r.pack(fill="x", pady=(6, 0))
            label(r, "Windows Firewall may block friends from joining.", 9, WARN).pack(side="left")
            Btn(r, "Allow", self.allow_firewall, "primary").pack(side="left", padx=8)

    def copy(self, text):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.toast("Copied: %s" % text, ACCENT)

    def chat_line(self, who, text, sys_msg=False):
        self.chat.configure(state="normal")
        if sys_msg:
            self.chat.insert("end", text + "\n", "sys")
        else:
            self.chat.insert("end", who + "  ", "who")
            self.chat.insert("end", text + "\n")
        if int(self.chat.index("end-1c").split(".")[0]) > 1000:
            self.chat.delete("1.0", "200.0")
        self.chat.see("end")
        self.chat.configure(state="disabled")

    # ------------------------------------------------------- game state --
    def refresh_game(self):
        try:
            self.info = sims4_paths.Sims4Info(self.cfg.get("user_dir_override"), self.cfg.get("install_dir_override"))
        except Exception:
            log.exception("game detection failed")
            self.info = sims4_paths.Sims4Info.__new__(sims4_paths.Sims4Info)
            self.info.user_dir = self.info.install_dir = self.info.store = self.info.version = None
            self.info.packs = []
        try:
            self.mods = scan_mods(self.info.mods_dir)
        except Exception:
            log.exception("mod scan failed")
            self.mods = []
        saves = sims4_paths.saves(self.info.user_dir) if self.info.user_dir else []
        self.save_combo.configure(values=[NO_SAVE] + [n for n, _s, _m in saves])
        if self.link is None or self.link.user_dir != self.info.user_dir:
            self._restart_link()
        self.fw_ok = netutil.firewall_rule_ok(self._host_port())
        self._update_checks()

    def _host_port(self):
        try:
            return int(self.host_port.get())
        except (ValueError, AttributeError):
            return P.DEFAULT_LOBBY_PORT

    def allow_firewall(self):
        err = netutil.request_firewall_rule(self._host_port())
        if err:
            messagebox.showerror(APP_TITLE, err)
            return
        self.toast("Approve the Windows prompt to let friends in.", BLUE)
        for delay in (3000, 8000, 15000):
            self.root.after(delay, self._recheck_firewall)

    def _recheck_firewall(self):
        self.fw_ok = netutil.firewall_rule_ok(self._host_port())
        self._update_checks()
        if self.session and self.session.is_host:
            self._render_invite()

    def _bridge_state(self):
        """'missing', 'old' or 'ok'."""
        if not self.info.mods_dir:
            return "missing"
        installed = os.path.join(self.info.mods_dir, "S4MP", BRIDGE_FILE)
        if not os.path.exists(installed):
            return "missing"
        src = bundled_bridge()
        if src and file_hash(src) != file_hash(installed):
            return "old"
        return "ok"

    def _update_checks(self):
        i = self.info
        store = {"steam": "Steam", "ea": "EA app"}.get(i.store, None)
        bridge = self._bridge_state()
        scripts_ok = bool(i.user_dir) and sims4_paths.mods_ready(i.user_dir)
        running = sims4_paths.game_running()
        linked = bool(self.link and self.link.connected)
        items = [
            (bool(i.user_dir and i.install_dir),
             "The Sims 4 found" if i.install_dir else "The Sims 4 not found",
             ("%s · version %s · %d packs · %d mod files" % (store, i.version or "?", len(i.packs), len(self.mods)))
             if i.install_dir else "Install the game, then start it once so it creates its Documents folder.",
             None, None),
            (scripts_ok, "Script mods enabled" if scripts_ok else "Script mods are off",
             "Needed for the in-game part of multiplayer." if not scripts_ok else "Custom content and script mods are on.",
             "Turn on", self.enable_scripts if not scripts_ok and i.user_dir else None),
            ({"ok": True, "old": None, "missing": False}[bridge],
             {"ok": "In-game mod installed", "old": "In-game mod needs an update",
              "missing": "In-game mod not installed"}[bridge],
             "Mods\\S4MP\\%s" % BRIDGE_FILE,
             "Install" if bridge == "missing" else "Update",
             self.install_bridge if bridge != "ok" and i.mods_dir else None),
            (True if running else None, "Game running" if running else "Game not running",
             "Start it from here so it opens the right way for %s." % (store or "your store"),
             "Launch", self.launch_game if not running and i.install_dir else None),
            (True if linked else None, "Game connected to this app" if linked else "Game not connected yet",
             "Connects by itself once a household is loaded." if not linked else
             "The in-game mod talks to this app (%s link)." % ("fast" if self.link.transport == "tcp" else "file"),
             None, None),
        ]
        if self.fw_ok is not None:
            items.append((True if self.fw_ok else None,
                          "Windows Firewall lets friends in" if self.fw_ok else "Windows Firewall may block friends",
                          ("Only needed when you host. Allows TCP port %d." % self._host_port()) if not self.fw_ok
                          else "TCP port %d is allowed for hosting." % self._host_port(),
                          "Allow", self.allow_firewall if not self.fw_ok else None))
        if self.link and self.link.port_busy:
            items.append((None, "Port %d is in use" % P.DEFAULT_GAME_LINK_PORT,
                          "Another program uses it; the slower file link is used instead.", None, None))
        if self.current_is("setup"):
            self._render_checks(items)
        todo = sum(1 for it in items[:3] if it[0] is not True)
        self.setup_badge.configure(text=("%d thing(s) to fix before playing" % todo) if todo else "All set")
        self.setup_badge.configure(fg=WARN if todo else ACCENT)
        self.pill_game.set(ACCENT if i.install_dir else BAD,
                           ("%s %s" % (store, i.version or "")).strip() if i.install_dir else "not found")
        self.pill_mod.set({"ok": ACCENT, "old": WARN, "missing": BAD}[bridge] if scripts_ok else BAD,
                          {"ok": "installed", "old": "update", "missing": "missing"}[bridge] if scripts_ok
                          else "script mods off")
        self.pill_link.set(ACCENT if linked else (WARN if running else MUTED),
                           "connected" if linked else ("waiting for a household" if running else "game closed"))

    def current_is(self, name):
        return getattr(self, "current", None) == name

    def _restart_link(self):
        if self.link:
            self.link.close()
            self.link = None
        if self.info.user_dir:
            try:
                self.link = GameLink(self.info.user_dir, lambda m: self.events.put(("bridge", m)))
                self.link.start()
            except OSError:
                log.exception("game link failed")
                self.link = None

    def _status_loop(self):
        try:
            self._update_checks()
        finally:
            self.root.after(3000, self._status_loop)

    def install_bridge(self):
        if not self.info.mods_dir:
            messagebox.showerror(APP_TITLE, "The Sims 4 user folder was not found. Start the game once first.")
            return
        src = bundled_bridge()
        if not src:
            messagebox.showerror(APP_TITLE, "The in-game mod file is missing from this app (s4mp_bridge.ts4script).")
            return
        dst_dir = os.path.join(self.info.mods_dir, "S4MP")
        try:
            os.makedirs(dst_dir, exist_ok=True)
            shutil.copy2(src, os.path.join(dst_dir, BRIDGE_FILE + ".tmp"))
            os.replace(os.path.join(dst_dir, BRIDGE_FILE + ".tmp"), os.path.join(dst_dir, BRIDGE_FILE))
        except OSError as e:
            messagebox.showerror(APP_TITLE, "Could not copy the mod. If the game is running, close it and try "
                                            "again.\n\n%s" % e)
            return
        self.refresh_game()
        self.toast("In-game mod installed. Restart the game if it is open.", ACCENT)

    def enable_scripts(self):
        if sims4_paths.game_running():
            messagebox.showwarning(APP_TITLE, "Close The Sims 4 first: the game rewrites this setting when it exits.")
            return
        try:
            shutil.copy2(os.path.join(self.info.user_dir, "Options.ini"),
                         os.path.join(self.info.user_dir, "Options.ini.s4mp_backup"))
            sims4_paths.enable_script_mods(self.info.user_dir)
        except OSError as e:
            messagebox.showerror(APP_TITLE, str(e))
        self.refresh_game()
        self.toast("Script mods turned on (backup: Options.ini.s4mp_backup).", ACCENT)

    def launch_game(self):
        if sims4_paths.game_running():
            self.toast("The Sims 4 is already running.")
            return
        if not self.info.install_dir:
            messagebox.showerror(APP_TITLE, "The Sims 4 was not found on this PC.")
            return
        err = sims4_paths.launch_game(self.info.install_dir, self.info.store)
        self.toast(err or "Starting The Sims 4... load a household and it connects by itself.", BAD if err else ACCENT)

    # ------------------------------------------------------------ lobby --
    def _local(self):
        return LocalInfo(self._name(), self.info.version, self.info.store, self.info.packs, self.mods,
                         self.info.user_dir)

    def _on_event(self, kind, data):
        self.events.put(("lobby", (kind, data)))

    def create_lobby(self):
        try:
            port = int(self.host_port.get())
            if not 1024 <= port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror(APP_TITLE, "The port must be a number between 1024 and 65535.")
            return
        host = LobbyHost(self._local(), self._on_event, port=port, password=self.host_pw.get(),
                         settings={"max_players": int(self.host_max.get() or 4)})
        try:
            host.start_server()
        except OSError as e:
            messagebox.showerror(APP_TITLE, "Could not open port %d. Is another lobby or program using it?\n\n%s"
                                 % (port, e))
            return
        self.cfg["port"], self.cfg["upnp"] = port, bool(self.host_upnp.get())
        save_config(self.cfg)
        self.session = host
        self.invite = {"upnp": "working" if self.host_upnp.get() else "off"}
        self.fw_ok = netutil.firewall_rule_ok(host.port)
        self._enter_lobby("Your lobby")
        self.push_settings()
        if self.host_upnp.get():
            lan = [ip for ip in local_ips() if netutil.is_private_ip(ip)]
            threading.Thread(target=self._open_port, args=(host.port, lan[0] if lan else ""), daemon=True).start()

    def _open_port(self, port, local_ip):
        mapper = netutil.PortMapper(port, local_ip)
        try:
            ext = mapper.open()
            self.events.put(("upnp", {"ok": True, "ip": ext, "mapper": mapper}))
        except Exception as e:
            log.info("UPnP failed: %s", e)
            self.events.put(("upnp", {"ok": False, "error": str(e)}))

    def _on_upnp(self, d):
        if not (self.session and self.session.is_host):
            if d.get("mapper"):
                threading.Thread(target=d["mapper"].close, daemon=True).start()
            return
        if d["ok"] and d.get("ip"):
            self.mapper = d["mapper"]
            ip = d["ip"]
            self.invite.update(upnp="ok", external_ip=ip, code=netutil.make_invite_code(ip, self.session.port),
                               cgnat=netutil.describe_external_ip(ip))
        elif d["ok"]:
            self.mapper = d["mapper"]
            self.invite.update(upnp="failed", error="the router did not say its public address")
        else:
            self.invite.update(upnp="failed", error=d.get("error"))
        self._render_invite()

    def test_connection(self):
        try:
            host, port = parse_address(self.join_addr.get())
        except ValueError as e:
            self.preview.configure(text=str(e), fg=BAD)
            return
        self.preview.configure(text="Contacting %s:%d..." % (host, port), fg=MUTED)

        def work():
            info, err = netutil.probe_lobby(host, port)
            self.events.put(("probe", {"info": info, "error": err}))
        threading.Thread(target=work, daemon=True).start()

    def _on_probe(self, d):
        if d["error"]:
            self.preview.configure(text="✖  " + d["error"], fg=BAD)
            return
        i = d["info"]
        parts = ["✔  Found %s's lobby" % P.clean_name(i.get("host")),
                 "%s/%s players" % (i.get("players"), i.get("max_players")),
                 "world: %s" % P.clean_text(i.get("world") or "?", 40)]
        if i.get("password"):
            parts.append("needs a password")
        if i.get("started"):
            parts.append("already started")
        color = ACCENT
        if i.get("proto") != P.PROTOCOL_VERSION:
            parts.append("DIFFERENT APP VERSION (%s): update both apps" % P.clean_text(str(i.get("app")), 12))
            color = WARN
        elif self.info.version and i.get("version") and i.get("version") != self.info.version:
            parts.append("different game version (host %s, you %s)" % (i.get("version"), self.info.version))
            color = WARN
        self.preview.configure(text="   ·   ".join(parts), fg=color)

    def join_lobby(self):
        addr = self.join_addr.get().strip()
        try:
            parse_address(addr)
        except ValueError as e:
            self.preview.configure(text="✖  %s" % e, fg=BAD)
            return
        client = LobbyClient(self._local(), self._on_event, password=self.join_pw.get())
        self.preview.configure(text="Connecting...", fg=MUTED)
        self.root.update_idletasks()
        try:
            client.connect(addr)
        except (OSError, ValueError) as e:
            self.preview.configure(text="✖  Could not reach %s: %s. Try Test connection for details." % (addr, e), fg=BAD)
            return
        recent = [addr] + [r for r in self.cfg.get("recent", []) if r != addr]
        self.cfg["recent"], self.cfg["last_address"] = recent[:5], addr
        save_config(self.cfg)
        self._show_recent()
        self.session = client
        self.invite = {"host": addr, "note": "Waiting for the host to let you in..."}
        self._enter_lobby("Lobby")

    def _enter_lobby(self, title):
        host = self.session.is_host
        self.lobby_title.configure(text=title)
        for w in self.set_widgets:
            if isinstance(w, ttk.Combobox):
                w.configure(state="readonly" if host else "disabled")
            else:
                w.configure(state="normal" if host else "disabled")
        self.settings_note.configure(text="You choose these." if host else "Chosen by the host.")
        self.ready_var.set(False)
        self.ready_btn.configure(text="I'm ready")
        self.chat.configure(state="normal")
        self.chat.delete("1.0", "end")
        self.chat.configure(state="disabled")
        self.save_status.configure(text="")
        self.start_note.configure(text="Waiting for players..." if host else "")
        self._layout_actions()
        self._render_invite()
        self.show("lobby")

    def leave(self):
        s = self.session
        if not s:
            self.show("home")
            return
        if s.is_host and len(s.players) > 1:
            if not messagebox.askyesno(APP_TITLE, "Close the lobby for everyone?"):
                return
        elif s.started and not messagebox.askyesno(APP_TITLE, "Leave the running game?"):
            return
        self._close_session()
        self.show("home")

    def _close_session(self):
        s, self.session = self.session, None
        if s:
            s.close()
        if self.mapper:
            threading.Thread(target=self.mapper.close, daemon=True).start()
            self.mapper = None
        if self.link:
            self.link.send({"t": P.SESSION, "active": False})

    def send_chat(self):
        text = self.chat_var.get()
        self.chat_var.set("")
        if self.session and text.strip():
            self.session.send_chat(text)

    def toggle_ready(self):
        if self.session:
            ready = not self.ready_var.get()
            self.ready_var.set(ready)
            self.ready_btn.configure(text="Ready ✔  (click to undo)" if ready else "I'm ready")
            self.session.set_ready(ready)

    def push_settings(self):
        if not self.session or not self.session.is_host or self._updating_settings:
            return
        save = self.set_vars["save"].get()
        if save == NO_SAVE:
            save = ""
        actions = next((k for k, v in ACTION_CHOICES.items() if v == self.set_vars["player_actions"].get()), "ask")
        self.session.update_settings(save=save, world=self.set_vars["world"].get(), player_actions=actions,
                                     strict_mods=bool(self.set_vars["strict_mods"].get()))

    def start_game(self):
        s = self.session
        if not s or not s.is_host:
            return
        ok, why = s.can_start()
        if not ok:
            self.start_note.configure(text=why, fg=WARN)
            return
        save_path = None
        if s.settings.get("save"):
            from lobby import find_saves_dir
            save_path = os.path.join(find_saves_dir(self.info.user_dir) or "", s.settings["save"])
            if not os.path.exists(save_path):
                messagebox.showerror(APP_TITLE, "The chosen save no longer exists.")
                return
            if sims4_paths.game_running() and not messagebox.askyesno(
                    APP_TITLE, "The game is running. Save your game first so friends get the latest version. "
                               "Send the save now?"):
                return
        err = s.start_game(save_path)
        if err:
            self.start_note.configure(text=err, fg=WARN)

    def _player_menu(self, event):
        s = self.session
        if not (s and s.is_host):
            return
        row = self.tree.identify_row(event.y)
        if not row:
            return
        pid = int(row)
        if pid == 1:
            return
        name = next((p["name"] for p in s.players if p.get("id") == pid), "?")
        m = tk.Menu(self.root, tearoff=0, bg=PANEL2, fg=TEXT, activebackground="#24405f")
        m.add_command(label="Remove %s" % name, command=lambda: s.kick(pid))
        m.add_command(label="Ban %s for this session" % name, command=lambda: s.kick(pid, "Banned by the host.", True))
        m.tk_popup(event.x_root, event.y_root)

    # ------------------------------------------------------ event routing --
    def _pump(self):
        try:
            for _ in range(200):
                source, payload = self.events.get_nowait()
                try:
                    if source == "lobby":
                        self._lobby_event(*payload)
                    elif source == "bridge":
                        self._bridge_message(payload)
                    elif source == "upnp":
                        self._on_upnp(payload)
                    elif source == "probe":
                        self._on_probe(payload)
                except Exception:
                    log.exception("event %s failed", source)
        except queue.Empty:
            pass
        self.root.after(50, self._pump)

    def _to_bridge(self, msg):
        if self.link:
            self.link.send(msg)

    def _lobby_event(self, kind, d):
        s = self.session
        if kind == "state":
            self._show_players(d["players"])
            self._show_settings(d["settings"])
            self._to_bridge({"t": P.LOBBY_STATE, "players": d["players"]})
            if s and s.is_host and not s.started:
                ok, why = s.can_start()
                self.start_note.configure(text="Everyone is ready." if ok else why, fg=ACCENT if ok else MUTED)
        elif kind == "chat":
            self.chat_line(d.get("from", "?"), d.get("text", ""))
            self._to_bridge({"t": P.CHAT, "from": d.get("from"), "text": d.get("text")})
        elif kind == "joined":
            extra = (" (%s)" % d["warning"]) if d.get("warning") else ""
            self.chat_line("", "%s joined%s." % (d["name"], extra), True)
        elif kind == "left":
            self.chat_line("", d.get("note") or "%s left." % d["name"], True)
        elif kind == "refused":
            if s and s.is_host:
                self.chat_line("", "Refused a player: %s" % d["reason"], True)
        elif kind == "welcome":
            host = d.get("host_name")
            self.invite = {"host": "%s's lobby" % host,
                           "note": "Back in the game." if d.get("rejoined") else "Tick I'm ready when you are set."}
            self._render_invite()
            if d.get("rejoined"):
                self.chat_line("", "Reconnected to %s's lobby." % host, True)
            else:
                self.chat_line("", "Joined %s's lobby as %s." % (host, d.get("name")), True)
        elif kind == "reconnecting":
            self.chat_line("", "%s Reconnecting..." % d.get("reason"), True)
            self.toast("Connection lost, reconnecting...", WARN)
        elif kind == "closed":
            if s and not s.is_host:
                self._close_session()
                self.show("join")
                self.preview.configure(text="✖  " + (d.get("reason") or "Disconnected."), fg=BAD)
        elif kind == "started":
            self._on_started(d)
        elif kind == "save_progress":
            self._save_progress(d)
        elif kind == "game":
            self._to_bridge({"t": P.GAME, "ev": d.get("ev") or {}})
        elif kind == "hosting":
            self.toast("Lobby open on port %d." % d["port"], ACCENT)

    def _show_players(self, players):
        self.tree.delete(*self.tree.get_children())
        for p in players:
            if not isinstance(p, dict):
                continue
            notes = []
            if p.get("host"):
                notes.append("host")
            if p.get("warning"):
                notes.append(str(p["warning"]))
            if p.get("save_status"):
                notes.append(str(p["save_status"]))
            if not p.get("connected", True):
                status, tag = "reconnecting", "off"
            else:
                status, tag = ("ready" if p.get("ready") else "not ready"), ("warn" if p.get("warning") else "")
            store = {"steam": "Steam", "ea": "EA app"}.get(p.get("store"), "?")
            ping = "-" if p.get("host") or p.get("ping") is None else "%d ms" % p["ping"]
            try:
                iid = str(int(p.get("id")))
            except (TypeError, ValueError):
                continue
            self.tree.insert("", "end", iid=iid, tags=(tag,),
                             values=(P.clean_name(p.get("name")), status, store, p.get("version") or "?", ping,
                                     ", ".join(notes)))

    def _show_settings(self, s):
        self._updating_settings = True
        try:
            self.set_vars["world"].set(s.get("world", WORLDS[0]))
            self.set_vars["player_actions"].set(ACTION_CHOICES.get(s.get("player_actions"), ACTION_CHOICES["ask"]))
            self.set_vars["strict_mods"].set(bool(s.get("strict_mods", True)))
            if not (self.session and self.session.is_host):
                self.set_vars["save"].set(s.get("save") or NO_SAVE)
        finally:
            self._updating_settings = False

    def _on_started(self, d):
        settings = d.get("settings") or {}
        players = d.get("players") or []
        self.chat_line("", "The game is starting in %s." % settings.get("world", "?"), True)
        self.start_note.configure(text="Game started.", fg=ACCENT)
        self._to_bridge({"t": P.SESSION, "active": True, "players": players, "settings": settings,
                         "my_id": self.session.my_id if self.session else None})
        if settings.get("save") and self.session and not self.session.is_host:
            self.save_status.configure(text="Waiting for the host's save...")
            return
        self._offer_launch()

    def _save_progress(self, d):
        if d.get("slot"):
            self.save_status.configure(text="Save received. In the game: Load Game, pick the newest save.", fg=ACCENT)
            self._offer_launch()
        elif "done" in d and d.get("total"):
            pct = int(100 * d["done"] / max(1, d["total"]))
            self.save_status.configure(text="%s: %d%%" % (d.get("status"), pct), fg=BLUE)
        elif d.get("name"):
            self.chat_line("", "%s: %s" % (d["name"], d.get("status")), True)
        else:
            self.save_status.configure(text=d.get("status", ""), fg=WARN)

    def _offer_launch(self):
        if sims4_paths.game_running() or not self.info.install_dir:
            return
        if messagebox.askyesno(APP_TITLE, "Start The Sims 4 now?"):
            self.launch_game()

    def _bridge_message(self, m):
        t = m.get("t")
        s = self.session
        if t == P.BRIDGE_HELLO:
            self.toast("The game connected to the app (mod %s)." % P.clean_text(m.get("bridge_version") or "?", 12), ACCENT)
            if s:
                self._to_bridge({"t": P.LOBBY_STATE, "players": s.players})
                if s.started:
                    self._to_bridge({"t": P.SESSION, "active": True, "players": s.players, "settings": s.settings,
                                     "my_id": s.my_id})
            self._update_checks()
        elif t == P.CHAT and s:
            s.send_chat(m.get("text"))
        elif t == P.ZONE and s:
            info = m.get("info") if isinstance(m.get("info"), dict) else {}
            s.send_game({"kind": P.EV_ZONE, "info": info})
        elif t == P.GAME and s:
            ev = m.get("ev")
            if isinstance(ev, dict):
                s.send_game(ev)

    def on_close(self):
        s = self.session
        if s and s.is_host and len(s.players) > 1:
            if not messagebox.askyesno(APP_TITLE, "Closing the app closes the lobby for everyone. Close it?"):
                return
        mapper = self.mapper
        self._close_session()
        if mapper:
            t = threading.Thread(target=mapper.close, daemon=True)
            t.start()
            t.join(3)
        if self.link:
            self.link.close()
        self.root.destroy()


def main():
    logs = setup_logging()
    log.info("starting %s %s", APP_TITLE, P.APP_VERSION)
    root = tk.Tk()
    if already_running():
        root.withdraw()
        messagebox.showinfo(APP_TITLE, "Sims 4 Multiplayer is already open.")
        return
    try:
        App(root)
    except Exception:
        log.exception("startup failed")
        messagebox.showerror(APP_TITLE, "The app could not start. Details: %s" % os.path.join(logs, "app.log"))
        raise
    root.mainloop()


if __name__ == "__main__":
    main()
