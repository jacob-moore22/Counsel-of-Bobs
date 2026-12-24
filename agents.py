#!/usr/bin/env python3
"""A board for a team of AI agents.

  agents                              open the board
  agents --once                       print it once, as plain text

Cards
  agents add                          add a card, step by step
  agents cards                        list them
  agents test [card]                  check that a card answers
  agents set <card> key=value ...     change a setting (roles=worker,reviewer  priority=20  model=...  enabled=false)
  agents remove <card>                take a card off the board
  agents key <NAME>                   save a key for a paid service

Messages and jobs
  agents send <card|everyone> "text"  the same as typing it on the board (--from NAME says who's writing)
  agents jobs                         list the jobs
  agents job <id>                     one job in full
  agents stop <id>                    stop a job
  agents report <name> <STATE> ...    show something else's status on the board (--job --note --of --eta)

Packs, projects and lessons
  agents packs                        list the job packs
  agents pack new <name>              start one of your own, in my-packs/
  agents pack share|private <name>    allow its jobs on friends' machines, or keep them on yours
  agents projects                     list the projects
  agents project new <name> ["about"]           a new folder that lasts longer than one job
  agents project add <name> <folder> ["about"]  a folder you already have, such as a code repo
  agents project share|private <name>
  agents lessons                      what the cards learned
  agents lesson add <card|all> "text" [--pack NAME]
  agents lesson fix <id> "how"

Friends' machines (docs/REMOTE.md)
  agents share on <card> [--slots N]  lend this computer's local model to the friends you invite
  agents share off
  agents share status
  agents invite <friend> [--address HOST]   make a friend's invite code
  agents uninvite <friend>
  agents remote add <invite> [--name NAME]  add a friend's machine to your Remote card
  agents remote remove <name>
  agents remote                       see them all

  agents doctor                       check the whole setup
  agents watch                        run the watcher here (the service normally does)
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from core import board, cards, door, engine, lessons, nodes, packs, projects, settings as S  # noqa: E402


def fail(text):
    raise SystemExit(str(text))


def options(args, *names):
    """Take --name value pairs out of the arguments."""
    got, rest, i = {}, [], 0
    while i < len(args):
        if args[i].startswith("--") and args[i][2:] in names:
            if i + 1 >= len(args):
                fail(f"{args[i]} needs a value")
            got[args[i][2:]] = args[i + 1]
            i += 2
        else:
            rest.append(args[i])
            i += 1
    return got, rest


def need(args, n):
    if len(args) < n:
        fail(__doc__)
    return args


def show_cards():
    cs = cards.load_all(True)
    if not cs:
        print("No cards yet. Add one with: agents add")
    for c in cs:
        rest = cards.out_of_usage(c["name"])
        print(f"{c['name']:<14} {', '.join(c['roles']):<28} priority {c['priority']:<4} {cards.label(c)}" + ("" if c["enabled"] else "  (off)") + (f"  (out of usage, about {rest} min)" if rest else ""))


def set_card(args):
    c = cards.get(need(args, 2)[0]) or fail(f"no card called {args[0]}")
    for pair in args[1:]:
        k, sep, v = pair.partition("=")
        if not sep or k in ("name", "harness", "nodes"):
            fail(f"write it as key=value (not {pair})")
        if k == "roles":
            c[k] = [r.strip() for r in v.split(",") if r.strip()]
        elif v == "":
            c.pop(k, None)
        else:
            try:
                c[k] = json.loads(v)
            except ValueError:
                c[k] = v
    bad = cards.check(c) or ("priority must be a number" if not isinstance(c.get("priority"), int) else "") \
        or ("parallel must be a whole number, 1 or more" if type(c.get("parallel", 1)) is not int or c.get("parallel", 1) < 1 else "")
    if bad:
        fail(bad)
    if c["name"] == cards.REMOTE and "lead" in c["roles"]:
        fail("the Remote card can't be the lead, because the lead sees your whole board")
    cards.save(c)
    print("Saved.")


def show_job(jid):
    j = engine.get(jid) or fail(f"no job {jid}")
    print(f"{j['title']}  ({j['id']})\n{j['state']}, {j['pack']} pack" + (f", project {j['project']}" if j["project"] else "")
          + (", own machines only" if engine.home_only(j) else ", friends' machines can help") + (f"\n{j['note']}" if j["note"] else ""))
    for s in j["steps"]:
        print(f"  {s['id']:<10} {s['state']:<8} {s['card']}{' on ' + s['node'] if s['node'] else ''}  {s['title']}")
    print(f"Files:   {engine.work_folder(j)}\nPrompts: {engine.folder(jid)}/steps/<step>/sent.md")
    if engine.spent(j):
        print(f"Cost:    ${engine.spent(j):.4f}")


def share(args):
    opt, args = options(args, "slots")
    what = args[0] if args else "status"
    if what == "on":
        name = args[1] if len(args) > 1 else fail("which card? agents share on <card>")
        door.share(name, opt.get("slots", 1))
        port = door.conf()["port"]
        print(f"{name}'s model can now be used by friends you invite. Your own work always goes first.\n\n"
              f"1. Let Tailscale carry it (once; it stays on after a restart):\n     sudo tailscale serve --bg --tcp={port} tcp://localhost:{port}\n"
              "2. Share this machine with your friend in Tailscale, and limit what they can reach: docs/REMOTE.md\n"
              "3. Make their invite:\n     agents invite <friend>")
    elif what == "off":
        door.stop_sharing()
        print(f"Sharing is off. To take it off Tailscale too: sudo tailscale serve --tcp={door.conf().get('port', door.PORT)} off")
    else:
        d, now = door.conf(), S.read_json(os.path.join(S.RUN, "door.json"), {}) or {}
        c = door.shared_card()
        print(f"Sharing: {(c['name'] + ' (' + c['model'] + ')') if c else 'off'}" + (f"; the door is {'open' if now.get('open') else 'closed'}" if c else "") + (f" ({now['error']})" if now.get("error") else ""))
        if d.get("card") and not c:
            why = cards.why_not_shareable(cards.get(d["card"]) or {}) if cards.get(d["card"]) else "the card is gone"
            print(f"  {d['card']} isn't being shared: {why}")
        print("Friends: " + (", ".join(f"{n} (since {f['added'][:10]})" + (" using it now" if n in now.get("using", []) else "") for n, f in (d.get("friends") or {}).items()) or "none invited"))


def show_remote():
    if not nodes.all_nodes():
        print("No friends' machines yet. Add one with: agents remote add <invite>")
        return
    nodes.refresh()
    s = nodes.seen()
    for n in nodes.all_nodes():
        i = s.get(n["name"], {})
        print(f"{n['name']:<14} {i.get('state', '?'):<6} {i.get('model', '')}  {i.get('context', 0) // 1000}K context" + (", images" if i.get("vision") else "")
              + (f", {i['speed']:.0f} tokens a second" if i.get("speed") else "") + (f"  ({i['why']})" if i.get("why") else ""))


def doctor():
    """Check everything a fresh setup needs, in the order you'd fix it."""
    from core import sandbox
    good = True

    def line(ok, text, fix=""):
        nonlocal good
        good = good and ok is not False
        print({True: "  ok    ", False: "  FIX   ", None: "  note  "}[ok] + text + (f"\n          {fix}" if fix and ok is not True else ""))

    line(sys.version_info >= (3, 10), f"Python {sys.version.split()[0]}", "Python 3.10 or newer is needed")
    S.load()
    line(True, f"settings are readable (you are {S.owner()}, this computer is {S.host()})")
    t = sandbox.selftest()
    S.write_json(os.path.join(S.RUN, "sandbox_check.json"), t)
    line(t["ok"], "the sandbox works" if t["ok"] else "the sandbox: " + "; ".join(t["failed"]), "install the bubblewrap package if it's missing, then run this again")
    if t["missing"]:
        line(None, "not installed, some jobs may want it: " + ", ".join(t["missing"]))
    try:
        age = time.time() - os.path.getmtime(os.path.join(S.RUN, "watcher_alive"))
    except OSError:
        age = None
    line(age is not None and age < 60, "the watcher is running" if age is not None and age < 60 else "the watcher isn't running", "bash install.sh, or for a look at it: agents watch")
    cs = cards.load_all()
    line(bool(cs) or None, f"{len(cs)} card{'s' if len(cs) != 1 else ''}" if cs else "no cards yet", "agents add")
    for c in cs:
        ok, what = cards.connector(c["harness"]).check(c)
        line(ok, f"{c['name']}: {what}")
    if cs and not cards.lead():
        line(None, "no card has the lead role, so jobs can't be started", "agents set <card> roles=lead,worker")
    if door.on():
        c = door.shared_card()
        line(bool(c), f"sharing {c['name']}'s model" if c else "the shared card can't be shared any more", "agents share status")
        addr = door.address()
        line(bool(addr) or None, f"Tailscale name: {addr}" if addr else "Tailscale isn't running, so friends can't reach it")
    print("\nAll good." if good else "\nFix the lines marked FIX, then run this again.")
    return 0 if good else 1


