"""The door: how friends use the model on your computer, and the only thing they can reach.

It listens on this computer only (127.0.0.1). Tailscale carries it to the friends you shared your machine with.
A friend's request is checked for their key, cut down to the fields a chat needs, and sent to the one local model you
chose. There is no way through it to your files, your board, your other cards or your subscriptions.
Your own work goes first (core/turns.py). Prompts are never written down; data/share_log.csv keeps who, when and how much.
"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import cards, settings as S, turns, web
from .errors import Busy, CardError, ModelOff

PORT = 8790
FILE = os.path.join(S.BASE, "data", "share.json")
LOG = os.path.join(S.DATA, "share_log.csv")
MAX_BODY = 48 * 2**20
MAX_TOKENS = 16000
FIELDS = ("messages", "tools", "tool_choice", "temperature", "top_p", "top_k", "stop", "reasoning_effort")  # everything else is dropped
_digest = lambda key: hashlib.sha256(key.encode()).hexdigest()


def conf():
    return S.read_json(FILE, {}) or {}


def on():
    return bool(conf().get("card"))


def shared_card():
    """The card whose model is shared, checked again every time, so editing the card can't open up something else."""
    c = cards.get(conf().get("card") or "") if conf().get("card") else None
    return c if c and c.get("enabled") and not cards.why_not_shareable(c) else None


def share(card_name, slots=1):
    c = cards.get(card_name)
    if not c:
        raise ValueError(f"there's no card called {card_name}")
    why = cards.why_not_shareable(c)
    if why:
        raise ValueError(f"{card_name} can't be shared: {why}")
    S.write_json(FILE, {**conf(), "card": card_name, "slots": max(1, int(slots)), "port": conf().get("port", PORT), "friends": conf().get("friends", {})}, 0o600)


def stop_sharing():
    S.write_json(FILE, {**conf(), "card": ""}, 0o600)


def address():
    """This computer's full Tailscale name, or ''."""
    try:
        d = json.loads(subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=8).stdout)
        return (d.get("Self") or {}).get("DNSName", "").rstrip(".")
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
        return ""


def invite(friend, where=""):
    """Make a key for a friend. Returns the code they add on their side; it's shown once and only its fingerprint is kept."""
    friend = S.slug(friend, 20)
    where = where or address()
    if not where:
        raise ValueError("Tailscale isn't running here. Start it, or give the address with --address")
    key = secrets.token_urlsafe(32)
    d = conf()
    d.setdefault("friends", {})[friend] = {"key": _digest(key), "added": S.now_iso()}
    S.write_json(FILE, d, 0o600)
    url = where if where.startswith("http") else f"http://{where}:{d.get('port', PORT)}"
    return "agents1." + base64.urlsafe_b64encode(json.dumps({"n": S.slug(S.host(), 20), "u": url, "k": key}).encode()).decode().rstrip("=")


def uninvite(friend):
    d = conf()
    if not (d.get("friends") or {}).pop(friend, None):
        raise ValueError(f"no friend called {friend}")
    S.write_json(FILE, d, 0o600)


def _who(header):
    key = (header or "").removeprefix("Bearer ").strip()
    mine = _digest(key)
    hit = ""
    for name, f in (conf().get("friends") or {}).items():
        if hmac.compare_digest(mine, f.get("key", "")):
            hit = name
    return hit


def clean(body):
    """Only what a chat needs, or a ValueError. Images must be inside the request, never links the server would fetch."""
    if not isinstance(body, dict) or not isinstance(body.get("messages"), list) or not body["messages"]:
        raise ValueError("no messages")
    for m in body["messages"]:
        if not isinstance(m, dict) or m.get("role") not in ("system", "user", "assistant", "tool"):
            raise ValueError("a message has no valid role")
        parts = m.get("content")
        if isinstance(parts, list):
            for p in parts:
                if p.get("type") == "text":
                    continue
                if p.get("type") != "image_url" or not str((p.get("image_url") or {}).get("url", "")).startswith("data:image/"):
                    raise ValueError("only text and images included in the request are allowed")
        elif parts is not None and not isinstance(parts, str):
            raise ValueError("a message's content isn't text")
    out = {k: body[k] for k in FIELDS if k in body}
    try:
        out["max_tokens"] = min(MAX_TOKENS, max(1, int(body.get("max_tokens") or 6000)))
    except (TypeError, ValueError):
        raise ValueError("max_tokens isn't a number")
    return out


