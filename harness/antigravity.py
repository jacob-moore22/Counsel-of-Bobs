"""Google's Antigravity CLI (agy), on your own Google AI plan. It's never shared with friends.

Card settings (all optional): effort (low, medium, high), program. The model is the one you pick with /model in agy.
It runs in agy's own sandbox, limited to the work folder. It works in rounds: each one picks up from progress.md.
"""
import json
import os
import re

from core import cli, settings as S
from core.errors import CardError, Result

LABEL = "Antigravity CLI (Google's agy, on your Google AI plan)"
SHORT = "agy"
KIND = "cli"
PROCESSES = ("agy", "antigravity")
SET_UP = "Install Google's Antigravity CLI, run  agy  once and sign in."
ENV = {"AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1"}
ROUND_SEC = 900


def found():
    return "" if cli.program("agy") else "agy isn't installed. " + SET_UP


def _run(card, prompt, folders, cwd, effort, timeout, step=None, settings_in=None):
    exe = cli.program("agy", card)
    if not exe:
        raise CardError(found())
    os.makedirs(cwd, exist_ok=True)
    conf = os.path.join(settings_in or cwd, "agy_settings.json")
    S.write(conf, json.dumps({"enableTerminalSandbox": True, "toolPermission": "proceed-in-sandbox", "permissions": {
        "allow": [f"{what}({os.path.realpath(p)})" for what, ps in folders.items() for p in ps],
        "deny": ["command(sudo)"]}}))
    return cli.run([exe, "-p", prompt, "--sandbox", "--settings", conf, "--effort", effort, "--output-format", "json",
                    "--print-timeout", f"{int(timeout)}s"], cwd, "", timeout + 30, step, ENV)


def check(card):
    try:
        return True, "answered: " + ask(card, "Answer in one word.", "Reply with just: ok", 150)[:40]
    except CardError as e:
        return False, str(e)


def ask(card, system, prompt, timeout=170):
    cwd = os.path.join(S.RUN, "chat")
    code, out, err = _run(card, f"{system}\n\n{prompt}\n\n(Just answer. Don't use any tools.)", {"read_file": [cwd]}, cwd, "low", timeout)
    d = cli.last_json(out) or {}
    text = str(d.get("response") or d.get("result") or "").strip()
    if not text:
        cli.problem(code, err or out, "agy")
    return text


def work(card, step):
    notes = os.path.join(step.work, "progress.md") if not step.frozen else os.path.join(step.folder, "progress.md")
    where = os.path.dirname(notes)
    if not step.again:
        S.write(notes, "")
    S.write(os.path.join(step.folder, "task.md"), step.system + "\n\n" + cli.full_task(step))
    folders = {"read_file": [step.work, step.folder] + step.box.read, "write_file": [where] if step.frozen else [step.work]}
    idle = 0
    while step.seconds_left() > 60:
        before = S.read(notes)
        code, out, err = _run(card, f"Read {step.folder}/task.md, then {notes}, and carry on with the step from where it stopped. "
                              f"Keep {notes} up to date as you go. When the whole step is finished, write your report at the end of it and put DONE alone on the last line. "
                              "If you can't go on without an answer, make the last line start with BLOCKED: and say what you need.",
                              folders, step.work, card.get("effort") or "high", min(ROUND_SEC, step.seconds_left()), step, step.folder)
        text = S.read(notes).strip()
        last = text.splitlines()[-1].strip("*# ") if text else ""
        if re.fullmatch(r"DONE[.*\s]*", last):
            return Result("DONE", text.rsplit("\n", 1)[0].strip()[-6000:] if "\n" in text else str((cli.last_json(out) or {}).get("response") or "Done."))
        if last.upper().startswith("BLOCKED"):
            return Result("BLOCKED", last)
        if code not in (0, -1) and not re.search(r"print.?timeout", (err or "") + (out or ""), re.I):
            cli.problem(code, err or out, "agy")
        idle = idle + 1 if text == before.strip() else 0
        if idle >= 3:
            return Result("ERROR", "agy ran three rounds without writing any progress")
        step.note("round finished, starting the next one")
    return Result("ERROR", "stopped at the time limit for one step (max_step_minutes in config.json)")
