# own.audio on the arcade

An [own.audio](https://www.own.audio) entry for a Batocera arcade: pick who is listening, then a
playlist, an album, a random mix, favourites or a search result. The music keeps playing after
you leave the menu, also while a game runs. Python with pygame and mpv, both already part of
Batocera. Built on a bartop with Batocera 43, joysticks and a 1280×1024 screen.

- Sign in with a code: the arcade shows a QR code and a short code, you approve it on your phone.
  No typing with a joystick.
- Several people per arcade, each with their own library
- Playlists, albums, recently added, random mix, favourite songs, and search with an on-screen
  keyboard (or a real keyboard)
- Now playing with the cover, progress, pause, skip, volume and stop
- Buttons follow the layout EmulationStation already learned for each controller: A select,
  B back, Y now playing, L/R jump by letter, left/right page

## Install

From a computer that can reach the arcade over SSH:

```bash
./deploy.sh root@<arcade-address>
```

Then restart EmulationStation once (Main menu > Quit > Restart EmulationStation) so the new
system shows up. Re-run `deploy.sh` to update; signed-in people are kept.

On the arcade:

```
/userdata/system/own-audio-arcade/              the app and run.sh
/userdata/system/own-audio-arcade/data/         profiles.json, config.json, arcade.log
/userdata/system/configs/emulationstation/es_systems_ownaudio.cfg
/userdata/roms/ownaudio/                        the menu entry
```

Sign-ins go to `https://api.own.audio`. To use your own server, or to offer several,
create `data/config.json`; with one server the arcade doesn't ask:

```json
{"device_name": "Arcade", "servers": [
  {"name": "Home", "url": "https://music.example.com"}]}
```

## How it works

- Sign-in is own.audio's device-code flow (API v2). The arcade keeps each person's access and
  refresh token and renews them as needed.
- Browsing goes through own.audio's API v2; covers are the server's signed image links.
- Playback is a detached `mpv`, controlled over `/tmp/ownaudio-arcade/mpv.sock`, so it outlives
  the menu. Beside it runs a small link server on `127.0.0.1`: mpv's queue holds its local
  addresses, and as each track starts it asks own.audio for a fresh stream link. A queue can
  play for longer than one link lasts, and no token reaches mpv. It stops when mpv does.

## Layout

- `ownaudio_arcade/app.py` — the screens and the main loop
- `ownaudio_arcade/api.py` — sign-in and the API v2 calls
- `ownaudio_arcade/player.py` — the mpv player
- `ownaudio_arcade/links.py` — the link server beside mpv
- `ownaudio_arcade/inputs.py` — joystick and keyboard, from EmulationStation's `es_input.cfg`
- `ownaudio_arcade/store.py` — signed-in people and settings
- `batocera/` — the EmulationStation system, menu entry and launcher

## Privacy

The arcade talks only to the own.audio server it is set to. Each person's tokens are kept in
`data/profiles.json` (mode 600). Removing someone in the menu deletes them from the arcade and
signs the arcade out on the server; you can also sign it out from your own.audio account's
devices.

Changes are listed in [CHANGELOG.md](CHANGELOG.md). [MPL-2.0](LICENSE), as the own.audio apps.
