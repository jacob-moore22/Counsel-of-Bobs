"""Friends' machines, all behind the one Remote card. This side sends prompts out and gets answers back.

  who's there      each machine is asked every few seconds: free, busy, used by its owner, or off
  who gets a job   the fastest free machine that fits: enough context, and image input if the job needs it
  staying put      a step stays on its machine, because moving means reading the whole conversation again
  moving           if the machine goes away or its owner needs it, the step carries on elsewhere from its saved history
"""
import base64
import json
import os
import threading
import time

from . import cards, settings as S, web
from .errors import CardError, ModelOff

STATE = os.path.join(S.RUN, "nodes.json")
_lock = threading.RLock()
_taken = {}  # machine -> the step that has it, in this process


def key_name(node):
    return "REMOTE_" + node.upper().replace("-", "_")


def all_nodes():
    c = cards.get(cards.REMOTE)
    return list((c or {}).get("nodes") or [])


def add(code, name=""):
    """Add a friend's machine from their invite. The Remote card appears with the first one."""
    try:
        head, _, data = code.strip().partition(".")
        d = json.loads(base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)))
        url, key = d["u"], d["k"]
        assert head == "agents1" and url.startswith(("http://", "https://")) and key
    except Exception:
        raise ValueError("that isn't a complete invite code. It starts with agents1.")
    name = S.slug(name or d.get("n") or "friend", 20)
    c = cards.get(cards.REMOTE) or {"name": cards.REMOTE, "harness": "remote", "roles": ["worker", "researcher"], "priority": 20, "nodes": []}
    c["nodes"] = [n for n in c["nodes"] if n["name"] != name] + [{"name": name, "url": url.rstrip("/"), "added": S.now_iso()}]
    S.set_key(key_name(name), key)
    cards.save(c)
    return name


def remove(name):
    c = cards.get(cards.REMOTE)
    if not c or name not in [n["name"] for n in c.get("nodes", [])]:
        raise ValueError(f"no machine called {name}")
    c["nodes"] = [n for n in c["nodes"] if n["name"] != name]
    S.set_key(key_name(name), "")
    if c["nodes"]:
        cards.save(c)
    else:
        cards.remove(cards.REMOTE)


def seen():
    """What was last heard from each machine, for the dashboard and for choosing."""
    return S.read_json(STATE, {}) or {}


def _note(name, **changes):
    with _lock:
        d = seen()
        d[name] = {**d.get(name, {}), **changes}
        S.write_json(STATE, d)


def probe(node):
    t = time.time()
    try:
        d = web.call(node["url"] + "/v1/node", key=S.get_key(key_name(node["name"])), timeout=6)
        _note(node["name"], state=str(d.get("state", "off")), model=str(d.get("model", ""))[:80], context=int(d.get("context") or 0),
              vision=bool(d.get("vision")), slots=int(d.get("slots") or 1), delay=round((time.time() - t) * 1000), at=time.time(), why="")
    except (CardError, ValueError, TypeError) as e:
        _note(node["name"], state="off", at=time.time(), why=str(e)[:160])
    return seen()[node["name"]]


def refresh():
    """Ask every machine at once."""
    ts = [threading.Thread(target=probe, args=(n,), daemon=True) for n in all_nodes()]
    for t in ts:
        t.start()
    for t in ts:
        t.join(8)
    names = {n["name"] for n in all_nodes()}
    with _lock:
        d = seen()
        if set(d) - names:
            S.write_json(STATE, {k: v for k, v in d.items() if k in names})


def fits(info, need):
    return info.get("context", 0) >= need.get("context", 0) and (info.get("vision") or not need.get("vision"))


def free(need=None, skip=()):
    """Machines that could take a step right now, fastest first. One that hasn't been timed yet goes before slow ones."""
    s = seen()
    out = [n for n in all_nodes() if n["name"] not in skip and n["name"] not in _taken
           and s.get(n["name"], {}).get("state") == "free" and time.time() - s[n["name"]].get("at", 0) < 90 and fits(s[n["name"]], need or {})]
    out.sort(key=lambda n: -(s[n["name"]].get("speed") or 30))
    return out


def could(need=None):
    """Machines that fit but may be busy or in use right now."""
    s = seen()
    return [n for n in all_nodes() if s.get(n["name"], {}).get("state") in ("free", "busy", "owner") and fits(s[n["name"]], need or {})]


def claim(step_id, need=None, prefer="", skip=()):
    """Reserve a machine for a step, the one it had before if that's free. None if there isn't one."""
    with _lock:
        ns = free(need, skip)
        ns.sort(key=lambda n: n["name"] != prefer)
        if ns:
            _taken[ns[0]["name"]] = step_id
            return ns[0]
    return None


def held():
    """How many machines are on a step right now."""
    with _lock:
        return sum(1 for v in _taken.values() if v != "chat")


def release(name):
    with _lock:
        _taken.pop(name, None)


def chat(node, messages, tools=None, max_tokens=6000, timeout=1800):
    """One answer from a friend's machine. Same shape as the local connector's."""
    body = {"messages": [{k: v for k, v in m.items() if k in ("role", "content", "tool_calls", "tool_call_id", "name")} for m in messages], "max_tokens": max_tokens}
    if tools:
        body["tools"] = tools
    t = time.time()
    try:
        d = web.call(node["url"] + "/v1/chat/completions", body, key=S.get_key(key_name(node["name"])), timeout=timeout)
    except ModelOff:
        _note(node["name"], state="off", at=time.time(), why="stopped answering")
        raise
    sec = time.time() - t
    try:
        choice = d["choices"][0]
        msg = choice["message"]
        assert isinstance(msg, dict)
    except (KeyError, IndexError, TypeError, AssertionError):
        raise CardError(f"{node['name']} sent an answer with no message in it")
    n = (d.get("usage") or {}).get("completion_tokens") or 0
    if n > 30:
        old = seen().get(node["name"], {}).get("speed")
        _note(node["name"], speed=round(n / sec if not old else old * .7 + n / sec * .3, 1))
    return {"message": msg, "usage": {**(d.get("usage") or {}), "cost": None}, "seconds": sec, "cut": choice.get("finish_reason") == "length"}
