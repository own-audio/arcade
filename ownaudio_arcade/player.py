"""Playback through a detached mpv, so music keeps going after the menu closes
and while a game runs. The menu talks to it over mpv's JSON IPC socket and
finds it again the next time it opens.

mpv's queue holds addresses of the link server beside it (links.py), which
asks own.audio for a fresh stream link as each track starts."""
import json
import os
import signal
import socket
import subprocess
import sys
import time

from . import store

RUN_DIR = "/tmp/ownaudio-arcade"
SOCK = os.path.join(RUN_DIR, "mpv.sock")
QUEUE = os.path.join(RUN_DIR, "queue.json")
INFO = os.path.join(RUN_DIR, "links.json")
PACKAGE_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MPV_AO = os.environ.get("OWNAUDIO_ARCADE_AO")  # tests use "null"


class Player:
    def __init__(self):
        os.makedirs(RUN_DIR, mode=0o700, exist_ok=True)
        self._req = 0
        self.tracks = []
        self.owner = ""
        self._load_queue()

    # --- IPC -------------------------------------------------------------
    def _send(self, *command):
        return self._send_many([list(command)])

    def _send_many(self, commands):
        """Sends commands in order on one connection; returns the last reply."""
        msg = ""
        for command in commands:
            self._req += 1
            msg += json.dumps({"command": command, "request_id": self._req}) + "\n"
        rid = self._req
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(3.0)
            s.connect(SOCK)
            s.sendall(msg.encode())
            buf = b""
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    return None
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    try:
                        reply = json.loads(line)
                    except ValueError:
                        continue
                    if reply.get("request_id") == rid:
                        if reply.get("error") not in (None, "success"):
                            return None
                        return reply.get("data")

    def _get(self, prop):
        try:
            return self._send("get_property", prop)
        except OSError:
            return None

    def alive(self):
        try:
            self._send("get_property", "pid")
            return True
        except OSError:
            return False

    def _ensure(self):
        if not self.alive():
            self._start_mpv()
        self._links()

    def _links(self):
        """The link server's port and secret, starting it when it isn't running."""
        info = self._links_info()
        if info:
            return info
        os.makedirs(store.DATA_DIR, mode=0o700, exist_ok=True)
        log = open(os.path.join(store.DATA_DIR, "links.log"), "a")
        try:
            subprocess.Popen(
                [sys.executable, "-m", "ownaudio_arcade.links"], cwd=PACKAGE_PARENT,
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
            )
        finally:
            log.close()
        for _ in range(50):
            info = self._links_info()
            if info:
                return info
            time.sleep(0.1)
        raise RuntimeError("The link server did not start")

    def _links_info(self):
        try:
            with open(INFO) as f:
                info = json.load(f)
            with socket.create_connection(("127.0.0.1", info["port"]), timeout=1):
                return info
        except (OSError, ValueError, KeyError):
            return None

    def _start_mpv(self):
        try:
            os.unlink(SOCK)
        except FileNotFoundError:
            pass
        subprocess.Popen(
            [
                "mpv", "--idle=yes", "--no-video", "--no-terminal", "--force-window=no",
                "--audio-display=no", "--cache=yes", "--demuxer-max-bytes=64MiB",
                "--volume=100", "--ytdl=no", f"--input-ipc-server={SOCK}",
            ] + ([f"--ao={MPV_AO}"] if MPV_AO else []),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        for _ in range(50):
            if self.alive():
                return
            time.sleep(0.1)
        raise RuntimeError("The player did not start")

    # --- queue -----------------------------------------------------------
    def _load_queue(self):
        try:
            with open(QUEUE) as f:
                data = json.load(f)
            self.tracks, self.owner = data.get("tracks", []), data.get("owner", "")
        except (OSError, ValueError):
            self.tracks, self.owner = [], ""

    def _private_write(self, path, text):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text)

    def play(self, songs, start, owner):
        """Replace the queue with `songs` (from `owner`'s library) and start at `start`."""
        self._ensure()
        links = self._links()
        base = f"http://127.0.0.1:{links['port']}/{links['secret']}/{owner}"
        tracks = [
            {
                "id": s["id"],
                "title": s.get("title") or "Untitled",
                "artist": s.get("artist") or "",
                "album": s.get("album") or "",
                "cover": s.get("cover") or "",
                "duration": s.get("duration") or 0,
            }
            for s in songs
        ]
        self._private_write(QUEUE, json.dumps({"tracks": tracks, "owner": owner}))
        self.tracks, self.owner = tracks, owner
        # The addresses carry the link server's secret, so they go over the
        # socket rather than on a command line.
        commands = [["stop"]]
        commands += [["loadfile", f"{base}/{t['id']}", "append"] for t in tracks]
        commands += [["playlist-play-index", start], ["set_property", "pause", False]]
        self._send_many(commands)

    # --- transport -------------------------------------------------------
    def status(self):
        """None when nothing is playing."""
        if not self.tracks or not self.alive():
            return None
        pos = self._get("playlist-pos")
        if pos is None or pos < 0 or pos >= len(self.tracks):
            return None
        return {
            "index": pos,
            "count": len(self.tracks),
            "track": self.tracks[pos],
            "time": self._get("time-pos") or 0,
            "duration": self._get("duration") or self.tracks[pos]["duration"] or 0,
            "paused": bool(self._get("pause")),
            "volume": self._get("volume") or 0,
            "owner": self.owner,
        }

    def toggle_pause(self):
        self._safe("cycle", "pause")

    def next(self):
        self._safe("playlist-next", "force")

    def prev(self):
        if (self._get("time-pos") or 0) > 3:
            self._safe("seek", 0, "absolute")
        else:
            self._safe("playlist-prev", "force")

    def volume(self, delta):
        self._safe("add", "volume", delta)

    def stop(self):
        self._safe("quit")
        self.tracks, self.owner = [], ""
        info = self._links_info()
        if info:
            try:
                os.kill(int(info["pid"]), signal.SIGTERM)
            except (OSError, ValueError, KeyError):
                pass
        for path in (QUEUE, INFO):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass

    def _safe(self, *cmd):
        try:
            self._send(*cmd)
        except OSError:
            pass