class Door:
    def __init__(self, port=None):
        self.port = port or conf().get("port", PORT)
        self.using = {}  # friend -> when their current request started
        self.lock = threading.Lock()
        self.model_seen = (0.0, None)
        self.server = None

    # -- what friends' dashboards see --
    def state(self, card):
        """free, busy (another friend), owner (you're using it) or off."""
        if not card:
            return "off"
        t, up = self.model_seen
        if time.time() - t > 10:
            try:
                up = card["model"] in cards.connector("openai_api").models(card["url"], timeout=4)
            except CardError:
                up = False
            self.model_seen = (time.time(), up)
        if not up:
            return "off"
        if turns.owner_busy():
            return "owner"
        return "busy" if len(self.using) >= conf().get("slots", 1) else "free"

    def about(self, card):
        return {"ok": True, "name": S.host(), "state": self.state(card), "model": (card or {}).get("model", ""), "context": int((card or {}).get("context") or 0),
                "vision": bool((card or {}).get("vision")), "slots": conf().get("slots", 1)}

    def answer(self, friend, body):
        """Pass one request to the model. Raises Busy when it's not their turn."""
        card = shared_card()
        if not card:
            raise ModelOff("not sharing right now")
        with self.lock:  # one at a time through the check, so two friends can't take the same slot
            state = self.state(card)
            if state == "owner":
                raise Busy(f"{S.owner()} is using it")
            if state == "off":
                raise ModelOff("the model is off")
            if state == "busy" or friend in self.using:
                raise Busy("another job is using it")
            self.using[friend] = time.time()
        t = time.time()
        d = {}
        try:
            d = web.call(card["url"].rstrip("/") + "/chat/completions", {**body, "model": card["model"], "stream": False}, timeout=1800)
            return d
        finally:
            with self.lock:
                self.using.pop(friend, None)
            u = d.get("usage") or {}
            new = not os.path.exists(LOG)
            os.makedirs(S.DATA, exist_ok=True)
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(("time,friend,seconds,tokens_in,tokens_out\n" if new else "")
                        + f"{S.now_iso()},{friend},{time.time() - t:.0f},{int(u.get('prompt_tokens') or 0)},{int(u.get('completion_tokens') or 0)}\n")

    # -- the server --
    def start(self):
        door = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version, sys_version = "agents-door", ""
            timeout = 60  # a connection that sends nothing is dropped

            def log_message(self, *a):
                pass

            def reply(self, code, value):
                data = json.dumps(value).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)
                self.close_connection = True

            def friend(self):
                who = _who(self.headers.get("Authorization"))
                if not who:
                    time.sleep(1)  # makes guessing slow
                    self.reply(401, {"error": {"message": "unknown key"}})
                return who

            def do_GET(self):
                if self.friend():
                    if self.path == "/v1/node":
                        self.reply(200, door.about(shared_card()))
                    else:
                        self.reply(404, {"error": {"message": "nothing here"}})

            def do_POST(self):
                who = self.friend()
                if not who:
                    return
                if self.path != "/v1/chat/completions":
                    return self.reply(404, {"error": {"message": "nothing here"}})
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if not 0 < n <= MAX_BODY:
                        return self.reply(413, {"error": {"message": "the request is too big"}})
                    body = clean(json.loads(self.rfile.read(n)))
                except (ValueError, AttributeError, TypeError, OSError, RecursionError) as e:
                    return self.reply(400, {"error": {"message": f"bad request: {e}"}})
                try:
                    self.reply(200, door.answer(who, body))
                except Busy as e:
                    self.reply(503, {"error": {"message": str(e)}})
                except ModelOff as e:
                    self.reply(502, {"error": {"message": str(e)}})
                except CardError as e:
                    self.reply(400, {"error": {"message": str(e)[:300]}})
                except (OSError, socket.error):
                    pass  # the friend hung up

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, name="door", daemon=True).start()

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
