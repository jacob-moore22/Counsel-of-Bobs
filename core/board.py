"""The message board: status cards, inboxes and chats, all plain files in data/.

  status/<name>.txt   what a card is doing (key=value lines)
  inbox/<name>.txt    messages for a card, one per line: time, who sent it, text
  inbox/<name>.read   how many of them were picked up
  chat/<name>.md      the conversation as the dashboard shows it
  chat/archive/       chats you cleared

"everyone" is the shared chat. Anything can report here, card or not:  agents report <name> RUNNING --note "..."
"""
import os
import re
import threading
import time

from . import settings as S

EVERYONE = "everyone"
STATES = ("RUNNING", "WAITING", "BLOCKED", "ERROR", "DONE", "IDLE")
KEYS = ("agent", "job", "state", "chunk", "chunks", "updated", "note", "log", "started", "eta")
LINE_SEP = "\u2028"  # stands for a line break inside a message, so each message stays on one line
NAME = re.compile(r"^[a-z][a-z0-9_-]{0,19}$")
_lock = threading.RLock()


def _path(folder, name, ext):
    if not NAME.match(name):
        raise ValueError(f"not a valid name: {name!r}")
    return os.path.join(folder, name + ext)


# ---- status ----

def status(name):
    d = {}
    for line in S.read(_path(S.STATUS, name, ".txt")).splitlines():
        k, sep, v = line.partition("=")
        if sep:
            d[k.strip()] = v
    return d


def report(name, state, job=None, chunk=None, chunks=None, note="", log=None, eta=None):
    """Say what a card is doing. `started` is remembered until the job name changes."""
    state = state.upper()
    if state not in STATES:
        raise ValueError("state must be one of " + ", ".join(STATES))
    with _lock:
        old = status(name)
        same = job is None or job == old.get("job")
        keep = lambda k: old.get(k, "") if same else ""
        job = old.get("job", "") if job is None else job
        d = {"agent": name, "job": job, "state": state,
             "chunk": str(chunk) if chunk is not None else keep("chunk"),
             "chunks": str(chunks) if chunks is not None else keep("chunks"),
             "updated": S.now_iso(), "note": " ".join(str(note or "").split())[:240],
             "log": log if log is not None else keep("log"),
             "started": keep("started") or (S.now_iso() if job else ""),
             "eta": S.now_iso(time.time() + float(eta) * 60) if eta is not None else keep("eta")}
        if state in ("DONE", "IDLE"):
            d["eta"] = ""
        S.write(_path(S.STATUS, name, ".txt"), "".join(f"{k}={str(d[k]).replace(chr(10), ' ')}\n" for k in KEYS))
        if state != old.get("state") or d["job"] != old.get("job"):
            with open(_path(S.STATUS, name, ".log"), "a", encoding="utf-8") as f:
                f.write(f"{d['updated']} {state}{' ' + d['job'] if d['job'] else ''}: {d['note']}\n")
    return d


def forget(name):
    """Take a card's status off the board (its chat and history stay on disk)."""
    try:
        os.remove(_path(S.STATUS, name, ".txt"))
    except OSError:
        pass


# ---- messages ----

def _messages(name):
    data = S.read(_path(S.INBOX, name, ".txt"))
    out = []
    for line in data.split("\n")[:-1]:  # the last line may still be half written
        parts = line.split("\t", 2)
        if len(parts) == 3:
            out.append((parts[0], parts[1], parts[2].replace(LINE_SEP, "\n")))
    return out


def _read_count(name):
    try:
        return int(S.read(_path(S.INBOX, name, ".read")).strip() or 0)
    except ValueError:
        return 0


