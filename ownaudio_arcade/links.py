"""A small link server beside mpv: mpv's queue holds local addresses
(http://127.0.0.1:<port>/<secret>/<profile>/<track>), and each one is answered
with a redirect to a fresh signed own.audio stream link when mpv opens it.

own.audio's stream links work for six hours, and a queue played during games
can run longer than that. Asking for the link when the track starts also keeps
tokens and signed links out of mpv. The server stops by itself once mpv is gone.

Run as `python3 -m ownaudio_arcade.links`; the player starts it.
"""
import hmac
import json
import logging
import os
import secrets
import socket
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import api, store
from .player import INFO, RUN_DIR, SOCK

log = logging.getLogger("links")

# A cached link is used until this long before it expires.
MARGIN = 15 * 60


def _expiry(info):
    try:
        return datetime.fromisoformat(info["expires_at"].replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError):
        return time.time() + 3600


class Links:
    def __init__(self, secret):
        self.secret = secret
        self.clients = {}
        self.cache = {}
        self.lock = threading.Lock()

    def client(self, key):
        with self.lock:
            c = self.clients.get(key)
        if c is None:
            profile = store.find(key)
            if profile is None:
                return None
            c = api.Client(profile)
            with self.lock:
                self.clients[key] = c
        return c

    def resolve(self, key, track_id):
        with self.lock:
            hit = self.cache.get((key, track_id))
        if hit and hit[1] - MARGIN > time.time():
            return hit[0]
        c = self.client(key)
        if c is None:
            return None
        info = c.playback_info(track_id)
        with self.lock:
            self.cache[(key, track_id)] = (info["url"], _expiry(info))
        return info["url"]


def handler(links):
    class Handler(BaseHTTPRequestHandler):
        def _answer(self):
            parts = self.path.split("?")[0].strip("/").split("/")
            if len(parts) != 3 or not hmac.compare_digest(parts[0], links.secret):
                return self.send_error(404)
            try:
                url = links.resolve(parts[1], parts[2])
            except Exception as e:  # noqa: BLE001 — mpv just skips the track
                log.warning("no link for track %s: %s", parts[2], e)
                return self.send_error(502)
            if not url:
                return self.send_error(404)
            self.send_response(302)
            self.send_header("Location", url)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = _answer
        do_HEAD = _answer

        def log_message(self, *args):
            pass  # the paths carry the secret

    return Handler


def _mpv_alive():
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(2)
            s.connect(SOCK)
        return True
    except OSError:
        return False


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s links: %(message)s")
    os.makedirs(RUN_DIR, mode=0o700, exist_ok=True)
    links = Links(secrets.token_urlsafe(24))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(links))
    server.daemon_threads = True
    tmp = INFO + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"port": server.server_address[1], "secret": links.secret, "pid": os.getpid()}, f)
    os.replace(tmp, INFO)

    def watch():
        # mpv starts first; give it a moment, then follow it out.
        time.sleep(10)
        while _mpv_alive():
            time.sleep(15)
        server.shutdown()

    threading.Thread(target=watch, daemon=True).start()
    try:
        server.serve_forever()
    finally:
        try:
            with open(INFO) as f:
                if json.load(f).get("pid") == os.getpid():
                    os.unlink(INFO)
        except (OSError, ValueError):
            pass


if __name__ == "__main__":
    main()
