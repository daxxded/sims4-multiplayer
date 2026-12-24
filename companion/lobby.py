"""Lobby networking: one player hosts, up to three others join.

The host's companion app is the server (like a Minecraft server). Others
connect to its address: a LAN IP, the host's public IP with the port
forwarded (automatically over UPnP when the router allows it), an invite code,
or an address from playit.gg / Tailscale / ZeroTier / Radmin VPN.

Safety rules:
- The host is authoritative: it stamps who sent every chat line and game
  event, so nobody can speak or act for another player.
- Optional lobby password, never sent in clear (salted hash of a fresh nonce).
- Every field from the network is type-checked and size-capped.
- Flood limits per player; repeated wrong passwords ban that address.
- A player who drops after the game started can rejoin with their secret
  rejoin token and gets the same seat back.
- Received saves go to a NEW slot, are size-capped, disk-checked and
  hash-verified; a broken transfer leaves nothing behind.

All callbacks (on_event) run on network threads; the GUI must hand them to
its own thread.
"""

import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import shutil
import socket
import threading
import time

import s4mp_protocol as P
from modcheck import describe_mismatch, diff_mods, mods_fingerprint

log = logging.getLogger("s4mp.lobby")

SAVE_CHUNK_RAW = 192 * 1024
PING_EVERY = 4.0
DROP_AFTER = 25.0
HELLO_TIMEOUT = 15.0
MAX_PENDING = 8
MAX_BAD_PASSWORDS = 5
REJOIN_WINDOW = 15 * 60
MAX_MODS = 50000

DEFAULT_SETTINGS = {
    "max_players": 4,
    "save": "",              # filename in the host's Saves folder
    "world": "Willow Creek",
    "player_actions": "ask",  # what players may do to each other's sims: allow / ask / block
    "strict_mods": True,      # refuse players whose mods differ
    "strict_version": True,   # refuse players on another game version
}

WORLDS = [
    "Willow Creek", "Oasis Springs", "Newcrest", "Magnolia Promenade", "Windenburg",
    "San Myshuno", "Forgotten Hollow", "Brindleton Bay", "Del Sol Valley", "StrangerVille",
    "Sulani", "Glimmerbrook", "Britechester", "Evergreen Harbor", "Mt. Komorebi",
    "Henford-on-Bagley", "Tartosa", "Moonwood Mill", "Copperdale", "San Sequoia",
    "Chestnut Ridge", "Tomarang", "Ciudad Enamorada", "Ravenwood", "Nordhaven",
]


# ---------------------------------------------------------------------------
# input validation
# ---------------------------------------------------------------------------

def _str(v, limit=64, default=None):
    if isinstance(v, str):
        return v[:limit]
    return default


def sanitize_mods(mods):
    out = []
    if not isinstance(mods, list):
        return out
    for m in mods[:MAX_MODS]:
        if not isinstance(m, dict):
            continue
        h = m.get("hash")
        if not isinstance(h, str) or not re.match(r"^[0-9a-f]{8,64}$", h):
            continue
        name = P.clean_text(m.get("name") or "?", 120) or "?"
        size = m.get("size") if isinstance(m.get("size"), int) else 0
        out.append({"name": name, "hash": h, "size": size})
    return out


def sanitize_settings(s):
    out = dict(DEFAULT_SETTINGS)
    if isinstance(s, dict):
        try:
            out["max_players"] = max(2, min(P.MAX_PLAYERS_LIMIT, int(s.get("max_players", 4))))
        except (TypeError, ValueError):
            pass
        out["save"] = P.clean_text(_str(s.get("save"), 64, ""), 64)
        out["world"] = P.clean_text(_str(s.get("world"), 64, out["world"]), 64) or out["world"]
        if s.get("player_actions") in ("allow", "ask", "block"):
            out["player_actions"] = s["player_actions"]
        out["strict_mods"] = bool(s.get("strict_mods", True))
        out["strict_version"] = bool(s.get("strict_version", True))
    return out


