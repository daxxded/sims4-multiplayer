"""Bridge logic, kept free of game imports so it can be tested outside the game.

`game` is any object with:
    notify(title, text)       show an in-game notification
    show_menu(title, text)    show a dialog with an OK button
    describe_session()        dict about the loaded household/lot (may be {})

Safety:
- Pop-ups are queued and paced (one every 0.6 s, at most 12 waiting), so a
  flood of messages can never bury the screen or stall the game.
- If the bridge keeps failing (a game patch changed something), it switches
  itself off for this session and says so once, instead of erroring forever.
"""

import time

import s4mp_protocol as P

BRIDGE_VERSION = "0.2.0"
NOTIFY_EVERY = 0.6
NOTIFY_QUEUE_MAX = 12
ERROR_LIMIT = 25          # errors per minute before the bridge switches off


class Bridge(object):

    def __init__(self, link, game, log, clock=None):
        self.link = link
        self.game = game
        self.log = log
        self.clock = clock or time.time
        self.session = None          # set when the host starts the game
        self.app_linked = False
        self.disabled = False
        self.lobby_players = []
        self._last_inter = {}        # sim_id -> (affordance_id, target_id, time)
        self._notes = []
        self._dropped_notes = 0
        self._last_note = 0.0
        self._errors = []
        self._in_tick = False
        link.set_hello({"bridge_version": BRIDGE_VERSION})

    # ---- called by the game alarm ----
    def tick(self):
        if self._in_tick or self.disabled:
            return
        self._in_tick = True
        try:
            was = self.link.linked
            for m in self.link.poll():
                try:
                    self.handle(m)
                except Exception as e:
                    self.error("handling %s: %s" % (m.get("t"), e))
            if was and not self.link.linked and self.app_linked:
                self.app_linked = False
                self.notify("Multiplayer", "Lost the connection to the S4MP companion app.")
            self._flush_notes()
        except Exception as e:
            self.error("tick: %s" % e)
        finally:
            self._in_tick = False

    def error(self, text):
        self.log("ERROR " + text)
        now = self.clock()
        self._errors = [t for t in self._errors if now - t < 60] + [now]
        if len(self._errors) >= ERROR_LIMIT and not self.disabled:
            self.disabled = True
            self.log("too many errors: bridge switched off for this session")
            try:
                self.game.notify("Multiplayer", "The multiplayer bridge hit repeated errors and switched itself off. "
                                 "Your game is safe. Please send s4mp\\bridge.log to the developer.")
            except Exception:
                pass

    # ---- notifications ----
    def notify(self, title, text):
        if len(self._notes) >= NOTIFY_QUEUE_MAX:
            self._dropped_notes += 1
            return
        self._notes.append((P.clean_text(title, 60) or "Multiplayer", P.clean_text(text, 300)))

    def _flush_notes(self):
        now = self.clock()
        if now - self._last_note < NOTIFY_EVERY:
            return
        if self._notes:
            title, text = self._notes.pop(0)
            if not self._notes and self._dropped_notes:
                text += " (+%d more messages, see the companion app)" % self._dropped_notes
                self._dropped_notes = 0
            self._last_note = now
            self.game.notify(title, text)

    # ---- messages from the app ----
    def handle(self, m):
        t = m.get("t")
        if t == P.APP_HELLO:
            if m.get("proto") != P.PROTOCOL_VERSION:
                self.notify("Multiplayer", "The companion app and the in-game mod are different versions. "
                                           "Use 'Install / update bridge mod' in the app.")
            if not self.app_linked:
                self.app_linked = True
                self.notify("Multiplayer", "Connected to the S4MP companion app.")
                info = self.game.describe_session()
                if info:
                    self.link.send({"t": P.ZONE, "info": info})
        elif t == P.NOTIFY:
            self.notify(m.get("title") or "Multiplayer", m.get("text"))
        elif t == P.CHAT:
            self.notify(P.clean_name(m.get("from")), m.get("text"))
        elif t == P.LOBBY_STATE:
            players = m.get("players")
            self.lobby_players = [p for p in players if isinstance(p, dict)][:P.MAX_PLAYERS_LIMIT] \
                if isinstance(players, list) else []
        elif t == P.SESSION:
            self.session = m if m.get("active") else None
            if self.session:
                players = m.get("players")
                if isinstance(players, list):
                    self.lobby_players = [p for p in players if isinstance(p, dict)][:P.MAX_PLAYERS_LIMIT]
                names = ", ".join(P.clean_name(p.get("name")) for p in self.lobby_players)
                self.notify("Multiplayer", "Session started with %s." % names)
            else:
                self.notify("Multiplayer", "Session ended.")
        elif t == P.GAME:
            ev = m.get("ev")
            if isinstance(ev, dict):
                self._remote_event(ev)

    def _remote_event(self, ev):
        """Stage 1: show what other players do. Later stages replay it."""
        who = P.clean_name(ev.get("player_name"))
        kind = ev.get("kind")
        if kind == P.EV_INTERACTION:
            target = ev.get("target_name")
            text = "%s's sim %s: %s%s" % (who, P.clean_text(ev.get("sim_name"), 40),
                                         P.clean_text(ev.get("affordance_name"), 60),
                                         (" with " + P.clean_text(target, 40)) if target else "")
            self.notify("Multiplayer", text)
        elif kind == P.EV_ZONE:
            info = ev.get("info") if isinstance(ev.get("info"), dict) else {}
            lot = info.get("lot_name")
            if lot:
                self.notify("Multiplayer", "%s is at %s." % (who, P.clean_text(lot, 60)))

    # ---- called from game hooks and console commands ----
    def send_chat(self, text):
        text = P.clean_text(text)
        if not text or self.disabled:
            return False
        return self.link.send({"t": P.CHAT, "text": text})

    def on_zone_loaded(self, info):
        if self.link.linked and not self.disabled:
            self.link.send({"t": P.ZONE, "info": info})

    def on_player_interaction(self, sim_id, sim_name, affordance_id, affordance_name,
                              target_id=None, target_name=None):
        """A sim the player controls started an interaction the player picked."""
        if self.disabled or not self.link.linked:
            return False
        now = self.clock()
        last = self._last_inter.get(sim_id)
        if last and last[0] == affordance_id and last[1] == target_id and now - last[2] < 1.0:
            return False  # the game re-queues the same pick; send it once
        self._last_inter[sim_id] = (affordance_id, target_id, now)
        ev = {"kind": P.EV_INTERACTION, "sim_id": sim_id, "sim_name": sim_name,
              "affordance_id": affordance_id, "affordance_name": affordance_name,
              "target_id": target_id, "target_name": target_name}
        return self.link.send({"t": P.GAME, "ev": ev})

    def status_lines(self):
        lines = ["Sims 4 Multiplayer bridge %s" % BRIDGE_VERSION]
        if self.disabled:
            lines.append("Switched off after repeated errors (see s4mp\\bridge.log).")
        if self.link.linked and self.app_linked:
            lines.append("Companion app: connected (%s)." % ("fast link" if self.link.transport == "tcp" else "file link"))
        else:
            lines.append("Companion app: not connected. Open the S4MP app on this PC.")
        if self.lobby_players:
            lines.append("Players:")
            for p in self.lobby_players:
                tag = " (host)" if p.get("host") else ""
                off = "" if p.get("connected", True) else " - reconnecting"
                lines.append("  %s%s%s" % (P.clean_name(p.get("name")), tag, off))
        else:
            lines.append("No lobby yet.")
        lines.append("Chat: open the cheat console (Ctrl+Shift+C) and type: mp your message")
        return lines

    def show_menu(self):
        self.game.show_menu("Sims 4 Multiplayer", "\n".join(self.status_lines()))
