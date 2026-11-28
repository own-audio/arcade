import io
import logging
import os
import queue
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import pygame
import qrcode
import requests

from . import api, store
from . import inputs as I
from .player import Player

log = logging.getLogger("arcade")

BG = (16, 14, 22)
PANEL = (30, 27, 40)
ROW_SEL = (110, 68, 255)
TEXT = (238, 236, 244)
DIM = (150, 146, 166)
ERR = (255, 110, 100)
FONT_FILES = {
    False: "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    True: "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
}


def fmt_time(sec):
    sec = int(sec or 0)
    return f"{sec // 60}:{sec % 60:02d}"


def error_text(e):
    if isinstance(e, requests.ConnectionError):
        return "Can't reach the server. Is the internet connection up?"
    if isinstance(e, requests.Timeout):
        return "The server is taking too long to answer."
    if isinstance(e, requests.HTTPError):
        return f"Server error (HTTP {e.response.status_code})."
    if isinstance(e, api.ApiError):
        return str(e)
    return "Something went wrong."


class App:
    def __init__(self):
        pygame.display.init()
        pygame.font.init()
        pygame.joystick.init()
        pygame.display.set_caption("own.audio")
        if os.environ.get("OWNAUDIO_ARCADE_WINDOW"):
            self.screen = pygame.display.set_mode((1280, 1024))
        else:
            self.screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
        pygame.mouse.set_visible(False)
        self.W, self.H = self.screen.get_size()
        self.s = self.H / 1024
        self._fonts = {}
        self.inputs = I.Inputs()
        for i in range(pygame.joystick.get_count()):
            self.inputs.add_stick(i)
        self.results = queue.Queue()
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.player = Player()
        self.now = None
        self._next_status = 0
        self.config = store.load_config()
        dropped = store.drop_legacy()
        if dropped:
            log.info("dropped %d profile(s) from 0.1; they sign in again", dropped)
        self.profiles = store.load_profiles()
        self._clients = {}
        self._covers = {}
        self.toast = None
        self.running = True
        self.stack = [ProfilesScreen(self)]

    # --- helpers ---------------------------------------------------------
    def font(self, size, bold=False):
        key = (size, bold)
        if key not in self._fonts:
            px = max(10, int(size * self.s))
            path = FONT_FILES[bold]
            self._fonts[key] = pygame.font.Font(path if os.path.exists(path) else None, px)
        return self._fonts[key]

    def text(self, surf, txt, pos, size=28, color=TEXT, bold=False, width=None, anchor="topleft"):
        f = self.font(size, bold)
        txt = str(txt)
        if width and f.size(txt)[0] > width:
            while txt and f.size(txt + "…")[0] > width:
                txt = txt[:-1]
            txt += "…"
        img = f.render(txt, True, color)
        rect = img.get_rect(**{anchor: pos})
        surf.blit(img, rect)
        return rect

    def task(self, fn, done, fail=None):
        def run():
            try:
                self.results.put((done, fn(), None))
            except Exception as e:  # noqa: BLE001 — surfaced on screen
                log.exception("task failed")
                self.results.put((fail, None, e))

        threading.Thread(target=run, daemon=True).start()

    def client(self, profile):
        k = profile["key"]
        if k not in self._clients:
            # The stored tokens may be newer than the ones the menu loaded.
            self._clients[k] = api.Client(store.find(k) or profile)
        return self._clients[k]

    def profile_by_key(self, key):
        return next((p for p in self.profiles if p["key"] == key), None)

    def cover(self, client, url, px):
        """The cover as a surface, or None while it loads (or if there is none)."""
        if not url:
            return None
        key = (url, px)
        if key in self._covers:
            return self._covers[key]
        self._covers[key] = None

        def fetch():
            data = client.cover(url, size=px)
            if not data:
                return
            img = pygame.image.load(io.BytesIO(data))
            self._covers[key] = pygame.transform.smoothscale(img, (px, px))

        self.pool.submit(fetch)
        return None

    def show_toast(self, msg):
        self.toast = (msg, time.monotonic() + 3)

    def push(self, screen):
        self.stack.append(screen)
        screen.enter()

    def pop(self):
        if len(self.stack) > 1:
            self.stack.pop()
            self.stack[-1].enter()
        else:
            self.running = False

    def pop_to_root(self):
        del self.stack[1:]
        self.stack[0].enter()

    def refresh_status(self, force=False):
        if force or time.monotonic() >= self._next_status:
            self.now = self.player.status()
            self._next_status = time.monotonic() + 0.5

    # --- loop ------------------------------------------------------------
    def run(self):
        clock = pygame.time.Clock()
        self.stack[0].enter()
        while self.running:
            top = self.stack[-1]
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT:
                    self.running = False
                    continue
                if ev.type == pygame.KEYDOWN and top.key(ev):
                    continue
                for a in self.inputs.handle(ev):
                    self.dispatch(a)
            for a in self.inputs.repeats():
                self.dispatch(a)
            while not self.results.empty():
                cb, value, err = self.results.get()
                if err is None and cb:
                    cb(value)
                elif err is not None and cb is not None:
                    # A failure is reported through the fail callback; a task
                    # without one is fire-and-forget.
                    cb(err)
            self.refresh_status()
            top = self.stack[-1]
            top.update()
            self.screen.fill(BG)
            top.draw(self.screen)
            self.draw_footer(top)
            pygame.display.flip()
            clock.tick(30)
        pygame.quit()

    def dispatch(self, action):
        top = self.stack[-1]
        if action == I.Y and self.now and not isinstance(top, NowPlayingScreen):
            self.push(NowPlayingScreen(self))
            return
        top.action(action)

    def draw_footer(self, top):
        s, W, H = self.s, self.W, self.H
        h = int(64 * s)
        pygame.draw.rect(self.screen, PANEL, (0, H - h, W, h))
        y = H - h // 2
        if self.now and not isinstance(top, NowPlayingScreen):
            t = self.now["track"]
            mark = "❚❚" if self.now["paused"] else "♪"
            line = f"{mark}  {t['title']}" + (f" · {t['artist']}" if t["artist"] else "")
            self.text(self.screen, line, (int(24 * s), y), 22, TEXT, width=W // 2 - int(40 * s), anchor="midleft")
        hint = top.hint + ("   Y now playing" if self.now and not isinstance(top, NowPlayingScreen) else "")
        self.text(self.screen, hint, (W - int(24 * s), y), 22, DIM, anchor="midright")
        if self.toast:
            msg, until = self.toast
            if time.monotonic() > until:
                self.toast = None
            else:
                r = self.font(26).size(msg)
                box = pygame.Rect(0, 0, r[0] + int(48 * s), r[1] + int(28 * s))
                box.midbottom = (W // 2, H - h - int(24 * s))
                pygame.draw.rect(self.screen, ROW_SEL, box, border_radius=int(14 * s))
                self.text(self.screen, msg, box.center, 26, TEXT, anchor="center")


# --- screens -----------------------------------------------------------------

class Screen:
    hint = "A select   B back"

    def __init__(self, app):
        self.app = app

    def enter(self):
        pass

    def key(self, ev):
        return False

    def action(self, a):
        if a == I.B:
            self.app.pop()

    def update(self):
        pass

    def draw(self, surf):
        pass

    def header(self, surf, title, subtitle=None):
        s = self.app.s
        self.app.text(surf, "own.audio", (int(40 * s), int(28 * s)), 24, ROW_SEL, bold=True)
        self.app.text(surf, title, (int(40 * s), int(62 * s)), 46, TEXT, bold=True, width=self.app.W - int(80 * s))
        if subtitle:
            self.app.text(surf, subtitle, (int(40 * s), int(124 * s)), 24, DIM, width=self.app.W - int(80 * s))
        return int(170 * s)


class ListScreen(Screen):
    """A scrolling list. `load` runs in the background and returns items:
    dicts with label, sub, cover (id or None) and whatever the caller needs."""

    row = 84

    def __init__(self, app, title, items=None, load=None, on_select=None, subtitle=None, client=None):
        super().__init__(app)
        self.title, self.subtitle = title, subtitle
        self.items, self.load, self.on_select = items or [], load, on_select
        self.client = client
        self.sel, self.top = 0, 0
        self.error, self.loading = None, False
        if load:
            self.reload()

    def reload(self):
        self.loading, self.error = True, None
        self.app.task(self.load, self._loaded, self._failed)

    def _loaded(self, items):
        self.items, self.loading = items, False
        self.sel = min(self.sel, max(0, len(items) - 1))

    def _failed(self, err):
        self.loading, self.error = False, error_text(err)

    def visible_rows(self):
        return max(1, int((self.app.H - self.list_top - 64 * self.app.s - 20) // (self.row * self.app.s)))

    def action(self, a):
        n = len(self.items)
        if a == I.B:
            return self.app.pop()
        if a == I.A and self.error and self.load:
            return self.reload()
        if not n:
            return
        page = self.visible_rows()
        if a == I.UP:
            self.sel = (self.sel - 1) % n
        elif a == I.DOWN:
            self.sel = (self.sel + 1) % n
        elif a == I.LEFT:
            self.sel = max(0, self.sel - page)
        elif a == I.RIGHT:
            self.sel = min(n - 1, self.sel + page)
        elif a in (I.PGUP, I.PGDN):
            self.sel = self._jump_letter(1 if a == I.PGDN else -1)
        elif a == I.A and self.on_select:
            self.on_select(self.items[self.sel], self.sel)
        else:
            self.extra_action(a)

    def extra_action(self, a):
        pass

    def _jump_letter(self, step):
        def initial(i):
            return (self.items[i].get("label") or " ")[0].upper()

        cur, i = initial(self.sel), self.sel
        while 0 <= i + step < len(self.items):
            i += step
            if initial(i) != cur:
                if step < 0:  # land on the first item of that letter
                    letter = initial(i)
                    while i > 0 and initial(i - 1) == letter:
                        i -= 1
                return i
        return i

    list_top = 0

    def draw(self, surf):
        app, s = self.app, self.app.s
        self.list_top = self.header(surf, self.title, self.subtitle)
        if self.loading:
            app.text(surf, "Loading…", (app.W // 2, app.H // 2), 32, DIM, anchor="center")
            return
        if self.error:
            app.text(surf, self.error, (app.W // 2, app.H // 2 - int(24 * s)), 28, ERR, anchor="center", width=app.W - 80)
            if self.load:
                app.text(surf, "A to try again", (app.W // 2, app.H // 2 + int(28 * s)), 24, DIM, anchor="center")
            return
        if not self.items:
            app.text(surf, "Nothing here yet.", (app.W // 2, app.H // 2), 30, DIM, anchor="center")
            return
        rows = self.visible_rows()
        if self.sel < self.top:
            self.top = self.sel
        elif self.sel >= self.top + rows:
            self.top = self.sel - rows + 1
        rh = int(self.row * s)
        x0, w = int(32 * s), app.W - int(64 * s)
        has_cover = any(it.get("cover") for it in self.items[self.top:self.top + rows])
        for i, it in enumerate(self.items[self.top:self.top + rows]):
            idx = self.top + i
            y = self.list_top + i * rh
            if idx == self.sel:
                pygame.draw.rect(surf, ROW_SEL, (x0, y, w, rh - int(6 * s)), border_radius=int(12 * s))
            tx = x0 + int(20 * s)
            if has_cover:
                csz = rh - int(18 * s)
                cov = app.cover(self.client, it.get("cover"), csz) if self.client else None
                box = pygame.Rect(tx, y + int(6 * s), csz, csz)
                if cov:
                    surf.blit(cov, box)
                else:
                    pygame.draw.rect(surf, PANEL, box, border_radius=int(6 * s))
                tx += csz + int(18 * s)
            tw = x0 + w - tx - int(20 * s)
            color = TEXT
            if it.get("sub"):
                app.text(surf, it["label"], (tx, y + int(8 * s)), 30, color, bold=idx == self.sel, width=tw)
                app.text(surf, it["sub"], (tx, y + int(44 * s)), 22, TEXT if idx == self.sel else DIM, width=tw)
            else:
                app.text(surf, it["label"], (tx, y + rh // 2 - int(3 * s)), 32, color, bold=idx == self.sel, width=tw, anchor="midleft")
        if len(self.items) > rows:
            total_h = rows * rh
            bar_h = max(int(30 * s), total_h * rows // len(self.items))
            bar_y = self.list_top + (total_h - bar_h) * self.top // max(1, len(self.items) - rows)
            pygame.draw.rect(surf, PANEL, (app.W - int(18 * s), self.list_top, int(6 * s), total_h), border_radius=3)
            pygame.draw.rect(surf, DIM, (app.W - int(18 * s), bar_y, int(6 * s), bar_h), border_radius=3)


class ProfilesScreen(ListScreen):
    hint = "A select   X remove   B exit"

    def __init__(self, app):
        super().__init__(app, "Who's listening?", on_select=self.select,
                         subtitle="Music keeps playing after you leave this menu.")

    def enter(self):
        self.app.refresh_status(force=True)
        items = []
        for p in self.app.profiles:
            host = urlparse(p["server"]).hostname or p["server"]
            items.append({"label": p["name"], "sub": " · ".join(x for x in (p.get("email"), host) if x),
                          "kind": "profile", "profile": p})
        items.append({"label": "+  Add someone", "kind": "add"})
        if self.app.now:
            items.append({"label": "Stop the music", "kind": "stop"})
        items.append({"label": "Back to games", "kind": "exit"})
        self.items = items
        self.sel = min(self.sel, len(items) - 1)

    def select(self, it, _):
        kind = it["kind"]
        if kind == "profile":
            self.app.push(HomeScreen(self.app, it["profile"]))
        elif kind == "add":
            servers = self.app.config["servers"]
            if len(servers) == 1:
                self.app.push(LinkScreen(self.app, servers[0]["url"]))
            else:
                self.app.push(ListScreen(
                    self.app, "Which server?",
                    items=[{"label": s["name"], "sub": s["url"], "url": s["url"]} for s in servers],
                    on_select=self.pick_server,
                ))
        elif kind == "stop":
            self.app.player.stop()
            self.app.refresh_status(force=True)
            self.enter()
        elif kind == "exit":
            self.app.running = False

    def pick_server(self, it, _):
        self.app.stack.pop()
        self.app.push(LinkScreen(self.app, it["url"]))

    def extra_action(self, a):
        it = self.items[self.sel]
        if a == I.X and it["kind"] == "profile":
            p = it["profile"]

            def remove():
                if self.app.player.owner == p["key"]:
                    self.app.player.stop()
                    self.app.refresh_status(force=True)
                current = store.find(p["key"]) or p
                store.remove_profile(p["key"])
                self.app.profiles = store.load_profiles()
                self.app._clients.pop(p["key"], None)
                self.app.pool.submit(api.revoke, current)
                self.app.show_toast(f"{p['name']} removed")

            self.app.push(ConfirmScreen(self.app, f"Remove {p['name']} from this arcade?", remove))


class ConfirmScreen(ListScreen):
    def __init__(self, app, question, on_yes):
        def pick(it, _):
            app.pop()
            if it["yes"]:
                on_yes()
                app.stack[-1].enter()

        super().__init__(app, question, items=[{"label": "No", "yes": False}, {"label": "Yes", "yes": True}], on_select=pick)


class HomeScreen(ListScreen):
    def __init__(self, app, profile):
        self.profile = profile
        self.c = app.client(profile)
        items = [
            {"label": "Playlists", "go": self.playlists},
            {"label": "Albums", "go": lambda: self.albums("title", "Albums")},
            {"label": "Recently added", "go": lambda: self.albums("added", "Recently added", 200)},
            {"label": "Random mix", "go": lambda: self.tracks("Random mix", lambda: self.c.random_songs(100))},
            {"label": "Favourite songs", "go": lambda: self.tracks("Favourite songs", self.c.starred_songs)},
            {"label": "Search", "go": lambda: app.push(SearchScreen(app, self))},
        ]
        super().__init__(app, profile["name"], items=items, on_select=lambda it, _: it["go"]())

    def playlists(self):
        def load():
            return [
                {"label": p.get("name") or "Playlist", "sub": f"{p.get('songCount', 0)} songs",
                 "cover": p.get("cover"), "id": p["id"]}
                for p in self.c.playlists()
            ]

        self.app.push(ListScreen(
            self.app, "Playlists", load=load, client=self.c,
            on_select=lambda it, _: self.tracks(it["label"], lambda: self.c.playlist(it["id"]), it.get("cover")),
        ))

    def albums(self, kind, title, limit=None):
        def load():
            out = []
            for a in self.c.albums(kind, limit):
                sub = " · ".join(str(x) for x in (a.get("artist"), a.get("year")) if x)
                out.append({"label": a.get("name") or "Album", "sub": sub, "cover": a.get("cover"), "id": a["id"]})
            return out

        self.app.push(ListScreen(
            self.app, title, load=load, client=self.c,
            on_select=lambda it, _: self.tracks(it["label"], lambda: self.c.album(it["id"]), it.get("cover"), it.get("sub")),
        ))

    def tracks(self, title, fetch, cover=None, subtitle=None):
        self.app.push(TrackListScreen(self.app, self, title, fetch, subtitle))


class TrackListScreen(ListScreen):
    def __init__(self, app, home, title, fetch, subtitle=None):
        self.home = home
        self.songs = []

        def load():
            self.songs = [s for s in fetch() if s.get("id")]
            if not self.songs:
                return []
            rows = [{"label": "▶  Play", "kind": "play"}, {"label": "Shuffle", "kind": "shuffle"}]
            for n, s in enumerate(self.songs):
                sub = " · ".join(x for x in (s.get("artist"), fmt_time(s.get("duration"))) if x)
                rows.append({"label": f"{n + 1}.  {s.get('title') or 'Untitled'}", "sub": sub, "kind": "song", "n": n})
            return rows

        super().__init__(app, title, load=load, on_select=self.pick, subtitle=subtitle)

    def pick(self, it, _):
        songs, start = self.songs, 0
        if it["kind"] == "shuffle":
            songs = random.sample(self.songs, len(self.songs))
        elif it["kind"] == "song":
            start = it["n"]
        play(self.app, self.home, songs, start)


def play(app, home, songs, start):
    try:
        app.player.play(songs, start, home.profile["key"])
    except Exception:  # noqa: BLE001
        log.exception("play failed")
        app.show_toast("The player didn't start")
        return
    app.refresh_status(force=True)
    app.push(NowPlayingScreen(app))


class SearchScreen(Screen):
    hint = "A type   B delete   START search"
    KEYS = ["ABCDEFGHIJ", "KLMNOPQRST", "UVWXYZ0123", "456789.'-&"]
    SPECIAL = ["Space", "Delete", "Search"]

    def __init__(self, app, home):
        super().__init__(app)
        self.home = home
        self.query = ""
        self.cx, self.cy = 0, 0

    def rows(self):
        return [list(r) for r in self.KEYS] + [self.SPECIAL]

    def key(self, ev):
        if ev.key == pygame.K_BACKSPACE:
            self.query = self.query[:-1]
            return True
        if ev.key in (pygame.K_RETURN, pygame.K_KP_ENTER):
            self.search()
            return True
        if ev.unicode and ev.unicode.isprintable():
            self.query += ev.unicode
            return True
        return False

    def press(self, k):
        if k == "Space":
            self.query += " "
        elif k == "Delete":
            self.query = self.query[:-1]
        elif k == "Search":
            self.search()
        else:
            self.query += k

    def action(self, a):
        rows = self.rows()
        if a == I.B:
            if self.query:
                self.query = self.query[:-1]
            else:
                self.app.pop()
        elif a == I.START:
            self.search()
        elif a in (I.UP, I.DOWN):
            self.cy = (self.cy + (1 if a == I.DOWN else -1)) % len(rows)
            self.cx = min(self.cx, len(rows[self.cy]) - 1)
        elif a in (I.LEFT, I.RIGHT):
            self.cx = (self.cx + (1 if a == I.RIGHT else -1)) % len(rows[self.cy])
        elif a == I.A:
            self.press(rows[self.cy][self.cx])

    def search(self):
        q = self.query.strip()
        if not q:
            return
        c = self.home.c

        def load():
            albums, songs = c.search(q)
            self.songs = songs
            out = []
            for a in albums:
                out.append({"label": a.get("name") or "Album", "sub": "Album · " + (a.get("artist") or ""),
                            "cover": a.get("cover"), "kind": "album", "id": a["id"]})
            for n, s in enumerate(songs):
                out.append({"label": s.get("title") or "Untitled",
                            "sub": " · ".join(x for x in (s.get("artist"), s.get("album")) if x),
                            "cover": s.get("cover"), "kind": "song", "n": n})
            return out

        def pick(it, _):
            if it["kind"] == "album":
                self.home.tracks(it["label"], lambda: c.album(it["id"]), subtitle=it["sub"])
            else:
                play(self.app, self.home, self.songs, it["n"])

        self.app.push(ListScreen(self.app, f"“{q}”", load=load, on_select=pick, client=c))

    def draw(self, surf):
        app, s = self.app, self.app.s
        top = self.header(surf, "Search", "Song, album or artist")
        box = pygame.Rect(int(40 * s), top, app.W - int(80 * s), int(80 * s))
        pygame.draw.rect(surf, PANEL, box, border_radius=int(12 * s))
        caret = "▏" if int(time.monotonic() * 2) % 2 else " "
        app.text(surf, self.query + caret, (box.x + int(24 * s), box.centery), 38, TEXT, anchor="midleft", width=box.w - 48)
        rows = self.rows()
        kh = int(96 * s)
        gy = box.bottom + int(40 * s)
        for r, keys in enumerate(rows):
            kw = (app.W - int(80 * s)) // len(keys)
            for c, k in enumerate(keys):
                rect = pygame.Rect(int(40 * s) + c * kw + 4, gy + r * kh + 4, kw - 8, kh - 8)
                sel = (r, c) == (self.cy, self.cx)
                pygame.draw.rect(surf, ROW_SEL if sel else PANEL, rect, border_radius=int(10 * s))
                app.text(surf, k, rect.center, 34 if len(k) == 1 else 28, TEXT, bold=sel, anchor="center")


class LinkScreen(Screen):
    hint = "B cancel"

    def __init__(self, app, server):
        super().__init__(app)
        self.server = server
        self.state = "starting"  # starting / waiting / finishing / error
        self.message = ""
        self.code = None
        self.qr = None
        self.busy = False
        self.next_poll = 0
        self.start()

    def start(self):
        self.state, self.code, self.qr = "starting", None, None
        name = self.app.config.get("device_name", "Arcade")
        self.app.task(lambda: api.device_start(self.server, name), self._started, self._failed)

    def _started(self, r):
        self.code = r["user_code"]
        self.device_code = r["device_code"]
        self.interval = max(2, int(r.get("interval", 5)))
        self.expires = time.monotonic() + int(r.get("expires_in", 600))
        base = r.get("verification_uri") or ""
        self.url = base
        if base:
            full = r.get("verification_uri_complete") or base
            img = qrcode.make(full, border=2).convert("RGB")
            frombytes = getattr(pygame.image, "frombytes", None) or pygame.image.fromstring
            surf = frombytes(img.tobytes(), img.size, "RGB")
            px = int(380 * self.app.s)
            self.qr = pygame.transform.scale(surf, (px, px))
        self.state = "waiting"
        self.next_poll = time.monotonic() + self.interval

    def _failed(self, err):
        self.state, self.message = "error", error_text(err)

    def update(self):
        if self.state != "waiting" or self.busy or time.monotonic() < self.next_poll:
            return
        if time.monotonic() > self.expires:
            return self.start()
        self.busy = True
        self.app.task(lambda: api.device_poll(self.server, self.device_code), self._polled, self._poll_failed)

    def _poll_failed(self, err):
        # One failed poll is usually a network blip; keep going until the code expires.
        self.busy = False
        self.next_poll = time.monotonic() + self.interval * 2

    def _polled(self, result):
        self.busy = False
        status, tokens = result
        if self.app.stack[-1] is not self:
            return
        if status == "approved":
            self.state = "finishing"
            self.app.task(lambda: api.finish_login(self.server, tokens), self._finished, self._failed)
        elif status == "denied":
            self.state, self.message = "error", "The request was declined."
        elif status == "expired":
            self.start()
        else:
            self.next_poll = time.monotonic() + self.interval * (2 if status == "slow_down" else 1)

    def _finished(self, profile):
        self.app.profiles = store.load_profiles()
        self.app._clients.pop(profile["key"], None)
        self.app.show_toast(f"Hi, {profile['name']}!")
        self.app.pop_to_root()

    def action(self, a):
        if a == I.B:
            self.app.pop()
        elif a == I.A and self.state == "error":
            self.start()

    def draw(self, surf):
        app, s = self.app, self.app.s
        top = self.header(surf, "Add someone", "Sign in with your phone — no typing here")
        cx = app.W // 2
        if self.state == "starting":
            app.text(surf, "Getting a code…", (cx, app.H // 2), 32, DIM, anchor="center")
            return
        if self.state == "finishing":
            app.text(surf, "Signed in. Setting up…", (cx, app.H // 2), 32, DIM, anchor="center")
            return
        if self.state == "error":
            app.text(surf, self.message, (cx, app.H // 2 - int(20 * s)), 30, ERR, anchor="center", width=app.W - 80)
            app.text(surf, "A to try again", (cx, app.H // 2 + int(30 * s)), 24, DIM, anchor="center")
            return
        y = top + int(10 * s)
        if self.qr:
            r = self.qr.get_rect(midtop=(cx, y))
            surf.blit(self.qr, r)
            y = r.bottom + int(24 * s)
            app.text(surf, "Scan with your phone, or open", (cx, y), 26, DIM, anchor="midtop")
            y += int(40 * s)
            app.text(surf, self.url.replace("https://", ""), (cx, y), 32, TEXT, bold=True, anchor="midtop")
            y += int(56 * s)
            app.text(surf, "and enter the code", (cx, y), 26, DIM, anchor="midtop")
            y += int(36 * s)
        app.text(surf, self.code, (cx, y), 96, ROW_SEL, bold=True, anchor="midtop")
        left = max(0, int(self.expires - time.monotonic()))
        app.text(surf, f"Waiting for approval… ({left // 60}:{left % 60:02d})", (cx, app.H - int(110 * s)), 24, DIM, anchor="center")


class NowPlayingScreen(Screen):
    hint = "A pause   ◀ ▶ skip   ▲ ▼ volume   X stop   B back"

    def action(self, a):
        p = self.app.player
        if a == I.B:
            return self.app.pop()
        if a == I.A:
            p.toggle_pause()
        elif a == I.RIGHT:
            p.next()
        elif a == I.LEFT:
            p.prev()
        elif a == I.UP:
            p.volume(5)
        elif a == I.DOWN:
            p.volume(-5)
        elif a == I.X:
            p.stop()
            self.app.refresh_status(force=True)
            return self.app.pop()
        self.app.refresh_status(force=True)

    def draw(self, surf):
        app, s = self.app, self.app.s
        now = app.now
        prof = app.profile_by_key(now["owner"]) if now else None
        top = self.header(surf, "Now playing", f"from {prof['name']}'s library" if prof else None)
        cx = app.W // 2
        if not now:
            app.text(surf, "Nothing is playing.", (cx, app.H // 2), 32, DIM, anchor="center")
            return
        t = now["track"]
        size = int(460 * s)
        box = pygame.Rect(0, 0, size, size)
        box.midtop = (cx, top)
        cov = app.cover(app.client(prof), t.get("cover"), size) if prof else None
        if cov:
            surf.blit(cov, box)
        else:
            pygame.draw.rect(surf, PANEL, box, border_radius=int(16 * s))
            app.text(surf, "♪", box.center, 160, DIM, anchor="center")
        y = box.bottom + int(28 * s)
        w = app.W - int(120 * s)
        app.text(surf, t["title"], (cx, y), 44, TEXT, bold=True, anchor="midtop", width=w)
        y += int(60 * s)
        app.text(surf, t["artist"], (cx, y), 30, TEXT, anchor="midtop", width=w)
        y += int(42 * s)
        app.text(surf, t["album"], (cx, y), 26, DIM, anchor="midtop", width=w)
        y += int(56 * s)
        bar = pygame.Rect(int(120 * s), y, app.W - int(240 * s), int(10 * s))
        pygame.draw.rect(surf, PANEL, bar, border_radius=5)
        if now["duration"]:
            done = bar.copy()
            done.w = int(bar.w * min(1, now["time"] / now["duration"]))
            pygame.draw.rect(surf, ROW_SEL, done, border_radius=5)
        y = bar.bottom + int(14 * s)
        app.text(surf, fmt_time(now["time"]), (bar.left, y), 22, DIM)
        app.text(surf, fmt_time(now["duration"]), (bar.right, y), 22, DIM, anchor="topright")
        state = "Paused" if now["paused"] else "Playing"
        app.text(surf, f"{state} · {now['index'] + 1} of {now['count']} · volume {int(now['volume'])}%",
                 (cx, y + int(4 * s)), 22, DIM, anchor="midtop")
