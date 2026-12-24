"""Cards: one small JSON file each in cards/. A fresh copy has none.

  {"name": "bob", "harness": "openai_api", "model": "...", "url": "http://127.0.0.1:1234/v1",
   "roles": ["worker"], "priority": 10, "context": 32768}

Roles say what a card does on the team. Jobs ask for a role, never for a name:
  lead        answers you, plans jobs and hands out the steps (one card)
  worker      does steps with clear instructions
  researcher  does open-ended steps: finding things out, design choices
  reviewer    checks finished work done by another card
  notes       tidies the team's lessons (optional)
When several cards share a role, the lowest priority number that's free goes first, so give free local models a low
number and paid ones a higher one. That's also how a backup works.
"""
import importlib
import ipaddress
import os
import socket
import sys
import threading
import time
import urllib.parse

from . import board, settings as S

ROLES = ("lead", "worker", "researcher", "reviewer", "notes")
RESERVED = {"everyone", "group", "you", "all", "new", "remote", "claude-app"}
REMOTE = "remote"  # the one card that stands for all your friends' machines
DEFAULTS = {"roles": ["worker"], "priority": 50, "enabled": True, "about": ""}
_mods = {}
_quota = threading.Lock()


def harness_names():
    out = [f[:-3] for f in sorted(os.listdir(os.path.join(S.CODE, "harness"))) if f.endswith(".py") and not f.startswith("_")]
    return [n for n in out if n != "remote"]


def connector(name):
    """The connector module for a harness (harness/<name>.py)."""
    if name not in _mods:
        if S.CODE not in sys.path:
            sys.path.insert(0, S.CODE)
        if not os.path.exists(os.path.join(S.CODE, "harness", name + ".py")):
            raise KeyError(f"there's no connector harness/{name}.py")
        _mods[name] = importlib.import_module("harness." + name)
    return _mods[name]


def path(name):
    if not board.NAME.match(name):
        raise ValueError(f"not a valid card name: {name!r}")
    return os.path.join(S.CARDS, name + ".json")


def load_all(all_cards=False):
    """Every card, the lead first, then by priority. Disabled cards only with all_cards."""
    out = []
    try:
        files = sorted(os.listdir(S.CARDS))
    except OSError:
        files = []
    for f in files:
        if not f.endswith(".json"):
            continue
        c = S.read_json(os.path.join(S.CARDS, f))
        if not isinstance(c, dict) or not c.get("harness") or not board.NAME.match(f[:-5]):
            continue
        c = {**DEFAULTS, **c, "name": f[:-5]}
        if c["enabled"] or all_cards:
            out.append(c)
    out.sort(key=lambda c: ("lead" not in c["roles"], c["name"] == REMOTE, c["priority"], c["name"]))
    return out


def get(name):
    return next((c for c in load_all(True) if c["name"] == name), None)


def lead():
    return next((c for c in load_all() if "lead" in c["roles"] and c["name"] != REMOTE), None)


def with_role(role):
    return [c for c in load_all() if role in c["roles"]]


def label(card):
    """What the card runs on, for the dashboard."""
    if card["name"] == REMOTE:
        n = len(card.get("nodes") or [])
        return f"friends' machines ({n})"
    return card.get("label") or " ".join(x for x in (card.get("model"), "·", connector(card["harness"]).SHORT) if x).strip(" ·")


def check(card, new=False):
    """Problems with a card's settings, as text, or ''."""
    n = card.get("name", "")
    if not board.NAME.match(n):
        return "a name is 1-20 lowercase letters, digits, - or _, starting with a letter"
    if n in RESERVED and card.get("harness") != "remote":
        return f"'{n}' is taken by the board itself"
    if new and os.path.exists(path(n)):
        return f"there's already a card called {n}"
    bad = [r for r in card.get("roles", []) if r not in ROLES]
    if bad or not card.get("roles"):
        return "roles are: " + ", ".join(ROLES)
    if "lead" in card["roles"]:
        other = lead()
        if other and other["name"] != n:
            return f"{other['name']} is already the lead. Take the role off it first: agents set {other['name']} roles=worker"
    try:
        connector(card["harness"])
    except Exception as e:
        return f"harness {card.get('harness')!r}: {e}"
    return ""


def save(card):
    card = {k: v for k, v in card.items() if not k.startswith("_")}
    S.write_json(path(card["name"]), card)


def remove(name):
    """Take a card off the board. Its file moves to cards/removed/, so it can be put back."""
    dst = os.path.join(S.CARDS, "removed", f"{name}-{int(time.time())}.json")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    os.replace(path(name), dst)
    board.forget(name)
    return dst


# ---- what may be shared with friends: a model running on your own hardware, and nothing else ----

def _own_address(host_name):
    """True if an address is this computer or a machine on the home network."""
    if host_name in ("localhost", socket.gethostname()):
        return True
    try:
        ip = ipaddress.ip_address(host_name)
    except ValueError:
        return False  # any other name could be a website, so it doesn't count as yours
    return ip.is_loopback or (ip.is_private and not ip.is_unspecified and not ip.is_link_local)


def why_not_shareable(card):
    """'' if this card's model can be lent to friends, otherwise the reason it can't."""
    if card.get("harness") != "openai_api":
        return "only a local model server can be shared. Subscriptions and command-line agents never are"
    if card.get("key_name"):
        return "it uses an account key, so it isn't a model of your own"
    u = urllib.parse.urlparse(card.get("url", ""))
    if u.username or u.password or u.scheme not in ("http", "https"):
        return "its address isn't a plain local one"
    if not _own_address(u.hostname or ""):
        return f"{u.hostname} isn't this computer or your home network"
    if card.get("model", "").lower().endswith(("-cloud", ":cloud")):
        return "that model runs in Ollama's cloud on your account, not on your hardware"
    return ""


# ---- cards that ran out of usage rest for a while, so another card with the role takes over ----

def _quota_file():
    return os.path.join(S.RUN, "quota.json")


def out_of_usage(name):
    """Minutes left until the card is tried again, or 0."""
    t = (S.read_json(_quota_file(), {}) or {}).get(name, 0)
    return max(0, int((t - time.time()) / 60) + 1) if t > time.time() else 0


def rest(name, minutes=60):
    with _quota:
        d = {k: v for k, v in (S.read_json(_quota_file(), {}) or {}).items() if v > time.time()}
        d[name] = time.time() + minutes * 60
        S.write_json(_quota_file(), d)
