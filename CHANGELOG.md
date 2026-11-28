# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/).

## [1.0.0] — 2026-11-28

### Changed

- Everything goes through own.audio's API v2: device sign-in with access and refresh tokens,
  browsing, covers and playback. The Subsonic API and API v1 are no longer used.
- People signed in with 0.1 have to sign in again; their Subsonic keys are deleted from the
  arcade.
- Removing someone also signs the arcade out on the server.
- `deploy.sh` takes the arcade's address as its argument.

### Added

- A small link server beside mpv fetches a fresh stream link as each track starts, so a long
  queue keeps playing during games and no token is handed to mpv.

## [0.1.0] — 2026-10-31

### Added

- First version: an own.audio system in EmulationStation with one entry, "own.audio Music".
- Who's listening: people signed in on the arcade, Add someone (device code and QR approved on
  a phone), remove with X, stop the music, back to games.
- Per person: playlists, albums, recently added, random mix, favourite songs, search with an
  on-screen keyboard; Play, Shuffle or start from a chosen song.
- Now playing: cover, title, artist, album, progress, pause, previous / next, volume, stop.
- Music keeps playing after the menu closes and during games, in a detached mpv; reopening the
  menu finds it again.
- Controls from EmulationStation's own `es_input.cfg`, with a keyboard fallback.
- `config.json` for the servers to sign in to.

### Fixed

- Nothing played when the queue was handed to mpv as a playlist file; it now goes to mpv over
  its control socket.
