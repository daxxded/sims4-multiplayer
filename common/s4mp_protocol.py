"""Shared wire protocol for Sims 4 Multiplayer (S4MP).

Used by the companion app (modern Python) and by the in-game bridge
(The Sims 4 runs Python 3.7), so this file must stay Python 3.7 compatible:
no walrus operator, no match statements, no built-in generic annotations.

Every message is one JSON object on one line (UTF-8, newline terminated).
The "t" field names the message type.
"""

import json

PROTOCOL_VERSION = 2
APP_VERSION = "0.2.0"

# Default ports. The lobby port is what the host forwards on the router or
# exposes through playit.gg / Tailscale / ZeroTier. The game link port is
# only ever bound to 127.0.0.1.
DEFAULT_LOBBY_PORT = 47200
DEFAULT_GAME_LINK_PORT = 47201

MAX_PLAYERS_LIMIT = 4
MAX_LINE_BYTES = 4 * 1024 * 1024  # a save chunk or a big mod list
MAX_CLIENT_LINE_BYTES = 64 * 1024  # what a joined player may send in one message
MAX_SAVE_BYTES = 2 * 1024 * 1024 * 1024

# ---- lobby messages (companion app <-> companion app) ----------------------
CHALLENGE = "challenge"        # host -> client on connect: nonce + lobby preview
HELLO = "hello"                # client -> host: who I am, what I have
WELCOME = "welcome"            # host -> client: accepted, your player id
REJECT = "reject"              # host -> client: refused, with reason
LOBBY_STATE = "lobby_state"    # host -> all: players and settings
READY = "ready"                # client -> host: ready flag
CHAT = "chat"                  # any -> host -> all
SETTINGS = "settings"          # host -> all (host changes them locally)
START = "start"                # host -> all: session begins
SAVE_BEGIN = "save_begin"      # host -> client: save transfer header
SAVE_CHUNK = "save_chunk"      # host -> client: base64 piece
SAVE_END = "save_end"          # host -> client: transfer finished + hash
SAVE_DONE = "save_done"        # client -> host: save stored (or failed)
GAME = "game"                  # envelope for gameplay events, relayed by host
PING = "ping"
PONG = "pong"
BYE = "bye"

# ---- game link messages (companion app <-> bridge, localhost only) ---------
BRIDGE_HELLO = "bridge_hello"  # bridge -> app on connect
APP_HELLO = "app_hello"        # app -> bridge: session info
NOTIFY = "notify"              # app -> bridge: show an in-game notification
ZONE = "zone"                  # bridge -> app: lot/zone loaded
SESSION = "session"            # app -> bridge: session started/ended, players

# ---- gameplay event kinds (inside GAME envelopes) ---------------------------
EV_INTERACTION = "interaction"   # a player's sim started an interaction
EV_ZONE = "zone"                 # a player's game loaded a lot
EV_CHAT = "chat"                 # chat typed in the in-game console


class ProtocolError(Exception):
    pass


def encode(msg):
    """dict -> bytes line."""
    if "t" not in msg:
        raise ProtocolError("message without type")
    data = json.dumps(msg, separators=(",", ":"), ensure_ascii=False)
    return (data + "\n").encode("utf-8")


def decode(line):
    """bytes or str line -> dict."""
    if isinstance(line, bytes):
        line = line.decode("utf-8")
    line = line.strip()
    if not line:
        return None
    try:
        msg = json.loads(line)
    except ValueError as e:
        raise ProtocolError("bad json: %s" % e)
    if not isinstance(msg, dict) or not isinstance(msg.get("t"), str):
        raise ProtocolError("message without type")
    return msg


class LineBuffer(object):
    """Collects bytes from a socket and yields complete decoded messages."""

    def __init__(self, limit=MAX_LINE_BYTES):
        self._buf = b""
        self.limit = limit

    def feed(self, data):
        self._buf += data
        out = []
        while True:
            idx = self._buf.find(b"\n")
            if idx < 0:
                break
            line = self._buf[:idx]
            self._buf = self._buf[idx + 1:]
            msg = decode(line)
            if msg is not None:
                out.append(msg)
        if len(self._buf) > self.limit:
            self._buf = b""
            raise ProtocolError("line too long")
        return out


def clean_text(text, limit=500):
    """Chat text: strip control characters, cap length."""
    if not isinstance(text, str):
        text = str(text)
    text = "".join(ch for ch in text if ch == " " or (ch.isprintable() and ch not in "\r\n\t"))
    return text.strip()[:limit]


def clean_name(name):
    name = clean_text(name, 24)
    return name or "Player"


def password_proof(nonce, password):
    """What the client sends instead of the password itself."""
    import hashlib
    data = ("s4mp:%s:%s" % (nonce, password)).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


class RateLimiter(object):
    """Token bucket: `rate` events per second, bursts up to `burst`."""

    def __init__(self, rate, burst, clock=None):
        import time
        self.rate = float(rate)
        self.burst = float(burst)
        self.tokens = float(burst)
        self.clock = clock or time.time
        self.last = self.clock()

    def allow(self, cost=1.0):
        now = self.clock()
        self.tokens = min(self.burst, self.tokens + (now - self.last) * self.rate)
        self.last = now
        if self.tokens >= cost:
            self.tokens -= cost
            return True
        return False
