"""Job packs: everything the team should know about one kind of work.

  <pack>/pack.json         {"title", "description", "private": true, "review": true, "network": true, "context": 8000, "vision": false}
  <pack>/instructions.md   how this kind of job is done
  <pack>/rules*.md         rules that win over the instructions and examples (optional)
  <pack>/checklist.md      what the reviewer checks (optional)
  <pack>/files/            templates and examples the cards can read (optional)

Packs that come with the framework are in packs/. Yours go in my-packs/, which never goes to GitHub. A pack of yours
with the same name wins. private = "my machines only": its jobs never run on a friend's machine. Every pack starts
private; `agents pack share <name>` changes that.
"""
import glob
import os
import re

from . import settings as S

DEFAULTS = {"title": "", "description": "", "private": True, "review": True, "network": True, "context": 8000, "vision": False}
NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def names():
    out = set()
    for top in (S.PACKS, S.MY_PACKS):
        for f in glob.glob(os.path.join(top, "*", "pack.json")):
            n = os.path.basename(os.path.dirname(f))
            if NAME.match(n):
                out.add(n)
    return sorted(out, key=lambda n: (n != "general", n))


def get(name):
    """A pack with its text loaded, or None."""
    if not NAME.match(str(name)):
        return None
    for top in (S.MY_PACKS, S.PACKS):
        d = os.path.join(top, name)
        p = S.read_json(os.path.join(d, "pack.json"))
        if isinstance(p, dict):
            break
    else:
        return None
    mine = (S.load()["packs"] or {}).get(name) or {}
    files = os.path.join(d, "files")
    p = {**DEFAULTS, **p, **mine, "name": name, "folder": d, "mine": top == S.MY_PACKS,
         "instructions": S.read(os.path.join(d, "instructions.md")).strip(),
         "rules": "\n\n".join(filter(None, (S.read(f).strip() for f in sorted(glob.glob(os.path.join(d, "rules*.md")))))),
         "checklist": S.read(os.path.join(d, "checklist.md")).strip(),
         "files": files if os.path.isdir(files) and os.listdir(files) else ""}
    p["private"] = p["private"] is not False  # anything but a clear "false" keeps it home
    p["title"] = p["title"] or name
    return p


def set_private(name, private):
    if not get(name):
        raise KeyError(name)
    all_ = dict(S.load()["packs"] or {})
    all_[name] = {**(all_.get(name) or {}), "private": bool(private)}
    S.save({"packs": all_})


def new(name, description=""):
    """Start a pack of your own, with files to fill in."""
    if not NAME.match(name):
        raise ValueError("a pack name is lowercase letters, digits, - or _")
    d = os.path.join(S.MY_PACKS, name)
    if os.path.exists(d):
        raise ValueError(f"{d} is already there")
    S.write_json(os.path.join(d, "pack.json"), {"title": name.replace("-", " ").capitalize(), "description": description or "What this kind of job is, in one sentence",
                                                "private": True, "review": True, "network": True, "context": 8000, "vision": False})
    S.write(os.path.join(d, "instructions.md"), "# How this kind of job is done\n\nSteps, tools, file names, what the finished thing looks like.\n")
    S.write(os.path.join(d, "rules.md"), "# Rules\n\nWhat must always or never happen. These win over the instructions and any example.\n")
    S.write(os.path.join(d, "checklist.md"), "- What the reviewer checks, one line each.\n")
    os.makedirs(os.path.join(d, "files"), exist_ok=True)
    return d
