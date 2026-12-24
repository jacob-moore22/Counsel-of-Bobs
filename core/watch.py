"""The watcher: runs in the background, answers messages, starts jobs, keeps an eye on friends' machines, and opens the
door for them if you share your model. It's the systemd user service that install.sh sets up.

Each chat has its own lane (thread), so a long answer in one never holds up the others.
"""
import os
import sys
import threading
import time

from . import board, cards, door, engine, lead, lessons, nodes, packet, sandbox, settings as S
from .errors import CardError, Quota

ALIVE = os.path.join(S.RUN, "watcher_alive")
CHECK = os.path.join(S.RUN, "sandbox_check.json")
PENDING = os.path.join(S.RUN, "pending.json")  # messages being answered right now, so a restart doesn't lose them
POLL_SEC = 2
NODES_SEC = 12  # how often friends' machines are asked how they are
_lanes = {}
_plock = threading.Lock()

CHAT = ("You are {name}, one of {who}'s AI helpers. {owner} is messaging you on the team's board. Answer in plain text, short and direct. "
        "You can't use tools or start work from this chat; if {owner} asks for work, say the lead sets up jobs.{about}")
GROUP = ("You are {name}, one of {who}'s AI helpers, in the team's shared chat.{about} Speak only if {owner} asked you something, by name or by asking everyone, "
         "or if you have a result, a problem or something new to report. Otherwise answer with just PASS. No greetings, no \"all good\". "
         "If you do speak: one to three plain sentences. You can't use tools or start work here.")


def is_pass(text):
    return (text or "").strip().strip(".*`\"'").upper() == "PASS"


def _pending(key, value=None):
    with _plock:
        d = S.read_json(PENDING, {}) or {}
        d.pop(key, None)
        if value:
            d[key] = value
        S.write_json(PENDING, d)


def _words(card, form):
    about = f" You run on {cards.label(card)}. Your part: {', '.join(card['roles'])}." + (f" {card['about']}" if card.get("about") else "")
    return form.format(name=card["name"].capitalize(), who=S.who(), owner=S.owner(), about=about)


def _ask(card, system, prompt):
    try:
        return cards.connector(card["harness"]).ask(card, system, prompt)
    except Quota as e:
        cards.rest(card["name"])
        return f"(I'm out of usage for now: {e})"
    except CardError as e:
        return f"(I couldn't answer: {e})"


def _status(card):
    d = board.status(card["name"])
    return f"Your status: {d.get('state', 'IDLE')}" + (f", {d['job']}" if d.get("job") else "") + (f": {d['note']}" if d.get("note") else "")


def _command(text, chat):
    """/jobs, /stop <job>, /help. Returns the answer, or None if it isn't one."""
    word, _, rest = text.strip().partition(" ")
    if word == "/jobs":
        js = engine.all_jobs()[-8:]
        return "\n".join(f"{j['id']}: {j['title']}, {j['state']}, {sum(s['state'] == 'DONE' for s in j['steps'])}/{len(j['steps'])} steps" + (f". {j['note']}" if j["note"] else "") for j in js) or "No jobs yet."
    if word == "/stop":
        active = engine.all_jobs(active=True)
        jid = rest.strip() or (active[0]["id"] if len(active) == 1 else "")
        if not jid:
            return "Which one? " + (", ".join(j["id"] for j in active) or "Nothing is running.")
        return f"Stopped {jid}." if engine.get(jid) and engine.stop(jid) else f"There's no job {jid}."
    if word == "/help":
        return "/jobs lists the jobs. /stop <job> stops one. Anything else goes to the card."
    return None


def answer_card(name, msgs, again=False):
    """One card answers its own chat. A card that's stuck takes the message as its answer and carries on."""
    card = cards.get(name)
    if not card:
        return
    text = board.as_text(msgs)
    quick = _command(text, name) if len(msgs) == 1 else None
    if quick is not None:
        return board.say(name, "Board", quick)
    stuck = engine.blocked_on(name)
    if stuck:
        title = engine.resume(stuck[0][0], text, stuck[0][1])
        if title:
            return board.say(name, card["name"].capitalize(), f"Thanks, carrying on with \"{title}\".")
    had_status, before = board.status(name), board.recent(name, 20, skip=msgs)
    if "lead" in card["roles"]:
        board.report(name, "RUNNING", job="", note="reading your message")
        try:
            out = lead.handle(card, text, name, before)
        except Quota as e:
            cards.rest(name)
            out = f"(I'm out of usage for now: {e})"
        except CardError as e:
            out = f"(I couldn't answer: {e})"
        if engine._busy(name):
            pass  # a step of a job is on this card; its own status stands
        else:
            board.report(name, "IDLE", job="", note="ready")
    else:
        background = packet.everyone(card)
        out = _ask(card, _words(card, CHAT), _status(card) + (f"\n\n{background}" if background else "")
                   + f"\n\n## The last messages in this chat\n{before or '(none)'}\n\nThe message to answer:\n{text}")
        if not had_status:
            board.report(name, "IDLE", note="ready")
    if not is_pass(out):
        board.say(name, card["name"].capitalize(), out)


