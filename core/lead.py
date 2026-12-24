"""The lead: whichever card has that role answers you and turns requests into jobs.

The lead only writes a plan. The engine checks it and runs it, so any model that can write a little JSON can lead,
and a lead can't do anything the engine doesn't allow.
"""
import json
import re

from . import board, cards, engine, lessons, nodes, packet, packs, projects, settings as S

HOW = """You are {name}, the lead of {who}'s AI team. You answer {owner} on the team's message board and turn requests into jobs.

Decide first: is {owner} talking, or asking for work?

TALKING (a question about you, the team, how a job is going, or something you simply know): answer in plain text, short and direct. No JSON.
  Message: who are you?
  Answer: I'm {name}. I plan jobs for the team and tell you how they went. What do you need?

WORK (a file has to be made or changed, or something has to be run, read or looked up): answer with one JSON object and nothing else.
  Message: fix the spelling in ~/Documents/letter.txt
  Answer: {{"say": "I'll use the general pack.", "job": {{"title": "Fix the letter", "pack": "general", "project": "", "files": ["~/Documents/letter.txt"], "steps": [{{"id": "s1", "title": "Fix the spelling", "role": "worker", "task": "Fix the spelling mistakes in letter.txt, which is in your folder. Change nothing else. Save it under the same name and list every change in your report.", "needs": []}}]}}}}

"files" is only for files that already exist and that {owner} named; they're copied into the job's folder. Files the job will make don't go there.
You can't use tools here, so don't claim you looked at or did something.

Planning rules
- Say in "say" which pack you picked, so {owner} can correct you.
- The card doing a step sees only its task, the pack's instructions and rules, the files, and the reports of the steps in "needs". Write every task so it stands on its own: inputs, exact outputs and file names, and how to tell it's done.
- Use as few steps as the work needs. One step is fine. Don't add review steps; finished work is reviewed by itself.
- {seats} can work at the same time. When parts don't depend on each other (chapters, files, sections), make them separate steps with empty "needs", each with its own output files, and a last step that needs them all to put them together.
- Roles: worker = clear instructions, researcher = open-ended, lead = you do it yourself.
- Never invent facts for a task. If something is missing that you can't do without, ask {owner} instead of planning.

Other things you can answer with, also as one JSON object
{{"say": "...", "resume": {{"job": "job id", "text": "the answer a stuck step needs"}}}}
{{"say": "...", "stop": "job id"}}
{{"say": "...", "lesson": {{"for": ["card name or all"], "pack": "pack name or any", "text": "what to do next time"}}}}   when {owner} corrects something that should stick
"""


def seats():
    """How many steps can run at once, in words for the prompt."""
    own = [c for c in cards.load_all() if c["name"] != cards.REMOTE and set(c["roles"]) & {"worker", "researcher"}]
    n = sum(int(c.get("parallel") or 1) for c in own)
    far = len(nodes.could())
    return f"{max(1, n)} step{'s' if n > 1 else ''}" + (f", plus {far} on friends' machines for packs that aren't private," if far else "")


def situation():
    """What the lead can work with right now."""
    out = ["The team:"]
    for c in cards.load_all():
        d = board.status(c["name"])
        rest = cards.out_of_usage(c["name"])
        out.append(f"- {c['name']}: {', '.join(c['roles'])}; {cards.label(c)}; {'out of usage for about ' + str(rest) + ' min' if rest else d.get('state', 'IDLE')}"
                   + (f"; {c['about']}" if c.get("about") else ""))
    out.append("\nPacks:")
    for n in packs.names():
        p = packs.get(n)
        out.append(f"- {n}: {p['description']}" + (" (own machines only)" if p["private"] else ""))
    ps = [projects.get(n) for n in projects.names()]
    ps = [p for p in ps if p]
    if ps:
        out.append("\nProjects:")
        for p in ps:
            out.append(f"- {p['name']}: {p['about'] or 'no description'}" + (" (own machines only)" if p["private"] else "") + "\n  " + projects.listing(p["folder"], 12).replace("\n", "\n  "))
    js = engine.all_jobs(active=True)
    if js:
        out.append("\nJobs under way:")
        for j in js:
            out.append(f"- {j['id']} ({j['title']}): {j['state']}. " + "; ".join(f"{s['title']}: {s['state']}{' by ' + s['card'] if s['card'] else ''}" for s in j["steps"])
                       + (f". Note: {j['note']}" if j["note"] else ""))
    done = [j for j in engine.all_jobs() if j["state"] == "DONE"][-4:]
    if done:
        out.append("\nFinished lately: " + "; ".join(f"{j['title']} ({j['id']}, files in {engine.work_folder(j)})" for j in done))
    return "\n".join(out)


