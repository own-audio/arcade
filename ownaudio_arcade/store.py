"""Profiles (who has signed in on this arcade) and settings, kept on /userdata.

The menu and the link server (links.py) both use the profiles, and a refresh
token works only once, so every change to profiles.json happens under a file
lock and re-reads the file first.
"""
import contextlib
import fcntl
import hashlib
import json
import os

DATA_DIR = os.environ.get("OWNAUDIO_ARCADE_DATA", "/userdata/system/own-audio-arcade/data")
PROFILES = os.path.join(DATA_DIR, "profiles.json")
LOCK = os.path.join(DATA_DIR, "profiles.lock")
CONFIG = os.path.join(DATA_DIR, "config.json")

DEFAULT_SERVER = "https://api.own.audio"
DEFAULT_CONFIG = {
    "device_name": "Arcade",
    "servers": [{"name": "own.audio", "url": DEFAULT_SERVER}],
}


def profile_key(server, user_id):
    return hashlib.sha256(f"{server.rstrip('/')}|{user_id}".encode()).hexdigest()[:16]


def _read(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(_read(CONFIG, {}))
    return cfg


@contextlib.contextmanager
def locked():
    os.makedirs(DATA_DIR, mode=0o700, exist_ok=True)
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def load_profiles():
    return [p for p in _read(PROFILES, []) if p.get("refresh_token") and p.get("key")]


def save_profiles(profiles):
    """Call with the lock held."""
    os.makedirs(DATA_DIR, mode=0o700, exist_ok=True)
    tmp = PROFILES + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(profiles, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, PROFILES)


def find(key):
    return next((p for p in load_profiles() if p["key"] == key), None)


def put_profile(profile):
    with locked():
        rest = [p for p in load_profiles() if p["key"] != profile["key"]]
        save_profiles(rest + [profile])


def remove_profile(key):
    with locked():
        save_profiles([p for p in load_profiles() if p["key"] != key])


def drop_legacy():
    """Profiles from 0.1 kept a Subsonic key; they have to sign in again.
    Returns how many were dropped."""
    with locked():
        raw = _read(PROFILES, [])
        kept = load_profiles()
        if len(kept) != len(raw):
            save_profiles(kept)
        return len(raw) - len(kept)
