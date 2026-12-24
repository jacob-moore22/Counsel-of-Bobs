"""Jobs: a plan with steps, handed out by role to whichever card is free.

data/jobs/<id>/
  job.json          the plan and how far it is
  work/             the job's files (a project job works in the project's folder instead)
  steps/<step>/     sent.md (the exact prompt), history.json, log.md, report.md

A step goes to the free card with its role and the lowest priority number. Steps that don't need each other run at the
same time, which is what makes several machines useful. Finished work goes to a reviewer that didn't do it, if there is one.
"""
import os
import re
import shutil
import threading
import time

from . import board, cards, lessons, nodes, packet, packs, projects, settings as S
from .errors import CardError, ModelOff, Busy, Quota, Result, Stopped
from .sandbox import Box

ACTIVE = ("RUNNING", "BLOCKED")
MAX_STEPS = 24
RETRY_SEC = 5   # before a step that didn't work out is tried again
REST_SEC = 120  # before a card whose model was off or busy gets the same step again
_lock = threading.RLock()
_lanes = {}    # "job/step" -> thread
_beats = {}    # card -> last time its status was refreshed
_events = {}   # job id -> Event that stops it


# ---- storage ----

def folder(jid):
    if not re.fullmatch(r"[a-z0-9-]{1,60}", jid):
        raise ValueError(f"not a job id: {jid}")
    return os.path.join(S.JOBS, jid)


def get(jid):
    try:
        return S.read_json(os.path.join(folder(jid), "job.json"))
    except ValueError:
        return None


def all_jobs(active=False):
    out = []
    try:
        ids = os.listdir(S.JOBS)
    except OSError:
        ids = []
    for i in ids:
        j = get(i) if re.fullmatch(r"[a-z0-9-]{1,60}", i) else None
        if j and (not active or j["state"] in ACTIVE):
            out.append(j)
    return sorted(out, key=lambda j: (j["created"], j.get("at", 0)))  # created is in whole seconds


def _save(job):
    S.write_json(os.path.join(folder(job["id"]), "job.json"), job)


def _edit(jid, fn):
    """Change a job under the lock, from what's on disk now. fn gets the job."""
    with _lock, S.alone("jobs"):
        job = get(jid)
        fn(job)
        _save(job)
        return job


def _set(jid, sid, **changes):
    return _edit(jid, lambda j: next(s for s in j["steps"] if s["id"] == sid).update(changes))


def _stuck(jid, why):
    """The job waits for the owner, unless it was stopped a moment ago."""
    _edit(jid, lambda j: j.update(state="BLOCKED", note=why) if j["state"] in ACTIVE else None)


def step_of(job, sid):
    return next(s for s in job["steps"] if s["id"] == sid)


def work_folder(job):
    p = projects.get(job["project"]) if job.get("project") else None
    return p["folder"] if p else os.path.join(folder(job["id"]), "work")


def home_only(job):
    """True if this job must stay on your own machines. Anything missing or unclear counts as yes."""
    pack = packs.get(job["pack"])
    if not pack or pack["private"]:
        return True
    if job.get("project"):
        p = projects.get(job["project"])
        return not p or p["private"]
    return False


# ---- starting a job ----

def _input_file(name):
    """A file the owner wants in a job, or '' if it doesn't exist. Only from the usual places, never hidden files."""
    home = os.path.realpath(os.path.expanduser("~"))
    p = os.path.realpath(os.path.expanduser(name))
    ok = [os.path.join(home, d) for d in ("Downloads", "Documents", "Desktop", "Pictures")] + [projects.get(n)["folder"] for n in projects.names() if projects.get(n)]
    top = next((d for d in ok if p.startswith(os.path.realpath(d) + "/")), None)
    if not top or any(part.startswith(".") for part in os.path.relpath(p, os.path.realpath(top)).split("/")):
        raise ValueError(f"{name}: jobs can take files from Downloads, Documents, Desktop, Pictures or a project")
    return p if os.path.isfile(p) else ""  # a lead sometimes lists files the job will make; those are left out