def sanitize_game_event(ev):
    """Gameplay events are relayed to other games: keep only small, plain data."""
    if not isinstance(ev, dict) or not isinstance(ev.get("kind"), str):
        return None
    out = {}
    for k, v in list(ev.items())[:32]:
        if not isinstance(k, str) or len(k) > 32:
            continue
        if isinstance(v, bool) or v is None:
            out[k] = v
        elif isinstance(v, int):
            out[k] = max(-(2 ** 63), min(2 ** 64, v))
        elif isinstance(v, float):
            out[k] = v
        elif isinstance(v, str):
            out[k] = P.clean_text(v, 200)
        elif isinstance(v, dict):
            out[k] = {str(a)[:32]: (b if isinstance(b, (int, float, bool)) or b is None else P.clean_text(str(b), 200))
                      for a, b in list(v.items())[:32]}
        elif isinstance(v, list):
            out[k] = [P.clean_text(str(x), 80) if not isinstance(x, (int, float)) else x for x in v[:16]]
    return out


# ---------------------------------------------------------------------------
# connection helpers
# ---------------------------------------------------------------------------

class Player(object):
    def __init__(self, pid, name, is_host=False):
        self.id = pid
        self.name = name
        self.is_host = is_host
        self.ready = is_host
        self.version = None
        self.store = None
        self.packs = []
        self.mods_fp = None
        self.warning = ""
        self.save_status = ""
        self.conn = None
        self.addr = None
        self.rejoin_token = secrets.token_hex(16)
        self.ping_ms = None
        self.connected = True
        self.chat_limit = P.RateLimiter(2.0, 8)
        self.game_limit = P.RateLimiter(30.0, 60)
        self.strikes = 0

    def public(self):
        return {"id": self.id, "name": self.name, "host": self.is_host, "ready": self.ready,
                "version": self.version, "store": self.store, "warning": self.warning,
                "save_status": self.save_status, "ping": self.ping_ms, "connected": self.connected}


