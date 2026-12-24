"""Paths, settings and small helpers used everywhere. Only the standard library is needed.

Code and your own things are kept apart:
  the code      this folder, safe to publish
  your things   config.json, cards/, my-packs/, my-rules.md and data/ (all in .gitignore)
  your keys     ~/.config/agents/keys.env, outside this folder

AGENTS_HOME=/some/folder keeps "your things" somewhere else, which is how the tests run two copies side by side.
"""
import contextlib
import fcntl
import getpass
import json
import os
import re
import socket
import tempfile
import time

CODE = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
BASE = os.path.realpath(os.environ.get("AGENTS_HOME") or CODE)
CONFIG = os.path.join(BASE, "config.json")
CARDS = os.path.join(BASE, "cards")
MY_PACKS = os.path.join(BASE, "my-packs")
MY_RULES = os.path.join(BASE, "my-rules.md")
PACKS = os.path.join(CODE, "packs")
DATA = os.path.join(BASE, "data")
STATUS = os.path.join(DATA, "status")
INBOX = os.path.join(DATA, "inbox")
CHAT = os.path.join(DATA, "chat")
JOBS = os.path.join(DATA, "jobs")
PROJECTS = os.path.join(DATA, "projects")
LESSONS = os.path.join(DATA, "lessons")
HOMES = os.path.join(DATA, "homes")      # each card's private home folder inside the sandbox
RUN = os.path.join(DATA, "run")          # small state files that can be thrown away
KEYS_FILE = os.path.expanduser(os.environ.get("AGENTS_KEYS") or "~/.config/agents/keys.env")

DEFAULTS = {
    "owner": "",                # your first name; empty = your login name
    "about_owner": "",          # one sentence the cards should know about you
    "host": "",                 # name in the dashboard header and in invites; empty = this computer's name
    "weather": "",              # "" = off, a city or zip, or "auto" (guessed from your internet address)
    "downloads": "read",        # can cards read ~/Downloads in their sandbox: "read" or "off". Never on Remote jobs
    "max_step_minutes": 120,    # one step of a job stops after this long
    "service": "agents-watch",  # the watcher's systemd service; install.sh sets it if you pick another name
    "packs": {},                # your changes to the packs, for example {"coding": {"private": false}}
}


def read(path, default=""):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return default


def write(path, text, mode=None):
    """Write a whole file in one move, so nobody ever reads half of it."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=os.path.dirname(path))
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, mode if mode is not None else 0o644)
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, value, mode=None):
    write(path, json.dumps(value, indent=1, ensure_ascii=False) + "\n", mode)


@contextlib.contextmanager
def alone(name):
    """Hold a lock that counts between programs too: the watcher, the dashboard and `agents stop` change the same files.
    Taking the same one twice in a row waits forever, so don't nest it."""
    os.makedirs(RUN, exist_ok=True)
    with open(os.path.join(RUN, name + ".lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def now_iso(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def slug(text, n=32):
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return (s[:n].strip("-")) or "job"


def load():
    """Your settings on top of the defaults. A mistake in config.json stops here with a clear message."""
    try:
        with open(CONFIG, encoding="utf-8") as f:
            mine = json.load(f)
    except FileNotFoundError:
        mine = {}
    except ValueError as e:
        raise SystemExit(f"{CONFIG} isn't valid JSON: {e}")
    if not isinstance(mine, dict):
        raise SystemExit(f"{CONFIG} must be one {{...}} block")
    return {k: (mine.get(k) if mine.get(k) is not None else v) for k, v in DEFAULTS.items()}


def save(changes):
    """Change some settings, keeping whatever else is in config.json."""
    mine = read_json(CONFIG, {}) or {}
    mine.update(changes)
    write_json(CONFIG, mine)


def owner():
    return load()["owner"] or getpass.getuser().capitalize()


def host():
    return load()["host"] or socket.gethostname()


def who():
    about = load()["about_owner"].rstrip(".")
    return owner() + (f" ({about})" if about else "")


# ---- keys: never in this folder, never in a card file ----

def get_key(name):
    if not name:
        return ""
    if os.environ.get(name):
        return os.environ[name].strip()
    for line in read(KEYS_FILE).splitlines():
        k, sep, v = line.strip().partition("=")
        if sep and k.strip() == name:
            return v.strip().strip("'\"")
    return ""


def set_key(name, value):
    """Save one key (or, with an empty value, forget it). The file can only be read by you."""
    lines = [l for l in read(KEYS_FILE).splitlines() if l.strip() and l.partition("=")[0].strip() != name]
    if value:
        lines.append(f"{name}={value}")
    os.makedirs(os.path.dirname(KEYS_FILE), mode=0o700, exist_ok=True)
    write(KEYS_FILE, "".join(l + "\n" for l in lines), 0o600)