def parse(text):
    """The lead's answer as (what to say, the JSON object or None)."""
    text = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    for raw in ([m[1]] if m else []) + ([text[text.find("{"): text.rfind("}") + 1]] if "{" in text and "}" in text else []):
        try:
            d = json.loads(raw, strict=False)  # line breaks inside texts are fine
        except ValueError:
            continue
        if isinstance(d, dict) and {"job", "resume", "stop", "lesson", "say"} & set(d):
            around = text.replace(raw, "").replace("```json", "").replace("```", "").strip()
            return str(d.get("say") or around or "").strip(), d
    return text, None


def looks_like_plan(text):
    return bool(re.search(r'"(job|steps|resume|stop)"\s*:', text or ""))


def act(d, asked, chat):
    """Do what the lead's JSON says. Returns lines to add to the reply. Raises ValueError with what's wrong."""
    out = []
    if d.get("lesson"):
        l = d["lesson"] if isinstance(d["lesson"], dict) else {"text": d["lesson"]}
        who = l.get("for") or ["all"]
        for w in [who] if isinstance(who, str) else who:
            lessons.add(w, l.get("text", ""), l.get("pack") or "any")
        out.append("Noted for next time.")
    if d.get("stop"):
        jid = str(d["stop"])
        if not engine.get(jid):
            raise ValueError(f"there's no job {jid}")
        engine.stop(jid)
        out.append(f"Stopped {jid}.")
    if d.get("resume"):
        r = d["resume"] if isinstance(d["resume"], dict) else {}
        title = engine.resume(str(r.get("job") or ""), str(r.get("text") or asked))
        if title:
            out.append(f"Carrying on with: {title}.")
        elif not d.get("say"):
            raise ValueError(f"job {r.get('job')} has no stuck step")
    if d.get("job"):
        job = engine.create(d["job"], asked, chat)
        n = len(job["steps"])
        out.append(f"Started {job['id']}: {n} step{'s' if n > 1 else ''}, {job['pack']} pack" + (f", in the project {job['project']}" if job["project"] else "")
                   + (", on your own machines only." if engine.home_only(job) else ", friends' machines can help."))
    return out


def handle(card, asked, chat, before, replies=None):
    """Answer a message as the lead, starting whatever work it asks for. before is what was said in this chat until then.
    Returns the text to post, or 'PASS'."""
    ask = cards.connector(card["harness"]).ask
    system = HOW.format(name=card["name"].capitalize(), who=S.who(), owner=S.owner(), seats=seats())
    rules = S.read(S.MY_RULES).strip()
    learned = lessons.for_card(card["name"], "any")
    background = packet.everyone(card) if chat != board.EVERYONE else ""
    prompt = (situation() + (f"\n\n{S.owner()}'s rules:\n{rules}" if rules else "") + (f"\n\nLessons:\n{learned}" if learned else "")
              + (f"\n\n{background}" if background else "") + f"\n\n## The last messages in this chat\n{before or '(none)'}")
    if replies:
        prompt += "\n\nThe others already answered, so don't repeat them:\n" + "\n".join(f"{k}: {v}" for k, v in replies.items())
    if chat == board.EVERYONE:
        prompt += f"\n\nThis is the shared chat. If {S.owner()} didn't ask a question or for work and you have nothing to report, answer with just PASS."
    prompt += f"\n\nThe message to answer:\n{asked}"  # last, so nothing older reads as part of it
    text = ask(card, system, prompt)
    for attempt in (1, 2):
        say, d = parse(text)
        try:
            if d is None and looks_like_plan(text):
                raise ValueError("the JSON has a mistake in it")
            return "\n".join(filter(None, [say] + (act(d, asked, chat) if d else []))) or "Done."
        except ValueError as e:
            if attempt == 2:
                return f"I couldn't turn that into a job: {e}. Try saying it another way."
            text = ask(card, system, f"{prompt}\n\nYour last answer was:\n{text}\n\nIt couldn't be used: {e}. Send the corrected JSON object only.")
