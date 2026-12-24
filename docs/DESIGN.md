# Design

## Shape

```
 Friend's PC                               Host's PC
 ┌─────────────┐   lobby TCP :47200    ┌─────────────┐
 │ companion   │◄────────────────────► │ companion   │  (server, authoritative)
 │ app         │  (router / playit.gg) │ app         │
 └──────┬──────┘                        └──────┬──────┘
        │ 127.0.0.1:47201 or file mailbox      │
 ┌──────┴──────┐                        ┌──────┴──────┐
 │ The Sims 4  │                        │ The Sims 4  │
 │ + bridge    │                        │ + bridge    │
 └─────────────┘                        └─────────────┘
```

Each player runs their own copy of the game with the same save and mods.
The bridges report what happens; the host's app decides and relays.

## Why two parts

The game's Python is 3.7, single-threaded, and has no UI toolkit for menus.
Networking, lobby, file transfer and checks are easier, safer and
patch-proof in a normal app. The in-game part stays small: hooks, a 10 Hz
poll, and (later) replaying actions.

## Rules

- **Host is authoritative.** It stamps the sender of every chat line and game
  event; clients cannot act for another player. Later it also rolls every
  random outcome and broadcasts the result.
- **Same game version and mods.** Mods are compared by content hash, so
  folder layout does not matter. Strict by default, can be loosened.
- **One lot at a time.** The game only simulates the loaded lot, so all
  players travel together.
- **Nothing is overwritten.** A received save goes into a new slot.

## Protocol

JSON lines, see `common/s4mp_protocol.py`. Lobby: hello / welcome / reject /
lobby_state / ready / chat / start / save_* / game / ping. Game link:
bridge_hello (with token from `s4mp/link.json`) / app_hello / chat / notify /
zone / session / game.

## Roadmap

1. **Done:** companion app, lobby up to 4, chat app↔game, version + mod
   check, save transfer, game link, player interactions shown to others.
   *Bridge not yet run inside the game.*
2. Each player claims one sim of the shared household; only that sim is
   controllable on their PC (others' sims made unselectable, autonomy off).
3. Replay: interactions are pushed on the other PCs by affordance id + target
   id; host sends positions every few seconds and corrects drift; host owns
   game speed and pause.
4. Player-to-player actions: allow / ask / block setting, consent pop-up on
   the target player's screen, host rolls outcomes (e.g. a gun mod's hit).
5. Travel together, then compatibility patches for popular script mods.
6. Package the app as one .exe with the bridge inside.
