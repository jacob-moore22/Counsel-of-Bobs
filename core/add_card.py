"""Adding a card, step by step. Used by  agents add  and by the a key on the dashboard."""
import sys

from . import board, cards, settings as S
from .errors import CardError

PRESETS = {"openrouter.ai": {"key_name": "OPENROUTER_API_KEY", "extra": {"provider": {"data_collection": "deny"}, "usage": {"include": True}}}}


class Cancel(Exception):
    pass


def ask(question, default="", check=None):
    while True:
        try:
            a = input(f"{question}" + (f" [{default}]" if default != "" else "") + ": ").strip() or str(default)
        except (EOFError, KeyboardInterrupt):
            raise Cancel
        why = check(a) if check else ""
        if not why:
            return a
        print("  " + why)


def choose(question, options, default=1):
    """Pick from a list by number. Returns the index."""
    print(question)
    for i, o in enumerate(options, 1):
        print(f"  {i}. {o}")
    a = ask("Number", default, lambda x: "" if x.isdigit() and 1 <= int(x) <= len(options) else f"type a number from 1 to {len(options)}")
    return int(a) - 1


def yes(question, default=True):
    return ask(question + (" (Y/n)" if default else " (y/N)"), "").lower()[:1] in (("y", "") if default else ("y",))


def _api(card):
    """Server, key, model and what the model can do."""
    import getpass
    api = cards.connector("openai_api")
    up = []
    for name, url in api.SERVERS:
        note = ""
        if url.startswith("http://127."):
            try:
                n = len(api.models(url, timeout=2))
                note = f"  (running, {n} model{'' if n == 1 else 's'})"
            except CardError:
                note = "  (not running)"
        up.append(f"{name}{'  ' + url if url else ''}{note}")
    running = next((i for i, t in enumerate(up, 1) if "(running" in t), 1)
    i = choose("Where does the model run?", up, running)
    card["url"] = api.SERVERS[i][1] or ask("Address, ending in /v1", check=lambda u: "" if u.startswith(("http://", "https://")) else "it starts with http:// or https://").rstrip("/")
    site = api.server_name(card)
    card.update({k: v for k, v in PRESETS.get(site, {}).items()})
    if site and cards.why_not_shareable({**card, "harness": "openai_api", "key_name": ""}) and not card.get("key_name"):
        card["key_name"] = ask("Name for its key, or empty if it needs none", "").upper()
    if not card.get("key_name"):
        card.pop("key_name", None)
    elif not S.get_key(card["key_name"]):
        key = getpass.getpass(f"Paste the key (it isn't shown, and it's saved in {S.KEYS_FILE}, not in this folder): ").strip()
        if key:
            S.set_key(card["key_name"], key)
    try:
        have = api.models(card["url"], S.get_key(card.get("key_name")), timeout=8)
    except CardError as e:
        print(f"  Couldn't get the list of models: {e}")
        have = []
    if len(have) > 25 or not have:
        card["model"] = ask("Model id", check=lambda m: "" if m else "it needs a model")
    else:
        card["model"] = have[choose("Which model?", have)]
    d = api.details(card["url"], card["model"])
    if "context" not in d:
        print("  The server doesn't say how much context the model is loaded with.")
    card["context"] = int(ask("Context length in tokens", d.get("context", 32768), lambda x: "" if x.isdigit() and int(x) >= 4096 else "a number, 4096 or more"))
    card["vision"] = yes("Can it look at images?", d.get("vision", False))
    if not cards.why_not_shareable({**card, "harness": "openai_api"}):
        card["priority"] = 10
    if card["context"] < 16384:
        print("  Note: jobs need room. Under 16,000 tokens this card will only manage small steps.")


def wizard():
    """Ask what's needed, test it, save it. Returns the card's name, or ''."""
    print("\nAdd a card\n")
    names = cards.harness_names()
    names.sort(key=lambda n: ["openai_api", "claude_code", "codex", "antigravity", "command"].index(n) if n in ("openai_api", "claude_code", "codex", "antigravity", "command") else 9)
    labels = [cards.connector(n).LABEL + ("" if not cards.connector(n).found() else "  (not installed)") for n in names]
    h = names[choose("What does this card run on?", labels)]
    missing = cards.connector(h).found()
    if missing:
        print("\n" + missing)
        if not yes("Add it anyway?", False):
            return ""
    card = {"harness": h, "priority": 50}
    if h == "openai_api":
        _api(card)
    elif h == "command":
        print(cards.connector(h).__doc__.split("Card settings:")[1].rstrip())
        card["work_cmd"] = ask("Command for a step of a job", check=lambda x: "" if x else "it needs a command")
        card["ask_cmd"] = ask("Command for a chat answer (empty = the same)", "")
    else:
        m = ask("Model (empty = its own default)", "") if h != "antigravity" else ""
        if m:
            card["model"] = m
    print()
    card["name"] = ask("Name for the card", check=lambda n: cards.check({**card, "name": n, "roles": ["worker"]}, new=True))
    team = cards.load_all()
    default = "lead,worker,researcher" if not cards.lead() else "worker"
    print("Roles: lead (answers you and plans jobs), worker, researcher, reviewer (checks others' work), notes (tidies lessons)")
    if not team:
        print("This is your first card, so it should be the lead.")
    card["roles"] = [r.strip() for r in ask("Its roles, with commas", default,
                                            lambda x: cards.check({**card, "roles": [r.strip() for r in x.split(",") if r.strip()]}, new=True)).split(",") if r.strip()]
    print("\nWhen cards share a role, the lowest number goes first. Free local models suit 10, paid ones 50.")
    card["priority"] = int(ask("Priority", card["priority"], lambda x: "" if x.isdigit() else "a number"))
    if cards.connector(h).KIND == "cli" and h in ("claude_code", "command"):
        print("\nOn a job, this card can run commands and change files with your own permissions. It isn't in the sandbox.")
        if not yes("Is that OK?", True):
            return ""
    print("\nTesting it...")
    ok, what = cards.connector(h).check(card)
    print(("  It works: " if ok else "  It didn't work: ") + what)
    if not ok and not yes("Save it anyway?", False):
        return ""
    cards.save(card)
    board.report(card["name"], "IDLE", note="ready")
    print(f"\n{card['name'].capitalize()} is on the board.")
    return card["name"]


def main():
    try:
        return wizard()
    except Cancel:
        print("\nNothing was added.")
        return ""


if __name__ == "__main__":
    main()
    sys.exit(0)