def send(name, text, sender="You"):
    """Put a message in a card's inbox (or everyone's) and show it in the chat right away."""
    text = "\n".join(l for l in (" ".join(l.split()) for l in str(text).splitlines()) if l)
    sender = " ".join(re.sub(r"[^\w .-]", " ", str(sender)).split())[:24] or "You"
    if not text:
        return
    path = _path(S.INBOX, name, ".txt")
    os.makedirs(S.INBOX, exist_ok=True)
    with _lock, open(path, "a", encoding="utf-8") as f:
        f.write(f"{S.now_iso()}\t{sender}\t{text.replace(chr(10), LINE_SEP)}\n")
    say(name, sender, text)


def waiting(name):
    """Messages nobody has picked up yet, as (sender, text), without picking them up."""
    return [(who, text) for _, who, text in _messages(name)[_read_count(name):]]


def take(name):
    """Pick up the new messages, oldest first, as (sender, text)."""
    with _lock:
        msgs = _messages(name)
        new = msgs[_read_count(name):]
        if new:
            S.write(_path(S.INBOX, name, ".read"), str(len(msgs)))
    return [(who, text) for _, who, text in new]


def as_text(msgs):
    """Messages for a prompt. The sender is named only when it isn't the owner typing."""
    return "\n\n".join(text if who == "You" else f"(from {who}) {text}" for who, text in msgs)


# ---- chat ----

def _said(who, text):
    """A message the way the chat file has it, after the time."""
    lines = [l.rstrip() for l in str(text).strip().splitlines()] or [""]
    # A line that starts like a timestamp would look like a new message, so it gets a space in front.
    lines = [lines[0]] + [(" " + l if re.match(r"\d{4}-\d\d-\d\dT", l) else l) for l in lines[1:]]
    return f"{who}: " + "\n".join(lines)


def say(name, who, text):
    os.makedirs(S.CHAT, exist_ok=True)
    path = _path(S.CHAT, name, ".md")
    with _lock, S.alone("chat"), open(path, "a", encoding="utf-8") as f:
        f.write(f"{S.now_iso()} {_said(who, text)}\n")


def _entries(name, skip=()):
    """The messages in a chat, oldest first, each whole with its time and sender. skip leaves out messages, as (sender, text)."""
    out = []
    for line in S.read(_path(S.CHAT, name, ".md")).splitlines():
        if out and not re.match(r"\d{4}-\d\d-\d\dT", line):
            out[-1] += "\n" + line
        else:
            out.append(line)
    for who, text in skip:
        said = _said(who, text)
        i = next((i for i in reversed(range(len(out))) if out[i].partition(" ")[2] == said), None)
        if i is not None:
            del out[i]
    return out


def recent(name, n=16, skip=()):
    return "\n".join("\n".join(_entries(name, skip)).splitlines()[-n:])


def everyone_recent(n=20, max_chars=2000, skip=()):
    """The last messages of the Everyone chat for a prompt, oldest first, never more than max_chars in all.
    Messages stay whole. One that doesn't fit is cut at the end, so its time and sender stay, and a first line says if older ones are missing."""
    older, cut = "(older messages omitted)", " [...cut]"
    msgs, out = _entries(EVERYONE, skip), []
    for m in reversed(msgs[-n:]):
        room = max_chars - sum(len(x) + 1 for x in out) - (len(older) + 1 if len(out) + 1 < len(msgs) else 0)
        if len(m) > room:
            if not out or room > 200:  # a shorter piece isn't worth it, unless it's all there is
                out.insert(0, m[:max(0, room - len(cut))] + cut)
            break
        out.insert(0, m)
    return "\n".join(([older] if len(out) < len(msgs) else []) + out)


def clear(name):
    """Move a chat to the archive and start it empty. Returns the archive file."""
    src, dst = _path(S.CHAT, name, ".md"), _path(os.path.join(S.CHAT, "archive"), name, ".md")
    with _lock, S.alone("chat"):
        text = S.read(src)
        if text.strip():
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "a", encoding="utf-8") as f:
                f.write(f"\n## Archived {S.now_iso()} (chat cleared)\n\n" + text)
            S.write(src, "")
    return dst