def plan_problems(plan):
    """What's wrong with a plan from the lead, as text, or ''. Fills in small gaps."""
    if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list) or not plan["steps"]:
        return "the job needs a list of steps"
    if len(plan["steps"]) > MAX_STEPS:
        return f"at most {MAX_STEPS} steps"
    ids = []
    for i, s in enumerate(plan["steps"]):
        if not isinstance(s, dict) or not str(s.get("task") or "").strip():
            return f"step {i + 1} has no task"
        s["id"] = S.slug(s.get("id") or f"s{i + 1}", 20)
        if s["id"] in ids:
            return f"two steps are called {s['id']}"
        ids.append(s["id"])
        s["title"] = " ".join(str(s.get("title") or s["task"]).split())[:80]
        s["role"] = s.get("role") if s.get("role") in cards.ROLES and s.get("role") != "notes" else "worker"
        needs = s.get("needs") or []
        s["needs"] = [S.slug(n, 20) for n in (needs if isinstance(needs, list) else [needs])]
    for s in plan["steps"]:
        if any(n not in ids or n == s["id"] for n in s["needs"]):
            return f"step {s['id']} needs a step that isn't in the plan"
    left, done = list(plan["steps"]), set()
    while left:  # every step must be reachable, so no circles
        ready = [s for s in left if set(s["needs"]) <= done]
        if not ready:
            return "some steps wait for each other in a circle"
        done |= {s["id"] for s in ready}
        left = [s for s in left if s not in ready]
    if not packs.get(plan.get("pack") or "general"):
        return f"there's no pack called {plan.get('pack')}. Packs: {', '.join(packs.names())}"
    if plan.get("project") and not projects.get(plan["project"]):
        return f"there's no project called {plan['project']}. Projects: {', '.join(projects.names()) or 'none'}"
    try:
        for f in plan.get("files") or []:
            _input_file(str(f))
    except ValueError as e:
        return str(e)
    return ""


def create(plan, asked, chat="everyone"):
    """Start a job from a checked plan. Returns the job."""
    bad = plan_problems(plan)
    if bad:
        raise ValueError(bad)
    title = " ".join(str(plan.get("title") or plan["steps"][0]["title"]).split())[:80]
    with _lock:
        base, n = f"{time.strftime('%m%d')}-{S.slug(title, 30)}", 1
        jid = base
        while os.path.exists(folder(jid)):
            n += 1
            jid = f"{base}-{n}"
        job = {"id": jid, "title": title, "pack": plan.get("pack") or "general", "project": plan.get("project") or "", "asked": asked, "chat": chat,
               "state": "RUNNING", "created": S.now_iso(), "at": time.time(), "ended": "", "note": "", "fixes": 0,
               "steps": [{"id": s["id"], "title": s["title"], "role": s["role"], "task": s["task"], "needs": s["needs"], "kind": "work",
                          "state": "TODO", "card": "", "node": "", "tries": 0, "avoid": [], "report": ""} for s in plan["steps"]]}
        os.makedirs(os.path.join(folder(jid), "work"))
        for p in filter(None, (_input_file(str(f)) for f in plan.get("files") or [])):
            dst = os.path.join(work_folder(job) if job["project"] else os.path.join(folder(jid), "work"), os.path.basename(p))
            if os.path.lexists(dst) and os.path.realpath(dst) != p:
                raise ValueError(f"the project already has a {os.path.basename(p)}; rename one of them first")
            if os.path.realpath(dst) != p:
                shutil.copy2(p, dst)
        _save(job)
    return job


# ---- one step, as a connector sees it ----

