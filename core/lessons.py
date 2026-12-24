"""Team lessons: short notes the cards learn from, kept small so they cost almost nothing to carry.

A line in data/lessons/LESSONS.md:  - L7 [bob,shen] {coding} (seen 3x, last 2026-01-31) the lesson
[...] is who it's for (or "all"), {...} is the pack it belongs to ("any" = every kind of job).

Cards end a report with LESSON: lines. They land in inbox.md. A card with the "notes" role merges them now and then;
without one they're added as written. Repeats raise the counter, the list stays short, and old ones are archived.
"""
import json
import os
import re
import threading
import time

from . import settings as S

MAX_ACTIVE, STALE_DAYS = 40, 60
LINE = re.compile(r"^- (L\d+) \[([a-z0-9_,-]+)\] \{([a-z0-9_-]+)\} \(seen (\d+)x, last (\d{4}-\d\d-\d\d)\) (.+)$")
HEAD = "# Team lessons\n\nWhat the cards learned on earlier jobs. Retire one with: agents lesson fix L4 \"how\"\n\n"
_lock = threading.RLock()
_f = lambda n: os.path.join(S.LESSONS, n)
today = lambda: time.strftime("%Y-%m-%d")
clean = lambda t: " ".join(str(t).split())[:300]
name = lambda t, n=32: re.sub(r"[^a-z0-9_-]+", "-", str(t).lower()).strip("-")[:n]  # of a card or pack; those can have a _ in them


def load():
    out = []
    for line in S.read(_f("LESSONS.md")).splitlines():
        m = LINE.match(line.strip())
        if m:
            out.append({"id": m[1], "for": m[2].split(","), "pack": m[3], "seen": int(m[4]), "last": m[5], "text": m[6].strip()})
    return out


def _save(ls):
    S.write(_f("LESSONS.md"), HEAD + ("".join(
        f"- {l['id']} [{','.join(l['for'])}] {{{l['pack']}}} (seen {l['seen']}x, last {l['last']}) {l['text']}\n" for l in ls) or "(none yet)\n"))


def _next_id(ls):
    nums = [int(l["id"][1:]) for l in ls] + [int(n) for n in re.findall(r"(?m)^- L(\d+) ", S.read(_f("archive.md")))]
    return f"L{max(nums, default=0) + 1}"


def _archive(l, why):
    with open(_f("archive.md"), "a", encoding="utf-8") as f:
        f.write(f"- {l['id']} [{','.join(l['for'])}] {{{l['pack']}}} (seen {l['seen']}x) {l['text']}\n  retired {today()}: {why}\n")


def add(who, text, pack="any", job=""):
    """Drop a note in the inbox. Never raises: a note must not stop a job."""
    try:
        text = clean(text)
        if not text:
            return
        who, pack = name(who, 20) or "all", name(pack or "any") or "any"
        os.makedirs(S.LESSONS, exist_ok=True)
        with _lock:
            if any(l.split("\t")[1:] == [who, pack, job, text] for l in S.read(_f("inbox.md")).splitlines()):
                return
            for f in ("inbox.md", "history.md"):
                with open(_f(f), "a", encoding="utf-8") as h:
                    h.write("\t".join((S.now_iso(), who, pack, job.replace("\t", " "), text)) + "\n")
    except Exception:
        pass


def harvest(who, report, pack, job=""):
    """Collect the LESSON: lines of a report. LESSON(bob): is for bob. Returns how many."""
    found = re.findall(r"(?im)^[\s>*#-]*LESSON(?:\(([a-z0-9_-]+)\))?\s*:\s*(.+)$", report or "")
    for to, text in found:
        add(to or who, text, pack, job)
    return len(found)


def for_card(card, pack):
    ls = [l for l in load() if (card in l["for"] or "all" in l["for"]) and l["pack"] in (pack, "any")]
    ls.sort(key=lambda l: -l["seen"])
    return "\n".join(f"- {l['text']}" for l in ls)


def retire(lid, why):
    with _lock:
        ls = load()
        hit = [l for l in ls if l["id"].lower() == lid.lower()]
        if not hit:
            raise KeyError(lid)
        _archive(hit[0], why)
        _save([l for l in ls if l is not hit[0]])