def main():
    a = sys.argv[1:]
    cmd, args = (a[0], a[1:]) if a else ("", [])
    try:
        if cmd in ("", "--once"):
            from core import dashboard
            return dashboard.print_once() if cmd else dashboard.main()
        if cmd in ("-h", "--help", "help"):
            print(__doc__)
        elif cmd == "watch":
            from core import watch
            watch.main()
        elif cmd == "add":
            from core import add_card
            add_card.main()
        elif cmd == "cards":
            show_cards()
        elif cmd == "test":
            for c in [cards.get(args[0]) or fail(f"no card called {args[0]}")] if args else cards.load_all():
                ok, what = cards.connector(c["harness"]).check(c)
                print(f"{c['name']}: {'works, ' if ok else 'PROBLEM: '}{what}")
        elif cmd == "set":
            set_card(args)
        elif cmd == "remove":
            c = cards.get(need(args, 1)[0]) or fail(f"no card called {args[0]}")
            print(f"{c['name']} is off the board. Its file is in {cards.remove(c['name'])}")
        elif cmd == "key":
            import getpass
            name = need(args, 1)[0].upper()
            S.set_key(name, getpass.getpass(f"Paste {name} (it isn't shown): ").strip())
            print(f"Saved in {S.KEYS_FILE}")
        elif cmd == "send":
            opt, args = options(args, "from")
            to = need(args, 2)[0].lower()
            if to != board.EVERYONE and not cards.get(to):
                fail(f"no card called {to}")
            board.send(to, " ".join(args[1:]), opt.get("from", "You"))
        elif cmd == "report":
            opt, args = options(args, "job", "note", "of", "chunk", "eta")
            name = need(args, 2)[0].lower()
            if cards.get(name):
                fail(f"{name} is a card, and cards report by themselves")
            board.report(name, args[1], job=opt.get("job"), note=opt.get("note", ""), chunk=opt.get("chunk"), chunks=opt.get("of"), eta=opt.get("eta"))
        elif cmd == "jobs":
            for j in engine.all_jobs() or print("No jobs yet.") or []:
                print(f"{j['id']:<40} {j['state']:<8} {sum(s['state'] == 'DONE' for s in j['steps'])}/{len(j['steps'])}  {j['title']}" + (f"  ({j['note']})" if j["note"] else ""))
        elif cmd == "job":
            show_job(need(args, 1)[0])
        elif cmd == "stop":
            print("Stopped." if engine.stop(need(args, 1)[0]) else f"no job {args[0]}")
        elif cmd in ("packs", "pack"):
            if cmd == "pack" and args:
                what, name = need(args, 2)[:2]
                if what == "new":
                    print(f"Fill in the files in {packs.new(name, ' '.join(args[2:]))}")
                elif what in ("share", "private"):
                    packs.set_private(name, what == "private")
                    print(f"{name}: " + ("only on your own machines." if what == "private" else "friends' machines can take its jobs. They see everything in those prompts."))
                else:
                    fail(__doc__)
            else:
                for n in packs.names():
                    p = packs.get(n)
                    print(f"{n:<14} {'own machines only' if p['private'] else 'OK to share':<18} {'yours' if p['mine'] else 'built in':<9} {p['description']}")
        elif cmd in ("projects", "project"):
            if cmd == "project" and args:
                what, name = need(args, 2)[:2]
                if what == "new":
                    print(f"Made {projects.add(name, '', ' '.join(args[2:]))['folder']}")
                elif what == "add":
                    print(f"Added {projects.add(name, need(args, 3)[2], ' '.join(args[3:]))['folder']}")
                elif what in ("share", "private"):
                    projects.set_private(name, what == "private")
                    print(f"{name}: " + ("only on your own machines." if what == "private" else "friends' machines can work on it, for packs that are OK to share."))
                else:
                    fail(__doc__)
            else:
                for n in projects.names():
                    p = projects.get(n)
                    print(f"{n:<14} " + (f"{'own machines only' if p['private'] else 'OK to share':<18} {p['folder']}  {p['about']}" if p else "its folder is gone"))
        elif cmd in ("lessons", "lesson"):
            opt, args = options(args, "pack")
            if args and args[0] == "add":
                lessons.add(need(args, 3)[1], " ".join(args[2:]), opt.get("pack", "any"))
                print("Noted. It joins the list within a few minutes.")
            elif args and args[0] == "fix":
                lessons.retire(need(args, 3)[1], "fixed: " + " ".join(args[2:]))
                print("Retired.")
            else:
                for l in lessons.load():
                    print(f"{l['id']:<4} {','.join(l['for'])} · {l['pack']} · seen {l['seen']}x: {l['text']}")
        elif cmd == "share":
            share(args)
        elif cmd == "invite":
            opt, args = options(args, "address")
            if not door.on():
                fail("turn sharing on first: agents share on <card>")
            code = door.invite(need(args, 1)[0], opt.get("address", ""))
            print(f"Send this to {args[0]} privately. It works like a password, and it's shown only once:\n\n{code}\n\nThey run:  agents remote add <the code>")
        elif cmd == "uninvite":
            door.uninvite(need(args, 1)[0])
            print(f"{args[0]}'s invite no longer works.")
        elif cmd == "remote":
            opt, args = options(args, "name")
            if args and args[0] == "add":
                name = nodes.add(need(args, 2)[1], opt.get("name", ""))
                i = nodes.probe(next(n for n in nodes.all_nodes() if n["name"] == name))
                print(f"Added {name}: {i['state']}" + (f", {i['model']}, {i['context'] // 1000}K context" if i.get("model") else "") + (f" ({i['why']})" if i.get("why") else ""))
                if all(packs.get(n)["private"] for n in packs.names()):
                    print("Every pack is still for your own machines only. To let friends' machines help with one: agents pack share coding")
            elif args and args[0] == "remove":
                nodes.remove(need(args, 2)[1])
                print(f"Removed {args[1]}.")
            else:
                show_remote()
        elif cmd == "doctor":
            return doctor()
        else:
            fail(f"I don't know \"{cmd}\".\n{__doc__}")
    except (ValueError, KeyError) as e:
        fail(e.args[0] if e.args else e)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main() or 0)
