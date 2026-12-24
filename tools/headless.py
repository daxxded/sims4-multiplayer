"""Run the companion without a window (for servers and remote tests).

    py tools\\headless.py host [--port 47200] [--password X] [--name Host]
    py tools\\headless.py join ADDRESS [--password X] [--name Friend] [--ready]

Routes chat and game events between the lobby and the local game exactly
like the app does, and prints every event as one JSON line.
"""

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "common"), os.path.join(ROOT, "companion")]

import s4mp_protocol as P  # noqa: E402
import sims4_paths  # noqa: E402
from game_link import GameLink  # noqa: E402
from lobby import LobbyClient, LobbyHost, LocalInfo  # noqa: E402
from modcheck import scan_mods  # noqa: E402


def out(kind, **data):
    print(json.dumps(dict(kind=kind, time=time.strftime("%H:%M:%S"), **data), default=str), flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=("host", "join"))
    ap.add_argument("address", nargs="?")
    ap.add_argument("--port", type=int, default=P.DEFAULT_LOBBY_PORT)
    ap.add_argument("--password", default="")
    ap.add_argument("--name", default=os.environ.get("USERNAME", "Player"))
    ap.add_argument("--ready", action="store_true")
    ap.add_argument("--minutes", type=float, default=60)
    ap.add_argument("--loose", action="store_true", help="let players with other mods join")
    a = ap.parse_args()

    info = sims4_paths.Sims4Info()
    mods = scan_mods(info.mods_dir)
    out("game", **info.summary(), mods=len(mods))
    local = LocalInfo(a.name, info.version, info.store, info.packs, mods, info.user_dir)
    state = {"session": None}

    def to_game(msg):
        if link:
            link.send(msg)

    def on_lobby(kind, d):
        out("lobby." + kind, **{k: v for k, v in d.items() if k != "mapper"})
        if kind == "chat":
            to_game({"t": P.CHAT, "from": d.get("from"), "text": d.get("text")})
        elif kind == "state":
            to_game({"t": P.LOBBY_STATE, "players": d["players"]})
        elif kind == "game":
            to_game({"t": P.GAME, "ev": d.get("ev")})
        elif kind == "started":
            to_game({"t": P.SESSION, "active": True, "players": d.get("players"), "settings": d.get("settings")})

    def on_bridge(m):
        out("bridge." + str(m.get("t")), **{k: v for k, v in m.items() if k not in ("t", "token")})
        s = state["session"]
        t = m.get("t")
        if t == P.BRIDGE_HELLO and s:
            to_game({"t": P.LOBBY_STATE, "players": s.players})
        elif t == P.CHAT and s:
            s.send_chat(m.get("text"))
        elif t == P.ZONE and s:
            s.send_game({"kind": P.EV_ZONE, "info": m.get("info") or {}})
        elif t == P.GAME and s and isinstance(m.get("ev"), dict):
            s.send_game(m["ev"])

    link = GameLink(info.user_dir, on_bridge) if info.user_dir else None
    if link:
        link.start()
        out("link", port=link.port, port_busy=link.port_busy)

    if a.mode == "host":
        s = LobbyHost(local, on_lobby, port=a.port, password=a.password, settings={"strict_mods": not a.loose})
        s.start_server()
    else:
        s = LobbyClient(local, on_lobby, password=a.password)
        s.connect(a.address)
        if a.ready:
            time.sleep(1)
            s.set_ready(True)
    state["session"] = s

    # Commands on stdin are not available over a task; read a command file instead.
    cmd_file = os.path.join(ROOT, "headless_cmd.txt")
    end = time.time() + a.minutes * 60
    try:
        while time.time() < end:
            time.sleep(0.5)
            if os.path.exists(cmd_file):
                with open(cmd_file, "r", encoding="utf-8") as f:
                    lines = f.read().splitlines()
                os.remove(cmd_file)
                for line in lines:
                    cmd, _, arg = line.partition(" ")
                    if cmd == "chat":
                        s.send_chat(arg)
                    elif cmd == "start" and s.is_host:
                        out("start", error=s.start_game())
                    elif cmd == "notify":
                        to_game({"t": P.NOTIFY, "title": "Multiplayer", "text": arg})
                    elif cmd == "quit":
                        end = 0
    finally:
        s.close()
        if link:
            link.close()
        out("stopped")


if __name__ == "__main__":
    main()