class StepRun:
    """What a connector gets: the prompt, the folders, and ways to report, read messages and stop."""

    def __init__(self, job, step, card):
        self.job, self.card = job, card
        self.id = f"{job['id']}/{step['id']}"
        self.sid, self.title = step["id"], step["title"]
        self.folder = os.path.join(folder(job["id"]), "steps", step["id"])
        os.makedirs(self.folder, exist_ok=True)
        self.pack = packs.get(job["pack"])
        self.work = work_folder(job)
        self.node = step.get("node", "")
        self.answer, self.answer_no = step.get("answer", ""), step.get("answers", 0)
        self.again = os.path.exists(os.path.join(self.folder, "sent.md"))
        self.frozen = step["kind"] == "review"  # a reviewer can look at the work but not change it
        self.end = time.time() + float(S.load()["max_step_minutes"]) * 60
        self.remote = card["name"] == cards.REMOTE
        self.check_private()
        scratch = os.path.join(self.folder, "scratch") if self.frozen else ""
        read = [self.pack["files"]] + ([] if self.remote else [os.path.join(S.CHAT, board.EVERYONE + ".md")])
        self.box = Box(card["name"], self.work, os.path.join(folder(job["id"]), "tmp"), read=read, write=[scratch] if scratch else [],
                       remote=self.remote, network=self.pack["network"], frozen=self.frozen)
        self.system = packet.system(card, step["role"], self.pack)
        text = packet.review_task(job, self.work, self.pack, scratch) if self.frozen else step["task"]
        self.task = packet.task(job, {**step, "task": text}, self.work, projects.get(job["project"]) if job.get("project") else None, card)
        self.need = packet.need(self.pack, self.system + self.task)
        packet.record(self.folder, card, self.node, self.system, self.task)

    def note(self, text):
        self._note = text
        steps = self.job["steps"]
        where = f"{self.node}: " if self.node else ""
        board.report(self.card["name"], "RUNNING", job=self.job["title"], chunk=[s["id"] for s in steps].index(self.sid) + 1, chunks=len(steps),
                     note=f"{where}{self.title} · {text}", log=os.path.join(self.folder, "log.md"))
        _beats[self.card["name"]] = time.time()

    def beat(self):
        if time.time() - _beats.get(self.card["name"], 0) > 30:
            self.note(getattr(self, "_note", "working"))

    def log(self, text):
        with open(os.path.join(self.folder, "log.md"), "a", encoding="utf-8") as f:
            f.write(text + "\n")

    def on_node(self, name):
        self.node = name
        _set(self.job["id"], self.sid, node=name)
        packet.record(self.folder, self.card, name, self.system, self.task)

    def inbox(self):
        if self.remote or "lead" in self.card["roles"]:
            return []  # those chats aren't tied to one step
        msgs = board.take(self.card["name"])
        return [board.as_text(msgs)] if msgs else []

    def seconds_left(self):
        return self.end - time.time()

    def check_private(self):
        """The last lock before anything leaves: checked at the start and before every answer, so marking a pack private
        in the middle of a job works at once."""
        if self.remote and home_only(self.job):
            raise CardError("this job is for your own machines only")

    def check_stop(self):
        self.check_private()
        ev = _events.get(self.job["id"])
        if ev and ev.is_set() or (get(self.job["id"]) or {}).get("state") == "STOPPED":  # `agents stop` runs in another process
            raise Stopped("stopped")

    def count(self, usage):
        """Add up tokens and cost for the job's record."""
        f = os.path.join(self.folder, "usage.json")
        d = S.read_json(f, {}) or {}
        for k in ("prompt_tokens", "completion_tokens", "cost"):
            if usage.get(k):
                d[k] = round(d.get(k, 0) + float(usage[k]), 6)
        if d:
            S.write_json(f, d)


# ---- choosing a card ----

def _busy(name):
    """How many steps a card is on right now."""
    return sum(1 for t in list(_lanes.values()) if t.is_alive() and t.card == name)  # a copy: tick() changes it meanwhile


def _room(card, need):
    if card["name"] == cards.REMOTE:  # steps that were just handed over but haven't picked their machine yet count too
        return len(nodes.free(need)) - max(0, _busy(cards.REMOTE) - nodes.held())
    return int(card.get("parallel") or 1) - _busy(card["name"])


def candidates(job, step):
    """Cards that may take this step, best first: right role, allowed, not resting. A missing role is filled by whoever there is."""
    skip = {n for n, t in (step.get("resting") or {}).items() if t > time.time()} | set(step.get("avoid", []))
    everyone = [c for c in cards.load_all() if not cards.out_of_usage(c["name"]) and c["name"] not in skip]
    if home_only(job) or step.get("answer") and step["card"] != cards.REMOTE:  # an answer from a local card's chat stays home too
        everyone = [c for c in everyone if c["name"] != cards.REMOTE]
    if step["kind"] == "review":
        did = {s["card"] for s in job["steps"] if s["kind"] == "work"}
        pool = [c for c in everyone if c["name"] not in did]
        got = [c for c in pool if "reviewer" in c["roles"]] or [c for c in pool if "lead" in c["roles"]]
    else:
        got = [c for c in everyone if step["role"] in c["roles"]] or [c for c in everyone if "worker" in c["roles"]] \
            or [c for c in everyone if "lead" in c["roles"]] or everyone
    return sorted(got, key=lambda c: (c["priority"], c["name"]))


