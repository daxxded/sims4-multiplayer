"""Tests that run without the game:  py -m unittest discover tests"""

import ast
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in ("common", "companion", "bridge"):
    sys.path.insert(0, os.path.join(ROOT, p))

import s4mp_protocol as P  # noqa: E402
import sims4_paths  # noqa: E402
from game_link import GameLink  # noqa: E402
import netutil  # noqa: E402
from lobby import LobbyClient, LobbyHost, LocalInfo, next_free_slot, parse_address, sanitize_game_event  # noqa: E402
from s4mp_bridge import link as bridge_link  # noqa: E402
from s4mp_bridge.core import Bridge  # noqa: E402

MODS_A = [{"name": "a.package", "hash": "aaaaaaaaaaaaaaaaaaaaaaaa", "size": 1}, {"name": "gun.ts4script", "hash": "bbbbbbbbbbbbbbbbbbbbbbbb", "size": 2}]
MODS_B = [{"name": "a.package", "hash": "aaaaaaaaaaaaaaaaaaaaaaaa", "size": 1}]


def wait_for(pred, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


class Recorder(object):
    def __init__(self):
        self.q = queue.Queue()
        self.events = []
        self.lock = threading.Lock()

    def __call__(self, kind, data):
        with self.lock:
            self.events.append((kind, data))

    def of(self, kind):
        with self.lock:
            return [d for k, d in self.events if k == kind]


class Py37Syntax(unittest.TestCase):
    """The game runs Python 3.7: in-game code must parse as 3.7."""

    def test_bridge_and_protocol_parse_as_37(self):
        files = [os.path.join(ROOT, "common", "s4mp_protocol.py")]
        d = os.path.join(ROOT, "bridge", "s4mp_bridge")
        files += [os.path.join(d, n) for n in os.listdir(d) if n.endswith(".py")]
        for f in files:
            with open(f, "r", encoding="utf-8") as fh:
                src = fh.read()
            ast.parse(src, filename=f, feature_version=(3, 7))
            self.assertNotIn(":=", src, f)


class ProtocolTests(unittest.TestCase):
    def test_roundtrip_and_split_lines(self):
        buf = P.LineBuffer()
        data = P.encode({"t": "chat", "text": "ciao ÃƒÂ¨"}) + P.encode({"t": "ping"})
        self.assertEqual(buf.feed(data[:7]), [])
        msgs = buf.feed(data[7:])
        self.assertEqual([m["t"] for m in msgs], ["chat", "ping"])
        self.assertEqual(msgs[0]["text"], "ciao ÃƒÂ¨")

    def test_clean_text(self):
        self.assertEqual(P.clean_text("hi\x00\nthere\t!"), "hithere!")
        self.assertEqual(P.clean_name("   "), "Player")

    def test_parse_address(self):
        self.assertEqual(parse_address("1.2.3.4"), ("1.2.3.4", P.DEFAULT_LOBBY_PORT))
        self.assertEqual(parse_address("x.playit.gg:1234"), ("x.playit.gg", 1234))
        self.assertEqual(parse_address("[::1]:5"), ("::1", 5))


class LobbyBase(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.sessions = []

    def tearDown(self):
        for s in self.sessions:
            s.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def host(self, mods=MODS_A, version="1.110.0.1", **settings):
        rec = Recorder()
        h = LobbyHost(LocalInfo("Leo", version, "ea", ["EP01"], mods, self.tmp), rec, port=0,
                      bind="127.0.0.1", settings=settings)
        h.start_server()
        self.sessions.append(h)
        return h, rec

    def client(self, h, name, mods=MODS_A, version="1.110.0.1", store="steam", user_dir=None):
        rec = Recorder()
        c = LobbyClient(LocalInfo(name, version, store, ["EP01"], mods, user_dir), rec)
        c.connect("127.0.0.1:%d" % h.port)
        self.sessions.append(c)
        return c, rec


class LobbyTests(LobbyBase):

    def test_join_chat_ready_and_game_relay(self):
        h, hrec = self.host()
        c1, r1 = self.client(h, "Anna")
        c2, r2 = self.client(h, "Anna")  # duplicate name gets renamed
        self.assertTrue(wait_for(lambda: len(h.players) == 3))
        names = [p["name"] for p in h.players]
        self.assertEqual(names, ["Leo", "Anna", "Anna 2"])
        self.assertTrue(wait_for(lambda: len(c2.players) == 3))
        # EA host, Steam clients: mixing stores is fine
        self.assertEqual({p["store"] for p in h.players}, {"ea", "steam"})

        c1.send_chat("hello")
        self.assertTrue(wait_for(lambda: r2.of("chat")))
        self.assertEqual(r2.of("chat")[0]["from"], "Anna")
        self.assertTrue(wait_for(lambda: hrec.of("chat")))

        # a client cannot pretend to be someone else in a game event
        c1.send_game({"kind": P.EV_INTERACTION, "player": 1, "player_name": "Leo", "affordance_name": "Shoot"})
        self.assertTrue(wait_for(lambda: r2.of("game")))
        ev = r2.of("game")[0]["ev"]
        self.assertEqual((ev["player"], ev["player_name"]), (2, "Anna"))
        self.assertFalse(r1.of("game"))  # not echoed to the sender

        self.assertIn("Not ready", h.can_start()[1])
        c1.set_ready(True)
        c2.set_ready(True)
        self.assertTrue(wait_for(lambda: h.can_start()[0]))

    def test_refusals(self):
        h, _ = self.host(max_players=2)
        _c, r = self.client(h, "Bad", mods=MODS_B)
        self.assertTrue(wait_for(lambda: r.of("refused")))
        self.assertIn("gun.ts4script", r.of("refused")[0]["reason"])

        _c, r = self.client(h, "Old", version="1.99.0.0")
        self.assertTrue(wait_for(lambda: r.of("refused")))
        self.assertIn("game version", r.of("refused")[0]["reason"])

        _c, _r = self.client(h, "Ok")
        self.assertTrue(wait_for(lambda: len(h.players) == 2))
        _c, r = self.client(h, "Late")
        self.assertTrue(wait_for(lambda: r.of("refused")))
        self.assertIn("full", r.of("refused")[0]["reason"])

    def test_loose_mods_warns_instead(self):
        h, _ = self.host(strict_mods=False)
        self.client(h, "Diff", mods=MODS_B)
        self.assertTrue(wait_for(lambda: len(h.players) == 2))
        self.assertIn("mods differ", h.players[1]["warning"])

    def test_start_sends_save(self):
        user = os.path.join(self.tmp, "client_user")
        os.makedirs(os.path.join(user, "Saves"))
        open(os.path.join(user, "Saves", "Slot_00000003.save"), "wb").write(b"old")
        save = os.path.join(self.tmp, "Slot_00000001.save")
        payload = os.urandom(600 * 1024)
        open(save, "wb").write(payload)

        h, _ = self.host()
        c, r = self.client(h, "Anna", user_dir=user)
        self.assertTrue(wait_for(lambda: len(h.players) == 2))
        c.set_ready(True)
        self.assertTrue(wait_for(lambda: h.can_start()[0]))
        self.assertIsNone(h.start_game(save))
        self.assertTrue(wait_for(lambda: r.of("started")))
        self.assertTrue(wait_for(lambda: any(d.get("slot") for d in r.of("save_progress")), 10))
        got = open(os.path.join(user, "Saves", "Slot_00000004.save"), "rb").read()
        self.assertEqual(got, payload)
        self.assertEqual(open(os.path.join(user, "Saves", "Slot_00000003.save"), "rb").read(), b"old")
        self.assertTrue(wait_for(lambda: h.players[1]["save_status"] == "save ready"))
        _c, r2 = self.client(h, "Late")
        self.assertTrue(wait_for(lambda: r2.of("refused")))


class FakeGame(object):
    def __init__(self):
        self.notes = []

    def notify(self, title, text):
        self.notes.append((title, text))

    def show_menu(self, title, text):
        self.notes.append((title, text))

    def describe_session(self):
        return {"lot_name": "Test Lot", "zone_id": 7}


class GameLinkTests(unittest.TestCase):

    def setUp(self):
        self.user = tempfile.mkdtemp()
        self.from_bridge = []
        self.app = GameLink(self.user, self.from_bridge.append, port=0)
        self.app.start()

    def tearDown(self):
        self.app.close()
        bridge_link.socket = __import__("socket")
        shutil.rmtree(self.user, ignore_errors=True)

    def _run(self, force_files):
        if force_files:
            bridge_link.socket = None
        game = FakeGame()
        bl = bridge_link.BridgeLink(self.user, lambda s: None)
        b = Bridge(bl, game, lambda s: None)
        bl._last_try = 0
        ok = wait_for(lambda: (b.tick() or True) and b.app_linked)
        self.assertTrue(ok, "bridge never linked")
        self.assertEqual(self.app.transport, "file" if force_files else "tcp")
        self.assertIn(("Multiplayer", "Connected to the S4MP companion app."), game.notes)

        self.assertTrue(b.send_chat("hi from the game"))
        self.assertTrue(wait_for(lambda: (b.tick() or True) and any(m.get("t") == P.CHAT for m in self.from_bridge)))
        self.assertTrue(any(m.get("t") == P.ZONE for m in self.from_bridge))

        self.app.send({"t": P.CHAT, "from": "Anna", "text": "hey"})
        self.app.send({"t": P.GAME, "ev": {"kind": P.EV_INTERACTION, "player_name": "Anna", "sim_name": "Bella",
                                          "affordance_name": "Shoot", "target_name": "Leo Sim"}})
        self.assertTrue(wait_for(lambda: (b.tick() or True) and len(game.notes) >= 3))
        self.assertIn(("Anna", "hey"), game.notes)
        self.assertIn(("Multiplayer", "Anna's sim Bella: Shoot with Leo Sim"), game.notes)

        # the same click reported twice by the game is sent once
        self.assertTrue(b.on_player_interaction(1, "Leo", 99, "Go Here"))
        self.assertFalse(b.on_player_interaction(1, "Leo", 99, "Go Here"))
        return b, game

    def test_tcp(self):
        self._run(False)

    def test_file_mailbox(self):
        self._run(True)

    def test_wrong_token_is_ignored(self):
        d = os.path.join(self.user, "s4mp", "from_game")
        with open(os.path.join(d, "0000000000000001-000001.json"), "wb") as f:
            f.write(P.encode({"t": P.CHAT, "text": "spoof", "token": "nope"}))
        time.sleep(0.4)
        self.assertFalse(self.from_bridge)


class PathTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_enable_script_mods(self):
        ini = os.path.join(self.tmp, "Options.ini")
        open(ini, "w").write("[options]\nversion = 5\nmodsdisabled = 1\n")
        self.assertFalse(sims4_paths.mods_ready(self.tmp))
        sims4_paths.enable_script_mods(self.tmp)
        self.assertTrue(sims4_paths.mods_ready(self.tmp))
        self.assertIn("version = 5", open(ini).read())

    def test_game_version(self):
        open(os.path.join(self.tmp, "GameVersion.txt"), "wb").write(b"\x0e\x00\x00\x001.110.311.1020")
        self.assertEqual(sims4_paths.game_version(self.tmp), "1.110.311.1020")

    def test_next_free_slot(self):
        open(os.path.join(self.tmp, "Slot_0000000a.save"), "w").close()
        self.assertEqual(next_free_slot(self.tmp), "Slot_0000000b.save")


class SafetyTests(LobbyBase):
    """Password, flooding, bans, kicks, reconnecting."""

    def client_pw(self, h, name, password):
        rec = Recorder()
        c = LobbyClient(LocalInfo(name, "1.110.0.1", "steam", ["EP01"], MODS_A, None), rec, password=password)
        c.connect("127.0.0.1:%d" % h.port)
        self.sessions.append(c)
        return c, rec

    def test_password(self):
        h, _ = self.host()
        h.password = "plumbob"
        _c, r = self.client_pw(h, "NoPw", "")
        self.assertTrue(wait_for(lambda: r.of("refused")))
        self.assertIn("needs a password", r.of("refused")[0]["reason"])
        _c, r = self.client_pw(h, "Bad", "wrong")
        self.assertTrue(wait_for(lambda: r.of("refused")))
        self.assertIn("Wrong lobby password", r.of("refused")[0]["reason"])
        _c, r = self.client_pw(h, "Good", "plumbob")
        self.assertTrue(wait_for(lambda: len(h.players) == 2))

    def test_password_guessing_gets_banned(self):
        h, _ = self.host()
        h.password = "secret"
        for i in range(5):
            _c, r = self.client_pw(h, "G%d" % i, "guess%d" % i)
            self.assertTrue(wait_for(lambda: r.of("refused") or r.of("closed")))
        _c, r = self.client_pw(h, "Late", "secret")  # right password, but the address is banned now
        self.assertTrue(wait_for(lambda: r.of("closed")))
        self.assertEqual(len(h.players), 1)

    def test_chat_flood_is_limited_then_kicked(self):
        h, hrec = self.host()
        c, r = self.client(h, "Spam")
        self.assertTrue(wait_for(lambda: len(h.players) == 2))
        for i in range(60):
            c.send_chat("spam %d" % i)
        self.assertTrue(wait_for(lambda: r.of("closed"), 5))
        self.assertLessEqual(len(hrec.of("chat")), 10)
        self.assertEqual(len(h.players), 1)

    def test_kick_and_ban(self):
        h, _ = self.host()
        c, r = self.client(h, "Rude")
        self.assertTrue(wait_for(lambda: len(h.players) == 2))
        self.assertTrue(h.kick(2, ban=True))
        self.assertTrue(wait_for(lambda: r.of("closed")))
        self.assertIn("Removed", r.of("closed")[0]["reason"])
        _c, r2 = self.client(h, "Rude again")
        self.assertTrue(wait_for(lambda: r2.of("closed")))
        self.assertEqual(len(h.players), 1)

    def test_reconnect_after_start_keeps_the_seat(self):
        LobbyClient.RECONNECT_FOR = 20
        h, _ = self.host()
        c, r = self.client(h, "Anna")
        self.assertTrue(wait_for(lambda: len(h.players) == 2))
        c.set_ready(True)
        self.assertTrue(wait_for(lambda: h.can_start()[0]))
        h.start_game()
        self.assertTrue(wait_for(lambda: r.of("started")))
        c.conn.close()  # cable pulled
        self.assertTrue(wait_for(lambda: not h.players[1]["connected"]))
        self.assertTrue(wait_for(lambda: r.of("reconnecting")))
        self.assertTrue(wait_for(lambda: h.players[1]["connected"] and h.players[1]["id"] == 2, 10))
        self.assertTrue(any(d.get("rejoined") for d in r.of("welcome")))
        c.send_chat("back")
        self.assertTrue(wait_for(lambda: any(d.get("text") == "back" for d in r.of("chat"))))

    def test_probe_shows_lobby_preview(self):
        h, _ = self.host()
        info, err = netutil.probe_lobby("127.0.0.1", h.port)
        self.assertIsNone(err)
        self.assertEqual((info["host"], info["players"], info["password"]), ("Leo", 1, False))
        info, err = netutil.probe_lobby("127.0.0.1", 1, timeout=2)
        self.assertIsNone(info)
        self.assertTrue(err)

    def test_garbage_does_not_break_the_host(self):
        import socket as s
        h, _ = self.host()
        raw = s.create_connection(("127.0.0.1", h.port))
        raw.sendall(b"\x00\xff garbage\n{not json}\n")
        raw.close()
        raw = s.create_connection(("127.0.0.1", h.port))
        raw.sendall(b'{"t":"hello","proto":2,"name":123,"mods":"x","packs":[1,2],"version":[]}\n')
        time.sleep(0.3)
        raw.close()
        _c, _r = self.client(h, "Fine")
        self.assertTrue(wait_for(lambda: any(p["name"] == "Fine" for p in h.players)))


class NetUtilTests(unittest.TestCase):
    def test_invite_code_roundtrip_and_typos(self):
        code = netutil.make_invite_code("82.10.5.7", 47200)
        self.assertRegex(code, r"^S4MP-[A-Z2-7]{4}-[A-Z2-7]{4}-[A-Z2-7]{4}$")
        self.assertEqual(netutil.parse_invite_code(code), ("82.10.5.7", 47200))
        self.assertEqual(netutil.parse_invite_code(code.lower().replace("-", " ")), ("82.10.5.7", 47200))
        typo = code[:-1] + ("A" if code[-1] != "A" else "B")
        self.assertIsNone(netutil.parse_invite_code(typo))
        self.assertEqual(parse_address(code), ("82.10.5.7", 47200))
        with self.assertRaises(ValueError):
            parse_address("S4MP-AAAA-AAAA-AAAA")

    def test_parse_address_rejects_junk(self):
        for bad in ("", "host:abc", "host:70000", "a b c", "<script>"):
            with self.assertRaises(ValueError):
                parse_address(bad)
        self.assertEqual(parse_address("tcp://x.playit.gg:5/"), ("x.playit.gg", 5))

    def test_cgnat_warning(self):
        self.assertTrue(netutil.describe_external_ip("100.70.1.2"))
        self.assertIsNone(netutil.describe_external_ip("82.10.5.7"))

    def test_game_events_are_sanitized(self):
        ev = sanitize_game_event({"kind": "interaction", "sim_name": "A\x00" * 500, "deep": {"x": {"y": 1}},
                                  "list": list(range(100)), 5: "bad key"})
        self.assertLessEqual(len(ev["sim_name"]), 200)
        self.assertNotIn("\x00", ev["sim_name"])
        self.assertEqual(len(ev["list"]), 16)
        self.assertIsNone(sanitize_game_event({"no": "kind"}))


class BridgeSafetyTests(unittest.TestCase):
    class Link(object):
        linked = True
        transport = "tcp"

        def __init__(self):
            self.sent = []
            self.inbox = []

        def set_hello(self, h):
            pass

        def poll(self):
            out, self.inbox = self.inbox, []
            return out

        def send(self, m):
            self.sent.append(m)
            return True

    def make(self):
        self.now = [1000.0]
        game = FakeGame()
        link = self.Link()
        b = Bridge(link, game, lambda s: None, clock=lambda: self.now[0])
        return b, link, game

    def test_notifications_are_paced_and_capped(self):
        b, link, game = self.make()
        link.inbox = [{"t": P.CHAT, "from": "X", "text": "m%d" % i} for i in range(40)]
        b.tick()
        self.assertEqual(len(game.notes), 1)
        b.tick()
        self.assertEqual(len(game.notes), 1)  # too soon
        for _ in range(30):
            self.now[0] += 1
            b.tick()
        self.assertEqual(len(game.notes), 12)
        self.assertIn("more messages", game.notes[-1][1])

    def test_switches_off_after_repeated_errors(self):
        b, link, game = self.make()

        def boom():
            raise RuntimeError("game patch changed something")
        link.poll = boom
        for _ in range(30):
            b.tick()
        self.assertTrue(b.disabled)
        self.assertTrue(any("switched itself off" in n[1] for n in game.notes))
        self.assertFalse(b.send_chat("hi"))

    def test_menu_text(self):
        b, link, game = self.make()
        b.app_linked = True
        b.handle({"t": P.LOBBY_STATE, "players": [{"name": "Leo", "host": True}, {"name": "Anna", "connected": False}]})
        text = "\n".join(b.status_lines())
        self.assertIn("Leo (host)", text)
        self.assertIn("Anna - reconnecting", text)

if __name__ == "__main__":
    unittest.main()
