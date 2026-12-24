"""Projects: folders that last longer than one job, such as a codebase or a book. Many jobs can work in one.

data/projects/<name>.json says where the folder is. NOTES.md in the folder is what the cards leave for the next job.
Jobs in the same project run one after another, so two jobs never edit the same files at once.
"""
import os
import re

from . import settings as S

NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
SKIP = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", "target", ".mypy_cache"}


def names():
    try:
        return sorted(f[:-5] for f in os.listdir(S.PROJECTS) if f.endswith(".json") and NAME.match(f[:-5]))
    except OSError:
        return []


def get(name):
    if not NAME.match(str(name)):
        return None
    p = S.read_json(os.path.join(S.PROJECTS, name + ".json"))
    if not isinstance(p, dict) or not os.path.isdir(p.get("folder", "")):
        return None
    return {"about": "", **p, "private": p.get("private") is not False, "name": name}


def add(name, folder="", about=""):
    """Make a new project, or point at a folder you already have. It starts as "my machines only"."""
    if not NAME.match(name):
        raise ValueError("a project name is lowercase letters, digits, - or _")
    if os.path.exists(os.path.join(S.PROJECTS, name + ".json")):
        raise ValueError(f"there's already a project called {name}")
    home = os.path.realpath(os.path.expanduser("~"))
    if folder:
        folder = os.path.realpath(os.path.expanduser(folder))
        if not os.path.isdir(folder):
            raise ValueError(f"{folder} isn't a folder")
        rel = os.path.relpath(folder, home)
        if folder in ("/", home) or home.startswith(folder + "/") or (not rel.startswith("..") and rel.startswith(".")):
            raise ValueError("pick the project's own folder, not your home folder, a folder above it or a hidden one")
        if any((top + "/").startswith(folder + "/") or (folder + "/").startswith(top + "/") for top in (S.BASE, S.CODE)):
            raise ValueError("that folder holds the agents themselves, so a job there could change its own rules")
    else:
        folder = os.path.join(S.PROJECTS, name)
        os.makedirs(folder, exist_ok=True)
    if not os.path.exists(os.path.join(folder, "NOTES.md")):
        S.write(os.path.join(folder, "NOTES.md"), f"# {name}: notes for the next job\n\n{about}\n")
    S.write_json(os.path.join(S.PROJECTS, name + ".json"), {"folder": folder, "about": about, "private": True})
    return get(name)


def set_private(name, private):
    f = os.path.join(S.PROJECTS, name + ".json")
    p = S.read_json(f)
    if not p:
        raise KeyError(name)
    S.write_json(f, {**p, "private": bool(private)})


def notes(folder):
    """NOTES.md, but only if it's a real file in the folder. A link could point at something private."""
    p = os.path.join(folder, "NOTES.md")
    return S.read(p).strip() if os.path.realpath(p) == os.path.join(os.path.realpath(folder), "NOTES.md") else ""


def listing(folder, limit=60):
    """The files in a folder, newest first, for a prompt."""
    out = []
    for top, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP and not d.startswith(".")]
        for f in files:
            p = os.path.join(top, f)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            out.append((st.st_mtime, os.path.relpath(p, folder), st.st_size))
        if len(out) > 5000:
            break
    out.sort(reverse=True)
    lines = [f"- {name} ({size:,} bytes)" for _, name, size in out[:limit]]
    if len(out) > limit:
        lines.append(f"- ... and {len(out) - limit} more")
    return "\n".join(lines) or "(empty)"
