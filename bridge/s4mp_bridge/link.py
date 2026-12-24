"""Bridge side of the link to the companion app (Python 3.7, inside the game).

Never blocks the game: the socket is non-blocking and polled from a game
alarm. If sockets are unavailable or fail, the file mailbox is used.
"""

import json
import os
import time

import s4mp_protocol as P

try:
    import socket
except Exception:  # the game's Python may be stripped down
    socket = None

RECONNECT_EVERY = 3.0
HEARTBEAT_EVERY = 2.0


class BridgeLink(object):

    def __init__(self, user_dir, log):
        self.user_dir = user_dir
        self.dir = os.path.join(user_dir, "s4mp") if user_dir else None
        self.log = log
        self.info = None
        self.sock = None
        self.buf = P.LineBuffer()
        self.out = b""
        self.transport = None
        self._last_try = 0.0
        self._last_beat = 0.0
        self._link_mtime = 0.0
        self._seq = 0
        self._hello = {}

    def set_hello(self, hello):
        self._hello = dict(hello)

    # ---- link.json ----
    def _read_link_info(self):
        if not self.dir:
            return None
        path = os.path.join(self.dir, "link.json")
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            # The companion app is closed: forget the link until it is back.
            if self.info is not None:
                self.log("companion app gone")
            self.info = None
            self._drop_socket()
            self.transport = None
            return None
        if self.info is None or mtime != self._link_mtime:
            try:
                with open(path, "r") as f:
                    self.info = json.load(f)
                self._link_mtime = mtime
                self._drop_socket()
                self.transport = None
            except (OSError, ValueError):
                self.info = None
        return self.info

    # ---- polling, called ~10x per second ----
    def poll(self):
        """Returns a list of messages from the app."""
        now = time.time()
        if now - self._last_try >= RECONNECT_EVERY:
            self._last_try = now
            info = self._read_link_info()
            if info and self.transport is None:
                self._connect(info)
        msgs = []
        if self.transport == "tcp":
            msgs.extend(self._poll_socket())
        if self.transport == "file":
            msgs.extend(self._poll_files())
        if self.transport and now - self._last_beat >= HEARTBEAT_EVERY:
            self._last_beat = now
            self.send({"t": P.PING, "ts": now})
        return msgs

    def _connect(self, info):
        hello = dict(self._hello)
        hello.update({"t": P.BRIDGE_HELLO, "proto": P.PROTOCOL_VERSION, "token": info.get("token")})
        port = int(info.get("port") or 0)
        if socket is not None and port:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(0.5)
                s.connect(("127.0.0.1", port))
                s.setblocking(False)
                self.sock = s
                self.transport = "tcp"
                self.buf = P.LineBuffer()
                self.out = b""
                self.send(hello)
                self.log("linked to companion app over TCP port %d" % port)
                return
            except Exception as e:
                self.log("TCP link failed (%s), using file mailbox" % e)
                self._drop_socket()
        if self.dir:
            for sub in ("to_game", "from_game"):
                try:
                    os.makedirs(os.path.join(self.dir, sub))
                except OSError:
                    pass
            self.transport = "file"
            self.send(hello)
            self.log("linked to companion app over file mailbox")

    def _drop_socket(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except Exception:
                pass
        self.sock = None

    def _poll_socket(self):
        msgs = []
        try:
            while True:
                data = self.sock.recv(65536)
                if not data:
                    raise OSError("closed")
                msgs.extend(self.buf.feed(data))
        except (BlockingIOError, InterruptedError):
            pass
        except Exception as e:
            self.log("link lost: %s" % e)
            self._drop_socket()
            self.transport = None
            return msgs
        self._flush()
        return msgs

    def _flush(self):
        if not self.out or self.sock is None:
            return
        try:
            n = self.sock.send(self.out)
            self.out = self.out[n:]
        except (BlockingIOError, InterruptedError):
            pass
        except Exception:
            self._drop_socket()
            self.transport = None

    def _poll_files(self):
        d = os.path.join(self.dir, "to_game")
        msgs = []
        try:
            names = sorted(n for n in os.listdir(d) if n.endswith(".json"))
        except OSError:
            return msgs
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
                    m = P.decode(line)
                except P.ProtocolError:
                    continue
                if m is not None:
                    msgs.append(m)
        return msgs

    # ---- sending ----
    def send(self, msg):
        if self.transport == "tcp":
            self.out += P.encode(msg)
            self._flush()
            return True
        if self.transport == "file" and self.info:
            msg = dict(msg)
            msg["token"] = self.info.get("token")
            self._seq += 1
            d = os.path.join(self.dir, "from_game")
            name = "%016d-%06d.json" % (int(time.time() * 1000000), self._seq)
            try:
                with open(os.path.join(d, name + ".tmp"), "wb") as f:
                    f.write(P.encode(msg))
                os.replace(os.path.join(d, name + ".tmp"), os.path.join(d, name))
                return True
            except OSError:
                return False
        return False

    @property
    def linked(self):
        return self.transport is not None