def status():
    return len(load()), len([l for l in S.read(_f("inbox.md")).splitlines() if l.strip()])


def oldest_wait():
    """Seconds the oldest note has been waiting, or 0."""
    line = S.read(_f("inbox.md")).split("\n", 1)[0]
    try:
        import calendar
        return max(1, time.time() - calendar.timegm(time.strptime(line.split("\t", 1)[0], "%Y-%m-%dT%H:%M:%SZ")))
    except ValueError:
        return 0


ASK = """You keep a short list of lessons for a team of AI agents. A lesson is short, concrete and reusable: what to do or avoid next time.
Facts about one job are not lessons; drop them.

Current lessons (id, who it's for, kind of job, text):
{cur}

New notes (who, kind of job, text):
{new}

For each new note: it repeats a current lesson (bump it, maybe with sharper text), it's a new lesson (add it in one short sentence),
or it's not a lesson (leave it out). Merge notes that say the same thing. "for" is the agent the note came from, more agents only if
it clearly helps them too, or ["all"]. "pack" is the note's kind of job, or "any" if it helps on every kind.
Answer with JSON only:
{{"bump": [{{"id": "L3", "text": ""}}], "add": [{{"for": ["name"], "pack": "any", "text": "..."}}]}}"""


def tidy(ask=None):
    """Merge the inbox into the list. ask(prompt) is a model that sorts them; without one they're added as written."""
    lines = S.read(_f("inbox.md")).splitlines()
    notes = [l.split("\t", 4) for l in lines]
    notes = [n for n in notes if len(n) == 5]
    plan = None
    if notes and ask:
        try:
            cur = "\n".join(f"{l['id']} [{','.join(l['for'])}] {{{l['pack']}}} {l['text']}" for l in load()) or "(none)"
            ans = ask(ASK.format(cur=cur, new="\n".join(f"[{n[1]}] {{{n[2]}}} {n[4]}" for n in notes)))
            plan = json.loads(ans[ans.find("{"): ans.rfind("}") + 1])
            assert isinstance(plan, dict)
        except Exception:
            plan = None
    with _lock:
        ls = load()
        if plan is None:
            same = {(l["pack"], l["text"].lower()): l["id"] for l in ls}
            plan = {"bump": [{"id": same[(n[2], n[4].lower())]} for n in notes if (n[2], n[4].lower()) in same],
                    "add": [{"for": [n[1]], "pack": n[2], "text": n[4]} for n in notes if (n[2], n[4].lower()) not in same]}
        byid = {l["id"]: l for l in ls}
        for b in plan.get("bump") or []:
            l = byid.get(str(b.get("id") if isinstance(b, dict) else b).upper())
            if l:
                l["seen"] += 1
                l["last"] = today()
                if isinstance(b, dict) and clean(b.get("text") or ""):
                    l["text"] = clean(b["text"])
        for a in plan.get("add") or []:
            text = clean(a.get("text") or "") if isinstance(a, dict) else ""
            if text and not any(l["text"].lower() == text.lower() for l in ls):
                who = a.get("for") or ["all"]
                who = [name(w, 20) or "all" for w in ([who] if isinstance(who, str) else who)]
                ls.append({"id": _next_id(ls), "for": ["all"] if "all" in who else who, "pack": name(a.get("pack") or "any") or "any",
                           "seen": 1, "last": today(), "text": text})
        cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - STALE_DAYS * 86400))
        for l in [l for l in ls if l["last"] < cutoff]:
            _archive(l, f"not seen since {l['last']}")
            ls.remove(l)
        while len(ls) > MAX_ACTIVE:
            drop = min(ls, key=lambda l: (l["seen"], l["last"]))
            _archive(drop, f"the list is over {MAX_ACTIVE}")
            ls.remove(drop)
        rest = S.read(_f("inbox.md")).splitlines()[len(lines):]
        S.write(_f("inbox.md"), "".join(l + "\n" for l in rest))
        _save(ls)
    return f"{len(notes)} new notes, {len(ls)} lessons"
