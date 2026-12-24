# In-game tests

## Done (2026-12-24, Steam copy, game 1.130.87.1020)

- Every game call the bridge uses was checked against the game's own bytecode
  (zone hook, InteractionQueue.append, alarms, notifications, UiDialogOk,
  commands, SOURCE_PIE_MENU, is_selectable). The game's Python has `_socket`.
- The bridge loads inside the game with no hook errors (`s4mp_bridge loaded`).
- Two PCs in one lobby over the home network (one PC hosted, the PC with the game joined).
- Found: Windows Firewall blocked a host whose Wi-Fi is a Private network and
  only had a Public rule for Python. The app now detects it and offers Allow.

## Still to check (needs a household loaded)

The game's Python API is undocumented; these calls are the ones the modding community uses, and each
is wrapped so a failure is logged instead of crashing the game.

Check `<Sims 4 user folder>\s4mp\bridge.log` after each step.

1. Build and install: `py tools\build_bridge.py --install`. Enable script mods.
2. Start the game. The main menu should report script mods loaded, with
   `S4MP\s4mp_bridge.ts4script` listed. Log: `s4mp_bridge loaded`.
3. Load any household. Log: `polling alarm started`, then
   `linked to companion app over TCP` (or `file mailbox`). In game: a
   notification "Connected to the S4MP companion app."
4. Cheat console: `s4mp.status` → bridge version and link. `mp hi` → appears
   in the app's chat.
5. Type in the app's chat → a notification in game.
6. Click an object and pick an interaction → the other player's game shows
   "<name>'s sim <sim>: <interaction>".

Known risks to check first:
- `alarms.add_alarm_real_time` signature (use_sleep_time argument).
- `InteractionQueue.append` may be named or shaped differently; if no
  interactions show up, the hook moves to the pie-menu push command.
- `socket` may be missing from the game's Python: the file mailbox covers it.
