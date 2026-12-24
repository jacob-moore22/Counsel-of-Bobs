"""Any other command-line agent, without writing a connector: you give the command, the card runs it.

Card settings:
  work_cmd   the command for a step of a job, for example  myagent run --file {prompt_file}
  ask_cmd    the command for a quick chat answer (empty = the same as work_cmd)
  model      optional, for {model}
{prompt} is the prompt as one argument, {prompt_file} a file with it, {folder} the work folder, {model} the model.
With neither {prompt} nor {prompt_file} the prompt goes in on standard input. What the command prints is the answer.
It runs with your own permissions, not in the sandbox. It's never shared with friends.
"""
import os
import shlex

from core import cli, settings as S
from core.errors import CardError

LABEL = "Another command-line agent (you give the command)"
SHORT = "command"
KIND = "cli"
PROCESSES = ()


def found():
    return ""


def _run(card, which, prompt, cwd, timeout, step=None):
    line = card.get(which) or card.get("work_cmd") or ""
    try:
        parts = shlex.split(line)
    except ValueError as e:
        raise CardError(f"the card's {which} has a quoting mistake: {e}")
    if not parts:
        raise CardError(f"the card has no {which}")
    exe = cli.program(parts[0])
    if not exe:
        raise CardError(f"{parts[0]} isn't installed")
    os.makedirs(cwd, exist_ok=True)
    f = cli.own_file(step, f"prompt_{card['name']}.txt")
    S.write(f, prompt, 0o600)
    fill = {"{prompt}": prompt, "{prompt_file}": f, "{folder}": cwd, "{model}": card.get("model", "")}
    args = []
    for p in parts[1:]:
        for k, v in fill.items():
            if p == k:  # a whole argument
                p = v
                break
            if k != "{prompt}":
                p = p.replace(k, v)
        args.append(p)
    by_stdin = "{prompt}" not in parts and "{prompt_file}" not in line
    try:
        code, out, err = cli.run([exe] + args, cwd, prompt if by_stdin else "", timeout, step)
    finally:
        if not step:
            os.remove(f)
    if code != 0 or not out.strip():
        cli.problem(code, err or out, parts[0])
    return out.strip()


def check(card):
    try:
        return True, "answered: " + ask(card, "Answer in one word.", "Reply with just: ok", 180)[-60:]
    except CardError as e:
        return False, str(e)


def ask(card, system, prompt, timeout=300):
    return _run(card, "ask_cmd", f"{system}\n\n{prompt}", os.path.join(S.RUN, "chat"), timeout)


def work(card, step):
    return cli.result(_run(card, "work_cmd", step.system + "\n\n" + cli.full_task(step), step.work, step.seconds_left(), step))
