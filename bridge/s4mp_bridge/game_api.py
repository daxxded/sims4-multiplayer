"""Everything that touches The Sims 4's own Python modules lives here.

The game's API is not documented; these are the calls the modding community
uses. Each one is wrapped so a game update that breaks one feature logs an
error instead of breaking the game.

UNVERIFIED IN GAME until the first test run: see docs/TESTING.md.
"""

import os
import time
import traceback

_LOG_PATH = None
_LOG_MAX = 512 * 1024


def find_user_dir():
    """Walk up from this file (inside Mods\\...\\x.ts4script) to the folder with Options.ini."""
    path = os.path.abspath(__file__)
    for _ in range(8):
        path = os.path.dirname(path)
        if os.path.exists(os.path.join(path, "Options.ini")) or os.path.basename(path).lower() == "mods":
            if os.path.basename(path).lower() == "mods":
                return os.path.dirname(path)
            return path
    return None


def setup_log(user_dir):
    global _LOG_PATH
    if not user_dir:
        return
    d = os.path.join(user_dir, "s4mp")
    try:
        os.makedirs(d)
    except OSError:
        pass
    _LOG_PATH = os.path.join(d, "bridge.log")
    try:
        if os.path.getsize(_LOG_PATH) > _LOG_MAX:
            os.replace(_LOG_PATH, _LOG_PATH + ".old")
    except OSError:
        pass


def log(text):
    if not _LOG_PATH:
        return
    try:
        with open(_LOG_PATH, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), text))
    except Exception:
        pass


def log_exc(where):
    log("ERROR in %s:\n%s" % (where, traceback.format_exc()))


def inject(owner, name):
    """Decorator: wrap owner.name; the wrapper gets the original as first argument."""
    original = getattr(owner, name)

    def decorator(func):
        def wrapper(*args, **kwargs):
            return func(original, *args, **kwargs)
        wrapper.__name__ = getattr(original, "__name__", name)
        wrapper.__doc__ = getattr(original, "__doc__", None)
        setattr(owner, name, wrapper)
        return wrapper
    return decorator


class Game(object):
    """The `game` object the bridge core uses."""

    def zone_ready(self):
        try:
            import services
            zone = services.current_zone()
            return zone is not None and getattr(zone, "is_zone_running", True)
        except Exception:
            return False

    def notify(self, title, text):
        log("notify: %s: %s" % (title, text))
        if not self.zone_ready():
            return
        try:
            from sims4.localization import LocalizationHelperTuning
            from ui.ui_dialog_notification import UiDialogNotification
            dialog = UiDialogNotification.TunableFactory().default(
                None,
                text=lambda **_: LocalizationHelperTuning.get_raw_text(text),
                title=lambda **_: LocalizationHelperTuning.get_raw_text(title))
            dialog.show_dialog()
        except Exception:
            log_exc("notify")

    def show_menu(self, title, text):
        """A dialog with an OK button; falls back to a notification."""
        log("menu shown")
        if not self.zone_ready():
            return
        try:
            import services
            from sims4.localization import LocalizationHelperTuning
            from ui.ui_dialog import UiDialogOk
            owner = services.active_sim_info()
            dialog = UiDialogOk.TunableFactory().default(
                owner,
                text=lambda **_: LocalizationHelperTuning.get_raw_text(text),
                title=lambda **_: LocalizationHelperTuning.get_raw_text(title))
            dialog.show_dialog()
        except Exception:
            log_exc("show_menu")
            self.notify(title, text)

    def describe_session(self):
        out = {}
        try:
            import services
            zone = services.current_zone()
            if zone is None:
                return out
            out["zone_id"] = int(zone.id)
            lot = getattr(zone, "lot", None)
            if lot is not None:
                out["lot_id"] = int(getattr(lot, "lot_id", 0) or 0)
            try:
                persistence = services.get_persistence_service()
                zd = persistence.get_zone_proto_buff(zone.id)
                if zd is not None:
                    out["lot_name"] = str(zd.name)
            except Exception:
                pass
            hh = services.active_household()
            if hh is not None:
                out["household"] = str(getattr(hh, "name", ""))
                out["sims"] = [sim_name(si) for si in hh.sim_info_gen()]
        except Exception:
            log_exc("describe_session")
        return out


def sim_name(sim_or_info):
    info = getattr(sim_or_info, "sim_info", sim_or_info)
    first = getattr(info, "first_name", "") or ""
    last = getattr(info, "last_name", "") or ""
    return ("%s %s" % (first, last)).strip() or "Sim"


def object_name(obj):
    if obj is None:
        return None
    if getattr(obj, "is_sim", False):
        return sim_name(obj)
    definition = getattr(obj, "definition", None)
    name = getattr(definition, "name", None) or type(obj).__name__
    return clean_tuning_name(str(name))


def clean_tuning_name(name):
    """'si_GoHere' / 'object_fridge_GrabSnack' -> 'Go Here' / 'Grab Snack'-ish."""
    for prefix in ("si_", "mixer_", "social_", "object_", "interaction_"):
        if name.lower().startswith(prefix):
            name = name[len(prefix):]
    name = name.split("_")[-1] if "_" in name else name
    out = []
    for i, ch in enumerate(name):
        if i and ch.isupper() and not name[i - 1].isupper():
            out.append(" ")
        out.append(ch)
    return "".join(out).strip() or name