def pick(job, step):
    """The card for a step right now, or None to wait. Goes down the list by priority to the first one with room."""
    text = packs.get(job["pack"])
    need = {"context": int(text["context"]) if text else 0, "vision": bool(text and text["vision"])}
    return next((c for c in candidates(job, step) if _room(c, need) > 0), None)


# ---- running ----

def tick():
    """Start every step that's ready and has a card. Called every few seconds by the watcher."""
    with _lock:
        in_use = {}  # project -> the oldest active job in it; the others wait for that one
        for job in all_jobs(active=True):
            if job["project"] and in_use.setdefault(job["project"], job["id"]) != job["id"]:
                why = f"waiting for the job before it in this project: {in_use[job['project']]}"
                if job["note"] != why:
                    _edit(job["id"], lambda j: j.update(note=why))
                continue
            done = {s["id"] for s in job["steps"] if s["state"] == "DONE"}
            for step in job["steps"]:
                key = f"{job['id']}/{step['id']}"
                if key in _lanes and _lanes[key].is_alive():
                    continue
                if step["state"] == "RUNNING":  # nobody is on it: the watcher restarted
                    _set(job["id"], step["id"], state="TODO")
                    step["state"] = "TODO"
                if step["state"] != "TODO" or not set(step["needs"]) <= done or step.get("after", 0) > time.time():
                    continue
                card = pick(job, step)
                if not card:
                    _waiting(job, step)
                    continue
                _set(job["id"], step["id"], state="RUNNING", card=card["name"], wait="", node=step["node"] if card["name"] == cards.REMOTE else "")
                _edit(job["id"], lambda j: j.update(note=""))
                t = threading.Thread(target=_run, args=(job["id"], step["id"], card), name=key, daemon=True)
                t.card = card["name"]
                _lanes[key] = t
                t.start()
        for k in [k for k, t in _lanes.items() if not t.is_alive()]:
            del _lanes[k]


def _waiting(job, step):
    """Say why a step isn't starting, once, when it's something the owner can fix."""
    can = candidates(job, step)
    if not can and any(t > time.time() for t in (step.get("resting") or {}).values()):
        return  # it's tried again soon, and the note already says what went wrong
    if can:
        why = "waiting for a free card"
    elif not cards.load_all():
        why = "there are no cards yet. Press a on the dashboard to add one"
    else:
        rest = [f"{c['name']} (about {cards.out_of_usage(c['name'])} min)" for c in cards.load_all() if cards.out_of_usage(c["name"])]
        why = "waiting for usage to come back: " + ", ".join(rest) if rest else "no card can take it" + (". This job can't run on friends' machines" if home_only(job) else "")
    if step.get("wait") != why:
        _set(job["id"], step["id"], wait=why)
        _edit(job["id"], lambda j: j.update(note=f"{step['title']}: {why}"))


def _run(jid, sid, card):
    """One step on one card, start to finish, in its own thread."""
    job = get(jid)
    step = step_of(job, sid)
    _events.setdefault(jid, threading.Event())
    run = None
    try:
        run = StepRun(job, step, card)
        run.check_stop()
        run.note("starting")
        r = cards.connector(card["harness"]).work(card, run)
    except Stopped:
        r = Result("STOPPED", "stopped")
    except Quota as e:
        r = Result("QUOTA", str(e))
    except (ModelOff, Busy) as e:
        r = Result("LATER", str(e))
    except CardError as e:
        r = Result("ERROR", str(e))
    except Exception as e:  # a bug in a connector must not take the watcher down
        r = Result("ERROR", f"{e.__class__.__name__}: {e}")
    try:
        _ended(jid, sid, card, r, run)
    except Exception as e:
        _stuck(jid, f"{e.__class__.__name__}: {e}")
    finally:
        if _busy(card["name"]) <= 1:  # this thread still counts
            blocked = r.state == "BLOCKED"
            board.report(card["name"], "BLOCKED" if blocked else "ERROR" if r.state == "ERROR" else "IDLE", job=job["title"] if blocked else "",
                         note=(f"{step['title']}: {r.text}" if r.state in ("BLOCKED", "ERROR", "QUOTA") else f"finished {step['title']}" if r.state == "DONE" else "ready"))


