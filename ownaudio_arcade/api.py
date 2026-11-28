"""own.audio API v2: device sign-in (RFC 8628), the library lists, playback
links and covers.

The arcade never sees a password. Someone approves its code on their phone and
the arcade keeps that person's access and refresh tokens. Records are turned
into the small dicts the menu shows (`album`, `song`, `playlist` below).
"""
import threading
from concurrent.futures import ThreadPoolExecutor

import requests

from . import __version__, store

TIMEOUT = 15
PAGE = 500
HEADERS = {"User-Agent": f"own.audio-arcade/{__version__}"}
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
COVER_SIZES = (64, 128, 256, 512, 1024)


class ApiError(Exception):
    pass


class SignedOut(ApiError):
    pass


def _url(server, path):
    return server.rstrip("/") + path


def _problem(r):
    try:
        body = r.json()
        return body.get("detail") or body.get("title") or body.get("error") or ""
    except ValueError:
        return ""


# --- sign-in -----------------------------------------------------------------

def device_start(server, device_name):
    r = requests.post(
        _url(server, "/api/v2/auth/device"),
        json={"device_name": device_name, "device_kind": "other"},
        headers=HEADERS, timeout=TIMEOUT,
    )
    if r.status_code == 429:
        raise ApiError("Too many attempts, try again in a minute")
    r.raise_for_status()
    return r.json()


def device_poll(server, device_code):
    """Returns (status, tokens). status is approved / authorization_pending /
    slow_down / denied / expired."""
    r = requests.post(
        _url(server, "/api/v2/auth/token"),
        json={"grant_type": DEVICE_GRANT, "device_code": device_code},
        headers=HEADERS, timeout=TIMEOUT,
    )
    if r.status_code == 200:
        return "approved", r.json()
    if r.status_code == 429:
        return "slow_down", None
    try:
        error = r.json().get("error")
    except ValueError:
        error = None
    if error in ("authorization_pending", "slow_down"):
        return error, None
    if error == "access_denied":
        return "denied", None
    if error in ("expired_token", "invalid_grant"):
        return "expired", None
    raise ApiError(f"Sign-in failed (HTTP {r.status_code})")


def finish_login(server, tokens):
    """Turn approved tokens into a stored profile."""
    server = server.rstrip("/")
    r = requests.get(
        _url(server, "/api/v2/me"),
        headers={**HEADERS, "Authorization": f"Bearer {tokens['access_token']}"}, timeout=TIMEOUT,
    )
    r.raise_for_status()
    me = r.json()
    profile = {
        "key": store.profile_key(server, me["id"]),
        "server": server,
        "user_id": me["id"],
        "name": me.get("display_name") or me.get("email") or "Someone",
        "email": me.get("email") or "",
        "access_token": tokens["access_token"],
        "refresh_token": tokens["refresh_token"],
    }
    store.put_profile(profile)
    return profile


def revoke(profile):
    """Sign this arcade out for one person (best effort)."""
    try:
        requests.post(
            _url(profile["server"], "/api/v2/auth/revoke"),
            json={"token": profile["refresh_token"]}, headers=HEADERS, timeout=TIMEOUT,
        )
    except requests.RequestException:
        pass


# --- records -----------------------------------------------------------------

def _names(credits, contributors, roles=("artist", "featured")):
    out = ""
    for c in sorted(credits or [], key=lambda c: c.get("position", 0)):
        if c.get("role") not in roles:
            continue
        name = c.get("credited_as") or (contributors.get(c.get("contributor_id")) or {}).get("name")
        if name:
            out += name + (c.get("join_phrase") or "")
    return out.rstrip(" ;,&") if out else ""


class Included:
    def __init__(self):
        self.contributors, self.albums = {}, {}

    def add(self, included):
        for c in (included or {}).get("contributors") or []:
            self.contributors[c["id"]] = c
        for a in (included or {}).get("albums") or []:
            self.albums[a["id"]] = a
        return self

    def song(self, t):
        album = self.albums.get(t.get("album_id")) or {}
        return {
            "id": t["id"],
            "title": t.get("title") or "Untitled",
            "artist": _names(t.get("credits"), self.contributors),
            "album": album.get("title") or "",
            "cover": t.get("image") or album.get("image") or "",
            "duration": int((t.get("duration_ms") or 0) / 1000),
        }

    def album(self, a):
        year = (a.get("release_date") or "")[:4]
        return {
            "id": a["id"],
            "name": a.get("title") or "Album",
            "artist": _names(a.get("credits"), self.contributors),
            "year": year if year.isdigit() else "",
            "cover": a.get("image") or "",
        }


# --- a signed-in person --------------------------------------------------------

