# Sims 4 Multiplayer (S4MP)

Play The Sims 4 together: one player hosts a lobby (like a Minecraft server),
up to 3 friends join, everyone plays their own sim in the same save.

> Fan-made and free. Not made by, endorsed by or affiliated with Electronic Arts or Maxis.
> The Sims is a trademark of Electronic Arts Inc. You need your own copy of The Sims 4.

## Download

[![Download for Windows](https://img.shields.io/badge/Download-Windows%20installer-2fd16a?style=for-the-badge&logo=windows&logoColor=white)](https://github.com/daxxded/sims4-multiplayer/releases/latest/download/Sims4Multiplayer-Setup.exe)

**[Download the installer](https://github.com/daxxded/sims4-multiplayer/releases/latest/download/Sims4Multiplayer-Setup.exe)** (Windows 10/11, about 13 MB)
· [Portable zip](https://github.com/daxxded/sims4-multiplayer/releases/latest/download/Sims4Multiplayer-portable.zip)
· [All versions and checksums](https://github.com/daxxded/sims4-multiplayer/releases)

Run the installer, open **Sims 4 Multiplayer** from the Start menu, then click **Setup check**.

![Main menu](docs/screenshots/home.png)

S4MP has two parts:

| Part | What it does |
|---|---|
| **Companion app** (`companion/`) | Lobby (create / join, up to 4 players), chat, checks that everyone has the same game version and mods, sends the host's save to everyone, launches the game. |
| **Bridge mod** (`bridge/` → `s4mp_bridge.ts4script`) | Small script mod inside the game. Reports what your sim does to the app, shows what the others do, adds the `mp <text>` chat command. |

## Install

Download **Sims4Multiplayer-Setup-<version>.exe** and run it. It installs only for your user
(no administrator rights), adds a Start menu entry and an uninstaller, and shows what it does
before installing. Prefer no installer? Use the **portable .zip** instead.

**Is it safe?** The full source code is in this repository. Each release has a `SHA256SUMS.txt`
to check the download, and is scanned with Microsoft Defender when it is built. Until the
installer is code-signed, Windows may show "Windows protected your PC" for a new download:
click **More info**, then **Run anyway**.

Build it yourself: `py tools\build_release.py` (needs `.venv-build` with PyInstaller and Inno Setup 6).

## EA app and Steam

Both work, and players can mix them (an EA app host with Steam friends).
The app finds the game for either store and launches it the right way.
What must match is the **game version** (both stores get the same patches) and the **mods**.
Packs that differ show a warning.

## Hosting

The host clicks **Host a game** (default port 47200, TCP). The app tries to open the port on the
router by itself (UPnP) and shows an **invite code** like `S4MP-KIFA-KB4T-UBSA` to send to friends.
If Windows Firewall would block friends, the lobby shows an **Allow** button (Windows asks you to approve).
Friends click **Join a game** with the invite code or one of these addresses:

- **Same house / LAN:** the IP the app shows, e.g. `192.168.1.20`.
- **Port forwarding:** forward TCP 47200 on the router to the host PC, friends use the host's public IP.
- **No router access:** [playit.gg](https://playit.gg) (make a TCP tunnel to port 47200 and share its address), or put everyone on Tailscale, ZeroTier or Radmin VPN and use the host's address there.

## Safety

- Optional lobby password, never sent in clear; 5 wrong guesses ban that address.
- The host stamps every chat line and action with the real sender: nobody can act for someone else.
- Flood limits on chat and game events; the host can remove or ban players (right-click in the lobby).
- Everything received from the network is type-checked and size-limited.
- A player who loses the connection mid-game reconnects by itself and keeps their seat.
- Received saves go to a new slot, are size- and disk-checked and hash-verified: nothing is overwritten.
- In game, pop-ups are paced, and the mod switches itself off (and says so) if a game patch breaks it.
- Logs: `%LOCALAPPDATA%\S4MP\logs\app.log` and `<Sims 4 folder>\s4mp\bridge.log`.

## Use it (current stage)

1. `py companion\s4mp_app.py`
2. **Setup check**: install the in-game mod and turn on script mods (with the game closed).
3. Host: **Host a game**, pick the save and world. Others: **Join a game**, click **I'm ready**.
4. Host: **Start game**. The save is sent to everyone as a new save slot (nothing is overwritten).
5. In the game, open the cheat console (Ctrl+Shift+C): `mp` opens the multiplayer menu, `mp hello` chats.

## Development

```
py -m unittest discover tests      # runs without the game
py tools\build_bridge.py --install # needs Python 3.7 (the game's version)
py tools\headless.py host|join ...  # the app without a window (servers, remote tests)
```

See [docs/DESIGN.md](docs/DESIGN.md) for how it works and the roadmap, and
[docs/TESTING.md](docs/TESTING.md) for the first in-game test.

## Status

Early and experimental. Working: lobby, chat, mod and version checks, save transfer, invite codes,
router port opening, reconnecting, the in-game mod loading in the real game. Next: each player
controlling their own sim, and actions replayed on every PC (see the roadmap).

## Contributing

Issues and pull requests are welcome. Please run `py -m unittest discover tests` first.
In-game code (`bridge/`, `common/`) must stay Python 3.7 compatible, because that is what the game runs.
Never commit files from the game itself (EA's code or assets).

## License

MIT, see [LICENSE](LICENSE).

## Thanks

Thank you, Sora