def _ended(jid, sid, card, r, run):
    job = get(jid)
    step = step_of(job, sid)
    name = card["name"] + (f" ({run.node})" if run and run.node else "")
    if run:
        run.log(f"\n[{r.state}] {r.text[:300]}\n")
    if job["state"] == "STOPPED" or r.state == "STOPPED":
        _set(jid, sid, state="STOPPED")
        return
    if r.state == "DONE":
        S.write(os.path.join(folder(jid), "steps", sid, "report.md"), r.text + "\n")
        lessons.harvest(card["name"], r.text, job["pack"], job["title"])
        text = re.sub(r"(?im)^[\s>*#-]*LESSON(\([a-z0-9_-]+\))?\s*:.*$", "", r.text).strip()
        _set(jid, sid, state="DONE", report=text, answer="")
        _next(jid)
    elif r.state == "BLOCKED":
        _set(jid, sid, state="BLOCKED", report=r.text, answer="")
        _stuck(jid, f"{step['title']}: {r.text[:200]}")
        board.say(job["chat"], card["name"].capitalize(), f"I'm stuck on \"{step['title']}\" ({job['title']}). {re.sub(r'^[*# ]*BLOCKED:?[* ]*', '', r.text, flags=re.I)}\n"
                  f"Answer in {'my' if card['name'] != cards.REMOTE else 'the Remote'} chat and I'll carry on.")
    elif r.state == "QUOTA":
        cards.rest(card["name"])
        _set(jid, sid, state="TODO")
        board.say(job["chat"], "Board", f"{card['name'].capitalize()} is out of usage, so \"{step['title']}\" goes to the next card with that role. I'll try {card['name'].capitalize()} again in an hour.")
    elif r.state == "LATER":
        # Give the other cards with this role a go; this one is asked again in two minutes.
        _set(jid, sid, state="TODO", after=time.time() + RETRY_SEC, wait="", resting={**(step.get("resting") or {}), card["name"]: time.time() + REST_SEC})
        _edit(jid, lambda j: j.update(note=f"{step['title']}: {r.text[:200]}"))
    else:  # ERROR: one more try, on another card if there is one
        tries = step["tries"] + 1
        others = [c for c in candidates(job, step) if c["name"] != card["name"]]
        if tries < 3 and (others or tries < 2):
            _set(jid, sid, state="TODO", tries=tries, avoid=step.get("avoid", []) + ([card["name"]] if others else []), after=time.time() + RETRY_SEC)
        else:
            _set(jid, sid, state="BLOCKED", tries=0, avoid=[], report=r.text)
            _stuck(jid, f"{step['title']}: {r.text[:200]}")
            board.say(job["chat"], "Board", f"\"{step['title']}\" ({job['title']}) failed on {name}: {r.text[:300]}\nFix it and send {card['name'].capitalize()} a message to try again, or send /stop {jid}.")


def resume(jid, text="", sid=""):
    """Answer a stuck step so it carries on. Returns the step's title, or ''."""
    out = []

    def fix(j):
        if j["state"] not in ACTIVE:
            return
        for s in j["steps"]:
            if s["state"] == "BLOCKED" and (not sid or s["id"] == sid):
                s.update(state="TODO", answer=text, answers=s.get("answers", 0) + 1, after=0, wait="", avoid=[])
                out.append(s["title"])
        if out and not any(s["state"] == "BLOCKED" for s in j["steps"]):
            j.update(state="RUNNING", note="")
    if get(jid):
        _edit(jid, fix)
    return ", ".join(out)


def blocked_on(card_name):
    """(job id, step id) of the steps a card is stuck on."""
    return [(j["id"], s["id"]) for j in all_jobs(active=True) for s in j["steps"] if s["state"] == "BLOCKED" and s["card"] == card_name]


def stop(jid):
    if not get(jid):
        return False
    _events.setdefault(jid, threading.Event()).set()
    _edit(jid, lambda j: j.update(state="STOPPED", ended=S.now_iso(), note="stopped by you") if j["state"] in ACTIVE else None)
    for s in get(jid)["steps"]:
        if s["state"] == "BLOCKED":
            board.report(s["card"], "IDLE", job="", note="ready")
    return True


# ---- review and finish ----

def _verdict(text):
    m = re.search(r"VERDICT\W*(PASS|FIX)", text or "", re.I)
    return m[1].upper() if m else ""