class Client:
    """One person's access. A refresh token works once (a second use signs the
    device out), so a refresh happens under the profiles lock: whoever comes
    second takes the pair the first one stored."""

    def __init__(self, profile):
        self.key = profile["key"]
        self.base = profile["server"].rstrip("/")
        self.access = profile["access_token"]
        self.refresh_token = profile["refresh_token"]
        self.http = requests.Session()
        self.http.headers.update(HEADERS)
        self._lock = threading.Lock()

    def _refresh(self, stale):
        with self._lock:
            if self.access != stale:
                return
            with store.locked():
                current = store.find(self.key)
                if current is None:
                    raise SignedOut("This person was removed from the arcade")
                if current["refresh_token"] != self.refresh_token:
                    self.access, self.refresh_token = current["access_token"], current["refresh_token"]
                    return
                r = self.http.post(
                    f"{self.base}/api/v2/auth/token",
                    json={"grant_type": "refresh_token", "refresh_token": self.refresh_token},
                    timeout=TIMEOUT,
                )
                if r.status_code in (400, 401, 403):
                    raise SignedOut("Signed out by the server. Remove and add this person again.")
                r.raise_for_status()
                data = r.json()
                current["access_token"], current["refresh_token"] = data["access_token"], data["refresh_token"]
                profiles = [p for p in store.load_profiles() if p["key"] != self.key] + [current]
                store.save_profiles(profiles)
                self.access, self.refresh_token = data["access_token"], data["refresh_token"]

    def request(self, method, path, params=None, body=None):
        params = {k: v for k, v in (params or {}).items() if v is not None}
        for attempt in (1, 2):
            access = self.access
            r = self.http.request(
                method, f"{self.base}{path}", params=params or None, json=body,
                headers={"Authorization": f"Bearer {access}"}, timeout=TIMEOUT,
            )
            if r.status_code == 401 and attempt == 1:
                self._refresh(access)
                continue
            if r.status_code == 401:
                raise SignedOut("Signed out by the server. Remove and add this person again.")
            if r.status_code == 404:
                return None
            if r.status_code == 429:
                raise ApiError("The server is busy, try again in a moment.")
            if r.status_code >= 400:
                raise ApiError(_problem(r) or f"Server error (HTTP {r.status_code}).")
            return r.json() if r.content else None
        return None

    def get(self, path, **params):
        return self.request("GET", path, params)

    def pages(self, path, limit=None, **params):
        """Every item of a cursor-paged list (up to `limit`), with the included records."""
        inc, items, cursor = Included(), [], None
        while True:
            page = self.get(path, limit=PAGE, cursor=cursor, **params) or {}
            inc.add(page.get("included"))
            items.extend(page.get("items") or [])
            cursor = page.get("next")
            if not cursor or (limit and len(items) >= limit):
                return (items[:limit] if limit else items), inc

    # --- the menu's lists ------------------------------------------------------

    def ping(self):
        if self.get("/api/v2/me") is None:
            raise ApiError("The account is gone")

    def playlists(self):
        items, _ = self.pages("/api/v2/playlists")
        return [
            {"id": p["id"], "name": p.get("name") or "Playlist", "songCount": p.get("track_count", 0),
             "cover": p.get("image") or ""}
            for p in items
        ]

    def playlist(self, pid):
        items, inc = self.pages(f"/api/v2/playlists/{pid}/entries", include="albums,contributors")
        return [inc.song(e["track"]) for e in items if e.get("track")]

    def albums(self, sort="title", limit=None):
        items, inc = self.pages("/api/v2/albums", limit=limit, sort=sort, include="contributors")
        return [inc.album(a) for a in items]

    def album(self, aid):
        items, inc = self.pages("/api/v2/tracks", album_id=aid, sort="album", include="albums,contributors")
        return [inc.song(t) for t in items]

    def random_songs(self, n=100):
        page = self.get("/api/v2/tracks/random", limit=n, include="albums,contributors") or {}
        inc = Included().add(page.get("included"))
        return [inc.song(t) for t in page.get("items") or []]

    def starred_songs(self, limit=300):
        favs, _ = self.pages("/api/v2/me/favourites", limit=limit, kind="track")
        ids = [f["id"] for f in favs if f.get("kind", "track") == "track"]

        def one(tid):
            return self.get(f"/api/v2/tracks/{tid}", include="albums,contributors")

        with ThreadPoolExecutor(max_workers=6) as pool:
            records = [r for r in pool.map(one, ids) if r]
        inc = Included()
        for r in records:
            inc.add(r.get("included"))
        return [inc.song(r) for r in records]

    def search(self, query):
        res = self.get("/api/v2/search", q=query, types="albums,tracks", limit=60,
                       include="albums,contributors") or {}
        inc = Included().add(res.get("included"))
        return [inc.album(a) for a in res.get("albums") or []], [inc.song(t) for t in res.get("tracks") or []]

    # --- playback and covers ---------------------------------------------------

    def playback_info(self, track_id):
        """A signed link mpv can open without a header, and when it stops working."""
        info = self.request("POST", "/api/v2/playback-info", body={
            "kind": "track", "id": track_id,
            # mpv plays whatever the original is.
            "capabilities": {"direct": [], "transcode": ["aac", "mp3"]},
        })
        if not info or not info.get("url"):
            raise ApiError("No playback link")
        return info

    def cover(self, url, size=256):
        """Cover links are signed by the server and need no token."""
        if not url:
            return None
        w = next((s for s in COVER_SIZES if s >= size), COVER_SIZES[-1])
        r = self.http.get(url, params={"w": w}, timeout=TIMEOUT)
        if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/"):
            return None
        return r.content
