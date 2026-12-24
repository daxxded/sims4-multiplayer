"""Link between the companion app and the bridge mod inside The Sims 4.

Two transports, the bridge uses whichever works inside the game:
  1. TCP on 127.0.0.1 only (fast).
  2. A file mailbox in <Sims 4 user folder>\\s4mp\\ (always works, ~10 Hz).

The app writes s4mp\\link.json with the port and a session token; the bridge
reads it on start and must present the token.
"""

import json
import os
import secrets
import socket
import threading
import time

import s4mp_protocol as P

ALIVE_AFTER = 6.0


class GameLink(object):

    def __init__(self, user_dir, on_message, port=P.DEFAULT_GAME_LINK_PORT):
        self.user_dir = user_dir
        self.on_message = on_message
        self.port = port
        self.token = secrets.token_hex(8)
        self.dir = os.path.join(user_dir, "s4mp") if user_dir else None
        self._srv = None
        self._conn = None
        self._conn_lock = threading.Lock()
        self._running = False
        self._last_seen = 0.0
        self._seq = 0
        self.transport = None
        self.bridge_info = {}
        self.port_busy = False

    # ---- lifecycle ----
    def start(self):
        self._running = True
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", self.port))
            srv.listen(2)
            self.port = srv.getsockname()[1]
            self._srv = srv
            threading.Thread(target=self._accept_loop, name="s4mp-link", daemon=True).start()
        except OSError:
            self._srv = None  # port busy: the file mailbox still works
            self.port_busy = True
        if self.dir:
            for sub in ("to_game", "from_game"):
                os.makedirs(os.path.join(self.dir, sub), exist_ok=True)
            for n in os.listdir(os.path.join(self.dir, "to_game")):
                _silent_remove(os.path.join(self.dir, "to_game", n))  # stale from a previous run
            info = {"proto": P.PROTOCOL_VERSION, "port": self.port if self._srv else 0,
                    "token": self.token, "pid": os.getpid(), "written": time.time()}
            tmp = os.path.join(self.dir, "link.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(info, f)
            os.replace(tmp, os.path.join(self.dir, "link.json"))
            threading.Thread(target=self._mailbox_loop, name="s4mp-mailbox", daemon=True).start()

    def close(self):
        self._running = False
        if self._srv:
            try:
                self._srv.close()
            except OSError:
                pass
        with self._conn_lock:
            if self._conn:
                self._conn.close()
        if self.dir:
            _silent_remove(os.path.join(self.dir, "link.json"))

    @property
    def connected(self):
        return time.time() - self._last_seen < ALIVE_AFTER

    # ---- sending ----
    def send(self, msg):
        with self._conn_lock:
            conn = self._conn
        if conn is not None and not conn.closed and self.transport == "tcp":
            if conn.send(msg):
                return True
        if self.dir:
            self._seq += 1
            name = "%016d-%06d.json" % (time.time_ns() // 1000, self._seq)
            d = os.path.join(self.dir, "to_game")
            try:
                with open(os.path.join(d, name + ".tmp"), "wb") as f:
                    f.write(P.encode(msg))
                os.replace(os.path.join(d, name + ".tmp"), os.path.join(d, name))
                return True
            except OSError:
                return False
        return False

    # ---- receiving ----
    def _deliver(self, msg, transport):
        self._last_seen = time.time()
        self.transport = transport
        if msg.get("t") == P.BRIDGE_HELLO:
            if msg.get("token") != self.token:
                return
            self.bridge_info = msg
            self.send({"t": P.APP_HELLO, "proto": P.PROTOCOL_VERSION})
        if msg.get("t") in (P.PING, P.PONG):
            return
        try:
            self.on_message(msg)
        except Exception:
            pass

    def _accept_loop(self):
        from lobby import Conn
        while self._running:
            try:
                sock, _ = self._srv.accept()
            except OSError:
                break
            conn = Conn(sock, limit=256 * 1024)
            with self._conn_lock:
                if self._conn:
                    self._conn.close()
                self._conn = conn
            threading.Thread(target=self._read_loop, args=(conn,), daemon=True).start()

    def _read_loop(self, conn):
        authed = False
        try:
            while self._running:
                msgs = conn.read()
                if msgs is None:
                    break
                for m in msgs:
                    if not authed:
                        if m.get("t") != P.BRIDGE_HELLO or m.get("token") != self.token:
                            conn.close()
                            return
                        authed = True
                    self._deliver(m, "tcp")
        except P.ProtocolError:
            conn.close()

    def _mailbox_loop(self):
        d = os.path.join(self.dir, "from_game")
        while self._running:
            try:
                names = sorted(n for n in os.listdir(d) if n.endswith(".json"))
            except OSError:
                names = []
            for n in names:
                path = os.path.join(d, n)
                try:
                    with open(path, "rb") as f:
                        data = f.read()
                    os.remove(path)
                except OSError:
                    continue
                for line in data.splitlines():
                    try:
                        msg = P.decode(line)
                    except P.ProtocolError:
                        continue
                    # Every mailbox message carries the token (files have no session).
                    if msg is not None and msg.get("token") == self.token:
                        self._deliver(msg, "file")
            time.sleep(0.1)


def _silent_remove(path):
    try:
        os.remove(path)
    except OSError:
        pass