def _new_step(j, sid, title, role, task, kind):
    while any(s["id"] == sid for s in j["steps"]):  # the lead can have a step called review1 or fix1 too
        sid += "-b"
    j["steps"].append({"id": sid, "title": title, "role": role, "task": task, "needs": [], "kind": kind, "state": "TODO", "card": "", "node": "",
                       "tries": 0, "avoid": [], "report": ""})


def _next(jid):
    """After a step is done: review, fix, or finish, once nothing is left to do."""
    with _lock:
        job = get(jid)
        if job["state"] not in ACTIVE or any(s["state"] != "DONE" for s in job["steps"]):
            return
        pack = packs.get(job["pack"]) or {"review": True}
        reviews = [s for s in job["steps"] if s["kind"] == "review"]
        last = job["steps"][-1]
        if last["kind"] == "review" and _verdict(last["report"]) == "FIX" and job["fixes"] < 1:
            def fix(j):
                j["fixes"] += 1
                _new_step(j, f"fix{j['fixes']}", "Fix what the review found", next(s["role"] for s in reversed(j["steps"]) if s["kind"] == "work"),
                          f"The reviewer checked the finished work and found problems. Fix every must-fix and should-fix item, and change nothing else.\n\n{last['report']}", "work")
            _edit(jid, fix)
            return
        if pack["review"] and last["kind"] == "work" and len(reviews) < 2:
            probe = {"kind": "review", "role": "reviewer", "avoid": []}
            if candidates(job, probe):
                _edit(jid, lambda j: _new_step(j, f"review{len(reviews) + 1}", "Review", "reviewer", "", "review"))
                return
        _edit(jid, lambda j: j.update(state="DONE", ended=S.now_iso(), note="", told=False))
    threading.Thread(target=_finish, args=(jid,), daemon=True).start()


def checked_by(job):
    """One line on who checked the work. Says so plainly when nobody did."""
    r = [s for s in job["steps"] if s["kind"] == "review"]
    if not r:
        return "Nobody else checked this work: no other card could review it."
    who, v = r[-1]["card"].capitalize(), _verdict(r[-1]["report"])
    return {"PASS": f"{who} checked it: PASS" + (" after one round of fixes." if job["fixes"] else "."),
            "FIX": f"{who} checked it and still has open points. See the review below."}.get(v, f"{who} looked at it but gave no clear verdict.")


def spent(job):
    total = 0.0
    for s in job["steps"]:
        total += float((S.read_json(os.path.join(folder(job["id"]), "steps", s["id"], "usage.json"), {}) or {}).get("cost") or 0)
    return total


def finish_untold():
    """After a restart: report jobs that were done but never announced."""
    for j in all_jobs():
        if j["state"] == "DONE" and j.get("told") is False:
            _finish(j["id"])


def _finish(jid):
    """Tell the owner. With several steps the lead sums them up; one step speaks for itself."""
    job = get(jid)
    work = [s for s in job["steps"] if s["kind"] == "work"]
    review = next((s["report"] for s in reversed(job["steps"]) if s["kind"] == "review"), "")
    lead, text, who = cards.lead(), "", "Board"
    if lead and len(work) > 1 and not cards.out_of_usage(lead["name"]):
        reports = "\n\n".join(f"### {s['title']} ({s['card']})\n{s['report'][-3000:]}" for s in job["steps"])
        try:
            text = cards.connector(lead["harness"]).ask(
                lead, f"You are {lead['name'].capitalize()}, the lead of {S.who()}'s AI team.",
                f"The job \"{job['title']}\" is finished. {S.owner()} asked:\n{job['asked']}\n\nReports:\n\n{reports}\n\n"
                f"Tell {S.owner()} how it came out in a few plain sentences: the result first, then anything open or worth a look. Don't claim checks nobody did.")
            who = lead["name"].capitalize()
        except Exception:
            text = ""
    if not text:
        text = work[-1]["report"][-1800:]
        who = work[-1]["card"].capitalize()
    left = "" if _verdict(review) != "FIX" else "\nOpen points from the review:\n" + review[:1200]
    cost = spent(job)
    board.say(job["chat"], who, f"{job['title']}: done.\n{text}\n{checked_by(job)}{left}\nFiles: {work_folder(job)}" + (f"\nCost: ${cost:.3f}" if cost >= .001 else ""))
    _edit(jid, lambda j: j.update(told=True))