def answer_everyone(msgs, again=False):
    """The shared chat: the others speak up first if they have something, then the lead. It never goes to friends' machines."""
    text = board.as_text(msgs)
    quick = _command(text, board.EVERYONE) if len(msgs) == 1 else None
    if quick is not None:
        return board.say(board.EVERYONE, "Board", quick)
    first = cards.lead()
    others = [c for c in cards.load_all() if c["name"] != cards.REMOTE and (not first or c["name"] != first["name"]) and not cards.out_of_usage(c["name"])]
    replies = {}
    before = board.everyone_recent(max_chars=packet.EVERYONE_CHAT_MAX_CHARS, skip=msgs)  # without the others' replies, which the lead gets separately

    def one(c):
        out = _ask(c, _words(c, GROUP), f"{_status(c)}\n\nThe last messages:\n{before or '(none)'}\n\nThe message to answer, or PASS:\n{text}")
        if not is_pass(out):
            replies[c["name"].capitalize()] = out
            board.say(board.EVERYONE, c["name"].capitalize(), out)

    ts = [threading.Thread(target=one, args=(c,), daemon=True) for c in others]
    for t in ts:
        t.start()
    for t in ts:
        t.join(300)
    if not first:
        if not replies:
            board.say(board.EVERYONE, "Board", "Nobody had anything to add. No card has the lead role, so jobs can't be started: agents set <card> roles=lead,worker")
        return
    try:
        out = lead.handle(first, text, board.EVERYONE, before, replies)
    except Quota as e:
        cards.rest(first["name"])
        out = f"(I'm out of usage for now: {e})"
    except CardError as e:
        out = f"(I couldn't answer: {e})"
    if not is_pass(out):
        board.say(board.EVERYONE, first["name"].capitalize(), out)


# ---- lanes ----

def lane_busy(name):
    return name in _lanes and _lanes[name].is_alive()


def start(name, fn, *args):
    def run():
        try:
            fn(*args)
        except Exception as e:  # one bad message must not stop the watcher
            if name.startswith("chat:"):
                board.say(name[5:], "Board", f"Something went wrong: {e.__class__.__name__}: {e}")
        finally:
            _pending(name)
    t = threading.Thread(target=run, name=name, daemon=True)
    _lanes[name] = t
    t.start()


def chat_lane(name, msgs=None):
    lane = "chat:" + name
    msgs = msgs or board.take(name)
    if msgs:
        _pending(lane, msgs)
        start(lane, answer_everyone if name == board.EVERYONE else answer_card, *([msgs] if name == board.EVERYONE else [name, msgs]))


def tidy():
    card = next(iter(cards.with_role("notes")), None)
    ask = None
    if card and card["name"] != cards.REMOTE and not cards.out_of_usage(card["name"]):
        ask = lambda p: cards.connector(card["harness"]).ask(card, "You sort short notes.", p)
    lessons.tidy(ask)


def far_lane():
    while True:
        try:
            if nodes.all_nodes():
                nodes.refresh()
        except Exception:
            pass
        time.sleep(NODES_SEC)


def code_state():
    out = {}
    for top in ("core", "harness"):
        for f in os.listdir(os.path.join(S.CODE, top)):
            if f.endswith(".py"):
                out[f"{top}/{f}"] = os.path.getmtime(os.path.join(S.CODE, top, f))
    return out


def code_ok():
    try:
        for f in code_state():
            compile(S.read(os.path.join(S.CODE, f)), f, "exec")
        return True
    except (SyntaxError, ValueError, OSError):
        return False


def main(once=False):
    for d in (S.STATUS, S.INBOX, S.CHAT, S.JOBS, S.PROJECTS, S.LESSONS, S.RUN, S.CARDS):
        os.makedirs(d, exist_ok=True)
    S.load()
    S.write_json(CHECK, sandbox.selftest())
    for c in cards.load_all():  # nothing can be running yet
        if board.status(c["name"]).get("state") == "RUNNING":
            board.report(c["name"], "IDLE", job="", note="ready")
    left = S.read_json(PENDING, {}) or {}
    S.write_json(PENDING, {})
    for lane, msgs in left.items():  # messages a restart cut off
        chat_lane(lane.partition(":")[2], [tuple(m) for m in msgs])
    threading.Thread(target=engine.finish_untold, daemon=True).start()
    threading.Thread(target=far_lane, daemon=True).start()
    the_door, door_err = None, ""
    started = code_state()
    while True:
        S.write(ALIVE, str(time.time()))
        names = [c["name"] for c in cards.load_all()]
        for name in names + [board.EVERYONE]:
            if board.waiting(name) and not lane_busy("chat:" + name):
                # A card on an API works through its messages itself between moves; the others get them when the step is done.
                if name != board.EVERYONE and engine._busy(name) and not engine.blocked_on(name) and "lead" not in cards.get(name)["roles"] and name != cards.REMOTE:
                    continue
                chat_lane(name)
        engine.tick()
        if not lane_busy("notes") and (lessons.status()[1] >= 3 or lessons.oldest_wait() > 900):
            start("notes", tidy)
        want = door.on() and door.shared_card() is not None
        if want and not the_door:
            try:
                the_door = door.Door()
                the_door.start()
                door_err = ""
            except OSError as e:
                the_door, door_err = None, f"port {door.conf().get('port', door.PORT)}: {e.strerror}"
        elif the_door and not want:
            the_door.stop()
            the_door = None
        S.write_json(os.path.join(S.RUN, "door.json"), {"open": bool(the_door), "using": sorted(the_door.using) if the_door else [], "error": door_err})
        idle = not any(t.is_alive() for t in list(_lanes.values())) and not engine._lanes and not (the_door and the_door.using)
        if idle and code_state() != started and code_ok():  # updated (git pull): restart into the new version
            time.sleep(1)
            if the_door:
                the_door.stop()
            os.execv(sys.executable, [sys.executable, os.path.join(S.CODE, "agents.py"), "watch"])
        if once and idle and not engine.all_jobs(active=True):
            return
        time.sleep(POLL_SEC)
