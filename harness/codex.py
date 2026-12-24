"""Codex, OpenAI's command-line agent, on your own plan. It's never shared with friends.

Card settings (all optional): model, effort, program.
It runs in Codex's own sandbox: on a job it can write in the work folder and nowhere else.
"""
import os

from core import cli, settings as S
from core.errors import CardError

LABEL = "Codex (OpenAI's command-line agent, on your ChatGPT plan)"
SHORT = "Codex"
KIND = "cli"
PROCESSES = ("codex",)
SET_UP = "Install it (npm install -g @openai/codex), run  codex  once and sign in."


def found():
    return "" if cli.program("codex") else "codex isn't installed. " + SET_UP


def _run(card, prompt, sandbox, cwd, timeout, step=None):
    exe = cli.program("codex", card)
    if not exe:
        raise CardError(found())
    os.makedirs(cwd, exist_ok=True)
    last = cli.own_file(step, "codex_last.txt")
    S.write(last, "")
    cmd = [exe, "exec", "--skip-git-repo-check", "--sandbox", sandbox, "-c", 'approval_policy="never"', "--color", "never",
           "-C", cwd, "-o", last]
    if not step:
        cmd.append("--ephemeral")
    if card.get("model"):
        cmd += ["-m", card["model"]]
    if card.get("effort"):
        cmd += ["-c", f'model_reasoning_effort="{card["effort"]}"']  # codex exec has no flag for it
    try:
        code, out, err = cli.run(cmd + ["-"], cwd, prompt, timeout, step)
        text = S.read(last).strip()
    finally:
        os.remove(last)
    if code != 0 or not text:
        cli.problem(code, (err or "")[-3000:] + " " + (out or "")[-1000:], "Codex")
    return text


def check(card):
    try:
        return True, "answered: " + ask(card, "Answer in one word.", "Reply with just: ok", 180)[:40]
    except CardError as e:
        return False, str(e)


def ask(card, system, prompt, timeout=300):
    return _run(card, f"{system}\n\n{prompt}\n\n(Just answer. Don't run commands or look at files.)", "read-only", os.path.join(S.RUN, "chat"), timeout)


def work(card, step):
    text = _run(card, step.system + "\n\n" + cli.full_task(step), "read-only" if step.frozen else "workspace-write", step.work, step.seconds_left(), step)
    return cli.result(text)