class Conn(object):
    """A socket with a send lock and a line reader."""

    def __init__(self, sock, limit=P.MAX_LINE_BYTES):
        self.sock = sock
        self.lock = threading.Lock()
        self.buf = P.LineBuffer(limit)
        self.last_seen = time.time()
        self.closed = False

    def send(self, msg):
        data = P.encode(msg)
        with self.lock:
            if self.closed:
                return False
            try:
                self.sock.sendall(data)
                return True
            except OSError:
                self._close_locked()
                return False

    def read(self):
        """Block until messages arrive. Returns None when the connection is gone."""
        try:
            data = self.sock.recv(65536)
        except OSError:
            data = b""
        if not data:
            self.close()
            return None
        self.last_seen = time.time()
        return self.buf.feed(data)

    def close(self):
        with self.lock:
            self._close_locked()

    def _close_locked(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class LocalInfo(object):
    """What this PC brings to a lobby."""

    def __init__(self, name, version=None, store=None, packs=None, mods=None, user_dir=None):
        self.name = P.clean_name(name)
        self.version = version
        self.store = store
        self.packs = list(packs or [])
        self.mods = list(mods or [])
        self.user_dir = user_dir

    def hello(self):
        return {"t": P.HELLO, "proto": P.PROTOCOL_VERSION, "app": P.APP_VERSION, "name": self.name,
                "version": self.version, "store": self.store, "packs": self.packs,
                "mods": self.mods, "mods_fp": mods_fingerprint(self.mods)}


class Session(object):
    """Common interface the GUI talks to."""

    is_host = False

    def __init__(self, local, on_event):
        self.local = local
        self.on_event = on_event
        self.my_id = None
        self.players = []
        self.settings = dict(DEFAULT_SETTINGS)
        self.started = False

    def emit(self, kind, **data):
        try:
            self.on_event(kind, data)
        except Exception:  # never let the GUI kill a network thread
            log.exception("event handler failed for %s", kind)


# ---------------------------------------------------------------------------
# Host
# ---------------------------------------------------------------------------

class LobbyHost(Session):
    is_host = True

    def __init__(self, local, on_event, port=P.DEFAULT_LOBBY_PORT, settings=None, bind="0.0.0.0",
                 password=""):
        Session.__init__(self, local, on_event)
        self.settings = sanitize_settings(dict(DEFAULT_SETTINGS, **(settings or {})))
        self.port = port
        self.bind = bind
        self.password = password or ""
        self._lock = threading.RLock()
        self._next_id = 2
        host = Player(1, local.name, is_host=True)
        host.version, host.store, host.packs = local.version, local.store, local.packs
        host.mods_fp = mods_fingerprint(local.mods)
        self._players = {1: host}
        self._dropped = {}       # rejoin token -> (Player, time dropped)
        self._banned = set()     # addresses
        self._bad_pw = {}        # address -> count
        self._pending = 0
        self.my_id = 1
        self._srv = None
        self._running = False

    # ---- lifecycle ----
    def start_server(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt":
            # Refuse to share the port with another program (Windows-specific flag).
            srv.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
        else:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind((self.bind, self.port))
        srv.listen(16)
        self.port = srv.getsockname()[1]
        self._srv = srv
        self._running = True
        threading.Thread(target=self._accept_loop, name="s4mp-accept", daemon=True).start()
        threading.Thread(target=self._ping_loop, name="s4mp-ping", daemon=True).start()
        self._publish()
        log.info("hosting on port %d", self.port)
        self.emit("hosting", port=self.port)

    def close(self):
        self._running = False
        with self._lock:
            players = list(self._players.values())
        for p in players:
            if p.conn:
                p.conn.send({"t": P.BYE, "reason": "The host closed the lobby."})
                p.conn.close()
        if self._srv:
            try:
                self._srv.close()
            except OSError:
                pass
        self.emit("closed", reason="Lobby closed.")

    def preview(self):
        with self._lock:
            return {"host": self._players[1].name, "players": len(self._players),
                    "max_players": self.settings["max_players"], "password": bool(self.password),
                    "version": self._players[1].version, "started": self.started,
                    "world": self.settings["world"], "app": P.APP_VERSION, "proto": P.PROTOCOL_VERSION}

    # ---- networking ----
    def _accept_loop(self):
        while self._running:
            try:
                sock, addr = self._srv.accept()
            except OSError:
                if not self._running:
                    break
                time.sleep(0.2)
                continue
            ip = addr[0]
            with self._lock:
                too_many = self._pending >= MAX_PENDING
                banned = ip in self._banned
                if not too_many and not banned:
                    self._pending += 1
            if too_many or banned:
                try:
                    sock.close()
                except OSError:
                    pass
                continue
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            threading.Thread(target=self._client_loop, args=(Conn(sock), ip),
                             name="s4mp-client", daemon=True).start()

    def _ping_loop(self):
        while self._running:
            time.sleep(PING_EVERY)
            now = time.time()
            with self._lock:
                players = [p for p in self._players.values() if p.conn]
                for tok, (p, when) in list(self._dropped.items()):
                    if now - when > REJOIN_WINDOW:
                        del self._dropped[tok]
            for p in players:
                if now - p.conn.last_seen > DROP_AFTER:
                    log.info("dropping %s: silent", p.name)
                    p.conn.close()
                else:
                    p.conn.send({"t": P.PING, "ts": now})

    def _client_loop(self, conn, ip):
        player = None
        pending = [True]

        def done_pending():
            if pending[0]:
                pending[0] = False
                with self._lock:
                    self._pending = max(0, self._pending - 1)
        try:
            conn.sock.settimeout(HELLO_TIMEOUT)
            nonce = secrets.token_hex(16)
            conn.send({"t": P.CHALLENGE, "nonce": nonce, "lobby": self.preview()})
            hello = None
            leftovers = []
            while hello is None:
                msgs = conn.read()
                if msgs is None:
                    return
                if msgs:
                    hello, leftovers = msgs[0], msgs[1:]
            done_pending()
            if hello.get("t") != P.HELLO:
                conn.send({"t": P.REJECT, "reason": "Not a Sims 4 Multiplayer client."})
                return
            player = self._admit(conn, hello, nonce, ip)
            if player is None:
                return
            conn.sock.settimeout(None)
            conn.buf.limit = P.MAX_CLIENT_LINE_BYTES
            for m in leftovers:
                self._handle(player, m)
            while self._running and not conn.closed:
                msgs = conn.read()
                if msgs is None:
                    break
                for m in msgs:
                    self._handle(player, m)
        except P.ProtocolError as e:
            conn.send({"t": P.BYE, "reason": "Protocol error: %s" % e})
        except Exception:
            log.exception("client loop crashed")
        finally:
            conn.close()
            done_pending()
            if player is not None:
                self._on_disconnect(player, conn)

    def _on_disconnect(self, player, conn):
        with self._lock:
            if player.conn is not conn:
                return  # already replaced by a rejoin
            if self._players.get(player.id) is not player:
                return  # kicked
            if self.started:
                player.connected = False
                player.conn = None
                self._dropped[player.rejoin_token] = (player, time.time())
                note = "%s lost the connection (can rejoin)." % player.name
            else:
                self._players.pop(player.id, None)
                note = None
        self.emit("left", name=player.name, note=note)
        self._publish()

    def _admit(self, conn, hello, nonce, ip):
        def reject(reason, quiet=False):
            conn.send({"t": P.REJECT, "reason": reason})
            if not quiet:
                self.emit("refused", reason=reason)
            log.info("refused %s: %s", ip, reason)
            return None

        if hello.get("proto") != P.PROTOCOL_VERSION:
            return reject("Different Sims 4 Multiplayer version (host %s, you %s). Both players need the same "
                          "version of the app." % (P.APP_VERSION, _str(hello.get("app"), 16, "older")))
        if self.password:
            proof = _str(hello.get("password_proof"), 64, "")
            if not hmac.compare_digest(proof, P.password_proof(nonce, self.password)):
                with self._lock:
                    n = self._bad_pw.get(ip, 0) + 1
                    self._bad_pw[ip] = n
                    if n >= MAX_BAD_PASSWORDS:
                        self._banned.add(ip)
                return reject("Wrong lobby password." if proof else "This lobby needs a password.", quiet=not proof)

        token = _str(hello.get("rejoin_token"), 64)
        with self._lock:
            if token and token in self._dropped:
                p, _when = self._dropped.pop(token)
                old = p.conn
                p.conn, p.addr, p.connected = conn, ip, True
                if old:
                    old.close()
                rejoined = p
            else:
                rejoined = None
        if rejoined:
            conn.send({"t": P.WELCOME, "id": rejoined.id, "name": rejoined.name,
                       "host_name": self._players[1].name, "rejoin_token": rejoined.rejoin_token,
                       "rejoined": True})
            if self.started:
                conn.send({"t": P.START, "settings": self.settings, "players": self.players})
            self.emit("joined", name=rejoined.name, warning="rejoined")
            self._publish()
            return rejoined

        with self._lock:
            if self.started:
                return reject("The game has already started.")
            if len(self._players) >= int(self.settings["max_players"]):
                return reject("The lobby is full.")
            host = self._players[1]
            version = _str(hello.get("version"), 32)
            if self.settings["strict_version"] and host.version and version and version != host.version:
                return reject("Different game version: host %s, you %s. Update The Sims 4 so both match "
                              "(Steam and the EA app get the same updates)." % (host.version, version))
            mods = sanitize_mods(hello.get("mods"))
            missing, extra = diff_mods(self.local.mods, mods)
            mismatch = describe_mismatch(missing, extra)
            if mismatch and self.settings["strict_mods"]:
                return reject("Your mods differ from the host's: " + mismatch)
            name = P.clean_name(hello.get("name"))
            taken = {p.name.lower() for p in self._players.values()}
            base, n = name, 2
            while name.lower() in taken:
                name = "%s %d" % (base[:21], n)
                n += 1
            p = Player(self._next_id, name)
            self._next_id += 1
            p.conn, p.addr = conn, ip
            p.version = version
            p.store = hello.get("store") if hello.get("store") in ("ea", "steam") else None
            packs = hello.get("packs") if isinstance(hello.get("packs"), list) else []
            p.packs = [x.upper()[:8] for x in packs[:300] if isinstance(x, str)]
            p.mods_fp = _str(hello.get("mods_fp"), 32)
            warnings = []
            if mismatch:
                warnings.append("mods differ")
            if host.packs and set(p.packs) != set(host.packs):
                warnings.append("packs differ")
            if host.version and version and version != host.version:
                warnings.append("version differs")
            p.warning = ", ".join(warnings)
            self._players[p.id] = p
        conn.send({"t": P.WELCOME, "id": p.id, "name": p.name, "host_name": host.name,
                   "rejoin_token": p.rejoin_token})
        self.emit("joined", name=p.name, warning=p.warning)
        self._publish()
        return p

    def _strike(self, player, why):
        player.strikes += 1
        if player.strikes >= 20:
            log.warning("kicking %s for flooding (%s)", player.name, why)
            self.kick(player.id, "Too many messages.")

    def _handle(self, player, m):
        t = m.get("t")
        if t == P.PONG:
            ts = m.get("ts")
            if isinstance(ts, (int, float)):
                player.ping_ms = max(0, int((time.time() - ts) * 1000))
            return
        if t == P.PING:
            player.conn.send({"t": P.PONG, "ts": m.get("ts")})
            return
        if t == P.READY:
            player.ready = bool(m.get("ready"))
            self._publish()
        elif t == P.CHAT:
            if player.chat_limit.allow():
                self._chat(player, m.get("text"))
            else:
                self._strike(player, "chat")
        elif t == P.GAME:
            if player.game_limit.allow():
                self._game(player, m.get("ev"))
            else:
                self._strike(player, "game")
        elif t == P.SAVE_DONE:
            ok = bool(m.get("ok"))
            player.save_status = "save ready" if ok else ("save failed: %s" % P.clean_text(m.get("error") or "?", 80))
            self.emit("save_progress", name=player.name, status=player.save_status)
            self._publish()
        elif t == P.BYE:
            player.conn.close()

    # ---- state ----
    def _publish(self):
        with self._lock:
            self.players = [p.public() for p in sorted(self._players.values(), key=lambda x: x.id)]
            state = {"t": P.LOBBY_STATE, "players": self.players, "settings": self.settings,
                     "started": self.started}
            conns = [p.conn for p in self._players.values() if p.conn]
        for c in conns:
            c.send(state)
        self.emit("state", players=self.players, settings=self.settings)

    def _broadcast(self, msg, exclude=None):
        with self._lock:
            conns = [p.conn for p in self._players.values() if p.conn and p.id != exclude]
        for c in conns:
            c.send(msg)

    def _chat(self, player, text):
        text = P.clean_text(text)
        if not text:
            return
        msg = {"t": P.CHAT, "from": player.name, "from_id": player.id, "text": text}
        self._broadcast(msg)
        self.emit("chat", **{k: v for k, v in msg.items() if k != "t"})

    def _game(self, player, ev):
        ev = sanitize_game_event(ev)
        if ev is None:
            return
        ev["player"] = player.id
        ev["player_name"] = player.name
        self._broadcast({"t": P.GAME, "ev": ev}, exclude=player.id)
        if player.id != 1:
            self.emit("game", ev=ev)

    # ---- actions from the host's own GUI ----
    def send_chat(self, text):
        self._chat(self._players[1], text)

    def send_game(self, ev):
        self._game(self._players[1], ev)

    def set_ready(self, ready):
        pass  # the host is always ready

    def kick(self, pid, reason="Removed by the host.", ban=False):
        with self._lock:
            p = self._players.get(pid)
            if p is None or p.is_host:
                return False
            self._players.pop(pid, None)
            self._dropped.pop(p.rejoin_token, None)
            if ban and p.addr:
                self._banned.add(p.addr)
            conn = p.conn
        if conn:
            conn.send({"t": P.BYE, "reason": reason, "kicked": True})
            conn.close()
        self.emit("left", name=p.name, note="%s was %s." % (p.name, "banned" if ban else "removed"))
        self._publish()
        return True

    def update_settings(self, **changes):
        with self._lock:
            merged = dict(self.settings)
            merged.update({k: v for k, v in changes.items() if k in DEFAULT_SETTINGS})
            self.settings = sanitize_settings(merged)
        self._publish()

    def can_start(self):
        with self._lock:
            players = list(self._players.values())
        if len(players) < 2:
            return False, "Wait for at least one other player."
        not_ready = [p.name for p in players if not p.ready]
        if not_ready:
            return False, "Not ready yet: " + ", ".join(not_ready)
        return True, ""

    def start_game(self, save_path=None):
        ok, why = self.can_start()
        if not ok:
            return why
        if save_path and os.path.getsize(save_path) > P.MAX_SAVE_BYTES:
            return "That save is too large to send."
        with self._lock:
            self.started = True
            players = list(self._players.values())
        msg = {"t": P.START, "settings": self.settings, "players": [p.public() for p in players]}
        self._broadcast(msg)
        self._publish()
        self.emit("started", settings=self.settings, players=self.players)
        if save_path:
            for p in players:
                if p.conn:
                    p.save_status = "sending save"
                    threading.Thread(target=self._send_save, args=(p, save_path),
                                     name="s4mp-save", daemon=True).start()
            self._publish()
        return None

    def _send_save(self, player, path):
        conn = player.conn
        try:
            size = os.path.getsize(path)
            digest = hashlib.sha256()
            conn.send({"t": P.SAVE_BEGIN, "name": os.path.basename(path), "size": size})
            sent = 0
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(SAVE_CHUNK_RAW)
                    if not chunk:
                        break
                    digest.update(chunk)
                    if not conn.send({"t": P.SAVE_CHUNK, "data": base64.b64encode(chunk).decode("ascii")}):
                        return
                    sent += len(chunk)
            conn.send({"t": P.SAVE_END, "sha256": digest.hexdigest(), "size": sent})
        except OSError as e:
            player.save_status = "save failed: %s" % e
            self._publish()


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

def parse_address(text, default_port=P.DEFAULT_LOBBY_PORT):
    """Invite code, '1.2.3.4', '1.2.3.4:47200', 'name.playit.gg:12345', '[::1]:47200'."""
    from netutil import looks_like_code, parse_invite_code
    text = (text or "").strip()
    if not text:
        raise ValueError("Enter the host's address or invite code.")
    if looks_like_code(text):
        r = parse_invite_code(text)
        if not r:
            raise ValueError("That invite code is not valid. Check for typos.")
        return r
    text = re.sub(r"^[a-z]+://", "", text, flags=re.IGNORECASE).rstrip("/")
    m = re.match(r"^\[([^\]]+)\](?::(\d+))?$", text)
    if m:
        host, port = m.group(1), int(m.group(2) or default_port)
    elif text.count(":") == 1:
        host, port_s = text.split(":")
        if not port_s.strip().isdigit():
            raise ValueError("The port after ':' must be a number.")
        host, port = host.strip(), int(port_s)
    else:
        host, port = text, default_port
    if not (0 < port < 65536):
        raise ValueError("The port must be between 1 and 65535.")
    if not host or not re.match(r"^[A-Za-z0-9.\-:]+$", host):
        raise ValueError("That address has characters that cannot be in an address.")
    return host, port


class LobbyClient(Session):

    RECONNECT_FOR = 120.0

    def __init__(self, local, on_event, password=""):
        Session.__init__(self, local, on_event)
        self.conn = None
        self.password = password or ""
        self.address = None
        self.rejoin_token = None
        self._save = None
        self._closing = False

    def connect(self, address, timeout=10):
        self.address = parse_address(address)
        self._open(timeout)
        threading.Thread(target=self._loop, name="s4mp-client", daemon=True).start()

    def _open(self, timeout=10):
        sock = socket.create_connection(self.address, timeout=timeout)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        sock.settimeout(None)
        self.conn = Conn(sock)

    def close(self):
        self._closing = True
        if self.conn and not self.conn.closed:
            self.conn.send({"t": P.BYE})
            self.conn.close()

    def _loop(self):
        while True:
            reason, final = self._run_connection()
            self._abort_save()
            if final or self._closing or not self.started or not self.rejoin_token:
                self.emit("closed", reason=reason)
                return
            # The game is running: try to get the seat back.
            self.emit("reconnecting", reason=reason)
            end = time.time() + self.RECONNECT_FOR
            while time.time() < end and not self._closing:
                time.sleep(3)
                try:
                    self._open(timeout=6)
                    break
                except OSError:
                    continue
            else:
                self.emit("closed", reason=reason + " Could not reconnect.")
                return
            if self._closing:
                return

    def _run_connection(self):
        """Returns (reason, final)."""
        try:
            while True:
                msgs = self.conn.read()
                if msgs is None:
                    return "Lost the connection to the host.", False
                for m in msgs:
                    r = self._handle(m)
                    if r:
                        return r
        except P.ProtocolError as e:
            return "Protocol error: %s" % e, False
        except Exception as e:  # keep the app alive whatever the host sends
            log.exception("client handler crashed")
            return "Unexpected error: %s" % e, True
        finally:
            self.conn.close()

    def _handle(self, m):
        t = m.get("t")
        if t == P.CHALLENGE:
            hello = self.local.hello()
            lobby = m.get("lobby") if isinstance(m.get("lobby"), dict) else {}
            if self.password:
                hello["password_proof"] = P.password_proof(_str(m.get("nonce"), 64, ""), self.password)
            if self.rejoin_token:
                hello["rejoin_token"] = self.rejoin_token
            self.conn.send(hello)
        elif t == P.PING:
            self.conn.send({"t": P.PONG, "ts": m.get("ts")})
        elif t == P.WELCOME:
            self.my_id = m.get("id")
            self.rejoin_token = _str(m.get("rejoin_token"), 64) or self.rejoin_token
            self.emit("welcome", id=self.my_id, name=_str(m.get("name"), 32), rejoined=bool(m.get("rejoined")),
                      host_name=P.clean_name(m.get("host_name")))
        elif t == P.REJECT:
            reason = P.clean_text(m.get("reason") or "Refused by the host.", 300)
            self.emit("refused", reason=reason)
            return reason, True
        elif t == P.BYE:
            return P.clean_text(m.get("reason") or "The host closed the lobby.", 300), True
        elif t == P.LOBBY_STATE:
            players = m.get("players")
            self.players = [p for p in players if isinstance(p, dict)][:P.MAX_PLAYERS_LIMIT] if isinstance(players, list) else []
            self.settings = sanitize_settings(m.get("settings"))
            self.started = bool(m.get("started"))
            self.emit("state", players=self.players, settings=self.settings)
        elif t == P.CHAT:
            self.emit("chat", **{"from": P.clean_name(m.get("from")), "from_id": m.get("from_id"),
                                 "text": P.clean_text(m.get("text"))})
        elif t == P.START:
            self.started = True
            self.emit("started", settings=sanitize_settings(m.get("settings")), players=self.players)
        elif t == P.GAME:
            ev = sanitize_game_event(m.get("ev"))
            if ev:
                self.emit("game", ev=ev)
        elif t == P.SAVE_BEGIN:
            self._save_begin(m)
        elif t == P.SAVE_CHUNK:
            self._save_chunk(m)
        elif t == P.SAVE_END:
            self._save_end(m)
        return None

    # ---- save transfer ----
    def _save_fail(self, why):
        self._abort_save()
        self.conn.send({"t": P.SAVE_DONE, "ok": False, "error": why})
        self.emit("save_progress", status="Save transfer failed: %s" % why)

    def _abort_save(self):
        s, self._save = self._save, None
        if s:
            try:
                s["file"].close()
            except OSError:
                pass
            try:
                os.remove(s["tmp"])
            except OSError:
                pass

    def _save_begin(self, m):
        self._abort_save()
        if not self.started:
            return
        size = m.get("size")
        if not isinstance(size, int) or size <= 0 or size > P.MAX_SAVE_BYTES:
            return self._save_fail("bad size")
        saves_dir = find_saves_dir(self.local.user_dir)
        if not saves_dir:
            return self._save_fail("no Saves folder on this PC")
        if shutil.disk_usage(saves_dir).free < size + 200 * 1024 * 1024:
            return self._save_fail("not enough disk space")
        slot = next_free_slot(saves_dir)
        tmp = os.path.join(saves_dir, slot + ".s4mp_part")
        self._save = {"slot": slot, "tmp": tmp, "file": open(tmp, "wb"),
                      "sha": hashlib.sha256(), "size": size, "got": 0, "dir": saves_dir}
        self.emit("save_progress", status="Receiving the host's save", done=0, total=size)

    def _save_chunk(self, m):
        s = self._save
        if not s:
            return
        try:
            data = base64.b64decode(m.get("data") or "", validate=True)
        except (ValueError, TypeError):
            return self._save_fail("corrupted in transfer")
        if s["got"] + len(data) > s["size"]:
            return self._save_fail("more data than announced")
        s["file"].write(data)
        s["sha"].update(data)
        s["got"] += len(data)
        self.emit("save_progress", status="Receiving the host's save", done=s["got"], total=s["size"])

    def _save_end(self, m):
        s = self._save
        if not s:
            return
        s["file"].close()
        if s["got"] != s["size"] or s["sha"].hexdigest() != m.get("sha256"):
            return self._save_fail("corrupted in transfer")
        self._save = None
        final = os.path.join(s["dir"], s["slot"])
        if os.path.exists(final):  # never overwrite
            os.remove(s["tmp"])
            return self._save_fail("slot taken")
        os.replace(s["tmp"], final)
        self.conn.send({"t": P.SAVE_DONE, "ok": True})
        self.emit("save_progress", status="Save received", slot=s["slot"], done=s["got"], total=s["got"])

    # ---- actions ----
    def send_chat(self, text):
        text = P.clean_text(text)
        if text and self.conn:
            self.conn.send({"t": P.CHAT, "text": text})

    def send_game(self, ev):
        if self.conn:
            self.conn.send({"t": P.GAME, "ev": ev})

    def set_ready(self, ready):
        if self.conn:
            self.conn.send({"t": P.READY, "ready": bool(ready)})


def find_saves_dir(user_dir):
    if not user_dir:
        return None
    for name in ("Saves", "saves"):
        d = os.path.join(user_dir, name)
        if os.path.isdir(d):
            return d
    return None


def next_free_slot(saves_dir):
    """A new Slot_XXXXXXXX.save name that does not overwrite any save."""
    used = set()
    for n in os.listdir(saves_dir):
        m = re.match(r"^Slot_([0-9a-fA-F]{8})\.save", n)
        if m:
            used.add(int(m.group(1), 16))
    n = max(used) + 1 if used else 1
    while n in used:
        n += 1
    return "Slot_%08x.save" % n


def local_ips():
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))  # no packet is sent; picks the main LAN interface
        ips.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return [ip for ip in ips if not ip.startswith("127.")]
