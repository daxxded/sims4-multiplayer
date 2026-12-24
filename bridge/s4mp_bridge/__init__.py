"""S4MP bridge: the small in-game half of Sims 4 Multiplayer.

The game imports every module in a .ts4script on startup. This file sets up
logging, console commands, the zone-load hook, the interaction hook and the
polling alarm. Everything else lives in the companion app.

Console commands (Ctrl+Shift+C):
    mp               open the multiplayer menu (players, connection)
    mp <text>        chat to the other players  (also: s4mp.chat)
    s4mp.status      print the link state (also: mp.menu)
"""

from s4mp_bridge import game_api
from s4mp_bridge.game_api import inject, log, log_exc

_bridge = None
_alarm = None

# Open the log first so errors while installing the hooks below are recorded.
game_api.setup_log(game_api.find_user_dir())
log("s4mp_bridge loaded")


class _AlarmOwner(object):
    pass


_ALARM_OWNER = _AlarmOwner()


def bridge():
    global _bridge
    if _bridge is None:
        from s4mp_bridge.core import Bridge
        from s4mp_bridge.link import BridgeLink
        user_dir = game_api.find_user_dir()
        game_api.setup_log(user_dir)
        log("bridge starting, user folder: %s" % user_dir)
        _bridge = Bridge(BridgeLink(user_dir, log), game_api.Game(), log)
    return _bridge


def _tick(*_args):
    try:
        bridge().tick()
    except Exception:
        log_exc("tick")


def _start_alarm():
    """Poll the link 10x per second of real time (also while paused)."""
    global _alarm
    try:
        import alarms
        import clock
        if _alarm is not None:
            try:
                alarms.cancel_alarm(_alarm)
            except Exception:
                pass
        _alarm = alarms.add_alarm_real_time(_ALARM_OWNER, clock.interval_in_real_seconds(0.1),
                                            _tick, repeating=True, use_sleep_time=False)
        log("polling alarm started")
    except Exception:
        log_exc("start_alarm")


# ---- hooks ------------------------------------------------------------------

try:
    import zone as _zone_module

    @inject(_zone_module.Zone, "on_loading_screen_animation_finished")
    def _on_zone_loaded(original, self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        try:
            _start_alarm()
            b = bridge()
            b.on_zone_loaded(b.game.describe_session())
        except Exception:
            log_exc("zone loaded")
        return result
except Exception:
    log_exc("zone hook")


try:
    from interactions.context import InteractionContext
    from interactions.interaction_queue import InteractionQueue

    @inject(InteractionQueue, "append")
    def _on_queue_append(original, self, interaction, *args, **kwargs):
        result = original(self, interaction, *args, **kwargs)
        try:
            _report_interaction(interaction)
        except Exception:
            log_exc("interaction hook")
        return result

    def _report_interaction(interaction):
        context = getattr(interaction, "context", None)
        if context is None or context.source != InteractionContext.SOURCE_PIE_MENU:
            return  # only what the player clicked, not autonomy
        sim = getattr(interaction, "sim", None)
        if sim is None or not getattr(sim, "is_selectable", False):
            return
        affordance = getattr(interaction, "affordance", None)
        target = getattr(interaction, "target", None)
        bridge().on_player_interaction(
            sim_id=int(sim.id),
            sim_name=game_api.sim_name(sim),
            affordance_id=int(getattr(affordance, "guid64", 0) or 0),
            affordance_name=game_api.clean_tuning_name(getattr(affordance, "__name__", "interaction")),
            target_id=int(target.id) if target is not None and getattr(target, "id", None) else None,
            target_name=game_api.object_name(target) if target is not None and target is not sim else None)
except Exception:
    log_exc("interaction hook setup")


# ---- console commands -------------------------------------------------------

try:
    import sims4.commands

    @sims4.commands.Command("s4mp.chat", "mp", command_type=sims4.commands.CommandType.Live)
    def _cmd_chat(*words, _connection=None):
        output = sims4.commands.CheatOutput(_connection)
        text = " ".join(str(w) for w in words)
        try:
            if not text:
                bridge().show_menu()  # plain "mp" opens the multiplayer menu
            elif not bridge().send_chat(text):
                output("Not connected to the S4MP companion app. Is it open on this PC?")
        except Exception:
            log_exc("mp command")
            output("Multiplayer error, see s4mp\\bridge.log")

    @sims4.commands.Command("s4mp.status", "mp.menu", command_type=sims4.commands.CommandType.Live)
    def _cmd_status(_connection=None):
        output = sims4.commands.CheatOutput(_connection)
        try:
            b = bridge()
            for line in b.status_lines():
                output(line)
            b.show_menu()
        except Exception:
            log_exc("status command")
except Exception:
    log_exc("commands")
