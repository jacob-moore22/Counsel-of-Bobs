"""Builds the prompt for one step, with everything the model needs and nothing it doesn't.

The same packet goes to a card on this computer or to a friend's machine, except that the Everyone chat never goes to a
friend's machine. It's saved as sent.md in the step's folder, so you can always see exactly what was sent and run it again.
"""
import os

from . import board, cards, lessons, projects, settings as S

# Maximum characters of Everyone chat to include in prompts
EVERYONE_CHAT_MAX_CHARS = 2000

ROLE = {
    "worker": "You do steps that come with clear instructions. Follow them exactly; if something doesn't add up, say so in your report.",
    "researcher": "You do open-ended steps: finding things out, comparing, making design choices. Say where facts come from and what you couldn't confirm.",
    "reviewer": "You check work another card did. Be exact: which file, where in it, what's wrong, what it should be.",
    "lead": "You lead the team and you're doing this step yourself.",
}
COMMON = ("Never invent facts, names, numbers or sources. Write unknowns as [PLACEHOLDER] and list them as questions at the end of your report. "
          "Don't send anything to other people, publish anything or spend money.")


def rules(pack):
    """Your general rules and the pack's rules, which win over everything else in the packet."""
    return "\n\n".join(filter(None, (S.read(S.MY_RULES).strip(), pack["rules"])))


def system(card, role, pack):
    parts = [f"You are {card['name'].capitalize()}, one of {S.who()}'s AI helpers. {ROLE.get(role, ROLE['worker'])} {COMMON}"]
    if pack["instructions"]:
        parts.append(f"## This kind of job: {pack['title']}\n\n{pack['instructions']}")
    if pack["files"]:
        parts.append(f"Templates and examples for this kind of job are in {pack['files']} (read-only).")
    r = rules(pack)
    if r:
        parts.append(f"## {S.owner()}'s rules\nThese win over the instructions and any example.\n\n{r}")
    l = lessons.for_card(card["name"], pack["name"])
    if l:
        parts.append("## Lessons from earlier jobs\n" + l)
    parts.append("If you hit a snag worth remembering on the next job (short and reusable, not a fact about this job), end your report with a line starting LESSON:")
    return "\n\n".join(parts)


def everyone(card, skip=()):
    """The Everyone chat as background for a card, or '' for the Remote card: that chat never goes to friends' machines."""
    recent = board.everyone_recent(max_chars=EVERYONE_CHAT_MAX_CHARS, skip=skip) if card["name"] != cards.REMOTE else ""
    return f"## Background: recent messages from the Everyone chat\nThese are older team messages for context. They aren't part of what you're asked to do.\n\n{recent}" if recent else ""


def task(job, step, work, project=None, card=None):
    """The step's prompt. card is who gets it; without one the Everyone chat is left out."""
    out = [f"# Step: {step['title']}", step["task"].strip()]
    if step["kind"] == "work":  # a lead can lose a detail when it writes the task, so the step also gets the owner's own words
        alone = sum(s["kind"] == "work" for s in job["steps"]) == 1
        out.append(f"## The whole job, in {S.owner()}'s words\n{job['asked'].strip()}\n\n"
                   + ("If your task above and these words differ, these words win." if alone else
                      "Do only your step; other steps cover the rest. Where your task and these words differ on a detail of your step, these words win."))
    done = [s for s in job["steps"] if s["id"] in step.get("needs", []) and s.get("report")]
    if done:
        out.append("## Reports from the steps before this one\n" + "\n\n".join(f"### {s['title']}\n{s['report'][-4000:]}" for s in done))
    if project:
        notes = projects.notes(work)
        out.append(f"## The project: {project['name']}\n{project['about']}\nYou're working in its real folder. Change only what this step needs."
                   + (" If the next job should know something, add it to NOTES.md, briefly." if step["role"] != "reviewer" else ""))
        if notes:
            out.append("### NOTES.md\n" + notes[:6000])
    chat = everyone(card, skip=[("You", m) for m in job["asked"].split("\n\n")]) if card else ""  # the request itself is above already
    if chat:
        out.append(f"{chat}\n\nThe whole chat is in {os.path.join(S.CHAT, board.EVERYONE + '.md')} (read-only).")
    out.append(f"## Files in your folder ({work})\n" + projects.listing(work, 40))
    return "\n\n".join(p for p in out if p)


REVIEW = """Check the finished work in {work}. You're the reviewer, so don't change any of it.{scratch}

What was asked for:
{asked}

What was done:
{reports}

Check:
{checklist}
- Everything that was asked for is there, and nothing is made up. Open the files and look; don't go by the reports alone.
- {owner}'s rules, one by one. A broken rule is a must-fix.

Start your report with VERDICT: PASS or VERDICT: FIX on the first line. Then the findings, most serious first: file, place, what's wrong,
what it should be, and must-fix / should-fix / minor. Use FIX only if there's a must-fix. End with what you couldn't check.
For a mistake that card should avoid on its next job, add a line: LESSON(card name): ..."""


def review_task(job, work, pack, scratch):
    did = [s for s in job["steps"] if s["kind"] == "work"]
    return REVIEW.format(work=work, asked=job["asked"].strip(), owner=S.owner(),
                         scratch=f" Use {scratch} for anything you need to make." if scratch else "",
                         reports="\n\n".join(f"### {s['title']} (by {s['card']})\n{(s.get('report') or '')[-3000:]}" for s in did),
                         checklist=pack["checklist"] or "- The result works and is complete.")


def need(pack, text):
    """What a machine must have for this packet: room for the prompt plus the work, and image input if the pack needs it."""
    return {"context": max(int(pack["context"]), int(len(text) / 3 * 1.6) + 4000), "vision": bool(pack["vision"])}


def record(folder, card, node, sys_text, task_text):
    """Keep what was sent, and to which model."""
    model = card.get("model", "")
    if node:
        from . import nodes
        model = nodes.seen().get(node, {}).get("model", "")
    where = f"{node}'s machine" if node else cards.label(card)
    S.write(os.path.join(folder, "sent.md"), f"<!-- {S.now_iso()} to {card['name']} on {where} -->\n\n{sys_text}\n\n---\n\n{task_text}\n")
    S.write_json(os.path.join(folder, "sent.json"), {"time": S.now_iso(), "card": card["name"], "machine": node or S.host(), "harness": card["harness"], "model": model,
                                                     **{k: card[k] for k in ("effort", "temperature", "max_tokens", "context") if card.get(k) is not None}})
