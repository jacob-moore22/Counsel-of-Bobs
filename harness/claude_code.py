"""Claude Code, on your own Claude plan. It's never shared with friends.

Card settings (all optional): model, program, settings.
settings is a Claude Code settings file, for example one that points it at a local model server (claude --settings FILE).
On a job it can run commands and edit files without asking you, with your own permissions. It isn't in the sandbox.
"""
import os

from core import cli, settings as S
from core.errors import CardError

LABEL = "Claude Code (Anthropic's command-line agent, on your Claude plan)"
SHORT = "Claude Code"
KIND = "cli"
PROCESSES = ("claude",)
SET_UP = "Install it (https://claude.com/claude-code), run  claude  once and sign in."
WORK_TOOLS = "Bash,Read,Edit,Write,Glob,Grep"
READ_TOOLS = "Read,Glob,Grep"


def found():
    return "" if cli.program("claude") else "claude isn't installed. " + SET_UP


def _run(card, system, prompt, tools, cwd, timeout, step=None):
    exe = cli.program("claude", card)
    if not exe:
        raise CardError(found())
    sysfile = cli.own_file(step, f"system_{card['name']}.txt")
    S.write(sysfile, system, 0o600)
    cmd = [exe, "-p", "--output-format", "json", "--append-system-prompt-file", sysfile, "--permission-prompts", "none"]
    if tools:
        cmd += ["--allowedTools", tools]
    if "Edit" in tools:
        cmd += ["--permission-mode", "acceptEdits"]
    if "Bash" not in tools:
        cmd += ["--tools", tools]  # "" turns every tool off
    if card.get("settings"):
        conf = os.path.expanduser(card["settings"])
        if not os.path.isfile(conf):  # without it the card would quietly use the normal Claude plan
            raise CardError(f"the card's settings file {conf} isn't there")
        cmd += ["--settings", conf]
    if card.get("model"):
        cmd += ["--model", card["model"]]
    os.makedirs(cwd, exist_ok=True)
    try:
        code, out, err = cli.run(cmd, cwd, prompt, timeout, step, env={"BASH_DEFAULT_TIMEOUT_MS": "300000"})
    finally:
        if not step:
            os.remove(sysfile)
    d = cli.last_json(out)
    text = str((d or {}).get("result") or "").strip()
    if code != 0 or not d or d.get("is_error"):
        cli.problem(code, text or err or out, "Claude Code")
    if step:
        step.count({"cost": d.get("total_cost_usd")} if card.get("count_cost") else {})
    return text or "(no reply text)"


def check(card):
    try:
        return True, "answered: " + ask(card, "Answer in one word.", "Reply with just: ok", 120)[:40]
    except CardError as e:
        return False, str(e)


def ask(card, system, prompt, timeout=300):
    """A quick answer with no tools."""
    return _run(card, system, prompt, "", os.path.join(S.RUN, "chat"), timeout)


def work(card, step):
    text = _run(card, step.system, cli.full_task(step), READ_TOOLS if step.frozen else WORK_TOOLS, step.work, step.seconds_left(), step)
    return cli.result(text)
